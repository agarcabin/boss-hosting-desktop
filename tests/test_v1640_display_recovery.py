"""Synthetic displays only. Never open a real display driver or start the sidecar."""
import threading
import unittest
from unittest.mock import Mock, patch

import virtual_display as vdd
from hosting_sidecar.server import SidecarServer


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.s = s = SidecarServer.__new__(SidecarServer)
        s._terminating = threading.Event()
        s._lock = threading.RLock()
        s._boss_ui_lock = threading.RLock()
        s._display_side = "secondary"
        s._secondary_requested = True
        s._display_recovering = True
        s._exit_cleaned_up = False
        s._display_generation = 1
        s.log = Mock()
        s._taskbar = Mock()
        s.emit_event = Mock()
        s.boss = Mock()
        s.boss.list_display_monitors.return_value = [dict(is_primary=True)]
        s.boss.switch_display.return_value = {"ok":True}
        s.anomaly_monitor = Mock()
        s.anomaly_monitor.active_alert_dict.return_value = None
        s._physical_secondary_monitors = Mock(return_value=[])
        self.session = Mock(hwnd=42)
        self.session.stop.wait.return_value = False
        for name in ("is_virtual_active", "activate_virtual_display", "observe_desktop_output"):
            guard = patch.object(vdd, name)
            setattr(self, name, guard.start())
            self.addCleanup(guard.stop)
        self.activate_virtual_display.return_value = dict(state="started")
        self.is_virtual_active.side_effect = [False, True]

    def recover(self):
        self.s._recover_virtual_output(self.session, 1)
        self.assertFalse(self.s._display_recovering)

    def test_disconnect_rebuilds_monitor_and_moves_only_to_secondary(self):
        self.recover()
        self.activate_virtual_display.assert_called_once_with(hwnd=42)
        self.observe_desktop_output.assert_called_once()
        self.s.boss.switch_display.assert_called_once_with(target="secondary")
        self.s._taskbar.refresh.assert_called_once_with()

    def test_manual_recall_cancels_late_result(self):
        def recall(**kw):
            self.s._display_generation += 1
            self.s._secondary_requested = False
            return {"state":"started"}
        self.activate_virtual_display.side_effect = recall
        self.recover()
        self.s.boss.switch_display.assert_not_called()

    def test_no_restore_on_exit_or_manual_return(self):
        for field, val in (("_exit_cleaned_up",True), ("_secondary_requested",False),
                           ("_display_side","primary"), ("_display_generation",2)):
            with patch.object(self.s,field,val):
                self.recover()
        self.activate_virtual_display.assert_not_called()
        self.s.boss.switch_display.assert_not_called()

    def test_real_external_monitor_is_untouched(self):
        self.s.boss.list_display_monitors.return_value.append(dict(is_primary=False))
        self.recover()
        self.activate_virtual_display.assert_not_called()
        self.s.boss.switch_display.assert_not_called()

    def test_transient_loss_does_not_recreate_driver(self):
        self.is_virtual_active.side_effect = [True,True]
        self.recover()
        self.activate_virtual_display.assert_not_called()
        self.s.boss.switch_display.assert_called_once_with(target="secondary")

    def test_no_window_move_during_alert(self):
        self.s.anomaly_monitor.active_alert_dict.return_value = {"code":"human_verification_required"}
        self.recover()
        self.s.boss.switch_display.assert_not_called()

    def test_no_parallel_recovery_workers(self):
        with patch("threading.Thread") as thread:
            self.s._display_recovering = False
            self.s._on_virtual_output_lost(self.session)
            self.s._on_virtual_output_lost(self.session)
            thread.assert_called_once()
