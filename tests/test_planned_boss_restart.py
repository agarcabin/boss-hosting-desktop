"""Offline BOSS self-check, including background monitor passes between process changes."""
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import anomaly_monitor as am
import boss_startup
from hosting_sidecar.server import SidecarServer


def workbench(pid, hwnd):
    return dict(state="workbench_ready", window={"pid": pid, "hwnd": hwnd},
                documents=[{}], document_layers={"layer1_client_host": {"is_offscreen": False}})


class PlannedRestartTests(unittest.TestCase):
    def setUp(self):
        s = self.server = SidecarServer.__new__(SidecarServer)
        s._lock = threading.RLock()
        s._hosting_transition = threading.RLock()
        s._boss_ui_lock = threading.Lock()
        s._presence_stop = Mock()
        s._presence_stop.is_set.return_value = False
        s._monthly_cancel = threading.Event()
        s._render_restarting = threading.Event()
        s._self_check_in_progress = 0
        s._check_overlay_active = False
        s._render_startup_status = ""
        s._render_startup_pending = s._use_job_worker = s._auto_run_loop = True
        s._pending_render_exit = s._render_launch_path = s._active_run_id = None
        s._reply_only_hosting_active = s._exit_cleaned_up = False
        s._terminating = threading.Event()
        s._desktop_connections = {object()}
        s._taskbar = Mock()
        s.auto_reply_controller = Mock()
        s.auto_reply_controller.is_standalone_active_or_stopping.return_value = False
        s.followup_controller = Mock()
        s.followup_controller.is_running.return_value = False
        s.has_active_loop = Mock(return_value=False)
        s._resolve_boss_window_rect = Mock(return_value=None)
        s._self_check_timing_stats = s._fetch_jobs_timing_stats = lambda: {"sample_count": 0}
        s.provider = Mock()
        s.provider.get_settings.return_value = {}
        s.emit_event = Mock(return_value=1)
        s.log = Mock()
        s.boss = Mock()
        s.boss.backend.list_boss_processes.return_value = []
        self.path = Path("boss-zhipin.exe")
        self.alerts = []
        self.signals = Mock()
        self.signals.collect.return_value = am.BossSignalSnapshot()
        s.anomaly_monitor = am.AnomalyMonitor(
            collector=self.signals, is_hosting_active=lambda: False,
            is_window_lost_check_enabled=s._monitor_window_lost_enabled,
            on_alert=self.alerts.append)
        s.anomaly_monitor.inspect_once()
        self.elapsed = 0
        self.enterContext(patch("hosting_sidecar.server.time.monotonic", lambda: self.elapsed))
        s._presence_stop.wait.side_effect = self.advance

    def sample(self, state, **extra):
        self.signals.collect.return_value = am.BossSignalSnapshot(boss_state=state, **extra)
        return self.server.anomaly_monitor.inspect_once()

    def advance(self, seconds):
        self.elapsed += seconds
        if self.server._render_restarting.is_set():
            self.sample("tray_hidden")

    def launch(self, adapter, allowed, inform, stop, relaunch, remember, *, force):
        self.assertTrue(force)
        self.assertTrue(allowed())
        self.assertTrue(self.server._monitor_window_lost_enabled())
        remember((13, 1, 2, self.path))
        self.assertTrue(self.server.is_window_lost_check_enabled())
        self.assertFalse(self.sample("not_running").anomaly_detected)
        return "launched" if relaunch(self.path) else "launch_failed"

    def test_old_window_gone_then_retry_transient_shell_and_stable_new_process(self):
        s = self.server
        s._update_self_check_step = Mock()
        s.boss.detect_state.side_effect = [workbench(13, 2), *([{"state": "not_running"}] * 13),
            workbench(17, 3), {"state": "tray_hidden"}, *([workbench(18, 4)] * 3)]
        with patch.object(boss_startup, "ensure_rendering", side_effect=self.launch), \
                patch.object(boss_startup, "_inspect", side_effect=[OSError(), ("ready", None)]) as inspect:
            self.assertTrue(s._wait_startup_workbench())
        self.assertEqual(inspect.call_args_list, [call(s.boss, pid=18)] * 2)
        self.assertEqual(s.emit_event.call_args_list.count(
            call("event.boss_render_relaunch", {"path": str(self.path)})), 2)
        self.assertEqual(s.emit_event.call_args_list[-1],
                         call("event.boss_workbench_ready", {"pid": 18, "hwnd": 4}))
        self.assertEqual(s._render_startup_status, "restarted")
        self.assertFalse(s._render_restarting.is_set())
        self.assertEqual(self.alerts, [])
        self.assertEqual(self.sample("tray_hidden").alert.code, am.AnomalyCode.WINDOW_LOST)

    def test_failed_launch_restores_actual_window_loss_monitoring(self):
        s = self.server
        s.boss.detect_state.side_effect = [workbench(13, 2)] + [{"state": "not_running"}] * 30
        with patch.object(boss_startup, "ensure_rendering", side_effect=self.launch):
            report = s._rpc_system_self_check(dict(startup=True, check_updates=False))
        self.assertFalse(report["ok"])
        self.assertEqual(report["items"][0]["action"], "wake_boss")
        self.assertEqual(self.alerts, [])
        self.assertFalse(s._render_restarting.is_set())
        self.assertEqual(self.sample("not_running").alert.code, am.AnomalyCode.WINDOW_LOST)

    def test_missing_switches_after_restart_do_not_pass_self_check(self):
        s = self.server
        s.boss.detect_state.side_effect = [workbench(13, 2), workbench(14, 3), workbench(14, 3)]
        with patch.object(boss_startup, "ensure_rendering", side_effect=self.launch), \
                patch.object(boss_startup, "_inspect", return_value=("missing", None)):
            report = s._rpc_system_self_check(dict(startup=True, check_updates=False))
        self.assertFalse(report["ok"])
        self.assertIn("未能确认全部后台渲染参数", report["items"][0]["detail"])
        self.assertFalse(s._render_restarting.is_set())
        s.boss.self_check.assert_not_called()

    def test_login_verification_and_live_run_are_not_silenced(self):
        s = self.server
        s._render_restarting.set()
        s._active_run_id = "active"
        self.assertTrue(s._monitor_window_lost_enabled())
        s._active_run_id = None
        # The state alone can also mean an unreadable window. Simulate the
        # visible login document that confirms an actual expired session.
        login = self.sample("login_page", login_document_urls=["file:///fixture/index.html#/login"])
        self.assertEqual(login.alert.code, am.AnomalyCode.LOGIN_EXPIRED)
        self.assertEqual(self.sample("tray_hidden", popup_windows=[{"title": "安全验证"}]).alert.code,
                         am.AnomalyCode.HUMAN_VERIFICATION_REQUIRED)
        self.assertFalse(s._request_render_launch(self.path))
        s.emit_event.assert_not_called()

    def test_only_unique_verified_hidden_window_may_be_shown(self):
        s = self.server
        win = SimpleNamespace(pid=12, hwnd=51, is_iconic=False, is_visible=False, title="BOSS直聘")
        s.boss.find_recoverable_boss_windows.return_value = [win]
        api = Mock()
        api.GetWindowThreadProcessId.side_effect = lambda hwnd, pid: setattr(pid._obj, "value", 12)
        def restore():
            return boss_startup.restore_render_window(s.boss, self.path, s._can_restart_for_rendering)
        with patch.object(boss_startup.ctypes, "WinDLL", return_value=api, create=True), \
                patch("adapters.boss_electron._process_birth", return_value=24) as born, \
                patch.object(boss_startup, "_inspect", return_value=("ready", (12, 24, self.path))) as inspect:
            self.assertTrue(restore())
            born.return_value = 25
            self.assertFalse(restore())
            born.return_value = 24
            inspect.return_value = ("ready", (12, 24, Path("other") / self.path))
            self.assertFalse(restore())
            inspect.return_value = ("missing", (12, 24, self.path))
            self.assertFalse(restore())
            s.boss.find_recoverable_boss_windows.return_value = [win, win]
            self.assertFalse(restore())
        api.ShowWindowAsync.assert_called_once_with(51, 5)
        s.boss.backend.launch_exe.assert_not_called()
