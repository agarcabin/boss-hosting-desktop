import unittest
from threading import Event, RLock
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from hosting_sidecar.server import SidecarServer
from electron_greeting_loop import ElectronGreetingLoop


class SmartBackgroundTests(unittest.TestCase):
    def setUp(self):
        s = self.s = SidecarServer.__new__(SidecarServer)
        s._active_loop = NS(_pause_event=Event(), _stop_event=Event())
        s._active_run_id = s._loop_run_id = "example"
        s._active_loop_config = NS(dry_run=False)
        s._terminating = Event()
        s._stopping_run_ids = set()
        s._exit_cleaned_up = s._smart_manual_primary = False
        s._smart_restore_after = 0
        s._display_side = "primary"
        s._boss_ui_lock = RLock()
        s.log = Mock()
        s.anomaly_monitor = NS(active_alert=None)
        s.provider = Mock()
        self.settings = {}
        s.provider.get_settings.return_value = {"settings": self.settings}
        self.win = NS(pid=11, hwnd=12, is_on_primary_monitor=True, is_iconic=True, is_visible=True)
        s.boss = Mock(bound_window=self.win)

    def test_default_and_explicit_switches(self):
        self.assertTrue(self.s._smart_run_active())
        self.settings["secondary_hosting"] = True
        self.assertFalse(self.s._smart_run_active())
        self.settings.update(secondary_hosting=False, smart_background=False)
        self.assertFalse(self.s._smart_run_active())

    def test_restore_limited_and_fail_closed(self):
        s = self.s
        s.boss.backend.restore_background.side_effect = OSError
        self.assertFalse(s._restore_smart_window(self.win))
        self.assertFalse(s._restore_smart_window(self.win))
        s.boss.backend.restore_background.assert_called_once_with(self.win)
        s._smart_restore_after = 0
        s.boss.backend.restore_background.side_effect = None
        self.assertTrue(s._restore_smart_window(self.win))

    def test_pause_stop_alert_dry_and_run_change(self):
        s = self.s
        for flag in [s._terminating, s._active_loop._stop_event, s._active_loop._pause_event]:
            flag.set()
            self.assertFalse(s._restore_smart_window(self.win))
            flag.clear()
        s.anomaly_monitor.active_alert = object()
        self.assertFalse(s._restore_smart_window(self.win))
        s.anomaly_monitor.active_alert = None
        s._active_loop_config.dry_run = True
        self.assertFalse(s._restore_smart_window(self.win))
        s._active_loop_config.dry_run = False
        s._loop_run_id = None
        self.assertFalse(s._restore_smart_window(self.win))
        s.boss.backend.restore_background.assert_not_called()

    def test_different_pid_hidden_or_new_window_never_restore(self):
        a = be.BossElectronAdapter()
        a.restore_minimized_for_hosting = Mock(return_value=False)
        a.backend = Mock()
        a.backend.list_boss_processes.return_value = [NS(exe=be.BOSS_MAIN_EXE, pid=11)]
        a.find_main_windows = Mock(return_value=[])
        for field in (dict(pid=14), dict(hwnd=14), dict(is_visible=False), dict(is_iconic=False)):
            a.bound_window = self.win
            other = NS(**{**vars(self.win), **field})
            a.find_recoverable_boss_windows = Mock(return_value=[other])
            self.assertEqual(a.detect_state()["state"], "tray_hidden")
        a.restore_minimized_for_hosting.assert_not_called()
        a.bound_window = self.win
        a.find_recoverable_boss_windows.return_value = [self.win]
        self.assertEqual(a.detect_state()["state"], "tray_hidden")
        a.restore_minimized_for_hosting.assert_called_once_with(self.win)

    def test_manual_recall_or_stale_identity_blocks_fallback(self):
        s = self.s
        s._rpc_run_switch_display = Mock(return_value={"ok": True, "on_secondary_display": True})
        s._smart_manual_primary = True
        self.assertFalse(s._smart_fallback(self.win))
        s._smart_manual_primary = False
        s.boss.bound_window = NS(pid=22, hwnd=12, is_on_primary_monitor=True)
        self.assertFalse(s._smart_fallback(self.win))
        s.boss.bound_window = NS(**vars(self.win))
        self.assertTrue(s._smart_fallback(self.win))
        s._rpc_run_switch_display.assert_called_once()

    def test_auto_never_attaches_or_reconfigures_a_display(self):
        s = self.s
        s.boss.list_display_monitors.return_value = [{"is_primary": True}]
        with patch("virtual_display.activate_virtual_display") as create, patch(
                "virtual_display.sync_virtual_display_to_primary") as sync:
            self.assertFalse(s._switch_to_secondary_display(smart_window=self.win)["ok"])
            create.assert_not_called()
            sync.assert_not_called()
            s.boss.switch_display.assert_not_called()

    def test_move_only_when_still_parked_and_read_back(self):
        s = self.s
        target = {"is_primary": False, "device": "secondary"}
        s._physical_secondary_monitors = Mock(return_value=[target])
        s.boss.backend.renderer_parked.return_value = False
        self.assertFalse(s._smart_move(self.win, [target])["ok"])
        s.boss.backend.move_behind_to_secondary.assert_not_called()
        s.boss.backend.renderer_parked.return_value = True
        def bind(**kwargs):
            s.boss.bound_window = NS(pid=11, hwnd=12, is_on_primary_monitor=False, monitor_device="secondary")
            return {"state": "workbench_ready"}
        s.boss.detect_state.side_effect = bind
        self.assertTrue(s._smart_move(self.win, [target])["ok"])
        s.boss.backend.move_behind_to_secondary.assert_called_once_with(self.win, target)

    def test_wait_invalidates_cached_proofs_and_moves_once(self):
        loop = ElectronGreetingLoop.__new__(ElectronGreetingLoop)
        class Parked:
            def renderer_parked(self, hwnd):
                return True
        loop.boss = NS(backend=Parked(), bound_window=self.win)
        loop._emit_log = loop._emit_progress = loop._interruptible_sleep = Mock()
        loop._pre_action_gate = Mock()
        loop._smart_fallback = Mock()
        for _ in range(2):
            self.assertTrue(loop._wait_parked_renderer(None))
        loop._smart_fallback.assert_not_called()
        for _ in range(3):
            loop._wait_parked_renderer(None)
        loop._pre_action_gate.assert_called_once()
        loop._smart_fallback.assert_called_once_with(self.win)
        self.assertFalse(loop._recommend_job_synced or loop._recommend_filters_synced)
        self.assertIsNone(loop._region_proof)
        loop._waiting_renderer = False
        loop._pending_close = object()
        for _ in range(4):
            loop._wait_parked_renderer(None)
        loop._smart_fallback.assert_called_once()
