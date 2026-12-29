"""Offline regression tests for stop priority and hosting display ownership."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from hosting_sidecar import protocol
from test_beta16_schedule_reminders_resume import _make_server
from test_resume_acquisition import _capture_loop, _mock_capture_boss, overlay
import test_v1640_display_recovery as display_tests


class HostingControlTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.s = _make_server(Path(root.name))
        self.s._rpc_run_switch_display = Mock(return_value={"ok": True})
        self.s.emit_event = Mock()

    def test_secondary_default_off_and_persisted_separately(self):
        s = self.s
        self.assertFalse(s._rpc_config_get({})["behavior"]["secondary_hosting"])
        s._prepare_hosting_display(scheduled=False)
        s._rpc_run_switch_display.assert_not_called()
        s._rpc_config_save({"behavior": {"secondary_hosting": True}})
        s._rpc_config_save({"behavior": {"keep_awake": False}})
        self.assertTrue(s._rpc_config_get({})["behavior"]["secondary_hosting"])
        s._prepare_hosting_display(scheduled=False)
        s._rpc_run_switch_display.assert_called_once_with({"target": "secondary", "source": "hosting"})

    def test_schedule_switches_once_and_respects_manual_recall(self):
        s = self.s
        s._rpc_config_save({"behavior": {"secondary_hosting": True}})
        s._prepare_hosting_display(scheduled=True)
        s._display_side = "primary"
        s._prepare_hosting_display(scheduled=True)
        self.assertEqual(s._rpc_run_switch_display.call_count, 1)

    def test_unavailable_display_and_active_alert(self):
        s = self.s
        s._rpc_config_save({"behavior": {"secondary_hosting": True}})
        s._rpc_run_switch_display.side_effect = OSError()
        s._prepare_hosting_display(scheduled=False)
        with patch.object(s.anomaly_monitor, "active_alert_dict", return_value={"code": "window_lost"}):
            s._prepare_hosting_display(scheduled=False)
        self.assertEqual(s._rpc_run_switch_display.call_count, 1)

    def test_terminate_during_pause_and_schedule_preserves_slots(self):
        s = self.s
        slot = dict(id="am", start_time="09:00", end_time="11:00")
        plan = s._rpc_schedule_config_save(dict(enabled=True, start_now=True, slots=[slot]))
        self.assertTrue(plan["status"]["armed"])
        done = threading.Event()
        s.emit_event.side_effect = lambda method, data: done.set() if method == "event.run_state" else None
        s._active_loop = Mock()
        s._active_loop.active_seconds.return_value = 299
        s._active_run_id = "synthetic"
        def stop(run, **kw):
            s._active_run_id = None
        s._stop_active_loop = Mock(side_effect=stop)
        reply = s.auto_reply_controller._run_cancel_event = threading.Event()
        follow = s.followup_controller._cancel_event = threading.Event()
        old = s._stop_epoch
        with s._hosting_transition, s._boss_ui_lock:
            for _ in range(2):
                self.assertEqual(s.dispatch("run.stop", {"end_schedule": True})["phase"], "stopping")
            self.assertTrue(reply.is_set() and follow.is_set())
            s._active_loop.signal_stop.assert_called_once()
            s._stop_active_loop.assert_not_called()
            self.assertEqual(s.check_hosting_schedule_tick()["action"], "manual_stop")
        self.assertTrue(done.wait(3))
        self.assertFalse(s._termination_error)
        s._stop_active_loop.assert_called_once_with("synthetic", reason="manual_stop", manual_elapsed=299)
        cfg = s._rpc_schedule_config_get({})
        self.assertEqual(plan["slots"], cfg["slots"])
        self.assertFalse(cfg["status"]["armed"])
        for method in ("run.start", "run.resume", "run.force_start_from_current_resume"):
            with self.assertRaisesRegex(protocol.ProtocolError, "run_stopping"):
                s.dispatch(method, {"_stop_epoch": old})

    def test_cancel_before_start_or_while_recovering(self):
        self.s._terminating.set()
        with self.assertRaises(protocol.ProtocolError):
            self.s._prepare_hosting_display(scheduled=False)
        self.s._rpc_run_switch_display.assert_not_called()


class CaptureRecoveryTests(unittest.TestCase):
    def test_lock_owner_can_move_window_before_capture_once(self):
        fixture = display_tests.RecoveryTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        s = fixture.s
        ready = threading.Event()
        s.log.side_effect = lambda *args: ready.set() if "vdd_output_ready" in str(args) else None
        with s._boss_ui_lock:
            thread = threading.Thread(target=s._recover_virtual_output, args=(fixture.session, 1))
            thread.start()
            self.assertTrue(ready.wait(2))
            self.assertTrue(s._restore_before_capture(threading.Event()))
        thread.join(2)
        self.assertFalse(thread.is_alive())
        s.boss.switch_display.assert_called_once_with(target="secondary")

    def test_blank_during_rebuild_rechecks_identity_and_captures_again(self):
        current = overlay(1)
        boss = _mock_capture_boss(current)
        loop = _capture_loop(boss)
        loop._emit_log = Mock()  # Isolated loop has no clock or log sink.
        loop._stop_event = threading.Event()
        loop._before_capture = Mock(side_effect=[False, True])
        boss.capture_region_frame.side_effect = [
            {"ok": False, "reason": "blank_or_flat_frame"}, boss.capture_region_frame.return_value,
        ]
        loop._capture_and_ocr_resume(current)
        self.assertEqual(boss.capture_region_frame.call_count, 2)
        self.assertGreaterEqual(boss.extract_resume_overlay.call_count, 3)
        loop._freeze_run_with_reason.assert_not_called()
