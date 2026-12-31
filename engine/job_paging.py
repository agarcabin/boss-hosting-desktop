"""Paged, order-preserving reader for scrollable BOSS job lists.

The BOSS「职位」list (and job dropdowns) only expose the cards that are
currently rendered, so accounts with more than a handful of open jobs need to be
read screen by screen.  This module owns the *policy* (start from the top,
collect, scroll, adaptively wait for the list to settle, merge with a stable job
identity, stop cleanly at the bottom, bounded by safety limits).  It is pure
Python and UIA-free: the adapter supplies four small callbacks, which keeps the
policy unit-testable with a synthetic list.

Windows fast workers inspect mounted cards without scrolling. Only their final
visual fallback scrolls. The paged reader remains available to legacy callers.
"""

from __future__ import annotations

import time
import subprocess
import tempfile
import sys
import json
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence


@dataclass(frozen=True)
class PagingConfig:
    """Tunable but conservative limits; defaults support 30+ jobs comfortably."""

    max_pages: int = 80
    max_jobs: int = 300
    total_budget_s: float = 60.0
    # Adaptive settle: poll until two consecutive reads agree (or the cap).
    settle_poll_s: float = 0.08
    settle_max_s: float = 1.2
    stable_reads: int = 2
    # Calm pacing between pages; grows slightly for long lists so UIA can keep up.
    page_pause_s: float = 0.12
    page_pause_max_s: float = 0.32
    # Consecutive pages without any new job / position change before stopping.
    stagnant_limit: int = 2
    bottom_percent: float = 99.5
    verify_rows: bool = False


@dataclass
class PageObservation:
    """One read of the currently visible part of the list."""

    jobs: list[dict[str, Any]]
    # Scroll position in percent (0..100) when the list exposes one, else ``None``.
    position: float | None = None
    scrollable: bool = False
    at_bottom: bool = False


@dataclass
class PagedReadResult:
    jobs: list[dict[str, Any]]
    pages: int = 1
    reason: str = "single_page"  # single_page|bottom|stagnant|limit|time|blocked|error
    elapsed_s: float = 0.0
    complete: bool = True
    notes: list[str] = field(default_factory=list)
    subtitle_fragments: int = 0
    unstable_rows: int = 0


def job_identity_key(job: dict[str, Any]) -> str:
    """Stable per-job key: BOSS id first, else title plus distinguishing metadata."""

    ident = str(job.get("boss_job_id") or "").strip()
    if ident:
        return f"boss-id:{ident}"
    if not job.get("title"):
        return str(job.get("key") or "")
    # UI keys may contain a fingerprint of the company shown on the second line.
    return json.dumps([job.get(f) or "" for f in ("title", "city", "salary", "experience")],
                      ensure_ascii=False)


def _signature(jobs: Sequence[dict[str, Any]]) -> tuple[str, ...]:
    return tuple(job_identity_key(j) for j in jobs)


def _leading_subtitle(previous: Sequence[dict[str, Any]], current: Sequence[dict[str, Any]]) -> bool:
    """Detect a scroll overlap when Chromium exposes no title or company classes.

    The previous card's company is now in the title slot. Only discard this
    fragment when the same row was already read with all three counters.
    """
    if not previous or not current:
        return False
    fragment = current[0]
    title = str(fragment.get("title") or "").strip()
    if not title or fragment.get("company") or not fragment.get("metrics_complete"):
        return False
    if any(fragment.get(k) for k in ("is_collective", "is_competitive")):
        return False
    for row in previous:
        company = str(row.get("company") or "").strip()
        if not company or row.get("title") == title or not row.get("metrics_complete"):
            continue
        prefix = title.rstrip("….")
        if title != company and not (prefix and prefix != title and company.startswith(prefix)):
            continue
        if fragment.get("boss_job_id") and fragment["boss_job_id"] != row.get("boss_job_id"):
            continue
        if any(row.get(f) and fragment.get(f) and row[f] != fragment[f]
               for f in ("city", "salary", "experience", "status")):
            continue
        if all(row.get(f) == fragment.get(f) for f in
               ("viewed_me_count", "chatted_count", "interested_count")):
            return True
    return False


def row_signature(row):
    # A stable ID alone does not confirm a title or an active status.
    return tuple(str(row.get(k) or "").strip() for k in
                 ("boss_job_id", "title", "city", "salary", "status"))


