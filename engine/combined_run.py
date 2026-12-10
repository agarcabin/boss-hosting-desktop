"""Coordinate the existing greeting runner and the reply worker's page access."""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
import uuid

import ledger
import run_safety
from workflow_paths import workflow_dir

CONTROL_ACTIONS = frozenset(("pause", "resume", "stop"))
ACTIONS = CONTROL_ACTIONS | {"reply_current", "settings", "reply_report", "toggle_display"}
POLL_SECONDS = 3
BACKSTOP_SECONDS = 30
WORKER_HEARTBEAT_SECONDS = 90
SHANGHAI = timezone(timedelta(hours=8))


def today():
    return datetime.now(SHANGHAI).date().isoformat()


def read_json(path):
    try:
        value = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    result = json.loads(value)
    if not isinstance(result, dict):
        raise ValueError("invalid_combined_state")
    return result


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix=".combined-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(4):
            try:
                os.replace(filename, path)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(.025 * (attempt + 1))
    finally:
        Path(filename).unlink(missing_ok=True)


def configured_job(db, run_id):
    row = db.execute("SELECT value FROM settings WHERE key=?", ("combined_enabled/" + run_id,)).fetchone()
    return json.loads(row[0]) if row else None


def is_enabled(db, run_id):
    return configured_job(db, run_id) is not None


def save_setting(db, prefix, run_id, value):
    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",
               (prefix + "/" + run_id, json.dumps(value, ensure_ascii=False)))


def enable(db, run_id, company, job):
    company, job = str(company).strip(), str(job).strip()
    if not company or not job:
        raise ValueError("combined_job_required")
    save_setting(db, "combined_enabled", run_id, {"company": company, "job": job})


def snapshot(run_id):
    return read_json(workflow_dir(run_id) / "combined.json")


def worker_alive(db, run_id):
    row = db.execute("SELECT value FROM settings WHERE key=?", ("combined_worker/" + run_id,)).fetchone()
    if row is None:
        return False
    owner = json.loads(row[0])
    try:
        return abs(run_safety.process_birth(owner["pid"]) - owner["birth"]) < .0001
    except (OSError, ProcessLookupError):
        return False


def runtime_alive(db, run_id):
    if worker_alive(db, run_id):
        return True
    if not is_enabled(db, run_id):
        return False
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='workflow_owner'").fetchone():
        return False
    row = db.execute("SELECT pid,birth FROM workflow_owner WHERE run_id=?", (run_id,)).fetchone()
    if not row:
        return False
    try:
        return abs(run_safety.process_birth(row[0]) - row[1]) < .0001
    except (OSError, ProcessLookupError):
        return False


def submit_command(run_id, action, db=None):
    if action not in ACTIONS:
        raise ValueError("invalid_combined_command")
    if db is None:
        with contextlib.closing(ledger.connect(ledger.DEFAULT_DB)) as db:
            return submit_command(run_id, action, db=db)
    if not is_enabled(db, run_id):
        raise ValueError("combined_mode_not_enabled")
    if action in CONTROL_ACTIONS:
        result = ledger.control(db, argparse.Namespace(run=run_id, action=action), emit=False)
        if action != "resume" or result["state"] != "running":
            return result
    else:
        result = {"state": "queued"}
        if ledger.control_state(db, run_id) == "stopped":
            return {"state": "stopped"}
    identifier = f"{time.time_ns():020d}-{uuid.uuid4().hex}"
    write_json(workflow_dir(run_id) / "commands" / (identifier + ".json"),
               {"id": identifier, "action": action})
    return {**result, "command_id": identifier}


