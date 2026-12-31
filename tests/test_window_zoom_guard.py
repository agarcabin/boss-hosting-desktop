"""Synthetic window and heartbeat checks. No WinDLL, desktop, UIA or live server."""
from contextlib import contextmanager
from dataclasses import replace
from threading import Event, Lock
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

from adapters.boss_electron import WindowInfo
from hosting_sidecar.server import SidecarServer
from hosting_sidecar.window_zoom import Frame, HostingZoomGuard, NativeZoom


def window():
    return WindowInfo(42, 777, "Chrome_WidgetWin_0", "BOSS直聘", True, 900, 630,
                      rect=(2572, 16, 3472, 646), monitor_work=(2560, 0, 3840, 672),
                      is_on_primary_monitor=False, dpi=96)


def frame(win):
    return Frame(win.hwnd, win.pid, False, win.rect, 5, win.dpi)


class ZoomHeartbeatTests(unittest.TestCase):
    def setUp(self):
        win = window()
        self.boss = NS(bound_window=win, bound_state="workbench_ready")
        self.frame = frame(win)
        self.clock = Mock(return_value=0.)
        self.native = NS(sample=Mock(return_value=self.frame), restore=Mock(return_value="requested"))
        self.log = Mock()
        self.guard = HostingZoomGuard(self.log, native=self.native, clock=self.clock)
        self.server = NS(
            boss=self.boss, _window_zoom=self.guard, log=self.log, _boss_ui_lock=Lock(),
            _display_generation=1, _display_moves=0, _display_recovering=False,
            _terminating=Event(), _exit_cleaned_up=False, _stopping_run_ids=set(),
            _render_restarting=Event(), is_self_check_running=Mock(return_value=False),
            anomaly_monitor=NS(active_alert=None), _taskbar_preparing=False,
            _loop_starting=False, _active_loop_config=NS(dry_run=False),
            _current_hosting_runtime_state=Mock(return_value=("running", "reply_only")),
        )

    def tick(self, now, phase="reply_only"):
        self.clock.return_value = now
        SidecarServer._check_window_zoom(self.server, phase)
        self.assertFalse(getattr(self.server, "_zoom_error", False))

    def test_idle_and_suspended_or_unverified_windows_never_reach_native(self):
        for phase in ("idle", "paused", "alert", "waiting", None):
            self.tick(0, phase)
        self.boss.bound_state = "login_page"
        self.tick(10)
        self.boss.bound_state = "workbench_ready"
        win = self.boss.bound_window
        for changes in (dict(is_iconic=True), dict(is_visible=False), dict(width=230), dict(exe="other.exe")):
            self.boss.bound_window = replace(win, **changes)
            self.tick(20)
        self.native.sample.assert_not_called()
        self.native.restore.assert_not_called()

    def test_self_check_observes_only_start_requires_active_preparation(self):
        self.server._taskbar_preparing = True
        self.server.is_self_check_running.return_value = True
        self.tick(0, "start")
        self.tick(2)
        self.assertTrue(any("phase=self_check" in c.args[2] for c in self.log.call_args_list))
        self.server.is_self_check_running.return_value = False
        self.server._taskbar_preparing = False
        self.tick(3, "start")
        self.native.restore.assert_not_called()
        self.server._taskbar_preparing = True
        self.native.sample.side_effect = [self.frame, replace(self.frame, zoomed=True)]
        self.tick(4, "start")
        self.native.restore.assert_called_once()
        self.assertIn("confirmed=True", self.log.call_args.args[2])

    def test_shrink_requires_stable_geometry_phase_and_display_generation(self):
        self.native.sample.return_value = replace(self.frame, zoomed=True)
        self.tick(0)
        self.tick(3)
        self.native.sample.return_value = self.frame
        self.tick(4)
        self.tick(4.5)
        self.native.sample.return_value = replace(self.frame, rect=(2572, 16, 3490, 646))
        self.tick(4.8)
        self.server._display_generation += 1
        self.tick(5.6)
        self.server._current_hosting_runtime_state.return_value = ("running", "combined")
        self.tick(6.4, "combined")
        self.tick(6.9, "combined")
        self.native.restore.assert_not_called()
        self.tick(7.2, "combined")
        self.native.restore.assert_called_once()
        self.assertIn("confirmed=False", self.log.call_args.args[2])

    def test_unconfirmed_requests_are_limited_and_never_claim_cross_monitor_success(self):
        self.native.restore.return_value = "unconfirmed"
        self.server._taskbar_preparing = True
        after = replace(self.frame, zoomed=True, monitor=9)
        self.native.sample.side_effect = [self.frame, after]
        self.tick(0, "start")
        self.assertIn("confirmed=False", self.log.call_args.args[2])
        self.native.sample.side_effect = None
        for at in (1, 3, 4, 5, 8, 12, 20, 59):
            self.tick(at, "start")
        self.assertEqual(self.native.restore.call_count, 3)
        self.tick(61, "start")
        self.assertEqual(self.native.restore.call_count, 4)

    def test_state_changes_before_native_commit_revoke_permission(self):
        self.tick(0)
        self.tick(1)
        self.native.restore.assert_called_once()
        permitted = self.native.restore.call_args.args[2]
        self.assertTrue(permitted())
        for obj, name, value in (
            (self.server, "_display_generation", 2), (self.server, "_display_moves", 1),
            (self.server, "_display_recovering", True), (self.server, "_exit_cleaned_up", True),
            (self.server, "_stopping_run_ids", {"fixture"}), (self.server, "_loop_starting", True),
            (self.server._active_loop_config, "dry_run", True),
            (self.server.anomaly_monitor, "active_alert", object()),
            (self.server.is_self_check_running, "return_value", True),
            (self.server._current_hosting_runtime_state, "return_value", ("paused", "reply_only")),
            (self.server._current_hosting_runtime_state, "return_value", ("running", "greeting_only")),
            (self.boss, "bound_state", "login_page"),
            (self.boss, "bound_window", replace(self.boss.bound_window, hwnd=43)),
            (self.boss, "bound_window", replace(self.boss.bound_window, pid=888)),
        ):
            with self.subTest(name=name):
                old = getattr(obj, name)
                setattr(obj, name, value)
                self.assertFalse(permitted())
                setattr(obj, name, old)
        for event in (self.server._terminating, self.server._render_restarting):
            event.set()
            self.assertFalse(permitted())
            event.clear()

    def test_busy_ui_is_skipped_and_sample_errors_release_lock_without_log_flood(self):
        lock = self.server._boss_ui_lock
        self.server._boss_ui_lock = Mock()
        self.server._boss_ui_lock.acquire.return_value = False
        self.tick(0)
        self.server._boss_ui_lock.acquire.assert_called_once_with(blocking=False)
        self.server._boss_ui_lock.release.assert_not_called()
        self.native.sample.assert_not_called()
        self.server._boss_ui_lock = lock
        self.native.sample.side_effect = OSError("fixture")
        for _ in range(2):
            SidecarServer._check_window_zoom(self.server, "reply_only")
            self.assertFalse(lock.locked())
        self.log.assert_called_once_with("warn", "window_zoom", "check_failed=OSError")
        self.native.sample.side_effect = None
        self.tick(1)
        self.native.restore.assert_not_called()