def complete_title(row):
    title = str(row.get("title") or "").strip()
    # The displayed title is valid even if Chromium ellipsizes the suffix.
    return bool(title.strip(" .．…"))


def stable_open_rows(before, after):
    """Intersect consecutive observations of this viewport, ignoring live counters."""
    from collections import Counter
    old = Counter(map(row_signature, before))
    new = Counter(map(row_signature, after))
    return [row for row in after
            if row.get("status") == "active" and complete_title(row)
            and old[row_signature(row)] == new[row_signature(row)] == 1]


class PagedJobReader:
    """Read every job from a scrollable list, top to bottom, without duplicates."""

    def __init__(
        self,
        *,
        observe: Callable[[], PageObservation],
        scroll_to_top: Callable[[], bool],
        scroll_next: Callable[[PageObservation], bool],
        restore: Callable[[], None] | None = None,
        is_unsafe: Callable[[], bool] | None = None,
        merge: Callable[[list[dict[str, Any]], list[dict[str, Any]]], list[dict[str, Any]]],
        config: PagingConfig | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        on_progress: Callable[[int, int], None] | None = None,
        repair: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    ) -> None:
        self._observe = observe
        self._scroll_to_top = scroll_to_top
        self._scroll_next = scroll_next
        self._restore = restore
        self._is_unsafe = is_unsafe
        self._merge = merge
        self._cfg = config or PagingConfig()
        self._sleep = sleep
        self._monotonic = monotonic
        self._on_progress = on_progress
        self._repair = repair
        self._unstable_rows = 0

    # -- helpers ---------------------------------------------------------------------------
    def _settled_observation(self, first: PageObservation | None = None) -> PageObservation:
        """Adaptive settle: re-read until consecutive reads agree, never a fixed long sleep."""

        cfg = self._cfg
        obs = first if first is not None else self._observe()
        deadline = self._monotonic() + cfg.settle_max_s
        if cfg.verify_rows:
            # Confirm a viewport while it is still visible. Never use a card from
            # a previous visit to fill a gap in the current account's list.
            for attempt in range(2):
                self._sleep(cfg.settle_poll_s)
                nxt = self._observe()
                rows = stable_open_rows(obs.jobs, nxt.jobs)
                if (list(map(row_signature, obs.jobs)) == list(map(row_signature, nxt.jobs))
                        or attempt or self._monotonic() >= deadline):
                    break
                obs = nxt
            self._unstable_rows += max(len(obs.jobs), len(nxt.jobs)) - len(rows)
            nxt.jobs = self._repair(rows) if self._repair else rows
            return nxt
        stable = 1
        while stable < cfg.stable_reads and self._monotonic() < deadline:
            self._sleep(cfg.settle_poll_s)
            nxt = self._observe()
            if _signature(nxt.jobs) == _signature(obs.jobs) and nxt.position == obs.position:
                stable += 1
            else:
                stable = 1
            obs = nxt
        return obs

    def _pause(self, pages: int) -> None:
        cfg = self._cfg
        self._sleep(min(cfg.page_pause_max_s, cfg.page_pause_s + 0.01 * max(0, pages - 1)))

    # -- main entry ------------------------------------------------------------------------
    def read(self) -> PagedReadResult:
        cfg = self._cfg
        started = self._monotonic()
        merged: list[dict[str, Any]] = []
        result = PagedReadResult(jobs=merged)

        def finish(reason: str, complete: bool = True) -> PagedReadResult:
            result.unstable_rows = self._unstable_rows
            result.jobs = merged
            result.reason = reason
            result.complete = complete
            result.elapsed_s = max(0.0, self._monotonic() - started)
            if self._restore is not None and reason != "blocked":
                try:
                    self._restore()
                except Exception:
                    result.notes.append("restore_failed")
            return result

        try:
            first = self._observe()
            if not first.scrollable:
                # Fast path: a short list that fits one screen needs no waiting at all.
                if cfg.verify_rows:
                    first = self._settled_observation(first)
                merged = self._merge(merged + list(first.jobs), [])
                result.pages = 1
                return finish("single_page")

            # Scrollable: anchor at the top first so BOSS order is preserved, then read.
            anchored = first if cfg.verify_rows and first.position == 0 else None
            if anchored is None:
                try:
                    self._scroll_to_top()
                except Exception:
                    result.notes.append("scroll_to_top_failed")
            obs = self._settled_observation(anchored)
            merged = self._merge(merged + list(obs.jobs), [])
            result.pages = 1
            if self._on_progress:
                self._on_progress(result.pages, len(merged))

            stagnant = 0
            while True:
                if self._is_unsafe is not None and self._is_unsafe():
                    return finish("blocked", complete=False)
                if result.pages >= cfg.max_pages or len(merged) >= cfg.max_jobs:
                    return finish("limit", complete=False)
                if self._monotonic() - started >= cfg.total_budget_s:
                    return finish("time", complete=False)

                prev_sig = _signature(obs.jobs)
                prev_pos = obs.position
                if obs.at_bottom and result.pages > 1:
                    return finish("bottom")
                moved = bool(self._scroll_next(obs))
                if not moved:
                    return finish("bottom")
                self._pause(result.pages)
                obs = self._settled_observation()
                result.pages += 1
                before = len(merged)
                page = obs.jobs
                # Repeated observations at the bottom can expose the same fragment.
                if _leading_subtitle(merged, page):
                    page = page[1:]
                    result.subtitle_fragments += 1
                merged = self._merge(merged + list(page), [])
                gained = len(merged) - before
                if self._on_progress:
                    self._on_progress(result.pages, len(merged))

                unchanged = _signature(obs.jobs) == prev_sig and obs.position == prev_pos
                if gained == 0 and unchanged:
                    stagnant += 1
                    if stagnant >= cfg.stagnant_limit:
                        return finish("stagnant")
                else:
                    stagnant = 0
                if gained == 0 and obs.at_bottom:
                    return finish("bottom")
        except Exception as exc:  # keep whatever was collected
            result.notes.append(f"error:{type(exc).__name__}")
            return finish("error", complete=False)


