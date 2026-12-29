"""Deterministic tests for resume close dispatch and diagnostics. No live BOSS or desktop input."""
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

import focus_guard
from adapters import boss_electron as be
from electron_greeting_loop import ElectronGreetingLoop, _LoopHalt


class ResumeCloseTests(TestCase):
    def setUp(self):
        self.fg = self.enterContext(patch.object(focus_guard, "foreground_window", return_value=41))
        self.ime = self.enterContext(patch.object(focus_guard, "composition_visible", return_value=True))
        self.backend = b = MagicMock()
        b.noactivate_window_scope.side_effect = lambda hwnd: nullcontext()
        b.click_render_point_for_element.return_value = False
        b.send_escape_key_message.return_value = False
        b.send_escape_key_to_renderer.return_value = False
        self.a = a = be.BossElectronAdapter(backend=b, sleep_fn=lambda _: None)
        a.bound_window = NS(hwnd=41, rect=(0, 0, 1000, 600), is_on_primary_monitor=False)
        a.detect_state = Mock(return_value=dict(active_module="recommend", state="workbench_ready"))
        a.detect_boss_app_error_window = Mock(return_value=None)
        a.has_resume_rejection_prompt = Mock(return_value=False)
        a.dispatch_action = a.dispatch_action_once = Mock(return_value={"ok": False})
        self.ov = be.ResumeOverlay(dialog_element=object(), dialog_automation_id="test",
            dialog_bounds=dict(x=120, y=10, width=640, height=520), close_button=object(),
            native_account_id="private_account", native_geek_id="private_candidate", resume_anchor_id="sample")
        self.live = self.ov
        a.extract_resume_overlay = a.extract_chat_resume_overlay = lambda **kw: self.live
        a.capture_region_frame = Mock(return_value={})
        a._dark_mask_point = Mock(return_value=(910, 250))
        self.loop = loop = ElectronGreetingLoop.__new__(ElectronGreetingLoop)
        loop.boss = a
        loop.config = NS(close_overlay_timeout_s=4, poll_interval_s=.1)
        loop._emit_log = Mock()
        loop._has_resume_probe = lambda: False
        loop._pre_action_gate = Mock()
        self.now = 0
        loop._monotonic = lambda: self.now
        loop._sleep = lambda s: setattr(self, "now", self.now + s)

    def test_secondary_all_routes_including_mask(self):
        def close(hwnd, x, y, *, ignore_composition):
            self.assertTrue(ignore_composition)
            self.live = None
            return True
        self.backend.click_render_point.side_effect = close
        self.assertTrue(self.loop._close_resume_overlay(self.ov))
        self.backend.click_render_point_for_element.assert_called_once_with(41, self.ov.close_button, ignore_composition=True)
        self.backend.send_escape_key_to_renderer.assert_called_once_with(41, ignore_composition=True)
        self.backend.send_escape_key_message.assert_not_called()
        self.loop._emit_log.assert_not_called()
        self.ime.assert_not_called()

    def test_primary_background_second_escape_and_failure_log(self):
        self.a.bound_window.is_on_primary_monitor = True
        self.fg.return_value = 99
        self.backend.send_escape_key_to_renderer.return_value = True
        self.assertFalse(self.loop._close_resume_overlay(self.ov))
        self.assertEqual(self.backend.send_escape_key_to_renderer.call_count, 2)
        for call in self.backend.send_escape_key_to_renderer.call_args_list:
            self.assertTrue(call.kwargs["ignore_composition"])
        self.backend.send_escape_key_message.assert_not_called()
        self.loop._emit_log.assert_called_once()
        msg = self.loop._emit_log.call_args.args[1]
        for token in ("mode=background", "elapsed_ms=", "uia:failed", "retry_esc:background:queued",
                      "mask:unconfirmed", "still_open", "window_changed=False"):
            self.assertIn(token, msg)
        self.assertNotIn("private_", msg)

    def test_switch_to_primary_foreground_before_escape_restores_guard(self):
        def move(hwnd, element, **kwargs):
            self.assertTrue(kwargs["ignore_composition"])
            self.a.bound_window.is_on_primary_monitor = True
            return False
        self.backend.click_render_point_for_element.side_effect = move
        self.assertFalse(self.a.dismiss_resume_overlay_fallback(self.ov))
        self.backend.send_escape_key_message.assert_called_once_with(41)
        self.backend.send_escape_key_to_renderer.assert_called_once_with(41)

    def test_primary_foreground_and_unknown_focus_use_guard(self):
        self.a.bound_window.is_on_primary_monitor = True
        for self.fg.return_value in (41, 0):
            self.backend.reset_mock()
            self.assertFalse(self.a.dismiss_resume_overlay_fallback(self.ov))
            self.backend.click_render_point_for_element.assert_called_once_with(41, self.ov.close_button)
            self.backend.send_escape_key_to_renderer.assert_called_once_with(41)
            self.assertFalse(self.a.dismiss_resume_backdrop(self.ov, chat=False))
            self.backend.click_render_point.assert_called_with(41, 910, 250)

    def test_real_renderer_guards_skip_only_for_background_close(self):
        b = be.Win32BossBackend.__new__(be.Win32BossBackend)
        b.list_render_child_hwnds = Mock(return_value=[])
        b._enable_dpi = Mock()
        api = MagicMock()
        api.IsWindowVisible.return_value = False
        with patch.object(be.ctypes, "WinDLL", create=True, return_value=api), patch.object(be.os, "name", "nt"):
            for action, args in ((b.click_render_point_for_element, (self.ov.close_button,)),
                                 (b.click_render_point, (40, 50)), (b.send_escape_key_to_renderer, ())):
                for primary, fg in ((False, 41), (True, 99)):
                    self.a.bound_window.is_on_primary_monitor = primary
                    self.fg.return_value = fg
                    self.ime.reset_mock()
                    self.assertFalse(be.resume_close_action(self.a, 41, action, "test", *args))
                    self.ime.assert_not_called()
                    self.assertFalse(action(41, *args))
                    self.ime.assert_called_once()
                self.fg.return_value = 41
                self.ime.reset_mock()
                self.assertFalse(be.resume_close_action(self.a, 41, action, "test", *args))
                self.ime.assert_called_once()
            api.PostMessageW.assert_not_called()

    def test_chat_no_background_foreground_escape(self):
        self.a.detect_state.return_value["active_module"] = "chat"
        self.assertFalse(self.a.close_chat_online_resume(self.ov))
        self.backend.send_escape_key_message.assert_not_called()
        self.backend.send_escape_key_to_renderer.assert_called_once_with(41, all_renderers=True, ignore_composition=True)
        self.backend.click_render_point.assert_called_with(41, 910, 250, ignore_composition=True)

    def test_identity_change_and_alert_prevent_click(self):
        self.live = replace(self.ov, native_geek_id="other")
        self.assertFalse(self.loop._close_resume_overlay(self.ov))
        self.assertIn("identity_changed", self.loop._emit_log.call_args.args[1])
        self.a.dispatch_action.assert_not_called()
        self.live = self.ov
        self.a.has_resume_rejection_prompt.return_value = True
        self.assertFalse(self.a.dismiss_resume_overlay_fallback(self.ov))
        self.backend.click_render_point_for_element.assert_not_called()
        self.backend.send_escape_key_to_renderer.assert_not_called()

    def test_pause_propagates_and_error_does_not_include_text(self):
        self.loop._pre_action_gate.side_effect = _LoopHalt("manual_pause", state="paused")
        with self.assertRaises(_LoopHalt):
            self.loop._close_resume_overlay(self.ov)
        self.a.dispatch_action.assert_not_called()
        self.loop._pre_action_gate.side_effect = ValueError("private_text")
        with self.assertRaises(ValueError):
            self.loop._close_resume_overlay(self.ov)
        msg = self.loop._emit_log.call_args.args[1]
        self.assertIn("ValueError", msg)
        self.assertNotIn("private_text", msg)
        self.assertIsNone(be._resume_close_steps.get())
