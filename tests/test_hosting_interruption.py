"""In-memory account and isolated ledger, no live workers or BOSS calls."""
import contextlib
from datetime import datetime
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock

import ledger
import run_admission
from hosting_sidecar import interruption
from test_beta16_schedule_reminders_resume import _make_server


class InterruptionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = s = _make_server(Path(tmp.name))
        self.addCleanup(s.shutdown, timeout_seconds=0.3)
        s.emit_event = Mock()
        s._personal_notice = Mock()
        s._mark_schedule_manual_stop = Mock()

    def greeting(self):
        with contextlib.closing(self.s._open_ledger()) as db, db:
            stamp = ledger.iso(ledger.now())
            db.execute("""INSERT INTO runs
                (run_id,started_at,deadline_at,target,profile_path,profile_hash,min_score,admission_build_id)
                VALUES ('test',?,?,3,'cloud:201','fixture',70,?)""", (stamp, stamp, run_admission.BUILD_ID))
            db.execute("INSERT INTO run_control(run_id,state,updated_at) VALUES ('test','running',?)", (stamp,))
        self.s._active_run_id = "test"

    def current(self):
        return self.s._rpc_run_status({})["hosting_interruption"]

    def test_manual_pause_and_stop_remain_in_status(self):
        self.greeting()
        pause = self.s._rpc_run_pause({})
        self.assertEqual(pause["pause_reason"], "manual_pause")
        self.assertTrue(pause["hosting_interruption"]["manual"])
        self.assertIn("暂停", pause["hosting_interruption"]["reason"])
        self.assertEqual(self.current(), pause["hosting_interruption"])
        stop = self.s._rpc_run_stop({})
        entry = self.current()
        self.assertEqual(entry, stop["hosting_interruption"])
        self.assertEqual(entry["kind"], "stopped")
        self.assertTrue(entry["manual"])
        self.assertIsNotNone(datetime.fromisoformat(entry["at"]).tzinfo)
        self.s.platform_client._user = {"id": 90}
        self.assertIsNone(self.current())

    def test_specific_pause_precedes_worker_pause_event(self):
        self.greeting()
        with contextlib.closing(self.s._open_ledger()) as db, db:
            db.execute("UPDATE run_control SET state='paused',pause_reason='recommend_job_mapping_mismatch'")
            snapshot = self.s._run_summary(db, "test", pause_reason_override="manual_pause")
        self.assertIn("切岗", snapshot["hosting_interruption"]["reason"])
        self.assertFalse(snapshot["hosting_interruption"]["manual"])
        self.assertEqual(self.current(), snapshot["hosting_interruption"])

    def test_city_conflict_points_to_mapping(self):
        self.greeting()
        with contextlib.closing(self.s._open_ledger()) as db, db:
            db.execute("UPDATE run_control SET state='paused',pause_reason='recommend_city_mismatch'")
        self.assertIn("城市", self.current()["reason"])
        self.assertIn("映射", self.current()["reason"])

    def test_schedule_stop_is_not_recorded_as_manual(self):
        self.greeting()
        self.s._schedule_stop_current_hosting(reason="schedule_window_ended")
        self.assertIn("时段", self.current()["reason"])
        self.assertFalse(self.current()["manual"])
        with contextlib.closing(self.s._open_ledger()) as db:
            self.assertEqual(ledger.run_row(db, "test")["stop_reason"], "schedule_window_ended")

    def test_reply_only_manual_pause_and_urgent_termination(self):
        s = self.s
        s._reply_only_hosting_active = True
        s.auto_reply_controller._standalone_state = "running"
        paused = s._rpc_run_pause({})
        self.assertEqual(paused["phase"], "paused")
        self.assertEqual(paused["pause_reason"], "manual_pause")
        self.assertTrue(self.current()["manual"])
        done = threading.Event()
        def pushed(method, data):
            if method == "event.run_state" and (data.get("hosting_interruption") or {}).get("kind") == "stopped":
                done.set()
        s.emit_event.side_effect = pushed
        s._rpc_run_stop({"end_schedule": True})
        self.assertTrue(done.wait(4))
        self.assertIn("终止", self.current()["reason"])
        self.assertTrue(self.current()["manual"])

    def test_reply_pause_without_stats_change_pushes_cause_and_resumes_cleanly(self):
        s = self.s
        s._reply_only_hosting_active = True
        reply = s.auto_reply_controller
        reply._standalone_state = "running"
        reply._emit_queue_event()
        s.emit_event.reset_mock()
        with reply._state_lock:
            reply._pause_standalone_locked("window_lost")
        reply._emit_queue_event()
        events = [c.args[1] for c in s.emit_event.call_args_list if c.args[0] == "event.run_state"]
        self.assertEqual(events[-1]["hosting_interruption"], self.current())
        self.assertIn("窗口", self.current()["reason"])
        self.assertFalse(self.current()["manual"])
        reply.resume_standalone = Mock(side_effect=lambda: setattr(reply, "_standalone_state", "running"))
        self.assertIsNone(s._control_run({}, "resume")["hosting_interruption"])
        self.assertIsNone(self.current())

    def test_followup_failure_and_new_run(self):
        s = self.s
        s._on_reply_subsystem_event("event.followup_progress", {
            "state": "frozen", "stop_reason": "anomaly:human_verification_required",
        })
        self.assertIn("验证", self.current()["reason"])
        s.auto_reply_controller.start_standalone = Mock()
        s.auto_reply_controller._standalone_state = "running"
        s._start_selected_replies({}, (Mock(),))
        self.assertIsNone(self.current())
        self.assertIsNone(s._last_interruption)

    def test_followup_terminal_notice_precedes_thread_release(self):
        controller = self.s.followup_controller
        pushed, release = threading.Event(), threading.Event()
        notices = []

        def on_progress(method, data):
            self.s._on_reply_subsystem_event(method, data)
            notices.append(self.current())
            pushed.set()
            release.wait(4)

        controller._on_event = on_progress
        worker = threading.Thread(target=controller._finalize_run, kwargs={
            "final_state": "frozen", "stop_reason": "anomaly:human_verification_required",
            "active_alert": None, "outcomes": [],
        })
        controller._thread = worker
        worker.start()
        try:
            self.assertTrue(pushed.wait(3))
            self.assertIn("人机验证", notices[0]["reason"])
            self.assertTrue(controller.is_running())
        finally:
            release.set()
            worker.join(timeout=4)
        self.assertFalse(controller.is_running())
        self.assertEqual(notices[0], self.current())

    def test_unknown_payload_never_displays_raw_details(self):
        self.assertNotIn("example", interruption.notice("paused", "example:unexpected")["reason"])
        self.assertIn("登录", interruption.notice("paused", "boss_not_ready:login_page")["reason"])
        self.assertIn("TimeoutError", interruption.notice("stopped", "loop_error:TimeoutError")["reason"])