def next_percent_step(current: float, view_size: float | None, *, minimum: float = 6.0) -> float:
    """Next scroll percentage: ~85% of a viewport (overlapping a little), never beyond 100."""

    if view_size is not None and 0.0 < view_size < 100.0:
        step = max(minimum, view_size * 0.85)
    else:
        step = 15.0
    return min(100.0, current + step)


def _confirmed_job_set(result):
    # Only the current account's management cards prove ownership and open status.
    if result.get("source") != "job_management" or (result.get("paging") or {}).get("complete") is False:
        return None
    jobs = result.get("jobs") or []
    for job in jobs:
        if not complete_title(job):
            return None
    # Check publication identity and status independently of company subtitles
    # and live counters. Preserve multiplicity when different jobs share a title.
    return tuple(sorted(map(row_signature, jobs))) if jobs else None


# (reader, timeout cap, seconds reserved for subsequent workers)
FAST_READS = (("uia_initial", 12, 32), ("uia_recheck", 12, 22), ("msaa", 14, 12), ("ocr", 32, 0))


def _open_job_evidence(result, scope, expected):
    """Compare clean no-footer observations without certifying list completeness."""
    paging = result["paging"]
    jobs = result["jobs"]
    if (not scope or not jobs or paging.get("reason") != "no_footer"
            or paging.get("complete") is not False or paging.get("filter_mismatch")
            or result.get("closed_count") or any(
                count not in (None, 0, len(jobs)) for count in
                (expected, paging.get("expected_rows"), paging.get("open_filter_count"), paging.get("footer_total"))
            )):
        return None
    # MSAA usually lacks publication IDs. Exact row metadata must still
    # distinguish every job, including same-name jobs at different companies.
    rows = {}
    ids = set()
    for job in jobs:
        if (job.get("status") != "active" or not complete_title(job)
                or job.get("status_label") not in ("开放中", "", None)):
            return None
        key = tuple(" ".join(str(job.get(k) or "").split())
                    for k in ("title", "raw_title", "company", "city", "salary", "experience"))
        publication = str(job.get("boss_job_id") or "").strip()
        if key in rows or (publication and publication in ids):
            return None
        rows[key] = publication
        ids.add(publication)
    context = (scope, result.get("boss_account_id") or "", result.get("observed_account_label") or "")
    return context, rows


def _same_open_jobs(uia, msaa):
    if not uia or not msaa or uia[0] != msaa[0]:
        return False
    left, right = uia[1], msaa[1]
    if left.keys() != right.keys():
        return False
    for key, publication in left.items():
        if publication and right[key]:
            if publication != right[key]:
                return False
        elif not any(key[2:]) or key[0].endswith(("…", "...", "．．．")):
            # A bare or clipped title does not prove a publication identity.
            return False
    return True