class CombinedRun:
    """A parked reply worker leaves the browser to the existing greeting runner."""

    @classmethod
    def create(cls, db, run_id, adapter):
        target = configured_job(db, run_id)
        return cls(db, run_id, adapter, target) if target else None

    def __init__(self, db, run_id, adapter, target):
        self.db, self.run_id, self.adapter, self.target = db, run_id, adapter, target
        self.folder = workflow_dir(run_id)
        self.path = self.folder / "combined.json"
        self.mapping_path = self.folder / "combined-mapping.json"
        self.signals_path = self.folder / "combined-signals.json"
        self.commands_path = self.folder / "commands"
        self.process = None
        self.reply_dir = None
        self.command = None
        self.mode = "mapping"
        self.mapping = read_json(self.mapping_path)
        self.watching = Event()
        self.observer_stop = Event()
        self.observer = None
        self.scan_due = 0.0
        self.seen_signal = read_json(self.signals_path).get("generation", 0)
        self.resume_list = False
        self.greeting_leased = False
        self.last_published = None
        self.last_published_at = 0.0

    def start(self):
        self._publish("mapping", "yellow", "正在准备岗位映射")
        self.observer_db = run_safety.db_path(self.db)
        self.observer = Thread(target=self._watch_badges, name="boss-unread-observer", daemon=True)
        self.observer.start()

    def _publish(self, mode, health, detail, worker=None, **extra):
        self.mode = mode
        data = {key: worker[key] for key in ("pending", "sent", "handoff",
                                             "remaining_seconds", "progress", "quiet_seconds")
                if worker and key in worker}
        data.update(mode=mode, health=health, detail=detail, **extra)
        now = time.time()
        if data != self.last_published or now - self.last_published_at >= POLL_SECONDS:
            write_json(self.path, dict(data, updated_at=now))
            self.last_published, self.last_published_at = data, now

    def _blocked(self, detail, worker=None):
        self.watching.clear()
        self._publish("blocked", "red", detail, worker)
        return {"state": "combined_blocked"}

    def _watch_badges(self):
        import message_badge

        with contextlib.closing(sqlite3.connect(self.observer_db, timeout=10)) as db:
            epoch = read_json(self.signals_path).get("generation", 0)
            previous = None
            healthy = None
            while not self.observer_stop.is_set():
                if not self.watching.wait(.25):
                    continue
                began = time.monotonic()
                try:
                    count = message_badge.observe(db, self.run_id)
                    ok = True
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    count, ok = None, False
                if self.watching.is_set() and not self.observer_stop.is_set():
                    if (ok and previous is not None and count != previous) or (not ok and healthy is not False):
                        epoch += 1
                    if ok:
                        previous = count
                    healthy = ok
                    write_json(self.signals_path, {"generation": epoch, "healthy": ok, "count": count,
                                                   "checked_at": time.time()})
                self.observer_stop.wait(max(.1, POLL_SECONDS - (time.monotonic() - began)))

    def _launch(self, parked=False):
        from display_switch import saved_binding
        from windows_process import hidden_options

        if worker_alive(self.db, self.run_id):
            raise RuntimeError("旧回复执行器仍在核对结果")
        binding, _ = saved_binding(self.db, self.run_id)
        worker = Path(__file__).with_name("combined_reply") / "session.py"
        if not worker.is_file():
            raise RuntimeError("安装包缺少自动回复执行器")
        self.reply_dir = self.folder / "reply" / uuid.uuid4().hex
        self.reply_dir.mkdir(parents=True)
        command = [sys.executable, "-X", "utf8", str(worker),
                   "--session-dir", str(self.reply_dir), "--browser-binding", str(binding),
                   "--prepared-state", str(self.folder / "reply" / "prepared.json"),
                   "--company", self.target["company"], "--job", self.target["job"],
                   "--owner-pid", str(os.getpid())]
        if parked:
            command.append("--parked")
        with (self.reply_dir / "worker.log").open("ab") as log:
            self.process = subprocess.Popen(command, stdout=log, stderr=log, **hidden_options())
        birth = run_safety.process_birth(self.process.pid)
        save_setting(self.db, "combined_worker", self.run_id, {"pid": self.process.pid, "birth": birth})
        self.launched_at = time.time()
        self.resume_list = not parked

    def _send(self, action):
        identifier = uuid.uuid4().hex
        write_json(self.reply_dir / "command.json", {"id": identifier, "action": action})
        self.command = (identifier, action)

    def _state(self):
        if self.reply_dir is None:
            return {}
        worker = read_json(self.reply_dir / "state.json")
        if self.command and worker.get("command_id") == self.command[0]:
            self.command = None
        return worker

    def _next_command(self, actions):
        for path in sorted(self.commands_path.glob("*.json")):
            action = read_json(path).get("action")
            if action in actions:
                return path, action
            if action not in ACTIONS:
                path.unlink(missing_ok=True)
        return None, None

    def _save_mapping(self, worker):
        # Only a verified parked worker can let the greeting runner navigate.
        account = worker.get("account")
        date = worker.get("date")
        if not account or date != today():
            raise ValueError("回复岗位映射需要重新校验")
        value = {"account": account, "date": date, "target": self.target,
                 "version": worker.get("mapping_version")}
        if value != self.mapping:
            write_json(self.mapping_path, value)
            self.mapping = value

    def may_close_candidate(self):
        if self.process is None or self.process.poll() is not None:
            return False
        worker = self._state()
        return (not self.command and worker.get("mode") == "parked"
                and worker.get("can_yield") is True)

    def guard_candidate(self):
        """Recover an in-flight candidate without giving a reply process page access."""
        if ledger.control_state(self.db, self.run_id) != "running":
            return None
        if self.greeting_leased and self.process and self.process.poll() is None:
            return None
        if self.greeting_leased and self.process and self.process.poll() is not None:
            self.watching.clear()
            self._publish("greeting", "red", "回复执行器已退出，完成当前候选人后等待恢复",
                          self._state())
            return None
        if (self.mapping.get("date") != today() or self.mapping.get("target") != self.target):
            return self._blocked("请先核验上次候选人的页面和岗位映射")
        try:
            if self.process is None:
                self._launch(parked=True)
            state = self._state()
            if self.process.poll() is not None or state.get("mode") == "blocked":
                return self._blocked(state.get("detail") or "无法恢复候选人交接", state)
            if state.get("mode") == "parked" and state.get("can_yield") is True:
                if (state.get("account") != self.mapping["account"]
                        or state.get("mapping_version") != self.mapping.get("version")):
                    return self._blocked("候选人尚未收尾，当前账号或岗位映射已变化", state)
                self._save_mapping(state)
                self.greeting_leased = True
                self.watching.set()
                self._publish("greeting", "green", "正在恢复候选人进度", state)
                return None
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            return self._blocked(str(exc))
        return {"state": "combined_mapping"}

    def tick(self, greeting_finished=False):
        """Run only at a greeting boundary. Return None to grant the next candidate."""
        self.greeting_leased = False
        try:
            return self._tick(greeting_finished)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            return self._blocked(str(exc))

    def _tick(self, greeting_finished):
        control = ledger.control_state(self.db, self.run_id)
        worker = self._state()
        mode = worker.get("mode", "mapping")
        if control == "stopped":
            return self._stop_at_boundary(worker)
        if control != "running":
            self.watching.clear()
            if self.process and self.process.poll() is None and mode not in ("paused", "blocked", "parked"):
                if not self.command or self.command[1] != "pause":
                    self._send("pause")
            self._publish("paused", "yellow", "已暂停，继续后恢复待处理任务", worker)
            return {"state": control}
        if self.process is None:
            self._launch()
            self._publish("mapping", "yellow", "正在核对当日回复岗位", worker)
            return {"state": "combined_mapping"}
        if self.process.poll() is not None:
            path, action = self._next_command({"resume", "settings"})
            if path and action in ("resume", "settings"):
                path.unlink(missing_ok=True)
                self.command = None
                self._launch(parked=action == "resume")
                self._publish("mapping", "yellow", "正在恢复回复执行器", worker)
                return {"state": "combined_mapping"}
            return self._blocked(worker.get("detail") or "回复执行器已退出，需要检查后重启", worker)
        parked = mode == "parked" and worker.get("can_yield") is True
        if not parked or self.command:
            stamp = worker.get("updated_at", self.launched_at)
            if time.time() - stamp > WORKER_HEARTBEAT_SECONDS:
                return self._blocked("回复执行器状态超时，等待核对当前页面", worker)
        if self.command:
            self.watching.clear()
            self._publish("switching", "yellow", "正在交接页面操作", worker)
            return {"state": "combined_switching"}
        actions = {"reply_report", "reply_current"}
        if parked or mode in ("blocked", "paused"):
            actions.add("settings")
        if parked:
            actions.add("toggle_display")
        if mode in ("blocked", "paused") or parked:
            actions.add("resume")
        path, action = self._next_command(actions)
        if path and self._dispatch(path, action, worker, parked):
            return {"state": "combined_switching"}
        if mode == "paused":
            return self._blocked(worker.get("detail") or "回复已暂停，请检查后继续", worker)
        if mode == "blocked":
            return self._blocked(worker.get("detail") or "请检查回复岗位映射或 BOSS 页面", worker)
        if not parked:
            self.watching.clear()
            display_mode = mode if mode in ("mapping", "reply", "quiet") else "switching"
            self._publish(display_mode, worker.get("health", "yellow"),
                          worker.get("detail") or "正在准备回复任务", worker)
            return {"state": "combined_" + display_mode}

        if worker.get("date") != today():
            self._request_reply("settings")
            return {"state": "combined_switching"}
        self._save_mapping(worker)
        if greeting_finished:
            self.watching.clear()
            if self.mode != "listening":
                self.scan_due = time.monotonic() + POLL_SECONDS
            if time.monotonic() >= self.scan_due:
                self._request_reply("reply")
            self._publish("listening", "green", "本轮招呼已完成，继续监听回复", worker)
            return {"state": "combined_listening"}

        if self.resume_list:
            self.adapter.restore_recommendations()
            self.resume_list = False
            self.scan_due = time.monotonic() + BACKSTOP_SECONDS

        observed = read_json(self.signals_path)
        if (observed.get("generation", 0) > self.seen_signal or time.monotonic() >= self.scan_due):
            self.seen_signal = observed.get("generation", 0)
            self._request_reply("reply")
            return {"state": "combined_switching"}

        self.greeting_leased = True
        self.watching.set()
        degraded = observed.get("healthy") is False
        detail = "未读提示暂不可读，正在等安全扫描点" if degraded else "正在按候选人轮次打招呼"
        self._publish("greeting", "yellow" if degraded else "green", detail, worker)
        return None

    def _dispatch(self, path, action, worker, parked):
        token = worker.get("mode")
        if action == "resume" and token not in ("paused", "blocked"):
            path.unlink(missing_ok=True)
            return False
        if action == "toggle_display":
            if not parked:
                return False
            from display_switch import toggle
            path.unlink(missing_ok=True)  # A restart must not replay a completed toggle.
            toggle(self.db, self.run_id)
            return True
        if action == "reply_report":
            self._send("report")
        elif action in ("settings", "reply_current", "resume"):
            if action == "settings" and not (parked or token in ("blocked", "paused")):
                return False
            self._request_reply(action)
        else:
            path.unlink(missing_ok=True)
            return False
        path.unlink(missing_ok=True)
        return True

    def _request_reply(self, action):
        self.watching.clear()
        self._send(action)
        self.resume_list = True
        self._publish("switching", "yellow", "正在安排消息页任务")

    def _stop_at_boundary(self, worker):
        self.watching.clear()
        if self.process and self.process.poll() is None:
            if not self.command or self.command[1] != "stop":
                if worker.get("mode") != "stopped":
                    self._send("stop")
            self._publish("stopping", "yellow", "正在核对回执并结束运行", worker)
            return {"state": "combined_stopping"}
        if worker_alive(self.db, self.run_id):
            self._publish("stopping", "yellow", "正在等待原回复执行器退出", worker)
            return {"state": "combined_stopping"}
        self._publish("stopped", "red", "运行已结束", worker)
        return {"state": "stopped"}

    def close(self):
        self.watching.clear()
        self.observer_stop.set()
        if self.process and self.process.poll() is None:
            try:
                self._send("stop")
                self.process.wait(timeout=25)
            except (OSError, subprocess.TimeoutExpired):
                self._publish("blocked", "red", "回复执行器仍在收尾，请查看运行状态")
                return False
        if ledger.control_state(self.db, self.run_id) == "stopped":
            self._publish("stopped", "red", "运行已结束", self._state())
        elif self.mode != "blocked":
            self._publish("blocked", "red", "统一运行器已退出，请检查后恢复", self._state())
        return True