class NativeZoomTests(unittest.TestCase):
    def setUp(self):
        self.win = window()
        self.expected = frame(self.win)
        self.guarded = False
        self.windows = [self.win]
        self.boss = NS(backend=NS(_display_owner_pid=lambda api, hwnd: self.win.pid,
                                  list_top_windows=lambda pids: self.windows,
                                  noactivate_window_scope=self.noactivate))
        # Never construct NativeZoom: its normal constructor loads user32.
        self.native = NativeZoom.__new__(NativeZoom)
        self.api = self.native.api = NS(
            GetWindowThreadProcessId=Mock(side_effect=self.owner), IsWindowVisible=lambda h: True,
            IsIconic=lambda h: False, GetAncestor=lambda h, flags: 42, IsWindowEnabled=lambda h: True,
            GetWindowRect=self.rect, MonitorFromWindow=lambda h, flags: 5, IsZoomed=lambda h: False,
            GetDpiForWindow=lambda h: 96, GetGUIThreadInfo=lambda tid, out: True,
            IsWindowArranged=lambda h: False, IsHungAppWindow=lambda h: False,
            GetWindowLongW=lambda h, index: 0x10000 if index == -16 else (0x08000000 if self.guarded else 0),
            SendMessageTimeoutW=Mock(side_effect=self.send),
        )

    def owner(self, h, pid):
        if pid is not None:
            pid._obj.value = 777
        return 18

    def rect(self, h, out):
        rect = out._obj
        rect.left, rect.top, rect.right, rect.bottom = self.win.rect
        return True

    @contextmanager
    def noactivate(self, hwnd, *, user32):
        self.assertEqual(hwnd, 42)
        self.assertIs(user32, self.api)
        self.guarded = True
        try:
            yield
        finally:
            self.guarded = False

    def send(self, h, message, action, arg, flags, timeout, result):
        self.assertTrue(self.guarded)
        self.assertEqual((h.value, message, action, arg), (42, 0x0112, 0xF030, 0))
        self.assertGreater(timeout, 0)
        self.assertLess(timeout, 500)
        return True

    def restore(self, allowed=True):
        return self.native.restore(self.boss, self.expected, lambda: allowed)

    def test_requests_only_sc_maximize_inside_nonactivating_scope(self):
        self.assertEqual(self.native.sample(self.win), self.expected)
        self.assertEqual(self.restore(), "requested")
        self.api.SendMessageTimeoutW.assert_called_once()
        self.assertFalse(self.guarded)

    def test_failed_noactivate_or_active_drag_never_sends_a_command(self):
        def dragging(thread, info):
            info._obj.move_size = 42
            return True

        self.api.GetGUIThreadInfo = dragging
        self.assertEqual(self.restore(), "interactive")
        self.api.GetGUIThreadInfo = lambda thread, info: True
        self.api.GetWindowLongW = lambda h, index: 0x10000 if index == -16 else 0
        self.assertEqual(self.restore(), "changed")
        self.api.SendMessageTimeoutW.assert_not_called()
        self.assertFalse(self.guarded)

    def test_timeout_exits_scope_without_attempting_a_second_command(self):
        self.api.SendMessageTimeoutW.side_effect = None
        self.api.SendMessageTimeoutW.return_value = 0
        self.assertEqual(self.restore(), "unconfirmed")
        self.api.SendMessageTimeoutW.assert_called_once()
        self.assertFalse(self.guarded)

    def test_interaction_ambiguous_target_or_changed_frame_prevent_request(self):
        self.api.IsWindowArranged = lambda h: True
        self.assertEqual(self.restore(), "interactive")
        self.api.IsWindowArranged = lambda h: False
        self.windows.append(replace(self.win, hwnd=43))
        self.assertEqual(self.restore(), "ambiguous")
        self.windows.pop()
        self.assertEqual(self.restore(False), "changed")
        self.api.GetDpiForWindow = lambda h: 168
        self.assertEqual(self.restore(), "changed")
        self.api.GetWindowLongW = lambda h, index: 0
        self.assertEqual(self.restore(), "unavailable")
        self.boss.backend._display_owner_pid = lambda api, hwnd: 0
        self.assertEqual(self.restore(), "changed")
        self.api.SendMessageTimeoutW.assert_not_called()
        self.assertFalse(self.guarded)

    def test_wrong_owner_hidden_minimized_or_detached_window_is_not_sampled(self):
        self.assertIsNone(self.native.sample(replace(self.win, pid=888)))
        for field, output in (("IsWindowVisible", False), ("IsIconic", True), ("GetAncestor", 43),
                              ("IsWindowEnabled", False), ("MonitorFromWindow", 0)):
            with self.subTest(field=field):
                original = getattr(self.api, field)
                setattr(self.api, field, lambda *args: output)
                self.assertIsNone(self.native.sample(self.win))
                setattr(self.api, field, original)
        self.api.SendMessageTimeoutW.assert_not_called()
