"""Offline button lifecycle tests. No COM, BOSS actions or display switches."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from boss_taskbar import TaskbarButton, HostingTaskbar, WindowsTabs
from test_beta16_schedule_reminders_resume import _make_server


def window(hwnd=10):
    return SimpleNamespace(hwnd=hwnd, pid=12, class_name="Chrome_WidgetWin_1",
                           exe="boss-zhipin.exe")


class TaskbarTests(unittest.TestCase):
    def setUp(self):
        self.tabs = Mock()
        self.tabs.matches.return_value = True
        self.tabs.context.return_value = (1, 2, True)
        self.button = TaskbarButton(self.tabs)
        self.state = [True, False, window()]
        self.task = HostingTaskbar(lambda: tuple(self.state), Mock())

    def sync(self):
        self.task._sync(self.button)

    def test_primary_start_failed_switch_and_manual_moves(self):
        self.tabs.context.return_value = None
        for _ in range(3):
            self.task.refresh()
            self.sync()
        self.tabs.change.assert_not_called()
        # No switch event is needed to follow a drag or a display removal.
        for monitor in (2, 2, None, None, 3, None):
            self.tabs.context.return_value = (1, monitor, True) if monitor else None
            self.sync()
        self.assertEqual(self.tabs.change.call_args_list, [
            call(10, visible=False), call(10, visible=True),
            call(10, visible=False), call(10, visible=True)])

    def test_lost_binding_while_returning_to_primary(self):
        self.sync()
        self.state[2] = None
        self.tabs.context.return_value = None
        self.sync()
        self.sync()
        self.assertEqual(self.tabs.change.call_args_list,
                         [call(10, visible=False), call(10, visible=True)])

    def test_native_monitor_flags_and_lookup_failures(self):
        import ctypes
        from boss_taskbar import _MonitorInfo
        tabs = WindowsTabs.__new__(WindowsTabs)
        user = tabs.user = Mock()
        user.FindWindowW.return_value = 99
        user.IsWindowVisible.return_value = True
        user.MonitorFromWindow.return_value = None
        self.assertIsNone(tabs.context(10))
        user.MonitorFromWindow.assert_called_once_with(10, 0)
        user.GetMonitorInfoW.assert_not_called()
        user.MonitorFromWindow.return_value = 23
        user.GetMonitorInfoW.return_value = False
        self.assertIsNone(tabs.context(10))

        def read_info(monitor, pointer):
            self.assertEqual(monitor, 23)
            info = ctypes.cast(pointer, ctypes.POINTER(_MonitorInfo)).contents
            self.assertEqual(info.cbSize, ctypes.sizeof(_MonitorInfo))
            info.dwFlags = flags
            return True

        user.GetMonitorInfoW.side_effect = read_info
        for flags, expected in [(1, None), (0, (99, 23, True)), (1, None)]:
            self.assertEqual(tabs.context(10), expected)

    def test_primary_during_preparation_and_all_hosting_modes(self):
        with tempfile.TemporaryDirectory() as root:
            srv = _make_server(Path(root))
            srv.boss = Mock(bound_window=window())
            self.tabs.context.return_value = None
            srv._display_side = "secondary"  # stale requested side
            for preparing, run, reply, followup in [
                    (True, None, False, False), (False, "run", False, False),
                    (False, None, True, False), (False, None, False, True)]:
                srv._taskbar_preparing = preparing
                srv._loop_run_id = run
                srv.auto_reply_controller = Mock()
                srv.auto_reply_controller.is_standalone_active_or_stopping.return_value = reply
                srv.followup_controller = Mock()
                srv.followup_controller.is_running.return_value = followup
                srv._taskbar._sync(self.button)
            self.tabs.change.assert_not_called()

    def test_only_transitions_write_buttons(self):
        self.state[0] = False
        self.sync()
        self.tabs.change.assert_not_called()
        self.state[0] = True
        for _ in range(5):
            self.sync()
        self.tabs.change.assert_called_once_with(10, visible=False)
        self.state[0] = False
        self.sync()
        self.sync()
        self.assertEqual(self.tabs.change.call_args_list,
                         [call(10, visible=False), call(10, visible=True)])

    def test_alert_and_manual_recall(self):
        self.sync()
        self.state[1] = True
        self.sync()
        self.tabs.context.return_value = None
        self.state[1] = False
        self.sync()
        self.assertIsNone(self.button.hidden)
        self.tabs.context.return_value = (1, 2, True)
        self.sync()
        self.assertEqual(self.button.hidden, (10, 12))
        self.tabs.context.return_value = None
        self.sync()
        self.state[0] = False
        self.sync()
        self.state[0] = True
        self.sync()
        self.tabs.change.assert_called_with(10, visible=True)

    def test_alert_without_recall_can_resume(self):
        self.sync()
        self.state[1] = True
        self.sync()
        self.state[1] = False
        self.sync()
        self.assertEqual(self.tabs.change.call_args_list, [
            call(10, visible=False), call(10, visible=True), call(10, visible=False)])

    def test_lost_binding_and_replacement(self):
        self.sync()
        self.state[2] = None
        self.sync()
        self.state[2] = window(20)
        self.sync()
        self.assertEqual(self.tabs.change.call_args_list, [
            call(10, visible=False), call(10, visible=True), call(20, visible=False)])

    def test_reused_handle_is_never_restored(self):
        self.sync()
        self.tabs.matches.return_value = False
        self.state[0] = False
        self.sync()
        self.tabs.change.assert_called_once_with(10, visible=False)

    def test_ignore_other_exes_popups_and_unowned_handles(self):
        self.state[2].exe = "other.exe"
        self.sync()
        self.state[2] = window()
        self.state[2].class_name = "#32770"
        self.sync()
        self.state[2] = window()
        self.tabs.matches.return_value = False
        self.sync()
        self.tabs.change.assert_not_called()

    def test_shell_or_display_recreated(self):
        self.sync()
        for context in [(2, 2, True), (2, 3, True), (2, 3, False), (2, 3, True)]:
            self.tabs.context.return_value = context
            self.sync()
        self.assertEqual(self.tabs.change.call_args_list, [call(10, visible=False)] * 4)

    def test_retry_failure_without_forgetting_ownership(self):
        self.tabs.change.side_effect = [OSError(), None, OSError(), None]
        with self.assertRaises(OSError):
            self.sync()
        self.assertIsNone(self.button.hidden)
        self.sync()
        self.state[0] = False
        with self.assertRaises(OSError):
            self.sync()
        self.assertIsNotNone(self.button.hidden)
        self.sync()
        self.assertIsNone(self.button.hidden)

    def test_worker_close_restores_and_releases(self):
        def finish_on_hide(hwnd, visible):
            if not visible:
                self.task.close()
        self.tabs.change.side_effect = finish_on_hide
        with patch("boss_taskbar.WindowsTabs", return_value=self.tabs):
            self.task._run()
        self.assertEqual(self.tabs.change.call_args_list,
                         [call(10, visible=False), call(10, visible=True)])
        self.tabs.close.assert_called_once()

    def test_sidecar_handoff_pause_and_end(self):
        with tempfile.TemporaryDirectory() as root:
            srv = _make_server(Path(root))
            srv.boss = Mock(bound_window=window())
            reply = srv.auto_reply_controller = Mock()
            followup = srv.followup_controller = Mock()
            reply.is_standalone_active_or_stopping.return_value = False
            followup.is_running.return_value = False
            srv._taskbar._sync(self.button)
            self.tabs.change.assert_not_called()
            srv._loop_run_id = "run"
            srv._taskbar._sync(self.button)
            srv._active_run_id = None
            srv._taskbar._sync(self.button)
            srv._loop_run_id = None
            followup.is_running.return_value = True
            srv._taskbar._sync(self.button)
            followup.is_running.return_value = False
            reply.is_standalone_active_or_stopping.return_value = True
            srv._taskbar._sync(self.button)
            srv._taskbar._sync(self.button)
            self.tabs.change.assert_called_once_with(10, visible=False)
            reply.is_standalone_active_or_stopping.return_value = False
            srv._taskbar._sync(self.button)
            self.tabs.change.assert_called_with(10, visible=True)

