"""Synthetic modal, delayed chat and minimum-view regression cases."""
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, MagicMock
from dataclasses import replace

from adapters import boss_electron as be
from electron_greeting_loop import ElectronGreetingLoop, _LoopHalt
from platform_client import VALID_STAGE_NAMES


class TestBackdrop(TestCase):
    def setUp(self):
        self.adapter = a = be.BossElectronAdapter(backend=MagicMock(), sleep_fn=lambda _: None)
        a.backend.noactivate_window_scope = None  # No implicit foreground state from the test desktop.
        a.bound_window = NS(hwnd=41, rect=(-1000, 20, 0, 620))
        a.bound_layers = NS(resume_frame=None, recommend_frame=NS(is_offscreen=False, element=object()))
        a.detect_state = Mock(return_value={"state":"workbench_ready", "active_module":"chat"})
        a.detect_boss_app_error_window = Mock(return_value=None)
        a.has_resume_rejection_prompt = Mock(return_value=False)
        self.dialog = be.ResumeOverlay(
            dialog_element=object(), dialog_automation_id="chat-online-resume",
            dialog_bounds=dict(x=-880, y=-100, width=640, height=810),
            resume_anchor_id="chat-online-resume", native_account_id="acct", native_geek_id="sample")
        self.live = self.dialog
        a.extract_chat_resume_overlay = lambda **kw: self.live
        a.extract_resume_overlay = lambda **kw: self.live
        band = bytes([103,100,98,255])
        row = band*120 + bytes([255])*640*4 + band*240
        a.capture_region_frame = Mock(return_value=dict(ok=True, width=1000, height=600, bgra=row*600))
        self.click = a.backend.click_render_point
        self.close_at = 2
        def click(hwnd, x, y):
            self.assertEqual(hwnd,41)
            self.assertTrue(-240 < x < -60 and 160 < y < 500)
            if self.click.call_count == self.close_at:
                self.live = None
            return True
        self.click.side_effect = click

    def test_two_verified_clicks_on_clipped_chat(self):
        self.assertTrue(self.adapter.close_chat_online_resume(self.dialog))
        self.assertEqual(self.click.call_count, 2)
        self.assertEqual(self.adapter.capture_region_frame.call_count, 2)

    def test_one_click_does_not_click_through(self):
        self.close_at = 1
        self.assertTrue(self.adapter.close_chat_online_resume(self.dialog))
        self.click.assert_called_once()

    def test_recommendation_backdrop(self):
        self.adapter.detect_state.return_value["active_module"] = "recommend"
        self.assertTrue(self.adapter.dismiss_resume_backdrop(self.dialog, chat=False))
        self.assertEqual(self.click.call_count, 2)

    def test_no_third_click(self):
        self.close_at = 3
        self.assertFalse(self.adapter.close_chat_online_resume(self.dialog))
        self.assertEqual(self.click.call_count, 2)

    def test_bright_or_black_frame_not_a_backdrop(self):
        for color in (255, 0):
            self.adapter.capture_region_frame.return_value["bgra"] = bytes([color])*2400000
            self.assertFalse(self.adapter.dismiss_resume_backdrop(self.dialog, chat=True))
        self.click.assert_not_called()

    def test_alert_between_clicks(self):
        self.adapter.detect_state.side_effect = [
            {"state":"workbench_ready","active_module":"chat"},
            {"state":"security_verification","active_module":"chat"}]
        self.assertFalse(self.adapter.close_chat_online_resume(self.dialog))
        self.click.assert_called_once()

    def test_changed_candidate_or_account(self):
        for edits in (dict(native_geek_id="other"), dict(native_account_id="other"),
                      dict(native_identity_conflict=True)):
            self.live = replace(self.dialog, **edits)
            self.assertFalse(self.adapter.close_chat_online_resume(self.dialog))
        self.click.assert_not_called()

    def test_cancel_and_window_change(self):
        self.assertFalse(self.adapter.dismiss_resume_backdrop(self.dialog, chat=True, cancel_check_fn=lambda: "stop"))
        self.click.assert_not_called()
        self.adapter._sleep = lambda _: setattr(self.adapter.bound_window, "hwnd", 71)
        self.assertFalse(self.adapter.close_chat_online_resume(self.dialog))
        self.click.assert_not_called()
        self.adapter.bound_window.hwnd = 41
        self.assertFalse(self.adapter.dismiss_resume_backdrop(self.dialog, chat=True))
        self.click.assert_called_once()

    def test_obstructed_chat_does_not_click_underneath(self):
        a = self.adapter
        a.bound_layers.resume_frame = object()
        a.close_chat_online_resume = Mock(return_value=False)
        a._click_chat_row = Mock()
        result = a.open_chat_conversation(dict(candidate_name="测试甲", job_title="测试岗位", conversation_id="c1"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["detail_reason"], "resume_overlay_blocked")
        a._click_chat_row.assert_not_called()

    def test_late_dialog_read_without_second_click(self):
        a = self.adapter
        target = dict(candidate_name="测试甲",job_title="测试岗位",conversation_id="c1",is_selected=True)
        a._click_chat_row = Mock()
        a.read_current_chat_dialog = Mock(side_effect=[
            {"ok":False,"reason":"no_open_chat_dialog"},
            dict(target, ok=True, selected_row_id="c1", chat_diagnostics={})])
        a._monotonic = Mock(side_effect=iter(range(12)))
        self.assertTrue(a.open_chat_conversation(target, timeout_s=.15)["ok"])
        a._click_chat_row.assert_not_called()

    def recovery(self):
        a = self.adapter
        a.detect_state.return_value["active_module"] = "recommend"
        a.probe_resume_dialog = Mock(side_effect=lambda: self.live and object())
        a.read_bound_native_account_id = lambda: "acct"
        loop = ElectronGreetingLoop.__new__(ElectronGreetingLoop)
        loop.boss = a
        loop._stuck_resume = self.dialog
        loop._pre_action_gate = Mock()
        loop._interruptible_sleep = Mock()
        loop._close_resume_overlay = Mock(side_effect=lambda ov: setattr(self, "live", None) or True)
        return loop, NS(native_account_id="acct",native_identity_conflict=False)

    def test_close_verified_then_reacquire(self):
        loop, card = self.recovery()
        self.assertTrue(loop._recover_stuck_before_retry(card))
        loop._close_resume_overlay.assert_called_once()
        self.assertEqual([c.args[0] for c in loop._interruptible_sleep.call_args_list].count(1.), 1)
        self.assertEqual(loop._fresh_batch_cards_mono, -999.)

    def test_second_close_after_five_seconds(self):
        loop, card = self.recovery()
        def close(overlay):
            if loop._close_resume_overlay.call_count == 2:
                self.live = None
        loop._close_resume_overlay.side_effect = close
        self.assertTrue(loop._recover_stuck_before_retry(card))
        self.assertEqual(loop._close_resume_overlay.call_count, 2)
        self.assertEqual([c.args[0] for c in loop._interruptible_sleep.call_args_list if c.args[0] >= 1], [1, 5])

    def test_overlay_disappears_during_delayed_review(self):
        loop, card = self.recovery()
        def settle(seconds):
            if seconds == 1.:
                self.live = None
        loop._interruptible_sleep.side_effect = settle
        self.assertTrue(loop._recover_stuck_before_retry(card))
        self.assertEqual(self.adapter.probe_resume_dialog.call_count, 2)
        loop._close_resume_overlay.assert_not_called()

    def test_account_change_during_delayed_review_stops_close(self):
        loop, card = self.recovery()
        def switch(seconds):
            if seconds == 1.:
                self.adapter.read_bound_native_account_id = lambda: 'another'
        loop._interruptible_sleep.side_effect = switch
        self.assertFalse(loop._recover_stuck_before_retry(card))
        loop._close_resume_overlay.assert_not_called()

    def test_stop_during_delayed_review_propagates(self):
        loop, card = self.recovery()
        def stop(seconds):
            if seconds == 1.:
                raise _LoopHalt('manual_stop', state='stopped')
        loop._interruptible_sleep.side_effect = stop
        with self.assertRaises(_LoopHalt):
            loop._recover_stuck_before_retry(card)
        loop._close_resume_overlay.assert_not_called()

    def test_late_close_needs_no_click(self):
        loop, card = self.recovery()
        self.live = None
        self.assertTrue(loop._recover_stuck_before_retry(card))
        self.assertNotIn(5., [c.args[0] for c in loop._interruptible_sleep.call_args_list])
        loop._close_resume_overlay.assert_not_called()

    def test_unconfirmed_or_switched_does_not_continue(self):
        loop, card = self.recovery()
        self.live = replace(self.dialog, native_geek_id="different")
        self.assertFalse(loop._recover_stuck_before_retry(card))
        loop._close_resume_overlay.assert_not_called()
        self.live = self.dialog
        loop._close_resume_overlay = Mock(return_value=False)
        self.assertFalse(loop._recover_stuck_before_retry(card))

    def test_recovery_after_move_during_mask_click(self):
        loop, card = self.recovery()
        del loop._close_resume_overlay  # exercise the real close path, including per-screen budget
        loop.config = NS(close_overlay_timeout_s=.3, poll_interval_s=.05)
        loop._monotonic = lambda: 0.
        loop._stuck_hwnd = 41
        loop._stuck_stamp = loop._current_window_display_stamp()
        self.adapter.dismiss_resume_overlay_fallback = Mock(return_value=False)

        def move_then_close(hwnd, x, y):
            if self.click.call_count == 1:
                self.adapter.bound_window.rect = (0,20,1000,620)
                self.live = replace(self.dialog, dialog_automation_id="new-dialog",
                                    dialog_bounds=dict(x=120, y=-100, width=640, height=810))
            else:
                self.assertTrue(760 < x < 940)
                self.live = None
            return True

        self.click.side_effect = move_then_close
        self.assertFalse(loop._close_resume_overlay(self.dialog))
        self.assertTrue(loop._recover_stuck_before_retry(card))
        self.assertEqual(self.click.call_count, 2)
        self.assertEqual(loop._fresh_batch_cards_mono, -999.)

    def test_monitor_move_reacquires_rebuilt_dialog(self):
        loop, card = self.recovery()
        loop._stuck_stamp = loop._current_window_display_stamp()
        self.adapter.bound_window.rect = (0, 0, 1200, 850)
        self.live = replace(self.dialog, dialog_automation_id="new-modal",
                            dialog_bounds=dict(x=250, y=30, width=700, height=790))
        fresh = self.live
        self.assertTrue(loop._recover_stuck_before_retry(card))
        loop._close_resume_overlay.assert_called_once_with(fresh)
        self.assertGreaterEqual(loop._pre_action_gate.call_count, 4)

    def test_rebuilt_dialog_requires_both_ids_and_same_window(self):
        loop, card = self.recovery()
        loop._stuck_stamp = loop._current_window_display_stamp()
        self.adapter.bound_window.rect = (0, 0, 1200, 850)
        for changes in (dict(native_geek_id="other"), dict(native_account_id=""),
                        dict(native_identity_conflict=True), dict(native_geek_id="")):
            self.live = replace(self.dialog, dialog_automation_id="new-modal", **changes)
            self.assertFalse(loop._recover_stuck_before_retry(card))
        self.live = self.dialog
        loop._stuck_hwnd = 55
        self.assertFalse(loop._recover_stuck_before_retry(card))
        loop._close_resume_overlay.assert_not_called()

    def test_stale_iframe_must_disappear_for_two_clean_samples(self):
        loop, card = self.recovery()
        self.live = None
        self.adapter.bound_layers.resume_frame = object()
        self.assertFalse(loop._recover_stuck_before_retry(card))
        def settle(*args):
            if self.adapter.probe_resume_dialog.call_count >= 8:
                self.adapter.bound_layers.resume_frame = None
        loop._pre_action_gate.side_effect = settle
        self.assertTrue(loop._recover_stuck_before_retry(card))
        loop._close_resume_overlay.assert_not_called()

    def test_candidate_changes_while_monitor_settles(self):
        loop, card = self.recovery()
        def change(*args):
            if self.adapter.probe_resume_dialog.called:
                self.live = replace(self.dialog, native_geek_id="other")
        loop._pre_action_gate.side_effect = change
        self.assertFalse(loop._recover_stuck_before_retry(card))
        loop._close_resume_overlay.assert_not_called()

    def test_recommend_left_band_when_right_is_clipped(self):
        self.adapter.detect_state.return_value["active_module"] = "recommend"
        self.live = replace(self.dialog, dialog_bounds=dict(x=-700, y=20, width=700, height=600))
        row = bytes([100,100,100,255])*300 + bytes([255])*700*4
        self.adapter.capture_region_frame.return_value["bgra"] = row*600
        def close(hwnd, x, y):
            self.assertEqual(hwnd, 41)
            self.assertTrue(-860 <= x < -740)
            self.live = None
            return True
        self.click.side_effect = close
        self.assertTrue(self.adapter.dismiss_resume_backdrop(self.live, chat=False))
        self.click.assert_called_once()

    def test_verification_during_capture_cancels_click(self):
        self.adapter.detect_state.side_effect = [
            {"state":"workbench_ready","active_module":"recommend"},
            {"state":"security_verification","active_module":"recommend"}]
        self.assertFalse(self.adapter.dismiss_resume_backdrop(self.dialog, chat=False))
        self.click.assert_not_called()

    def test_manual_pause_propagates(self):
        loop, card = self.recovery()
        loop._pre_action_gate.side_effect = _LoopHalt("manual_pause",state="paused")
        with self.assertRaises(_LoopHalt):
            loop._recover_stuck_before_retry(card)
        loop._close_resume_overlay.assert_not_called()


class TestViewDuration(TestCase):
    def test_wait_is_a_distinct_stage_and_never_negative(self):
        self.assertIn("min_view_wait", VALID_STAGE_NAMES)
        for elapsed, wait in ((5.58,14420),(20,0),(22,0)):
            loop = ElectronGreetingLoop.__new__(ElectronGreetingLoop)
            loop.config = NS(min_view_seconds_override=None)
            loop.job_cfg = {"minimum_seconds":20}
            clock = [elapsed]
            loop._monotonic = lambda: clock[0]
            loop._clock = lambda: datetime.fromtimestamp(clock[0],timezone.utc)
            loop._interruptible_sleep = Mock(side_effect=lambda t: clock.__setitem__(0,clock[0]+t))
            item = loop._wait_minimum_view("sample",0)
            self.assertEqual(item["stage_name"],"min_view_wait")
            self.assertEqual(item["duration_ms"],wait)
            self.assertEqual(loop._interruptible_sleep.call_count, int(wait>0))
            start,stamp = loop._monotonic(),loop._clock()
            clock[0] += 2.33
            verify = loop._make_stage_timing("sample","greet_click_verify",start,stamp)
            self.assertEqual(verify["duration_ms"],2330)
            self.assertEqual(item["ended_at"],verify["started_at"])

