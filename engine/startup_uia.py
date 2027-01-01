"""One disposable read-only UIA provider per desktop self-check. No frames or logs on disk."""
import contextlib
from contextvars import ContextVar
import json
from pathlib import Path
import subprocess
import sys
import threading
import time


_active = ContextVar("startup_reader", default=None)
current = _active.get


class Unverified(RuntimeError):
    """No fresh, trustworthy result. Never treat this as an absent client."""


class ReadTimeout(Unverified):
    """The reader exceeded its time budget, not an identity or login verdict."""


class Reader:
    def __init__(self, metrics, log, cancelled):
        self.metrics = metrics
        metrics.update(uia_ms={}, uia_timeouts=0, uia_retries=0, uia_recovered=0,
                       uia_starts=0, uia_start_ms=0, uia_ipc_ms=0)
        self.log, self.cancelled = log, cancelled
        self.proc = self.hint = self.identity = None
        self.token = _active.set(self)

    def _stop(self):
        proc, self.proc = self.proc, None
        if proc:
            with contextlib.suppress(OSError):
                if proc.poll() is None:
                    proc.kill()
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=1)
            for pipe in (proc.stdin, proc.stdout):
                with contextlib.suppress(OSError):
                    pipe.close()

    def refresh_surface(self):
        """Drop only the UIA connection. Every new read must verify the same process and HWND."""
        self._stop()
        self.hint = None

    def refresh_login(self):
        """Re-enumerate Electron windows in a fresh UIA process after login."""
        self._stop()
        self.hint = self.identity = None
        self.metrics["login_refreshes"] = self.metrics.get("login_refreshes", 0) + 1

    def close(self):
        _active.reset(self.token)
        self._stop()

    def _exchange(self, payload, budget):
        if not self.proc:
            root = str(Path(__file__).resolve().parent)
            program = "import sys;sys.path.insert(0,sys.argv[1]);import startup_uia;startup_uia._serve()"
            self.proc = subprocess.Popen(
                [sys.executable, "-B", "-c", program, root], cwd=root,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.metrics["uia_starts"] += 1
        proc = self.proc
        expired = threading.Event()

        # The timer always owns this particular helper, never a replacement
        # worker or the BOSS process. Killing it unblocks the pipe read.
        def expire():
            expired.set()
            with contextlib.suppress(OSError):
                proc.kill()

        timer = threading.Timer(budget, expire)
        timer.start()
        try:
            proc.stdin.write(json.dumps(payload).encode("ascii") + b"\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
        finally:
            timer.cancel()
            timer.join()
            if expired.is_set():
                raise TimeoutError()
        return json.loads(line)

    def read(self, stage, **params):
        m = self.metrics
        budget = {"surface": 1.5, "base": 12, "anomaly": 6, "account": 3}.get(stage, 4)
        # Only a pinned, read-only workbench probe can use the longer last
        # chance. A speculative overlay check never delays startup for this.
        pinned_surface = (stage == "surface" and self.identity and self.identity[2]
                          and self.identity[:2] == (params.get("pid"), params.get("hwnd")))
        timeouts = 0
        for attempt in (1, 2, 3):
            if attempt == 3:
                if not pinned_surface or timeouts != 2:
                    break
                budget = 4.0
            if self.cancelled():
                raise Unverified()
            start = time.monotonic()
            if attempt > 1:
                m["uia_retries"] += 1
            fresh = self.proc is None
            status = "failed"
            try:
                reply = self._exchange(dict(stage=stage, identity=self.identity, **params), budget)
                if not isinstance(reply, dict) or "result" not in reply:
                    # The QR window can disappear mid-enumeration. Only a
                    # non-bound state read may enumerate again from scratch.
                    if attempt == 1 and ((stage == "state" and not self.identity)
                                         or (self.identity and stage in ("state", "surface", "base", "anomaly"))):
                        # A transient empty reply can follow a Chromium resize. The new worker
                        # rechecks pid, process birth and HWND before and after its read.
                        continue
                    raise Unverified()
                status = "ok"
            except TimeoutError:
                status = "timeout"
                timeouts += 1
                m["uia_timeouts"] += 1
            except (OSError, ValueError):
                status = "transport"
            finally:
                elapsed = round((time.monotonic()-start)*1000)
                m["uia_ms"][stage] = m["uia_ms"].get(stage, 0) + elapsed
                if status == "ok":
                    overhead = max(0, elapsed - reply["ms"])
                    m["uia_ipc_ms"] += overhead
                    if fresh:
                        m["uia_start_ms"] += overhead
                else:
                    self._stop()
                    m["uia_failed_stage"] = stage
                self.log("info" if status == "ok" else "warn", "startup",
                         f"uia_reader stage={stage} attempt={attempt} status={status} elapsed_ms={elapsed} "
                         f"limit_ms={round(budget*1000)}")
            if status == "ok":
                if self.cancelled():
                    raise Unverified()
                if attempt > 1:
                    m["uia_recovered"] += 1
                if m.get("uia_failed_stage") == stage:
                    m.pop("uia_failed_stage", None)
                if stage == "base":
                    self.hint = reply.get("hint")
                return reply["result"]
        if status == "timeout":
            raise ReadTimeout()
        raise Unverified()


def _observe(adapter, req):
    from adapters import boss_electron as be
    stage = req["stage"]
    identity = req.get("identity")

    def verify():
        if identity:
            pid, hwnd, birth = identity
            wins = adapter.find_main_windows()
            if (not birth or be._process_birth(pid) != birth or len(wins) != 1 or
                    (wins[0].pid, wins[0].hwnd) != (pid, hwnd)):
                raise Unverified()

    verify()
    reply = {}
    if stage == "state":
        result = adapter.detect_state(ax_timeout_s=.45)
    elif stage == "surface":
        from workbench_probe import _run
        result = _run(req["pid"], req["hwnd"])
    elif stage == "base":
        result = adapter.self_check(include_screenshot=req["screenshot"])
        reply["hint"] = adapter.job_window_hint()
    elif stage == "anomaly":
        from anomaly_monitor import BossElectronSignalCollector
        timings = {} if req["compact"] else None
        snap = BossElectronSignalCollector(adapter).collect(
            check_screenshot=req["screenshot"], check_selectors=req["selectors"],
            verification_review=req["review"], startup_timings=timings)
        # COM objects and frame bytes never leave the worker. Retain the
        # presence of blocking controls, without exposing any action handle.
        snap.cap_controls = [False] * len(snap.cap_controls)
        if snap.screenshot_result is not None:
            snap.screenshot_result = {k: snap.screenshot_result.get(k) for k in ("ok", "reason")}
        result = {"snapshot": vars(snap), "timings": timings}
    elif stage == "account":
        result = adapter.read_current_native_account_id(daily_check=True)
    elif stage == "stale":
        from boss_startup import _stale_window_matches
        pid, birth, path = req["instance"]
        result = _stale_window_matches(adapter, (pid, birth, Path(path)), tuple(req["window"]),
                                       final=req["final"])
    else:
        raise Unverified()
    verify()
    reply["result"] = result
    return reply


def _serve():
    from adapters.boss_electron import BossElectronAdapter
    adapter = BossElectronAdapter().monitor_view()
    for line in sys.stdin.buffer:
        started = time.monotonic()
        try:
            response = _observe(adapter, json.loads(line))
            response["ms"] = round((time.monotonic()-started)*1000)
            data = json.dumps(response).encode("ascii")
        except Exception:
            data = b"{}"
        sys.stdout.buffer.write(data + b"\n")
        sys.stdout.buffer.flush()
