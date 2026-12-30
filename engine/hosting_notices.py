"""Personal Xiaoba notifications. No candidate data or caller-provided destination."""
from collections import deque
from contextlib import closing
from dataclasses import dataclass
import hashlib
import secrets
import socket
import threading
import time


@dataclass
class NoticeRun:
    owner: str
    scheduled: bool
    plan: dict
    started_at: int = 0
    announced: bool = False
    last_job: str = ""
    switch_number: int = 0
    stop_reason: str = ""
    stop_active: int | None = None


class HostingNotices:
    def __init__(self, client, open_db, log):
        self.client, self.open_db, self.log = client, open_db, log
        self.lock = threading.RLock()
        self.runs = {}
        self.cooldown = {}
        self.verification = None
        self.pending = deque()
        self.busy = False

    def preferences(self, owner, kind=None, enabled=None):
        prefix = f"xiaoba/hosting/{owner}/"
        keys = {prefix+"schedule": False, prefix+"anomaly": True, prefix+"job_switch": False}
        with closing(self.open_db()) as db:
            if kind in ("schedule", "anomaly", "job_switch") and enabled is not None:
                db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)",
                           (prefix+kind, str(int(enabled))))
                db.commit()
            for key, value in db.execute("SELECT key,value FROM settings WHERE key IN (?,?,?)", tuple(keys)):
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

    def job_selected(self, run, title, switched):
        """Notify only after a real, verified change. Ignore navigation back from chat."""
        title = (title or "").strip()
        if not title:
            return
        with self.lock:
            state = self.runs.get(run)
            if not state or not state.owner or state.stop_reason or state.owner != self.client.candidate_name_scope():
                return
            previous, state.last_job = state.last_job, title
            if not switched or previous == title:
                return
            state.switch_number += 1
            self.notify("job_switch", run, previous_job=previous[:80], current_job=title[:80])

    def clear_verification(self):
        with self.lock:
            self.verification = None

    def _verification_notice(self, run, boss_account):
        # Freeze and UI callbacks can report the same incident. Only a live
        # clearance ends it. A new challenge must not wait for the 30 min timer.
        with self.lock:
            state = self.runs.get(run)
            if run and not state:
                return
            owner = state.owner if state else self.client.candidate_name_scope()
            if not owner or owner != self.client.candidate_name_scope():
                return
            if self.verification and self.verification[0] == owner:
                return
            event_id = secrets.token_hex(32)
            self.verification = (owner, event_id)
            try:
                computer = socket.gethostname()[:128]
            except OSError:
                computer = ""
            body = {"event": "verification", "event_id": event_id, "details": {
                "observed": int(time.time()), "computer": computer,
                "boss_account": str(boss_account or "")[:100],
            }}
        # Independent of progress notices and of the optional general error feed.
        threading.Thread(target=self._send_verification, args=(owner, body),
                         name="xiaoba-verification", daemon=True).start()

    def _send_verification(self, owner, body):
        for delay in (0, 2, 6):
            if delay:
                time.sleep(delay)
            with self.lock:
                if self.verification != (owner, body["event_id"]):
                    return
            if owner != self.client.candidate_name_scope():
                return
            try:
                result = self._send(owner, body)
                if result.get("queued") or result.get("reason") == "duplicate":
                    if result.get("partial"):
                        self.log("warning", "xiaoba", "人机验证提醒仅部分入队，请核对企微绑定")
                    else:
                        self.log("info", "xiaoba", "人机验证提醒已入队")
                    return
                if result.get("reason") != "unreachable":
                    break
            except Exception as exc:
                if getattr(exc, "status_code", None) in (400, 401, 403, 422):
                    break
        self.log("warning", "xiaoba", "人机验证提醒未确认，请检查平台连接和企微绑定")

    def notify(self, event, run=None, *, stats=None, active=0, eta=None, reason="", window="", boss_account="",
               previous_job="", current_job=""):
        if event == "verification":
            return self._verification_notice(run, boss_account)
        with self.lock:
            state = self.runs.get(run)
            if run and not state:
                return
            owner = state.owner if state else self.client.candidate_name_scope()
            details = dict(state.plan) if state else {"window": window}
            if event == "job_switch":
                if not state or state.stop_reason or not current_job:
                    return
                details = {"previous_job": previous_job, "current_job": current_job}
                kind, key = "job_switch", f"{run}:{state.switch_number}"
            elif event in ("started", "finished", "stopped"):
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
                    if body["event"] == "job_switch" or getattr(exc, "status_code", None) != 422:
                        raise
                    result = self._send(owner, {k: body[k] for k in ("event", "event_id")})
                if not result.get("queued") and result.get("reason") != "duplicate":
                    self.log("warning", "xiaoba", "小八未能接收提醒，请检查本人企微绑定和单聊连接")
            except Exception:
                self.log("warning", "xiaoba", "小八提醒投递未确认，托管继续运行")

    def _send(self, owner, body):
        return self.client.hosting_request("POST", "/xiaoba/hosting", body=body,
                                           candidate_owner=owner, timeout_seconds=6)
