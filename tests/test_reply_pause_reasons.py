"""Exercise the standalone reply state machine without a desktop, account or actual worker."""
import contextlib
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from electron_auto_reply import ElectronAutoReplyController


class ReplyPauseReasons(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.events = []
        self.ctrl = ElectronAutoReplyController(
            boss_adapter=None,
            anomaly_monitor=SimpleNamespace(hosting_transition=contextlib.nullcontext),
            platform_client=SimpleNamespace(reply_session_stamp=lambda: ("test", 1)),
            config_provider=None,
            reply_db_path=Path(temp.name) / "reply.sqlite3",
            reply_prefs_root=Path(temp.name),
            on_event=lambda name, payload: self.events.append((name, payload)),
        )
        no_threads = patch.object(threading.Thread, "start")
        no_threads.start()
        self.addCleanup(no_threads.stop)
        self.ctrl.start_standalone()
        self.ctrl._thread.is_alive = Mock(return_value=True)

    def test_manual_pause_resume_stop_and_restart(self):
        ctrl = self.ctrl
        self.assertEqual(ctrl.pause_standalone()["pause_reason"], "manual_pause")
        self.assertEqual(self.events[-1][1]["pause_reason"], "manual_pause")
        self.assertIsNone(ctrl.resume_standalone()["pause_reason"])
        self.assertEqual(ctrl.pause_standalone()["pause_reason"], "manual_pause")
        ctrl._thread.is_alive.return_value = False
        status = ctrl.stop_standalone()
        self.assertIsNone(status["pause_reason"])
        self.assertIsNone(status["stop_reason"])
        self.assertIsNone(ctrl.start_standalone()["pause_reason"])

    def test_anomaly_freeze_retains_code_in_status_and_event_until_cancelled(self):
        ctrl = self.ctrl
        for reason, code in [("anomaly:login_expired", "login_expired"),
                             ("anomaly:active", "window_lost"),
                             ("anomaly:human_verification_required:detail", "human_verification_required")]:
            with self.subTest(reason=reason):
                ctrl.start_standalone()
                ctrl._thread = threading.current_thread()
                ctrl.process_unread_round = Mock(return_value={
                    "reason": reason, "active_alert": {"code": "window_lost"}
                })

                def observe_pause(timeout):
                    self.assertEqual(ctrl.status()["standalone_state"], "paused")
                    self.assertEqual(ctrl.status()["pause_reason"], code)
                    self.assertEqual(self.events[-1][1]["pause_reason"], code)
                    self.assertEqual(ctrl.pause_standalone()["pause_reason"], code)
                    ctrl.signal_stop()

                with patch.object(ctrl._wake_event, "wait", side_effect=observe_pause):
                    ctrl._standalone_worker(ctrl._run_cancel_event, ctrl._latest_run_id)
                self.assertIsNone(ctrl.status()["pause_reason"])
                self.assertIsNone(ctrl.status()["stop_reason"])

    def test_recoverable_poll_errors_do_not_pause_or_terminate(self):
        ctrl = self.ctrl
        ctrl._thread = threading.current_thread()
        ctrl.process_unread_round = Mock(side_effect=ValueError())

        def cancel(timeout):
            status = ctrl.status()
            self.assertEqual(status["standalone_state"], "running")
            self.assertIsNone(status["pause_reason"])
            self.assertIsNone(status["stop_reason"])
            ctrl.signal_stop()

        with patch.object(ctrl._wake_event, "wait", side_effect=cancel):
            ctrl._standalone_worker(ctrl._run_cancel_event, ctrl._latest_run_id)
        self.assertIsNone(ctrl.status()["stop_reason"])

    def test_unexpected_exit_notifies_idle_once_and_restart_clears_reason(self):
        ctrl = self.ctrl
        ctrl._thread = threading.current_thread()
        ctrl.process_unread_round = Mock(return_value={"ok": True})
        with patch.object(ctrl._wake_event, "wait", side_effect=RuntimeError()), self.assertRaises(RuntimeError):
            ctrl._standalone_worker(ctrl._run_cancel_event, ctrl._latest_run_id)
        self.assertEqual(ctrl.status()["standalone_state"], "idle")
        self.assertEqual(ctrl.status()["stop_reason"], "reply_worker_error")
        self.assertEqual(self.events[-1][1]["stop_reason"], "reply_worker_error")
        self.assertIsNone(ctrl.start_standalone()["stop_reason"])
