"""Paged, order-preserving reader for scrollable BOSS job lists.

The BOSS「职位」list (and job dropdowns) only expose the cards that are
currently rendered, so accounts with more than a handful of open jobs need to be
read screen by screen.  This module owns the *policy* (start from the top,
collect, scroll, adaptively wait for the list to settle, merge with a stable job
identity, stop cleanly at the bottom, bounded by safety limits).  It is pure
Python and UIA-free: the adapter supplies four small callbacks, which keeps the
policy unit-testable with a synthetic list.

Both the one-click self-check and the stand-alone「拉取岗位」button reach this
reader through ``BossElectronAdapter.fetch_published_jobs`` so they can never
disagree about how many jobs exist.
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

    # -- helpers ---------------------------------------------------------------------------
    def _settled_observation(self, first: PageObservation | None = None) -> PageObservation:
        """Adaptive settle: re-read until consecutive reads agree, never a fixed long sleep."""

        cfg = self._cfg
        obs = first if first is not None else self._observe()
        deadline = self._monotonic() + cfg.settle_max_s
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
            result.jobs = merged
            result.reason = reason
            result.complete = complete
            result.elapsed_s = max(0.0, self._monotonic() - started)
            if self._restore is not None:
                try:
                    self._restore()
                except Exception:
                    result.notes.append("restore_failed")
            return result

        try:
            first = self._observe()
            if not first.scrollable:
                # Fast path: a short list that fits one screen needs no waiting at all.
                merged = self._merge(merged + list(first.jobs), [])
                result.pages = 1
                return finish("single_page")

            # Scrollable: anchor at the top first so BOSS order is preserved, then read.
            try:
                self._scroll_to_top()
            except Exception:
                result.notes.append("scroll_to_top_failed")
            obs = self._settled_observation()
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
        title = str(job.get("title") or "").strip()
        if not title or title.endswith(("…", "...")):
            return None
    # Check publication identity and status independently of company subtitles
    # and live counters. Preserve multiplicity when different jobs share a title.
    fields = ("boss_job_id", "title", "city", "salary", "status")
    return tuple(sorted(tuple(str(j.get(k) or "").strip() for k in fields) for j in jobs)) if jobs else None


def fetch_with_retries(fetch, *, confirm=False, on_retry=None, on_snapshot=None):
    """Verify independent snapshots, ignoring order and volatile counters. Never union accounts."""
    retries = 0
    previous = account = None
    for attempt in range(4):
        started = time.monotonic()
        try:
            result = dict(fetch())
        except (TimeoutError, subprocess.TimeoutExpired):
            result = {"code": "timeout"}
        timed_out = (str(result.get("code", "")).endswith("timeout")
                     or (result.get("paging") or {}).get("reason") == "time"
                     or (time.monotonic() - started >= 60 and result.get("code") in ("ok", "fetch_failed", "no_jobs", "no_published_jobs_found", "")))
        if timed_out:
            if attempt == 3:
                return {"ok": False, "jobs": [], "total_count": 0, "code": "fetch_timeout",
                        "message": "岗位读取超时，已重试 3 次。请手动添加岗位或稍后重新拉取。"}
            previous = None
            retries += 1
            if on_retry:
                on_retry(retries)
            continue
        if not confirm or not result.get("ok") or not isinstance(result.get("source_counts"), dict):
            return result
        identity = (result.get("boss_account_id"), result.get("observed_account_label", result.get("account_label")))
        if account is not None and any(a and b and a != b for a, b in zip(account, identity)):
            return {"ok": False, "jobs": [], "total_count": 0, "code": "boss_account_changed",
                    "message": "两次读取的 BOSS 账号信息不同，请确认登录账号后重新拉取。"}
        if account != identity:
            previous = None
        account = tuple(a or b for a, b in zip(account or identity, identity))
        signature = _confirmed_job_set(result)
        if signature is not None and (result.get("management_confirmed") is True or signature == previous):
            return result
        previous = signature
        if attempt < 3:
            if on_snapshot:
                on_snapshot(signature is not None, int((time.monotonic() - started) * 1000))
            time.sleep(0.6)
    reason = (result.get("paging") or {}).get("reason")
    detail = ("未读到当前账号的在招职位卡片" if not result.get("jobs") or result.get("source") != "job_management"
              else "职位列表未加载完整" if (result.get("paging") or {}).get("complete") is False and reason != "unstable"
              else "职位名称被截断" if signature is None and reason != "unstable" else "两次读取的岗位信息不一致")
    return {"ok": False, "jobs": [], "total_count": 0, "code": "job_list_unverified",
            "message": f"{detail}，请在 BOSS 职位管理中确认开放中的岗位后重试。"}


def isolated_fetch(*, allow_navigation, include_closed, visual_fallback=False, on_trace=None):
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
    if visual_fallback:
        opts["visual_fallback"] = True
    # Flush milestones independently of stdout. A killed UIA worker never returns JSON.
    with tempfile.TemporaryFile() as diagnostics:
        try:
            child = subprocess.run(
                [sys.executable, "-B", "-c", worker, root, json.dumps(opts)],
                cwd=root, timeout=60, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=diagnostics,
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
