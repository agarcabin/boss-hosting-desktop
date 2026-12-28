"""Personal Xiaoba notifications. No candidate data or caller-provided destination."""
from collections import deque
from contextlib import closing
from dataclasses import dataclass
import hashlib
import threading
import time


@dataclass
class NoticeRun:
    owner: str
    scheduled: bool
    plan: dict
    started_at: int = 0
    announced: bool = False
    stop_reason: str = ""
    stop_active: int | None = None


class HostingNotices:
    def __init__(self, client, open_db, log):
        self.client, self.open_db, self.log = client, open_db, log
        self.lock = threading.RLock()
        self.runs = {}
        self.cooldown = {}
        self.pending = deque()
        self.busy = False

    def preferences(self, owner, kind=None, enabled=None):
        prefix = f"xiaoba/hosting/{owner}/"
        keys = {prefix+"schedule": False, prefix+"anomaly": True}
        with closing(self.open_db()) as db:
            if kind in ("schedule", "anomaly") and enabled is not None:
                db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)",
                           (prefix+kind, str(int(enabled))))
                db.commit()
            for key, value in db.execute("SELECT key,value FROM settings WHERE key IN (?,?)", tuple(keys)):
                keys[key] = value == "1"
        return {k[len(prefix):]+"_enabled": v for k,v in keys.items()}

    def track(self, run, scheduled, dry, *, window="", jobs=(), target=0, combined=False):
        owner = "" if dry else self.client.candidate_name_scope()
        # Capture the start-of-run quotas. Today's target can differ from this run's balance.
        plan = dict(window=window, jobs=list(jobs), target=target, combined=combined)
        with self.lock:
            self.runs[run] = NoticeRun(owner, scheduled, plan)

    def started(self, run):
        with self.lock:
            state = self.runs.get(run)
            if state and not state.started_at:
                state.started_at = int(time.time())

    def stopping(self, run, reason, *, active=None):
        with self.lock:
            state = self.runs.get(run)
            if state:
                state.stop_active = active
                state.stop_reason = reason if reason in {
                    "manual_stop", "schedule_disabled", "account_change", "schedule_window_ended",
                    "schedule_mode_switch",
                } else "stopped"

    def progress(self, run, *, active, eta, stats):
        # The existing scheduler polls every 12s, including during long rest periods.
        # Active time excludes pauses. No independent timer can outlive the run.
        if active < 300 or not eta or eta <= 0:
            return
        self.notify("started", run, active=active, eta=eta, stats=stats)

    def notify(self, event, run=None, *, stats=None, active=0, eta=None, reason="", window=""):
        with self.lock:
            state = self.runs.get(run)
            if run and not state:
                return
            owner = state.owner if state else self.client.candidate_name_scope()
            details = dict(state.plan) if state else {"window": window}
            if event in ("started", "finished", "stopped"):
                if event != "started":
                    self.runs.pop(run, None)
                if not state or not state.scheduled or not state.started_at:
                    return
                if event == "stopped":
                    # Use the time at the click, not when the worker finishes winding down.
                    if state.stop_active is not None:
                        active = state.stop_active
                    stop = state.stop_reason or reason
                    if stop in ("manual_stop", "schedule_disabled") and active < 300 and not state.announced:
                        return
                if event == "started":
                    if state.stop_reason or state.announced or not eta or active < 300:
                        return
                    state.announced = True
                    details["eta"] = min(eta, 31536000)
                kind, key = "schedule", run
            else:
                kind = "anomaly"
                now = time.monotonic()
                if now < self.cooldown.get((owner, event), 0):
                    return
                self.cooldown[owner, event] = now + 1800
                key = int(time.time() // 1800)
            if not owner or owner != self.client.candidate_name_scope():
                return
            if state:
                details.update(started_at=state.started_at, active=active)
                counts = stats or {}
                for field in ("sent", "viewed", "skipped", "replied"):
                    details[field] = max(0, int(counts.get(field) or 0))
            if event == "stopped" and state.stop_reason:
                reason = state.stop_reason
            if reason:
                details["reason"] = reason
            details["observed"] = int(time.time())
            token = hashlib.sha256(f"{owner}:{event}:{key}".encode()).hexdigest()
            body = {"event": event, "event_id": token, "details": details}
            self.pending.append((owner, kind, body, run))
            if not self.busy:
                self.busy = True
                threading.Thread(target=self._drain, name="xiaoba-hosting", daemon=True).start()

    def _drain(self):
        while True:
            with self.lock:
                if not self.pending:
                    self.busy = False
                    return
                owner, kind, body, run = self.pending.popleft()
                if body["event"] == "started" and (run not in self.runs or self.runs[run].stop_reason):
                    continue
            try:
                if owner != self.client.candidate_name_scope() or not self.preferences(owner)[kind+"_enabled"]:
                    continue
                try:
                    result = self._send(owner, body)
                except Exception as exc:
                    # Older platforms reject extra fields before queueing the event.
                    if getattr(exc, "status_code", None) != 422:
                        raise
                    result = self._send(owner, {k: body[k] for k in ("event", "event_id")})
                if not result.get("queued") and result.get("reason") != "duplicate":
                    self.log("warning", "xiaoba", "小八未能接收提醒，请检查本人企微绑定和单聊连接")
            except Exception:
                self.log("warning", "xiaoba", "小八提醒投递未确认，托管继续运行")

    def _send(self, owner, body):
        return self.client.hosting_request("POST", "/xiaoba/hosting", body=body,
                                           candidate_owner=owner, timeout_seconds=6)
