"""Check progress events and timing isolation without real windows or RPC traffic."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from hosting_sidecar.server import SidecarServer


class TrayMaskTests(unittest.TestCase):
    def setUp(self):
        s = self.s = SidecarServer.__new__(SidecarServer)
        s._lock = threading.RLock()
        s._check_overlay_baseline = {"total_ms": 8000}
        s._check_overlay_active = False
        s._tray_origin = (123, 456, "mock")
        s._tray_metrics = {}
        s._self_check_state = {"check_id": "a"}
        s._cloud_round = "test110"
        s._check_wall_start_ms = 60000
        s._has_blocking_anomaly_for_schedule = Mock(return_value=False)
        s._resolve_boss_window_rect = Mock(return_value=None)
        s._overlay_progress = s.log = Mock()
        s.emit_event = Mock(return_value=True)

    def test_start_before_wake_and_no_second_start_when_visible(self):
        s = self.s
        self.assertTrue(s._send_tray_wake(s._tray_origin))
        s._on_tray_window_visible({"pid": 123, "hwnd": 234, "state": "native_visible"})
        calls = s.emit_event.call_args_list
        self.assertEqual([c.args[0] for c in calls], ["event.boss_jobs_fetch_state", "event.boss_tray_wake"])
        self.assertEqual(calls[0].args[1]["target_pid"], 123)
        self.assertEqual(calls[0].args[1]["round_id"], "test110")

    def test_no_mask_when_manual_or_stopping(self):
        for guard in ("_check_stop_requested", "_check_mask_blocked", "_restart_wait"):
            setattr(self.s, guard, True)
            self.s._on_tray_window_visible({"pid": 123, "hwnd": 234, "state": "native_visible"})
            setattr(self.s, guard, False)
        self.s.emit_event.assert_not_called()

    @patch("hosting_sidecar.server.startup_cloud.save_metrics")
    def test_stale_panel_cannot_replace_current_result(self, save):
        with tempfile.TemporaryDirectory() as tmp:
            s = self.s
            s._self_check_timings_path = Path(tmp) / "t"
            send = s._rpc_system_self_check_panel
            self.assertFalse(send({"check_id": "old", "end_ms": 61000})["ok"])
            self.assertFalse(send({"check_id": "a", "end_ms": True})["ok"])
            self.assertTrue(send({"check_id": "a", "mount_ms": 59900, "end_ms": 61000})["ok"])
            save.assert_called_once_with(Path(tmp), "last_panel_metrics.json",
                                         {"id": "test110", "mount_ms": -100, "end_ms": 1000})
