"""Bounded process-local UIA diagnostics. No UIA calls, UI text or account identifiers."""
from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes as wt
import math
import os
import threading
import time


_KINDS = frozenset(("cards", "badge", "monitor", "close", "signals", "snapshot", "documents",
                    "dialog", "navigation", "presence", "observation", "open"))
_FIELDS = frozenset(("elapsed_ms", "gate_ms", "probe_ms", "action_ms", "confirm_ms", "lock_ms",
                     "sample_ms", "detect_ms", "read_ms", "bind_ms", "fallback_ms", "close_ms",
                     "recovery_ms", "parse_ms", "verify_ms", "locate_ms", "ready_ms", "wait_ms",
                     "branches", "background", "fallbacks", "mounted", "visible", "scanned", "rows", "windows", "docs", "visited",
                     "fallback", "failed", "closed", "uncertain", "conflict", "skipped",
                     "reused", "cached", "targeted", "partial", "reads", "signals", "rebind",
                     "retry", "dispatch", "confirmed", "incomplete", "slow", "recovered"))
_SUM = frozenset(("fallback", "background", "fallbacks", "failed", "closed", "uncertain", "conflict", "skipped", "reused",
                  "cached", "targeted", "partial", "reads", "signals", "rebind", "retry",
                  "dispatch", "confirmed", "incomplete", "slow", "recovered"))
_BADGE_FIELDS = frozenset(("scoped", "no_host", "no_scope", "provider_error", "remount", "ambiguous"))
_FIELDS |= _BADGE_FIELDS
_SUM |= _BADGE_FIELDS
_lock = threading.Lock()
_buckets = {}


class _Bucket:
    def __init__(self):
        self.count = 0
        self.total = {}
        self.maxima = {}
        self.times = deque(maxlen=256)

    def add(self, fields):
        self.count += 1
        for key, value in fields.items():
            if key not in _FIELDS or not isinstance(value, (int, float)) or not 0 <= value <= 86_400_000:
                continue
            value = round(value)
            self.total[key] = self.total.get(key, 0) + value
            self.maxima[key] = max(value, self.maxima.get(key, 0))
            if key == "elapsed_ms":
                self.times.append(value)

    def summary(self, kind):
        parts = [kind, f"n={self.count}"]
        if self.times:
            samples = sorted(self.times)
            parts.append(f"p95_ms={samples[math.ceil(.95*len(samples))-1]}")
        for key in sorted(self.total):
            if key in _SUM:
                parts.append(f"{key}={self.total[key]}")
            elif key == "elapsed_ms":
                parts.append(f"max_ms={self.maxima[key]}")
            else:
                parts.append(f"{key}_max={self.maxima[key]}")
        return " ".join(parts)


def record(kind: str, **fields):
    if kind not in _KINDS:
        return
    with _lock:
        bucket = _buckets.get(kind)
        if bucket is None:
            bucket = _buckets[kind] = _Bucket()
        bucket.add(fields)


def _take():
    global _buckets
    with _lock:
        data, _buckets = _buckets, {}
    return data


class _Counters(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD)] + [
        (key, ctypes.c_size_t) for key in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
            "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
            "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]


def _resources(pid):
    if os.name != "nt" or not pid:
        return "unavailable"
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    kernel.GetProcessHandleCount.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_Counters), wt.DWORD]
    handle = kernel.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
    if not handle:
        return "unavailable"
    try:
        info = _Counters()
        info.cb = ctypes.sizeof(info)
        count = wt.DWORD()
        stats = []
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(info), info.cb):
            stats.extend((f"rss_mb={info.WorkingSetSize//1048576}", f"private_mb={info.PrivateUsage//1048576}"))
        if kernel.GetProcessHandleCount(handle, ctypes.byref(count)):
            stats.append(f"handles={count.value}")
        return " ".join(stats) or "unavailable"
    finally:
        kernel.CloseHandle(handle)


class Reporter:
    """One reporter per sidecar process. Drain off the UIA hot path every 30s."""
    def __init__(self, log, clock=time.monotonic):
        self.log = log
        self.clock = clock
        self.since = None
        self.paused = False

    def tick(self, state, boss_pid=None):
        try:
            now = self.clock()
            active = state in ("combined", "greeting_only", "reply_only", "paused", "alert")
            paused = state in ("paused", "alert")
            if self.since is None:
                if not active:
                    return
                _take()  # discard idle/startup observations
                self.since = now
                self.paused = paused
                self._resources(boss_pid)
                return
            if active and now - self.since < 30 and not (paused and not self.paused):
                self.paused = paused
                return
            span = max(1, round(now - self.since))
            data = _take()
            self.since = now if active else None
            self.paused = paused
            if data:
                self._resources(boss_pid)
                for kind, bucket in sorted(data.items()):
                    self.log("info", "uia_perf", f"window_s={span} {bucket.summary(kind)}")
        except Exception:
            # Resource accounting cannot affect hosting or delivery.
            return

    def _resources(self, boss_pid):
        self.log("info", "uia_perf", f"sidecar {_resources(os.getpid())} | boss_main {_resources(boss_pid)}")