def fetch_with_retries(fetch, *, confirm=False, on_retry=None, on_snapshot=None, fast=False, last_reader=None,
                       platform_scoped=False):
    """Verify independent snapshots, ignoring order and volatile counters. Never union accounts."""
    retries = 0
    previous = account = best = None
    uia = None
    conflicting = False
    expected = 0
    attempts = len(FAST_READS) if fast else 4
    for attempt in range(attempts):
        started = time.monotonic()
        try:
            result = dict(fetch())
        except (TimeoutError, subprocess.TimeoutExpired):
            result = {"code": "timeout"}
        is_last = attempt == attempts - 1 or bool(last_reader and last_reader())
        timed_out = (str(result.get("code", "")).endswith("timeout")
                     or (result.get("paging") or {}).get("reason") == "time"
                     or (time.monotonic() - started >= 60 and result.get("code") in ("ok", "fetch_failed", "no_jobs", "no_published_jobs_found", "")))
        if fast and (result.get("paging") or {}).get("reason") in ("blocked", "page_lost"):
            return dict(result, ok=False, jobs=[], total_count=0, code="boss_operation_blocked")
        if fast and not timed_out and not result.get("ok"):
            if result.get("code") == "job_ocr_unverified" and best:
                return best
            # Login, anomaly, changed account and navigation guards are terminal.
            if result.get("code") not in ("reader_failed", "fetch_failed", "job_list_unverified",
                                          "no_jobs", "no_published_jobs_found"):
                return result
            if is_last:
                return best or result
            time.sleep(0.45)
            continue
        if confirm and not platform_scoped and result.get("ok"):
            identity = (result.get("boss_account_id"), result.get("observed_account_label", result.get("account_label")))
            if account is not None and any(a and b and a != b for a, b in zip(account, identity)):
                return {"ok": False, "jobs": [], "total_count": 0, "code": "boss_account_changed",
                        "message": "两次读取的 BOSS 账号信息不同，请确认登录账号后重新拉取。"}
            if account != identity:
                previous = None
            account = tuple(a or b for a, b in zip(account or identity, identity))
        if fast and result.get("ok"):
            paging = dict(result.get("paging") or {})
            scope = paging.pop("_open_page", None)
            result["paging"] = paging
            if uia and not result.get("jobs"):
                # A newer empty observation invalidates the earlier comparison.
                conflicting = True
            if paging.get("filter_mismatch") and not (paging.get("filter_transition") and not result.get("jobs")):
                conflicting = True
            # During a tab change the All list's footer is stale. Only retain a
            # count from the specifically identified Open tab in that case.
            expected = max(expected, int(paging.get("open_filter_count") or 0))
            if not paging.get("filter_mismatch"):
                expected = max(expected, int(paging.get("footer_total") or 0),
                               int(paging.get("expected_rows") or 0))
            if best:
                best["paging"]["expected_rows"] = expected
        if fast and result.get("ok") and result.get("source") == "job_management" and result.get("rows_verified"):
            rows = [row for row in result.get("jobs", []) if row.get("status") == "active" and complete_title(row)]
            if rows:
                partial = (not result.get("management_confirmed") or len(rows) < len(result["jobs"])
                           or paging.get("complete") is False or bool(expected and len(rows) != expected))
                candidate = dict(result, jobs=rows, total_count=len(rows), active_count=len(rows), partial=partial,
                                 management_confirmed=not partial, code="partial" if partial else "ok",
                                 paging=dict(paging, complete=not partial, expected_rows=expected))
                if not partial:
                    return candidate
                if (platform_scoped and not timed_out and not conflicting and paging.get("reason") == "no_footer"
                        and len(rows) == len(result["jobs"]) and len(rows) >= expected
                        and (not best or best["total_count"] <= len(rows))):
                    # No counter is normal on the Open tab. The observed rows
                    # suffice for a delta. Keep partial for destructive inventory updates.
                    return candidate
                if confirm and not conflicting and not timed_out:
                    evidence = _open_job_evidence(result, scope, expected)
                    if paging.get("method") == "uia3":
                        if not evidence or (uia and uia != evidence):
                            conflicting = True
                        else:
                            uia = evidence
                    elif (paging.get("method") == "msaa" and best
                          and best["paging"].get("method") == "uia3" and _same_open_jobs(uia, evidence)):
                        # Retain one UIA snapshot, including its richer IDs. Agreement
                        # with MSAA does not imply full coverage or a verified account.
                        best["paging"]["ocr_skipped"] = "uia_msaa_agree"
                        if not best.get("boss_account_id"):
                            best["scope_unverified"] = True
                        return best
                # Keep one snapshot only. On equal coverage prefer the first structured read.
                if not best or len(rows) > best["total_count"]:
                    best = candidate
        if timed_out:
            if is_last:
                return best or {"ok": False, "jobs": [], "total_count": 0, "code": "fetch_timeout",
                        "message": "岗位读取超时，请进入职位管理后刷新本地岗位。" if fast else
                                   "岗位读取超时，已重试 3 次。请手动添加岗位或稍后重新拉取。"}
            previous = None
            retries += 1
            if on_retry:
                on_retry(retries)
            continue
        if fast and confirm:
            # Fast workers verify their own rows. An empty or unverifiable read
            # is never a successful job list, even when the adapter returned ok.
            if not is_last:
                if on_snapshot:
                    on_snapshot(False, int((time.monotonic() - started) * 1000))
                time.sleep(0.45)
            signature = None
            if is_last:
                break
            continue
        if not confirm or not result.get("ok") or not isinstance(result.get("source_counts"), dict):
            return result
        signature = _confirmed_job_set(result)
        if signature is not None and (result.get("management_confirmed") is True or signature == previous):
            return result
        previous = signature
        if not is_last:
            if on_snapshot:
                on_snapshot(signature is not None, int((time.monotonic() - started) * 1000))
            time.sleep(0.6)
        else:
            break
    if best:
        return best
    reason = (result.get("paging") or {}).get("reason")
    detail = ("未读到当前账号的在招职位卡片" if not result.get("jobs") or result.get("source") != "job_management"
              else "职位列表未加载完整" if (result.get("paging") or {}).get("complete") is False and reason != "unstable"
              else "未读到职位名称" if signature is None and reason != "unstable" else "两次读取的岗位信息不一致")
    return {"ok": False, "jobs": [], "total_count": 0, "code": "job_list_unverified",
            "message": f"{detail}，请在 BOSS 职位管理中确认开放中的岗位后重试。"}


