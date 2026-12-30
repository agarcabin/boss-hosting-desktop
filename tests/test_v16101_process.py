"""Stalled tray verification. No native windows, process actions or network."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import boss_startup as startup
from adapters import boss_electron as be


class TrayProcessTests(unittest.TestCase):
    def setUp(self):
        self.exe = Path(self.enterContext(tempfile.TemporaryDirectory())) / be.BOSS_MAIN_EXE
        self.exe.touch()
        self.guard = self.exe.parent / "resources" / "cell" / "daemon" / be.BOSS_DAEMON_EXE
        self.main = be.ProcessInfo(10, be.BOSS_MAIN_EXE, str(self.exe), 1)
        self.child = be.ProcessInfo(11, be.BOSS_MAIN_EXE, str(self.exe), 10)
        self.daemon = be.ProcessInfo(15, be.BOSS_DAEMON_EXE, str(self.guard), 12)
        self.processes = [self.child, self.main, self.daemon]
        self.births = {10: 121, 11: 122, 15: 129}
        self.enterContext(patch.object(be, "_process_birth", side_effect=self.births.get))
        self.session = self.enterContext(patch("boss_install.same_session", return_value=True))
        self.client_args = [str(self.exe), *startup.RENDER_ARGS]
        self.guard_args = [str(self.guard), "10", str(self.exe)]
        self.argv = self.enterContext(patch.object(startup, "_arguments", side_effect=lambda pid, daemon=False:
                                                   self.guard_args if daemon else self.client_args))
        self.adapter = Mock()
        self.adapter.backend.list_boss_processes.side_effect = lambda **kw: list(self.processes)
        self.windows = self.adapter.find_recoverable_boss_windows
        self.windows.return_value = []
        self.raw = self.adapter.backend.list_top_windows
        self.raw.return_value = []
        self.hidden = be.WindowInfo(55, 10, "Chrome_WidgetWin_0", "BOSS直聘", False, 1280, 720)
        self.login = be.WindowInfo(56, 10, "Chrome_WidgetWin_0", "BOSS直聘", True, 640, 800)
        self.allowed = Mock(return_value=True)
        self.stop = threading.Event()
        self.enterContext(patch.object(self.stop, "wait"))
        self.close = self.enterContext(patch.object(startup, "_close_one", side_effect=AssertionError))
        self.force = self.enterContext(patch.object(startup, "_force_one", side_effect=self.simulate_exit))
        self.remember = Mock()
        self.launch = Mock(return_value=True)
        self.instance = startup.tray_identity(self.adapter)
        self.assertEqual(self.instance, (10, 121, self.exe))
        self.argv.assert_not_called()

    def simulate_exit(self, target, *, daemon, allowed):
        if not allowed():
            return False
        self.processes.clear()
        return True

    def check(self, *, stuck=True, force=True):
        return startup.ensure_rendering(self.adapter, self.allowed, Mock(), self.stop,
                                        self.launch, self.remember, force=force,
                                        tray_stuck=stuck, tray_instance=self.instance)

    def test_windowless_ready_waits_for_wake_then_pins_both_processes(self):
        self.assertEqual(self.check(stuck=False), "ready")
        self.remember.assert_not_called()
        self.assertEqual(self.check(), "launched")
        target = (10, 121, 0, self.exe)
        self.remember.assert_called_once_with(target)
        self.assertEqual(self.force.call_args.args, (target,))
        self.assertEqual(self.force.call_args.kwargs["daemon"], (15, 129, self.guard))
        self.launch.assert_called_once_with(self.exe)
        self.assertGreaterEqual(self.windows.call_count, 3)

    def test_missing_flags_wait_without_window_and_force_on_known_hidden_window(self):
        self.client_args = [str(self.exe)]
        self.assertEqual(self.check(stuck=False), "missing")
        self.remember.assert_not_called()
        self.windows.return_value = [self.hidden]
        self.assertEqual(self.check(stuck=False), "launched")
        self.remember.assert_called_once_with((10, 121, 55, self.exe))
        self.force.assert_called_once()

    def test_ready_hidden_may_recover_after_failed_wake(self):
        self.windows.return_value = [self.hidden]
        self.assertEqual(self.check(stuck=False), "ready")
        self.force.assert_not_called()
        self.assertEqual(self.check(), "launched")
        self.remember.assert_called_once_with((10, 121, 55, self.exe))

    def test_no_consent_without_original_identity_and_force(self):
        self.assertEqual(self.check(force=False), "changed")
        self.instance = None
        self.assertEqual(self.check(), "changed")
        self.assertEqual(startup.recover_rendering(self.adapter, (10, 121, 0, self.exe),
                                                     self.allowed, self.stop, self.launch), "changed")
        self.force.assert_not_called()
        self.launch.assert_not_called()

    def test_process_changed_before_retry(self):
        self.births[10] += 1
        self.assertEqual(self.check(), "changed")
        self.births[10] -= 1
        self.client_args.append("--type=renderer")
        self.assertEqual(self.check(), "changed")
        self.client_args = ["wrong-path"]
        self.assertEqual(self.check(), "changed")
        self.session.return_value = False
        self.assertIsNone(startup.tray_identity(self.adapter))
        self.assertEqual(self.check(), "changed")
        self.session.return_value = True
        self.processes.append(be.ProcessInfo(24, be.BOSS_MAIN_EXE, str(self.exe), 2))
        self.assertIsNone(startup.tray_identity(self.adapter))
        self.assertEqual(self.check(), "changed")
        self.force.assert_not_called()

    def test_windowless_requires_watchdog_and_rejects_bad_watchdog(self):
        self.guard_args[1] = "11"
        self.assertEqual(self.check(), "daemon_unverified")
        self.processes.remove(self.daemon)
        self.assertEqual(self.check(), "daemon_unverified")
        self.force.assert_not_called()
        self.launch.assert_not_called()

    def test_login_changed_window_or_ambiguous_target_vetoes_restart(self):
        for first, later in (([], [self.login]), ([self.hidden], []),
                             ([self.hidden], [self.hidden, self.login])):
            with self.subTest(first=len(first), later=len(later)):
                self.windows.side_effect = [first, later]
                self.assertEqual(self.check(), "changed")
        self.force.assert_not_called()
        self.launch.assert_not_called()

    def test_visible_popup_on_final_pinned_check_refuses_exit(self):
        self.raw.side_effect = [[], [], [be.WindowInfo(57, 10, "Dialog", "", True, 220, 120)]]
        self.assertEqual(self.check(), "exit_denied")
        self.assertIn(self.main, self.processes)
        self.launch.assert_not_called()

    def test_cancel_or_active_hosting_blocks_attempt(self):
        self.allowed.return_value = False
        self.assertEqual(self.check(), "busy")
        self.allowed.return_value = True
        self.remember.side_effect = lambda target: self.stop.set()
        self.assertEqual(self.check(), "busy")
        self.force.assert_not_called()
        self.launch.assert_not_called()

    def test_wake_hidden_or_minimized_uses_verified_async_show_only(self):
        api = Mock()
        api.GetWindowThreadProcessId.side_effect = lambda hwnd, pid: setattr(pid._obj, "value", 10)
        api.IsWindowVisible.return_value = False
        self.windows.return_value = [self.hidden]
        with patch.object(startup.ctypes, "WinDLL", return_value=api, create=True):
            for iconic in (False, True):
                api.IsIconic.return_value = iconic
                self.assertTrue(startup.wake_tray_window(self.adapter, self.instance, self.allowed))
                api.ShowWindowAsync.assert_called_once_with(55, 9 if iconic else 5)
                api.ShowWindowAsync.reset_mock()
            api.GetWindowThreadProcessId.side_effect = lambda hwnd, pid: setattr(pid._obj, "value", 22)
            self.assertFalse(startup.wake_tray_window(self.adapter, self.instance, self.allowed))
            api.ShowWindowAsync.assert_not_called()
        self.argv.assert_not_called()
        self.adapter.backend.launch_exe.assert_not_called()

    def test_wake_requires_original_hidden_window_and_idle_host(self):
        with patch.object(startup, "_show_existing_window") as show:
            for rows in ([], [self.login], [self.hidden, self.hidden]):
                self.windows.return_value = rows
                self.assertFalse(startup.wake_tray_window(self.adapter, self.instance, self.allowed))
            self.windows.return_value = [self.hidden]
            self.assertFalse(startup.wake_tray_window(self.adapter, self.instance, lambda: False))
            self.births[10] += 1
            self.assertFalse(startup.wake_tray_window(self.adapter, self.instance, self.allowed))
            show.assert_not_called()
        self.argv.assert_not_called()
        self.adapter.backend.launch_exe.assert_not_called()
