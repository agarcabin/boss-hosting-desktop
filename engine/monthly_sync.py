"""Read only missing closed BOSS days. Never infer a zero or overwrite an existing row."""

from __future__ import annotations

import time
from collections import Counter

import platform_client
from adapters.boss_electron import MONTHLY_METRIC_COLUMNS


def usable_scope(meta):
    """A verified subset is sufficient for a delta, never for replacing all jobs."""
    if not meta.get("ok") or meta.get("scope_unverified"):
        return False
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


def retry_pending(client, person, body, *, deadline=None):
    """Older pending files also contain previously synced rows. Reconcile on every retry."""
    try:
        dates = [r["stat_date"] for r in body["items"]]
        scope = {k: body[k] for k in ("boss_job_title", "boss_job_id") if body.get(k)}
        gaps, = _lookup(client, person, body, [scope], min(dates), max(dates), deadline)
        if person != client.operation_person_stamp():
            return {"ok": False, "code": "performance_owner_changed"}
        items = [r for r in body["items"] if r["stat_date"] in gaps]
        if not items:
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
              current, cancelled, progress, on_yesterday):
    client = server.platform_client
    started = time.monotonic()
    stats = dict(query_ms=0, monthly_ms=0, upload_ms=0, missing=0, requested_scopes=0,
                 read_rows=0, submitted=0, inserted=0, existing=0, remaining=0, uia_stats={})
    result = dict(ok=False, uploaded=False, history_complete=False, monthly_synced=False, history_days=0,
                  stat_date=yesterday, synced_on_date=today, incremental=True, monthly_jobs_skipped=0)

    pending = []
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
    if meta.get("partial"):
        result["verified_subset"] = True
        if not in_check or not key or not jobs or meta.get("total_count") != len(jobs):
            return finish("jobs_unverified")
    if stale():
        return finish("scope_changed")
    if not key:
        key = server._daily_check_key()
    native = str(meta.get("boss_account_id") or "").strip()
    observed_label = str(meta.get("observed_account_label") or "").strip()
    if not key or key[:2] != (today, person[0]) or (native and native != key[2]):
        return finish("account_unverified")
    # Visual job readers can lack an account ID even if the live workbench
    # exposed one. A local workbench fingerprint must never become a cloud ID.
    if not native and not key[2].startswith("workbench:"):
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
    first = today[:8] + "01"
    days = int(today[-2:]) - 1
    try:
        gaps = _lookup(client, person, account, scopes, first, yesterday, min(deadline, time.monotonic() + 4))
    except (ValueError, OSError, platform_client.PlatformClientError):
        stats["query_ms"] = round((time.monotonic() - started) * 1000)
        return finish("scope_changed" if stale() else "missing_query_failed")
    stats["query_ms"] = round((time.monotonic() - started) * 1000)
    if stale():
        return finish("scope_changed")
    if not isinstance(gaps, list) or len(gaps) != len(scopes) or not all(isinstance(g, list) for g in gaps):
        return finish("missing_query_failed")
    original = [frozenset(s) for s in gaps]
    pending = [set(s) for s in gaps]
    required.update(i for i in range(1, len(pending)) if pending[i])
    stats.update(missing=sum(map(len, gaps)), requested_scopes=sum(bool(g) for g in gaps))
    stats["remaining"] = stats["missing"]
    result["history_days"] = days - len(pending[0])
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
                fresh = _lookup(client, person, account, scopes, first, yesterday, min(deadline, query_start + 4))
            except (ValueError, OSError, platform_client.PlatformClientError):
                break
            finally:
                stats["query_ms"] += round((time.monotonic() - query_start) * 1000)
            if (not isinstance(fresh, list) or len(fresh) != len(scopes)
                    or not all(isinstance(group, list) for group in fresh)):
                break
            if stale() or key != server._daily_check_key():
                return finish("scope_changed")
            for i in required:
                pending[i].intersection_update(fresh[i])
            gaps = [sorted(group) for group in pending]
            if not any(gaps) or deadline - time.monotonic() < 8:
                break
            retried.update(i for i in required if pending[i])
        # Many scopes each need an acknowledged write. Reserve a bounded share of
        # the same overall deadline so later jobs can be saved before it expires.
        upload_budget = min(9, max(4, sum(bool(group) for group in gaps) * .75))
        # No UI lock during the network probe, and no navigation at all when complete.
        if not server._boss_ui_lock.acquire(blocking=not non_blocking):
            return finish("boss_ui_busy")
        try:
            if stale() or key != server._daily_check_key():
                return finish("scope_changed")
            if in_check:
                server._update_self_check_step("monthly_data", status="running",
                    detail=(f"正在补采 {len(retried)} 个岗位的缺失明细…" if attempt else
                            f"需补 {stats['missing']} 条月报，正在读取缺失日期…"))
            read_start = time.monotonic()
            raw = server.boss.collect_monthly_performance(
                jobs, today=today, allow_navigation=True, job_account=(native, observed_label),
                missing_dates=gaps, cancel=cancelled, jobs_deadline=deadline - upload_budget - 1,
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
                              "option_menu_empty", "missing_dates", "budget", "unverified_table",
                              "ambiguous_title", "ambiguous_id", "read_error") and type(count) is int:
                    observations["skipped_" + reason] = count
            for name, value in observations.items():
                stats["uia_stats"][name] = stats["uia_stats"].get(name, 0) + value
            if not raw.get("scopes") and time.monotonic() >= deadline:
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
        if ((native and read_id != native) or (read_id and read_id != key[2])
                or (not native and observed_label and label and label != observed_label)):
            return finish("scope_changed")
        if (read_id and read_id != native) or (not native and label and
                server._effective_boss_account_label(label) != account["boss_account_label"]):
            # The reader discovered a stronger identity than the initial list. It cannot use
            # a gap list obtained for a different account key.
            return finish("account_unverified")

        upload_start = time.monotonic()
        upload_end = min(deadline, upload_start + upload_budget) if in_check else deadline
        failed = False
        for i, rows in _batches(raw, scopes, gaps):
            if stale():
                return finish("scope_changed")
            stats["read_rows"] += len(rows)
            receipt = {}
            body = {**account, **scopes[i], "items": rows}
            ok = server._save_boss_history("monthly", body, person, today[:7],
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
    result.update(ok=complete, monthly_synced=not pending[0], history_complete=complete,
                  history_days=days-len(pending[0]), monthly_jobs_skipped=sum(map(bool, pending[1:])),
                  uploaded=complete and bool(stats["submitted"]))
    if complete:
        return finish("monthly_inserted")
    return finish("upload_unconfirmed" if failed else "monthly_timeout" if time.monotonic() >= deadline
                  else "history_incomplete")