def isolated_fetch(*, allow_navigation, include_closed, visual_fallback=False, msaa_fallback=False,
                   on_trace=None, fast=False, timeout=60, startup=False, startup_window=None, reopen_jobs=False):
    # A blocked native UIA call cannot be cancelled by a thread timeout. run()
    # kills and reaps only this reader before the next attempt gets the UI lock.
    worker = """
import sys, json
sys.path.insert(0, sys.argv[1])
from adapters.boss_electron import BossElectronAdapter
def trace(line):
    print("JOB_TRACE " + line, file=sys.stderr, flush=True)
jobs = BossElectronAdapter().fetch_published_jobs(trace=trace, **json.loads(sys.argv[2]))
print(json.dumps(jobs, ensure_ascii=True))
"""
    root = str(Path(__file__).resolve().parent)
    opts = dict(allow_navigation=allow_navigation, include_closed=include_closed, confirm_management=True)
    if fast:
        # Startup uses shorter, killable workers. Reserve time to serialize a checked result.
        opts.update(fast=True, mounted_only=True, msaa_fallback=msaa_fallback,
                    read_budget_s=max(1.0, timeout - (1.0 if startup else 5.0)))
        if startup:
            opts.update(startup=True, startup_window=startup_window)
        if reopen_jobs and allow_navigation and not include_closed and not (visual_fallback or msaa_fallback):
            opts["reopen_jobs"] = True
    if visual_fallback:
        opts["visual_fallback"] = True
    # Flush milestones independently of stdout. A killed UIA worker never returns JSON.
    with tempfile.TemporaryFile() as diagnostics:
        try:
            child = subprocess.run(
                [sys.executable, "-B", "-c", worker, root, json.dumps(opts)],
                cwd=root, timeout=timeout, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=diagnostics,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        finally:
            if on_trace:
                diagnostics.seek(0)
                for line in diagnostics:
                    if line.startswith(b"JOB_TRACE "):
                        on_trace(line[10:330].decode("ascii", errors="replace").strip())
    if child.returncode or not child.stdout.strip():
        return {"ok": False, "code": "reader_failed", "jobs": [],
                "message": "岗位读取进程异常退出，请重试或手动添加。"}
    return json.loads(child.stdout.splitlines()[-1])
