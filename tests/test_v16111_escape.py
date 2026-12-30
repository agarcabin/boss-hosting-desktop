"""Win32 Escape guards, all window calls stubbed."""
from contextlib import nullcontext
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import focus_guard


class EscapeTests(unittest.TestCase):
    def setUp(self):
        self.backend = be.Win32BossBackend()
        self.api = Mock()
        self.zoomed = {41}
        self.visible = {41, 42, 43}
        self.disabled = set()
        self.ancestors = {41: 41, 42: 41, 43: 41}
        self.owners = {41: 13, 42: 13, 43: 13}
        self.classes = {41: "Chrome_WidgetWin_1", 42: be.RENDER_HOST_CLASS, 43: be.RENDER_HOST_CLASS}
        self.rects = {41: (-1920, 0, 0, 1080), 42: (-1920, 50, 0, 1070), 43: (-1300, 100, -10, 920)}

        def get_owner(hwnd, pid):
            pid._obj.value = self.owners[hwnd]
            return 9

        def get_rect(hwnd, ptr):
            r = ptr._obj
            r.left, r.top, r.right, r.bottom = self.rects[hwnd]
            return True

        def get_class(hwnd, buf, _size):
            buf.value = self.classes[hwnd]
            return len(buf.value)

        self.api.GetWindowThreadProcessId.side_effect = get_owner
        self.api.GetClassNameW.side_effect = get_class
        self.api.GetAncestor.side_effect = lambda h, kind: self.ancestors[h]
        self.api.GetWindowRect.side_effect = get_rect
        self.api.IsWindowVisible.side_effect = self.visible.__contains__
        self.api.IsZoomed.side_effect = self.zoomed.__contains__
        self.api.IsWindowEnabled.side_effect = lambda h: h not in self.disabled
        self.api.IsIconic.return_value = False
        self.api.IsHungAppWindow.return_value = False
        self.api.PostMessageW.return_value = True
        self.backend._enum_direct_render_children = Mock(return_value=[42])
        self.backend._query_image = Mock(return_value="C:/synthetic/boss-zhipin.exe")
        self.ime = Mock(return_value=False)
        for p in (patch.object(be.os, "name", "nt"),
                  patch.object(be.ctypes, "WinDLL", create=True, return_value=self.api),
                  patch.object(focus_guard, "composition_visible", self.ime),
                  patch.object(focus_guard, "self_input_scope", side_effect=nullcontext)):
            p.start()
            self.addCleanup(p.stop)

    def post(self, **kwargs):
        return self.backend.send_escape_key_to_renderer(41, **kwargs)

    def tearDown(self):
        self.api.ShowWindow.assert_not_called()
        self.api.SetWindowPos.assert_not_called()
        self.api.SetForegroundWindow.assert_not_called()

    def test_one_verified_child_all_modes_never_top(self):
        for all_renderers in (False, True):
            for ignore in (False, True):
                self.api.PostMessageW.reset_mock()
                self.assertTrue(self.post(all_renderers=all_renderers, ignore_composition=ignore))
                self.assertEqual([x.args[:3] for x in self.api.PostMessageW.call_args_list],
                                 [(42, 0x0100, 0x1B), (42, 0x0101, 0x1B)])
                self.assertEqual(self.backend.last_escape_trace(), "esc:queued:z1>1:rect_changed=0")

    def test_no_child_top_self_multiple_and_reparented_all_fail_closed(self):
        for choices in ([], [41], [42, 43], [42] * 64):
            self.backend._enum_direct_render_children.return_value = choices
            self.assertFalse(self.post(all_renderers=True))
        self.backend._enum_direct_render_children.return_value = [42]
        self.ancestors[42] = 9
        self.assertFalse(self.post())
        self.api.PostMessageW.assert_not_called()

    def test_hidden_child_skipped_when_only_one_live_renderer(self):
        self.visible.remove(43)
        self.backend._enum_direct_render_children.return_value = [43, 42]
        self.assertTrue(self.post(all_renderers=True))
        self.assertEqual([x.args[0] for x in self.api.PostMessageW.call_args_list], [42, 42])

    def test_root_or_child_ineligible(self):
        for hwnd in (41, 42):
            self.visible.remove(hwnd)
            self.assertFalse(self.post())
            self.visible.add(hwnd)
            self.disabled.add(hwnd)
            self.assertFalse(self.post())
            self.disabled.clear()
            with patch.dict(self.classes, {hwnd: "OtherClass"}):
                self.assertFalse(self.post())
            with patch.dict(self.rects, {hwnd: (0, 0, 0, 1)}):
                self.assertFalse(self.post())
        self.rects[42] = (0, 0, 960, 740)
        self.assertFalse(self.post())
        self.api.PostMessageW.assert_not_called()

    def test_hung_minimized_wrong_process_and_child_pid_deny(self):
        for f in (self.api.IsHungAppWindow, self.api.IsIconic):
            f.return_value = True
            self.assertFalse(self.post())
            f.return_value = False
        with patch.dict(self.owners, {42: 99}):
            self.assertFalse(self.post())
        for exe in ("", "C:/bad/boss-zhipin-daemon.exe", "C:/other.exe"):
            self.backend._query_image.return_value = exe
            self.assertFalse(self.post())
        self.api.PostMessageW.assert_not_called()

    def test_renderer_remounted_or_multiple_mid_check(self):
        for next_view in ([43], [], [42, 43]):
            self.backend._enum_direct_render_children.side_effect = [[42], next_view]
            self.assertFalse(self.post())
            self.assertEqual(self.backend.last_escape_trace(), "esc:target_changed")
        self.api.PostMessageW.assert_not_called()

    def test_ime_race_and_guarded_background(self):
        self.ime.side_effect = [False, True]
        self.assertFalse(self.post())
        self.api.PostMessageW.assert_not_called()
        self.ime.reset_mock()
        self.assertTrue(self.post(ignore_composition=True))
        self.ime.assert_not_called()

    def test_window_changed_before_dispatch(self):
        def move(_kernel, _pid):
            self.zoomed.clear()
            return "boss-zhipin.exe"
        self.backend._query_image.side_effect = move
        self.assertFalse(self.post())
        self.api.PostMessageW.assert_not_called()

    def test_window_changed_after_dispatch_observation_only(self):
        def move(*args):
            self.zoomed.clear()
            self.rects[41] = (-1700, 30, -200, 850)
            return True
        self.api.PostMessageW.side_effect = move
        with self.assertLogs(be.__name__, "WARNING") as logs:
            self.assertTrue(self.post())
        self.assertIn("z1>0:rect_changed=1", logs.output[0])
        self.assertEqual(self.api.PostMessageW.call_count, 2)

    def test_partial_delivery_never_retries_never_changes_target(self):
        self.api.PostMessageW.side_effect = [True, False]
        self.assertTrue(self.post())
        self.assertIn("esc:partial", self.backend.last_escape_trace())
        self.assertEqual(self.api.PostMessageW.call_count, 2)
        self.api.PostMessageW.side_effect = [False]
        self.assertFalse(self.post())
        self.assertEqual(self.api.PostMessageW.call_count, 3)

    def test_native_probe_exception_fails_closed(self):
        self.api.GetWindowRect.side_effect = OSError("synthetic")
        self.assertFalse(self.post())
        self.api.PostMessageW.assert_not_called()
        self.assertEqual(self.backend.last_escape_trace(), "esc:blocked:OSError")


if __name__ == "__main__":
    unittest.main()
