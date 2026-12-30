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

    def test_mask_reapplied_after_external_change_and_released_on_secondary(self):
        w = window()
        self.button.sync(w, active=True, allow_primary=True)
        self.tabs.is_concealed.return_value = False
        self.button.sync(w, active=True, allow_primary=True)
        self.assertEqual(self.tabs.conceal.call_count, 2)
        w.is_on_primary_monitor = False
        self.button.sync(w, active=True)
        self.tabs.reveal.assert_called_once_with((10, 12))
        self.assertIsNone(self.button.concealed)

    def test_native_mask_rejects_other_layers_and_rolls_back_alpha_failure(self):
        tabs = WindowsTabs.__new__(WindowsTabs)
        tabs.matches = Mock(return_value=True)
        api = tabs.user = Mock()
        target = (10, 12)
        api.IsIconic.return_value = False
        api.GetWindowLongW.return_value = tabs._layered
        api.GetPropW.return_value = None
        with self.assertRaisesRegex(RuntimeError, 'existing_layer'):
            tabs.conceal(target)
        api.SetPropW.assert_not_called()
        def set_style(hwnd, index, style):
            api.GetWindowLongW.return_value = style
        def set_marker(hwnd, key, value):
            api.GetPropW.return_value = value
            return True
        api.SetPropW.side_effect = set_marker
        api.SetWindowLongW.side_effect = set_style
        api.GetWindowLongW.return_value = 0x120
        api.SetLayeredWindowAttributes.return_value = False
        with self.assertRaisesRegex(RuntimeError, 'alpha_failed'):
            tabs.conceal(target)
        self.assertEqual(api.GetWindowLongW.return_value, 0x120)
        api.RemovePropW.assert_called_once_with(10, tabs._marker)

    def test_restore_interrupted_secondary_button_without_alpha_layer(self):
        tabs = WindowsTabs.__new__(WindowsTabs)
        tabs.user = Mock()
        tabs.reveal, tabs.change = Mock(), Mock()
        tabs.user.GetPropW.side_effect = lambda hwnd, key: int(key == tabs._button_marker)
        tabs.recover_interrupted((10, 12))
        tabs.reveal.assert_not_called()
        tabs.change.assert_called_once_with(10, visible=True)
        tabs.user.GetPropW.side_effect = lambda *a: 0
        tabs.recover_interrupted((11, 13))
        tabs.change.assert_called_once()

    def test_recover_orphan_only_removes_our_bits(self):
        tabs = WindowsTabs.__new__(WindowsTabs)
        tabs.matches = Mock(return_value=True)
        tabs.change = Mock()
        api = tabs.user = Mock()
        api.GetPropW.return_value = tabs._mask & ~0x20
        api.GetWindowLongW.side_effect = [tabs._mask | 0x100, 0x120]
        tabs.recover_interrupted((10, 12))
        api.SetWindowLongW.assert_called_once_with(10, -20, 0x120)
        tabs.change.assert_called_once_with(10, visible=True)

    def test_explicit_primary_request_and_restore_without_an_active_run(self):
        self.state[0] = False
        self.tabs.context.side_effect = lambda hwnd, allow_primary=False: (1, 2, True) if allow_primary else None
        self.task._thread = Mock()
        def apply():
            self.task._sync(self.button)
        with patch.object(self.task, "refresh", side_effect=apply):
            self.assertTrue(self.task.set_background(self.state[2]))
            self.assertTrue(self.task.background)
            self.sync()
            self.assertTrue(self.task.set_background(None))
            self.assertFalse(self.task.background)
        self.assertEqual(self.tabs.change.call_args_list,
                         [call(10, visible=False), call(10, visible=True)])

    def test_primary_hiding_expires_on_stop_alert_or_new_binding(self):
        self.task._thread = Mock()
        self.tabs.context.side_effect = lambda hwnd, allow_primary=False: (1, 2, True) if allow_primary else None
        for reason in ("stop", "alert", "pid", "missing", "exit"):
            with self.subTest(reason=reason):
                self.state[:] = [False, False, window()]
                self.tabs.change.reset_mock()
                with patch.object(self.task, "refresh", side_effect=self.sync):
                    self.assertTrue(self.task.set_background(self.state[2]))
                self.state[0] = True
                self.sync()
                if reason == "stop":
                    self.state[0] = False
                elif reason == "alert":
                    self.state[1] = True
                elif reason == "pid":
                    self.state[2] = window()
                    self.state[2].pid = 28
                elif reason == "missing":
                    self.state[2] = None
                else:
                    self.task.release()
                self.sync()
                self.assertFalse(self.task.background)
                self.assertEqual(self.tabs.change.call_args_list,
                                 [call(10, visible=False), call(10, visible=True)])

    def test_timeout_does_not_apply_late_hide(self):
        self.task._thread = Mock()
        self.state[0] = False
        self.assertFalse(self.task.set_background(self.state[2], timeout=0))
        self.sync()
        self.assertFalse(self.task.background)
        self.tabs.change.assert_not_called()

    def test_sidebar_background_uses_bound_window_without_switching_monitors(self):
        with tempfile.TemporaryDirectory() as root:
            srv = _make_server(Path(root))
            win = window()
            win.is_visible, win.is_iconic = True, False
            srv.boss = Mock(bound_window=win)
            task = srv._taskbar
            task._thread = Mock()
            with patch.object(task, "refresh", side_effect=lambda: task._sync(self.button)):
                result = srv._rpc_run_switch_display({"target": "background", "hwnd": 99})
                self.assertTrue(result["ok"])
                self.assertTrue(result["background_hidden"])
                self.assertFalse(result["on_secondary_display"])
                self.tabs.change.assert_called_once_with(10, visible=False)
                result = srv._rpc_run_switch_display({"target": "show_taskbar"})
                self.assertTrue(result["ok"])
                self.assertFalse(result["background_hidden"])
                self.tabs.change.assert_called_with(10, visible=True)
                win.is_iconic = True
                self.assertFalse(srv._rpc_run_switch_display({"target": "background"})["ok"])
                srv.boss.switch_display.assert_not_called()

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
            self.assertEqual(tabs.context(10, allow_primary=True), (99, 23, True))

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

