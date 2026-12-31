"""Offline row rechecks. No native desktop, platform calls, or actual dispatch."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from adapters import boss_electron as be
import test_reply_followup_engine as fixtures


class OpenRowTests(TestCase):
    def setUp(self):
        self.case = c = fixtures.ManualCooldownTests()
        c.setUp()
        self.addCleanup(c.doCleanups)
        self.target = dict(c.rows[0], require_unread=True, element=object())
        self.other = dict(c.rows[1], is_unread=False, unread_count=0)
        self.read = dict(self.target, is_unread=False, unread_count=0)
        self.unread = dict(self.target, element=SimpleNamespace(raw_children=[]))
        self.adapter = a = object.__new__(be.BossElectronAdapter)
        a._monotonic = lambda: c.now
        a._sleep = lambda dt: setattr(c, "now", c.now + dt)
        a.bound_window = SimpleNamespace(hwnd=1)
        a.bound_layers = SimpleNamespace(resume_frame=None)
        a.detect_state = c.boss.detect_state
        a.detect_boss_app_error_window = c.boss.detect_boss_app_error_window
        a.read_bound_native_account_id = c.boss.read_bound_native_account_id
        a.read_unread_chat_badge = Mock(return_value=0)
        a._resolve_walker = lambda _: None
        a.dispatch_action_once = Mock(return_value={"ok": True})
        a.extract_chat_resume_overlay = Mock(return_value=None)
        self.empty = {"ok": False, "reason": "no_open_chat_dialog"}
        self.pane = dict(self.unread, ok=True, selected_row_id=c.a, native_account_id="acc-001")
        a.read_current_chat_dialog = Mock(return_value=self.empty)
        self.log = []
        c.ctrl._on_log = lambda level, msg: self.log.append(msg)
        c.ctrl._write_skip_handoff = Mock(return_value=True)

    def run_round(self, second, third, *rechecks, unread_tab=False):
        c = self.case
        c.boss.open_chat_conversation = self.adapter.open_chat_conversation
        c.boss.read_unread_chat_badge = Mock(return_value=1)
        c.boss._find_chat_document = Mock()
        c.ctrl._unread_tab = Mock(return_value=object() if unread_tab else None)
        c.boss.scan_chat_conversations = Mock(side_effect=[[dict(c.rows[0])], second, third, *rechecks])
        self.adapter.scan_chat_conversations = c.boss.scan_chat_conversations
        return c.ctrl.process_unread_round(trigger="standalone_poll", max_conversations=1)

    def assert_normal_skip(self, result, reason):
        self.assertEqual(result["outcomes"], [dict(ok=True, action="skipped", reason=reason)])
        self.adapter.dispatch_action_once.assert_not_called()
        self.case.ctrl._write_skip_handoff.assert_not_called()
        self.assertFalse(self.case.ctrl._failed_conversation_cooldowns)
        self.assertFalse(any("skip_issue=" in message for message in self.log))
        self.assertEqual(self.case.boss.sent_batches, [])

    def test_read_after_scan_does_not_create_handoff_or_alert(self):
        result = self.run_round([self.read], [self.other, self.read])
        self.assert_normal_skip(result, "conversation_already_read")
        self.assertEqual(self.adapter.scan_chat_conversations.call_count, 3)

    def test_changed_roster_needs_verified_zero_global_badge(self):
        result = self.run_round([self.other], [self.other])
        self.assert_normal_skip(result, "conversation_list_changed")
        self.adapter.read_unread_chat_badge.assert_called_once()

    def test_partial_roster_with_remaining_badge_is_still_diagnosed(self):
        self.adapter.read_unread_chat_badge.return_value = 1
        result = self.run_round([self.other], [self.other])
        self.assertEqual(result["outcomes"][0]["reason"], "conversation_open_failed")
        self.case.ctrl._write_skip_handoff.assert_called_once()
        self.adapter.dispatch_action_once.assert_not_called()
        diagnostics = [s for s in self.log if "row_recheck" in s]
        self.assertTrue(diagnostics)
        self.assertNotIn(self.target["candidate_name"], str(diagnostics))
        self.assertNotIn(self.target["conversation_id"], str(diagnostics))

    def test_unread_reappears_after_reorder_uses_only_fresh_target(self):
        wrong = dict(self.other, candidate_name=self.target["candidate_name"], is_unread=True)
        self.adapter.scan_chat_conversations = Mock(side_effect=[
            [self.read], [wrong, self.unread], [wrong, self.unread],
        ])
        self.adapter.read_current_chat_dialog.side_effect = [self.empty, self.pane]
        result = self.adapter.open_chat_conversation(self.target)
        self.assertTrue(result["ok"], result)
        self.adapter.dispatch_action_once.assert_called_once_with(self.unread["element"])

    def test_unread_tab_restores_missing_dot_and_verifies_identity(self):
        rows = [dict(self.unread, is_unread=False, unread_count=0)]
        self.adapter.read_current_chat_dialog.side_effect = [self.empty, self.pane]
        self.case.ctrl._read_dialog_full_history = Mock(return_value=self.pane)
        self.case.ctrl._execute_dialog_reply = Mock(return_value={"ok": True, "action": "skipped"})
        self.run_round(rows, [dict(rows[0])], [dict(rows[0])], unread_tab=True)
        self.adapter.dispatch_action_once.assert_called_once_with(self.unread["element"])
        self.case.ctrl._unread_tab.assert_called_with(selected=True)
        self.case.ctrl._execute_dialog_reply.assert_called_once()
        self.case.ctrl._write_skip_handoff.assert_not_called()

    def test_target_selected_during_row_recheck_verifies_pane_without_click(self):
        selected = dict(self.unread, is_selected=True)
        self.adapter.scan_chat_conversations = Mock(side_effect=[[self.unread], [selected], [selected]])
        self.adapter.read_current_chat_dialog.side_effect = [self.empty, self.pane]
        result = self.adapter.open_chat_conversation(self.target)
        self.assertTrue(result["ok"], result)
        self.adapter.dispatch_action_once.assert_not_called()

    def test_selected_during_scan_but_selection_lost_does_not_authorize_pane(self):
        selected = dict(self.unread, is_selected=True)
        self.adapter.scan_chat_conversations = Mock(side_effect=[[selected], [self.other], [self.other]])
        self.adapter.read_current_chat_dialog.side_effect = [self.empty, self.pane]
        result = self.adapter.open_chat_conversation(self.target)
        self.assertFalse(result["ok"])
        self.adapter.dispatch_action_once.assert_not_called()

    def test_unknown_badge_after_partial_scan_is_not_zero(self):
        self.adapter.read_unread_chat_badge.side_effect = be.BossElectronError("chat_badge_unavailable")
        self.adapter.scan_chat_conversations = Mock(return_value=[self.other])
        result = self.adapter.open_chat_conversation(self.target)
        self.assertEqual(result["reason"], "conversation_row_not_clickable")
        self.assertIn("badge_unavailable", result["chat_diagnostics"]["row_recheck"])
        self.adapter.dispatch_action_once.assert_not_called()

    def test_read_then_missing_is_not_proof_of_either(self):
        self.adapter.scan_chat_conversations = Mock(side_effect=[[self.read], [self.other]])
        result = self.adapter.open_chat_conversation(self.target)
        self.assertEqual(result["reason"], "conversation_row_not_clickable")
        self.assertEqual(result["chat_diagnostics"]["row_recheck"], ["read", "absent"])
        self.adapter.dispatch_action_once.assert_not_called()

    def test_empty_or_conflicting_identity_cannot_be_silently_skipped(self):
        for rows in ([], [dict(self.read, native_conversation_id="different")],
                     [dict(self.unread, identity_ambiguous=True)], [self.read, self.unread],
                     [dict(self.read, is_unread=None)], [dict(self.read, title_conflict=True)]):
            with self.subTest(rows=len(rows)):
                self.adapter.scan_chat_conversations = Mock(return_value=rows)
                result = self.adapter.open_chat_conversation(self.target)
                self.assertEqual(result["reason"], "conversation_row_not_clickable")
                self.assertFalse(result.get("preclick_skip"))
        self.adapter.dispatch_action_once.assert_not_called()

    def test_changed_account_is_not_a_read_skip(self):
        self.adapter.scan_chat_conversations = Mock(return_value=[self.read])
        result = self.adapter.open_chat_conversation(dict(self.target, native_account_id="old"))
        self.assertEqual(result["reason"], "conversation_account_mismatch")
        self.adapter.dispatch_action_once.assert_not_called()

    def test_cancel_during_recheck_never_dispatches(self):
        self.adapter.scan_chat_conversations = Mock(side_effect=[[self.read], [self.unread]])
        result = self.adapter.open_chat_conversation(self.target,
            cancel_check_fn=lambda: "stop" if self.adapter.scan_chat_conversations.called else None)
        self.assertEqual(result["reason"], "cancelled:stop")
        self.adapter.dispatch_action_once.assert_not_called()

    def test_after_dispatch_disappearing_dot_never_masks_true_timeout(self):
        self.adapter.scan_chat_conversations = Mock(side_effect=[[self.unread], [self.unread], [self.read]])
        result = self.adapter.open_chat_conversation(self.target, timeout_s=.4)
        self.assertEqual(result["reason"], "conversation_switch_timeout")
        self.assertEqual(result["detail_reason"], "no_open_chat_dialog")
        self.adapter.dispatch_action_once.assert_called_once_with(self.unread["element"])

    def test_no_dot_recheck_does_not_shorten_first_dispatch_timeout(self):
        c, a = self.case, self.adapter
        c.boss._find_chat_document = Mock()
        c.ctrl._unread_tab = Mock(return_value=object())
        target = dict(self.target, _recheck_unread_view=c.ctrl._scan_unread_view)
        for dot in (True, False):
            with self.subTest(dot=dot):
                # Each scan is a new snapshot. The unread view annotates rows in place.
                rows = Mock(side_effect=lambda **_: [dict(self.unread, is_unread=dot, unread_count=int(dot))])
                c.boss.scan_chat_conversations = a.scan_chat_conversations = rows
                sent_at = []
                a.dispatch_action_once = Mock(side_effect=lambda _: sent_at.append(c.now))
                a.read_current_chat_dialog = Mock(side_effect=lambda **_: (
                    self.pane if sent_at and c.now - sent_at[0] >= 3 else self.empty
                ))
                result = a.open_chat_conversation(target)
                self.assertTrue(result["ok"], result)
                a.dispatch_action_once.assert_called_once_with(self.unread["element"])
                self.assertGreaterEqual(c.now - sent_at[0], 3)
                if not dot:
                    c.ctrl._unread_tab.assert_called_with(selected=True)

    def test_user_selected_and_read_row_after_inbox_scan_skips_without_reply(self):
        self.assertFalse(self.case.rows[0]["is_selected"])
        self.adapter.read_current_chat_dialog.return_value = dict(self.pane, is_selected=True)
        selected = dict(self.read, is_selected=True)
        self.case.ctrl._execute_dialog_reply = Mock()
        result = self.run_round([selected], [dict(selected)])
        self.assert_normal_skip(result, "conversation_already_read")
        self.assertEqual(self.adapter.scan_chat_conversations.call_count, 3)
        self.case.ctrl._execute_dialog_reply.assert_not_called()

    def test_uia_row_rebound_to_another_candidate_during_guard_is_not_invoked(self):
        node = self.unread["element"]
        rows = [self.unread]
        self.adapter.scan_chat_conversations = Mock(side_effect=lambda **_: list(rows))

        def rebind():
            rows[0] = dict(self.other, element=node, is_unread=True, unread_count=1)
            return True

        result = self.adapter._click_chat_row(self.target, (), before_action=rebind)
        self.assertEqual(result, (False, None))
        self.assertEqual(self.adapter.scan_chat_conversations.call_count, 2)
        self.adapter.dispatch_action_once.assert_not_called()

    def test_row_moving_during_last_guard_does_not_receive_old_coordinates(self):
        self.adapter.scan_chat_conversations = Mock(return_value=[self.unread])
        self.adapter.backend = SimpleNamespace(click_screen_point=Mock())
        element = self.unread["element"]
        element.CurrentBoundingRectangle = dict(x=10, y=20, width=200, height=50)
        def reorder():
            element.CurrentBoundingRectangle["y"] = 120
            return True
        result = self.adapter._click_chat_row(self.target, (), coordinate_only=True, before_action=reorder)
        self.assertEqual(result, (False, None))
        self.adapter.backend.click_screen_point.assert_not_called()

    def test_preclick_skip_does_not_consume_another_rows_open_budget(self):
        c = self.case
        c.boss.open_chat_conversation = Mock(side_effect=[
            {"ok": False, "reason": "conversation_already_read", "preclick_skip": True},
            {"ok": False, "reason": "conversation_row_not_clickable"},
        ])
        result = c.ctrl.process_unread_round(trigger="standalone_poll", max_conversations=1)
        self.assertEqual([o["reason"] for o in result["outcomes"]],
                         ["conversation_already_read", "conversation_open_failed"])
        self.assertEqual(c.boss.open_chat_conversation.call_count, 2)
        c.ctrl._write_skip_handoff.assert_called_once()
        self.assertNotIn(c.a, c.ctrl._failed_conversation_cooldowns)
        self.assertIn(c.b, c.ctrl._failed_conversation_cooldowns)
