"""Read only yesterday's missing BOSS data (Beijing time). Never infer a zero or overwrite an existing row."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from datetime import date, timedelta
from collections import Counter
from contextlib import contextmanager

import platform_client
import secrets_dpapi
import state_paths
from adapters.boss_electron import MONTHLY_METRIC_COLUMNS


def _report_size(width, height, dpi):
    scale = max(96, dpi) / 96
    if width >= 1040 * scale and height >= 800 * scale:
        return width, height
    return max(width, round(1500 * scale)), max(height, round(1000 * scale))


@contextmanager
def _monthly_viewport(boss):
    """Let Chromium lay out the month selector and all columns on a small monitor."""
    from adapters.boss_electron import Win32BossBackend
    if not isinstance(getattr(boss, "backend", None), Win32BossBackend):
        yield
        return
    import ctypes as c
    from ctypes import wintypes as wt
    win = getattr(boss, "bound_window", None)
    if not win:
        boss.detect_state(ax_timeout_s=.35)
        win = boss.bound_window
    if not win or not boss.is_eligible_main_window(win):
        yield
        return
    api = c.WinDLL("user32")
    hwnd = wt.HWND(win.hwnd)
    def frame():
        pid, rect = wt.DWORD(), wt.RECT()
        if (api.GetWindowThreadProcessId(hwnd, c.byref(pid)) and pid.value == win.pid
                and not api.IsIconic(hwnd) and api.GetWindowRect(hwnd, c.byref(rect))):
            return rect.left, rect.top, rect.right-rect.left, rect.bottom-rect.top
    initial = frame()
    if not initial:
        yield
        return
    size = _report_size(*initial[2:], api.GetDpiForWindow(hwnd))
    flag = "BossHostingDesktop.MonthlyViewport.v1"
    if size == initial[2:] or not api.SetPropW(hwnd, flag, wt.HANDLE(1)):
        yield
        return
    def resize(dims):
        # Keep position, stacking and focus when sizing the temporary frame.
        return api.SetWindowPos(hwnd, None, 0, 0, *dims, 0x0002 | 0x0004 | 0x0010 | 0x0400)
    class Placement(c.Structure):
        _fields_ = [("length", wt.UINT), ("flags", wt.UINT), ("show", wt.UINT),
                    ("min", wt.POINT), ("max", wt.POINT), ("normal", wt.RECT)]
    original = Placement()
    original.length = c.sizeof(original)
    was_maximized = api.IsZoomed(hwnd) and api.GetWindowPlacement(hwnd, c.byref(original))
    placed = None
    try:
        if was_maximized:
            # Windows clamps a maximized Electron frame to the work area even
            # when SetWindowPos reports success. Restore without taking focus.
            api.ShowWindow(hwnd, 4)
            time.sleep(.2)
        if resize(size):
            time.sleep(.35)
            placed = frame()
        yield
    finally:
        try:
            if was_maximized and frame() and (not placed or frame() == placed):
                api.SetWindowPlacement(hwnd, c.byref(original))
            elif placed and frame() == placed and placed[:2] == initial[:2]:
                resize(initial[2:])
        finally:
            api.RemovePropW(hwnd, flag)


def platform_scope(key):
    return bool(key and key[2].startswith("platform-session:"))


def usable_scope(meta):
    """A verified subset is sufficient for a delta, never for replacing all jobs."""
    if not meta.get("ok") or meta.get("scope_unverified"):
        return False
    if meta.get("platform_scoped") and meta.get("total_count"):
        return True
    if not meta.get("partial"):
        return True
    page = meta.get("paging") or {}
    return bool(meta.get("account_rechecked") and meta.get("rows_verified")
                and meta.get("source") == "job_management"
                and page.get("ocr_skipped") == "uia_msaa_agree"
                and page.get("reason") == "no_footer" and not page.get("filter_mismatch"))


def _scope(job):
    title = str(job.get("title") or job.get("boss_published_title") or "").strip()
    job_id = str(job.get("boss_job_id") or "").strip()
    if not title or len(title) > 180 or len(job_id) > 180:
        raise ValueError("unverified_job")
    return {"boss_job_title": title, **({"boss_job_id": job_id} if job_id else {})}


def _key(scope):
    return (("id", scope["boss_job_id"]) if scope.get("boss_job_id")
            else ("title", scope.get("boss_job_title", "")))


def _row_valid(row):
    return all(type(row.get(k)) is int and row[k] >= 0 for k in MONTHLY_METRIC_COLUMNS.values())


def _lookup(client, person, account, scopes, first, last, deadline):
    return client.boss_monthly_missing(
        first, last, account_label=account["boss_account_label"], account_id=account.get("boss_account_id", ""),
        scopes=scopes, expected_person=person, deadline=deadline)


def _yesterday(today):
    return (date.fromisoformat(today) - timedelta(days=1)).isoformat()


def _yesterday_gaps(client, person, account, scopes, day, deadline):
    groups = _lookup(client, person, account, scopes, day, day, deadline)
    if (not isinstance(groups, list) or len(groups) != len(scopes)
            or any(group not in ([], [day]) for group in groups)):
        raise ValueError("invalid_yesterday_gaps")
    return groups


def retry_pending(client, person, body, *, deadline=None):
    """Recheck old multi-day files without widening the current collection window."""
    try:
        today = platform_client._china_today_iso()
        day = _yesterday(today)
        items = [r for r in body["items"] if r["stat_date"] == day]
        if not items:
            return {"ok": True, "code": "outside_window", "saved_count": 0, "existing_count": 0}
        scope = {k: body[k] for k in ("boss_job_title", "boss_job_id") if body.get(k)}
        gaps, = _yesterday_gaps(client, person, body, [scope], day, deadline)
        if person != client.operation_person_stamp() or today != platform_client._china_today_iso():
            return {"ok": False, "code": "performance_owner_changed"}
        if not gaps:
            return {"ok": True, "code": "monthly_current", "saved_count": 0, "existing_count": 0}
        return client.ingest_boss_monthly_missing({**body, "items": items}, expected_person=person,
                                                  deadline=deadline)
    except (ValueError, TypeError, AttributeError, KeyError, OSError, platform_client.PlatformClientError) as exc:
        return {"ok": False, "code": "missing_query_failed", "status_code": getattr(exc, "status_code", None)}


def _batches(raw, scopes, gaps):
    """Reject duplicate or misidentified scopes, even if the UI reported their row counts as complete."""
    observed = raw.get("scopes") or []
    counts = Counter(s.get("scope_index") for s in observed if isinstance(s, dict) and type(s.get("scope_index")) is int)
    for s in observed:
        i = s.get("scope_index") if isinstance(s, dict) else None
        if type(i) is not int or not 0 <= i < len(scopes) or counts[i] != 1 or not gaps[i]:
            continue
        if any(str(s.get(k) or "").strip() != scopes[i].get(k, "") for k in ("boss_job_id", "boss_job_title")):
            continue
        items = [r for r in s.get("items") or [] if isinstance(r, dict) and r.get("stat_date") in gaps[i]]
        seen = Counter(r["stat_date"] for r in items)
        valid = [{k: r[k] for k in ("stat_date", *MONTHLY_METRIC_COLUMNS.values())}
                 for r in items if seen[r["stat_date"]] == 1 and _row_valid(r)]
        if valid:
            yield i, valid


def reconcile(server, *, person, today, yesterday, key, deadline, in_check, collect_jobs, non_blocking,
              current, cancelled, progress, on_yesterday, enqueue=None):
    client = server.platform_client
    started = time.monotonic()
    stats = dict(query_ms=0, monthly_ms=0, upload_ms=0, missing=0, requested_scopes=0,
                 read_rows=0, submitted=0, inserted=0, existing=0, remaining=0, uia_stats={})
    result = dict(ok=False, uploaded=False, history_complete=False, monthly_synced=False, history_days=0,
                  stat_date=yesterday, synced_on_date=today, incremental=True, monthly_jobs_skipped=0)

    pending = []
    queued = 0
    required = set()
    retried = set()
    nonzero = set()
    acknowledged = Counter()
    def finish(code):
        if pending:
            outstanding = {i for i in required if pending[i]}
            successes = required - outstanding
            zero = {i for i in successes - nonzero if acknowledged[i] == len(original[i])}
            stats.update(job_total=len(jobs), job_expected=len(required), job_success=len(successes),
                         job_zero=len(zero), job_failed=len(outstanding), job_retried=len(retried),
                         job_recovered=len(retried - outstanding), remaining=sum(map(len, pending)))
            for i in sorted(required):
                status = "pending" if i in outstanding else "zero" if i in zero else "complete"
                server.log("info", "startup", f"monthly_job index={i}/{len(jobs)} result={status} "
                           f"needed={len(original[i])} pending={len(pending[i])} retry={int(i in retried)}")

        elapsed = round((time.monotonic() - started) * 1000)
        server.log("info" if result["ok"] else "warn", "startup",
                   f"monthly delta code={code} elapsed_ms={elapsed} " +
                   " ".join(f"{k}={v}" for k, v in stats.items() if k != "uia_stats") +
                   " " + " ".join(f"uia_{k}={v}" for k, v in stats["uia_stats"].items()))
        return {**result, **stats, "code": code, "elapsed_ms": elapsed}

    def stale():
        return (not current() or person != client.operation_person_stamp()
                or today != platform_client._china_today_iso() or cancelled(check_budget=False))

    with server._lock:
        meta = dict(server._published_jobs_meta or {})
        live = server._published_jobs_date == today
        jobs = [dict(j) for j in server._published_jobs] if live and collect_jobs else []
    if not live or not usable_scope(meta):
        return finish("jobs_unverified")
    if meta.get("partial") and not meta.get("platform_scoped"):
        result["verified_subset"] = True
        if not in_check or not key or not jobs or meta.get("total_count") != len(jobs):
            return finish("jobs_unverified")
    if stale():
        return finish("scope_changed")
    if not key:
        key = server._daily_check_key()
    native = str(meta.get("boss_account_id") or "").strip()
    observed_label = str(meta.get("observed_account_label") or "").strip()
    if platform_scope(key):
        native, observed_label = "", ""
    if not key or key[:2] != (today, person[0]) or (native and native != key[2]):
        return finish("account_unverified")
    # Visual job readers can lack an account ID even if the live workbench
    # exposed one. A local workbench fingerprint must never become a cloud ID.
    if not native and not platform_scope(key) and not key[2].startswith("workbench:"):
        native = key[2]
    account = {"boss_account_label": server._effective_boss_account_label(observed_label)}
    if native:
        account["boss_account_id"] = native
    try:
        scopes = [{}] + [_scope(job) for job in jobs]
        if len(set(map(_key, scopes))) != len(scopes):
            return finish("jobs_unverified")
    except ValueError:
        return finish("jobs_unverified")
    if yesterday != _yesterday(today):
        return finish("scope_changed")
    try:
        gaps = _yesterday_gaps(client, person, account, scopes, yesterday, min(deadline, time.monotonic() + 4))
    except (ValueError, OSError, platform_client.PlatformClientError):
        stats["query_ms"] = round((time.monotonic() - started) * 1000)
        return finish("scope_changed" if stale() else "missing_query_failed")
    stats["query_ms"] = round((time.monotonic() - started) * 1000)
    if stale():
        return finish("scope_changed")
    original = [frozenset(s) for s in gaps]
    pending = [set(s) for s in gaps]
    required.update(i for i in range(1, len(pending)) if pending[i])
    stats.update(missing=sum(map(len, gaps)), requested_scopes=sum(bool(g) for g in gaps))
    stats["remaining"] = stats["missing"]
    result["history_days"] = int(not pending[0])
    if not stats["missing"]:
        if key != server._daily_check_key() or person != client.operation_person_stamp() or cancelled(check_budget=False):
            return finish("scope_changed")
        result.update(ok=True, history_complete=True, monthly_synced=True, skipped_cached=True)
        return finish("monthly_current")

    # A confirmed aggregate never hides missing job rows. Retry at most once within
    # the original budget. A lost acknowledgement must wait for a new self-check.
    for attempt in range(2):
        if attempt:
            if failed or pending[0] or not any(pending[1:]) or deadline - time.monotonic() < 10:
                break
            if stale():
                return finish("scope_changed")
            query_start = time.monotonic()
            try:
                fresh = _yesterday_gaps(client, person, account, scopes, yesterday, min(deadline, query_start + 4))
            except (ValueError, OSError, platform_client.PlatformClientError):
                break
            finally:
                stats["query_ms"] += round((time.monotonic() - query_start) * 1000)
            if stale() or key != server._daily_check_key():
                return finish("scope_changed")
            for i in required:
                pending[i].intersection_update(fresh[i])
            gaps = [sorted(group) for group in pending]
            if not any(gaps) or deadline - time.monotonic() < 8:
                break
            retried.update(i for i in required if pending[i])
        # Foreground collection owns the whole deadline. Only local durable writes run here.
        # No UI lock during the network probe, and no navigation at all when complete.
        if not server._boss_ui_lock.acquire(blocking=not non_blocking):
            return finish("boss_ui_busy")
        try:
            if stale() or key != server._daily_check_key():
                return finish("scope_changed")
            if in_check:
                server._update_self_check_step("monthly_data", status="running",
                    detail=(f"正在补采昨日 {len(retried)} 个岗位的缺失明细…" if attempt else
                            f"正在读取昨日缺失的 {stats['missing']} 条数据…"))
            read_start = time.monotonic()
            with _monthly_viewport(server.boss):
                raw = server.boss.collect_monthly_performance(
                    jobs, today=today, allow_navigation=True, job_account=None if platform_scope(key) else (native, observed_label),
                    missing_dates=gaps, cancel=cancelled, jobs_deadline=deadline,
                    progress=progress if in_check else None) or {}
            stats["monthly_ms"] += round((time.monotonic() - read_start) * 1000)
            observations = {k: v for k, v in (raw.get("uia_stats") or {}).items()
                                  if type(v) is int and k in ("elapsed_ms", "scopes_requested", "scopes_read",
                                  "scopes_skipped", "dates_requested", "dates_read", "page_reads",
                                  "table_scrolls", "row_reads_saved", "menu_cache_hits", "tab_cache_hits", "observation_reuses",
                                  "initial_docs_reused", "nav_host_hits", "menu_opens", "menu_reads", "menu_scrolls", "wait_ms",
                                  "menu_wheels", "menu_pages", "menu_stagnant", "menu_jump_hits",
                                  "menu_unverified", "wheel_unverified")}
            for reason, count in (raw.get("skip_reasons") or {}).items():
                if reason in ("option_scroll_unverified", "option_click_unavailable", "option_not_found",
                              "option_menu_empty", "option_duplicate_title", "option_duplicate_id",
                              "option_id_conflict", "missing_dates", "budget", "unverified_table",
                              "ambiguous_title", "ambiguous_id", "read_error") and type(count) is int:
                    observations["skipped_" + reason] = count
            for name, value in observations.items():
                stats["uia_stats"][name] = stats["uia_stats"].get(name, 0) + value
            if not raw.get("scopes") and time.monotonic() >= deadline:
                if queued:
                    break
                return finish("monthly_timeout")
            if stale() or key != server._daily_check_key():
                return finish("scope_changed")
        finally:
            server._boss_ui_lock.release()

        if not raw:
            if attempt:
                break
            return finish("history_incomplete")
        read_id = str(raw.get("boss_account_id") or "").strip()
        label = str(raw.get("boss_account_label") or "").strip()
        if platform_scope(key):
            read_id, label = "", ""
        if ((native and read_id != native) or (read_id and read_id != key[2])
                or (not native and observed_label and label and label != observed_label)):
            return finish("scope_changed")
        if (read_id and read_id != native) or (not native and label and
                server._effective_boss_account_label(label) != account["boss_account_label"]):
            # The reader discovered a stronger identity than the initial list. It cannot use
            # a gap list obtained for a different account key.
            return finish("account_unverified")

        upload_start = time.monotonic()
        if enqueue is not None:
            batches = list(_batches(raw, scopes, gaps))
            if stale():
                return finish("scope_changed")
            if batches:
                bodies = [{**account, **scopes[i], "items": rows} for i, rows in batches]
                summary = next((r for i, rows in batches if not i for r in rows
                                if r["stat_date"] == yesterday), None)
                if not enqueue(person, bodies):
                    return finish("queue_failed")
                for i, rows in batches:
                    queued += len(rows)
                    stats["read_rows"] += len(rows)
                    pending[i].difference_update(row["stat_date"] for row in rows)
                    if any(row[k] for row in rows for k in MONTHLY_METRIC_COLUMNS.values()):
                        nonzero.add(i)
                    acknowledged[i] += len(rows)
                result.update(queued=queued, summary_collected=not pending[0])
                # The local snapshot is an observation, not a server receipt.
                if summary is not None and not stale():
                    on_yesterday(raw)
            failed = False
            continue
        upload_end = deadline
        failed = False
        for i, rows in _batches(raw, scopes, gaps):
            if stale():
                return finish("scope_changed")
            stats["read_rows"] += len(rows)
            receipt = {}
            body = {**account, **scopes[i], "items": rows}
            ok = server._save_boss_history("monthly", body, person, yesterday[:7],
                                           upload_deadline=0.0 if failed else upload_end, monthly_receipt=receipt)
            if receipt.get("attempted"):
                stats["submitted"] += len(rows)
            if not ok:
                failed = True
                continue
            stats["inserted"] += receipt["saved_count"]
            stats["existing"] += receipt["existing_count"]
            pending[i].difference_update(row["stat_date"] for row in rows)
            acknowledged[i] += len(rows)
            if any(row[k] for row in rows for k in MONTHLY_METRIC_COLUMNS.values()):
                nonzero.add(i)
            if i == 0 and receipt["saved_count"] == len(rows) and yesterday in gaps[0]:
                if any(row["stat_date"] == yesterday for row in rows) and not stale():
                    on_yesterday(raw)
        stats["upload_ms"] += round((time.monotonic() - upload_start) * 1000)
    stats["remaining"] = sum(map(len, pending))
    if stale():
        return finish("scope_changed")
    complete = not stats["remaining"]
    if queued:
        result.update(collection_complete=complete, history_days=int(not pending[0]),
                      monthly_jobs_skipped=sum(map(bool, pending[1:])))
        return finish("queued" if complete else "queued_partial")
    result.update(ok=complete, monthly_synced=not pending[0], history_complete=complete,
                  history_days=int(not pending[0]), monthly_jobs_skipped=sum(map(bool, pending[1:])),
                  uploaded=complete and bool(stats["submitted"]))
    if complete:
        return finish("monthly_inserted")
    return finish("upload_unconfirmed" if failed else "monthly_timeout" if time.monotonic() >= deadline
                  else "history_incomplete")


class MonthlyOutbox:
    """Encrypted, immutable per-capture files. A replay always rechecks missing dates."""

    def __init__(self, client, log, on_confirm=None):
        self.on_confirm = on_confirm
        self.client = client
        self.log = log
        self.lock = threading.Lock()
        self.running = False
        self.wake = False
        self.idle = threading.Event()
        self.idle.set()

    def _folder(self, person):
        owner = hashlib.sha256(person[0].encode()).hexdigest()
        return state_paths.state_dir() / "monthly_outbox" / owner

    def enqueue(self, person, bodies, *, ticket=None):
        if not bodies or not person[0] or self.client.operation_person_stamp() != person:
            return False
        try:
            blob = json.dumps({"owner": person[0], "batches": bodies, "ticket": ticket}, ensure_ascii=False).encode()
            path = self._folder(person) / f"{time.time_ns()}-{uuid.uuid4().hex}.bin"
            secrets_dpapi._atomic_write_bytes(path, secrets_dpapi.dpapi_protect(blob))
        except Exception as exc:
            self.log("warn", "startup", f"monthly queue_failed error={type(exc).__name__}")
            return False
        self.start()
        return True

    def start(self):
        # Never wait for a network operation or the legacy history cache lock.
        with self.lock:
            self.wake = True
            if not self.running:
                self.running = True
                self.idle.clear()
                try:
                    threading.Thread(target=self._run, daemon=True, name="monthly-upload").start()
                except RuntimeError:
                    self.running = False
                    self.idle.set()
                    self.log("warn", "startup", "monthly upload deferred")

    def _run(self):
        while True:
            with self.lock:
                self.wake = False
            try:
                self._flush()
            except Exception as exc:
                self.log("warn", "startup", f"monthly upload deferred error={type(exc).__name__}")
            with self.lock:
                if not self.wake:
                    self.running = False
                    self.idle.set()
                    return

    def _flush(self):
        client = self.client
        person = client.operation_person_stamp()
        if not person[0] or not client.is_authenticated or client.offline_mode or client.is_guest:
            return
        for path in sorted(self._folder(person).glob("*.bin")):
            try:
                item = json.loads(secrets_dpapi.dpapi_unprotect(path.read_bytes()))
                if item["owner"] != person[0]:
                    continue
                batches = item["batches"]
            except Exception as exc:
                self.log("warn", "startup", f"monthly queue_unreadable error={type(exc).__name__}")
                continue
            saved = 0
            target = _yesterday(platform_client._china_today_iso())
            expired = any(row.get("stat_date") != target for body in batches for row in body["items"])
            for body in batches:
                if client.operation_person_stamp() != person:
                    return
                receipt = retry_pending(client, person, body, deadline=time.monotonic() + 30)
                if not receipt.get("ok"):
                    self.log("warn", "startup", f"monthly upload deferred saved={saved}")
                    return
                expired |= receipt.get("code") == "outside_window"
                saved += receipt.get("saved_count", 0)
            if expired:
                # Keep the encrypted evidence outside the active queue. Never issue a false receipt.
                path.rename(path.with_suffix(".expired"))
                self.log("info", "startup", f"monthly upload expired inserted={saved}")
                continue
            path.unlink(missing_ok=True)
            if self.on_confirm and item.get("ticket") and client.operation_person_stamp() == person:
                self.on_confirm(person, item["ticket"])
            self.log("info", "startup", f"monthly upload confirmed scopes={len(batches)} inserted={saved}")
