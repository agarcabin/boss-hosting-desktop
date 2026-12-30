"""Offline open-pane polling tests. Synthetic conversations and UIA trees only."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from test_beta11_auto_reply_identity import Node, Walker
import test_reply_followup_engine as fixtures


class InboxTests(unittest.TestCase):
    def setUp(self):
        fixtures.ManualCooldownTests.setUp(self)
        self.rows[0].update(is_selected=True, is_unread=False, unread_count=0)
        self.rows[1].update(is_selected=False, is_unread=False, unread_count=0)
        self.boss.current_conv_id = self.a
        self.d = self.dialogs[self.a]
        self.d["messages"][0]["native_id"] = "origin"

    def poll(self):
        return self.ctrl.process_unread_round(trigger="standalone_poll", max_conversations=1)

    def other(self):
        self.rows[1].update(is_unread=True, unread_count=1)

    def sent(self):
        return [cid for cid, _ in self.boss.sent_batches]

    def incoming(self, text="怎么报名"):
        msg = dict(role="candidate", text=text, native_id="new", kind="text")
        self.d["messages"].append(msg)
        self.d["all_messages"].append(dict(msg))

    def test_no_badge_no_scroll_no_reopen_repeat_and_replayed_snapshot(self):
        self.boss.read_full_chat_dialog = Mock(side_effect=AssertionError("unexpected full history"))
        old = deepcopy(self.d)
        self.assertEqual(self.poll()["selected_replied"], 1)
        self.poll()
        self.incoming()
        self.assertEqual(self.poll()["selected_replied"], 1)
        self.dialogs[self.a] = old
        self.poll()
        self.assertEqual(self.sent(), [self.a, self.a])
        self.assertFalse(self.boss.opened_conv_ids)
        self.boss.read_full_chat_dialog.assert_not_called()

    def test_current_does_not_take_other_unread_slot(self):
        self.other()
        result = self.poll()
        self.assertEqual(self.sent(), [self.a, self.b])
        self.assertEqual(self.boss.opened_conv_ids, [self.b])
        self.assertEqual(result["selected_replied"], 1)
        self.assertEqual(result["replied_count"], 2)

    def test_incoming_while_sending_is_processed_before_next_click(self):
        self.other()
        send = self.boss.send_chat_reply_segments

        def receive(*args, **kwargs):
            result = send(*args, **kwargs)
            if self.sent() == [self.a]:
                self.incoming()
            return result

        self.boss.send_chat_reply_segments = receive
        self.poll()
        self.assertEqual(self.sent(), [self.a, self.a, self.b])
        self.assertEqual(self.boss.opened_conv_ids, [self.b])

    def test_stale_timestamps_suppress_only_unbadged(self):
        self.d["messages"][0].update(sent_at="2026-12-23T16:30:00+08:00")
        self.poll()
        self.d["messages"][0].pop("sent_at")
        self.rows[0]["date"] = "昨天"
        self.poll()
        self.assertFalse(self.sent())
        self.rows[0]["is_unread"] = True
        self.poll()
        self.assertEqual(self.sent(), [self.a])

    def test_no_selected_row_needs_explicit_pane_native_id(self):
        self.rows.pop(0)
        self.d.update(selected_row_id="", native_conversation_id="", conversation_id="conv-header-generated")
        self.poll()
        self.assertFalse(self.sent())
        self.d["pane_native_conversation_id"] = self.a
        self.poll()
        self.assertEqual(self.sent(), [self.a])
        self.assertFalse(self.boss.opened_conv_ids)

    def test_multiple_selections_or_conflicting_explicit_native_identity(self):
        self.rows[1]["is_selected"] = True
        self.poll()
        self.rows[1]["is_selected"] = False
        self.d["pane_native_conversation_id"] = self.b
        self.poll()
        self.d.pop("pane_native_conversation_id")
        self.d["chat_diagnostics"]["same_header_identity_count"] = 2
        self.poll()
        self.assertFalse(self.sent())

    def test_incoming_while_rechecking_is_coalesced_and_queue_moves(self):
        self.other()
        read = self.boss.read_current_chat_dialog
        calls = []

        def appended(**kwargs):
            calls.append(1)
            if len(calls) == 2:
                self.incoming()
            return read(**kwargs)

        self.boss.read_current_chat_dialog = appended
        self.poll()
        self.assertEqual(self.sent(), [self.a, self.b])

    def test_pane_changes_before_prepare_other_unread_works(self):
        self.other()
        read = self.boss.read_current_chat_dialog
        calls = []

        def replaced(**kwargs):
            calls.append(1)
            if len(calls) == 2:
                return dict(self.dialogs[self.b])
            return read(**kwargs)

        self.boss.read_current_chat_dialog = replaced
        self.poll()
        self.assertEqual(self.sent(), [self.b])
        self.assertEqual(self.boss.opened_conv_ids, [self.b])

    def test_pane_read_fails_before_prepare_other_unread_works(self):
        self.other()
        read = self.boss.read_current_chat_dialog
        calls = []

        def fail(**kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("simulated pane refresh")
            return read(**kwargs)

        self.boss.read_current_chat_dialog = fail
        self.poll()
        self.assertEqual(self.sent(), [self.b])

    def test_explicit_new_message_time_overrules_old_sidebar_label(self):
        self.rows[0]["date"] = "昨天"
        self.d["messages"][0]["sent_at"] = "2026-12-24T08:15:00+08:00"
        self.poll()
        self.assertEqual(self.sent(), [self.a])

    def test_disabled_mapping_does_not_send_or_query(self):
        self.ctrl.platform_client._daily_mappings[0].update(reply_enabled=False, auto_reply=False)
        self.ctrl.platform_client.query_knowledge = Mock(side_effect=AssertionError("disabled"))
        self.poll()
        self.poll()
        self.assertFalse(self.sent())
        self.ctrl.platform_client.query_knowledge.assert_not_called()
        self.assertFalse(self.boss.opened_conv_ids)

    def test_draft_closed_notice_manual_and_wrong_account_skip(self):
        for changes in [dict(draft="人工草稿"), dict(closed=True), dict(native_account_id="other"),
                        dict(all_messages=[dict(role="system", kind="notice", text="通知")])]:
            with patch.dict(self.d, changes):
                self.poll()
        with patch.object(self.ctrl, "manual_cooling", return_value=True):
            self.poll()
        self.assertFalse(self.sent())

    def test_uncertain_never_resubmits(self):
        self.boss.send_chat_reply_segments = Mock(return_value=dict(
            ok=False, reason="send_receipt_unconfirmed", pending_verification=True, sent_texts=["测试"]))
        self.poll()
        self.now += 45
        self.poll()
        self.assertEqual(self.boss.send_chat_reply_segments.call_count, 1)

    def tabs(self, *, switched=True, duplicate=False):
        walker = Walker()
        self.unread = Node(be.CT_TAB_ITEM, name="未读", class_name="active")
        self.all_tab = Node(be.CT_TAB_ITEM, name="全部")
        nodes = [self.unread, self.all_tab]
        if duplicate:
            nodes.append(Node(be.CT_TAB_ITEM, name="全部"))
        parent = Node(be.CT_GROUP, children=nodes)
        root = walker.link(Node(be.CT_DOCUMENT, children=[parent]))
        walker.GetParentElement = lambda node: parent if node in nodes else root
        self.boss._resolve_walker = lambda: walker
        self.boss._find_chat_document = lambda: SimpleNamespace(element=root)

        def click(node):
            if node is self.all_tab and switched:
                self.unread.CurrentClassName = ""
                self.all_tab.CurrentClassName = "active"
                self.boss.pages[0] = self.rows

        self.boss.dispatch_action_once = Mock(side_effect=click)
        self.boss.pages[0] = []

    def test_empty_unread_filter_can_restore_all_and_find_current(self):
        self.tabs()
        self.poll()
        self.boss.dispatch_action_once.assert_called_once_with(self.all_tab)
        self.assertEqual(self.sent(), [self.a])

    def test_failed_filter_switch_is_rate_limited(self):
        self.tabs(switched=False)
        self.poll()
        self.poll()
        self.boss.dispatch_action_once.assert_called_once_with(self.all_tab)
        self.assertFalse(self.sent())

    def test_ambiguous_filter_not_clicked(self):
        self.tabs(duplicate=True)
        self.poll()
        self.boss.dispatch_action_once.assert_not_called()
        self.assertFalse(self.sent())

    def test_snapshot_shared_rows_avoid_second_list_read_and_reject_user_switch(self):
        root = Node(be.CT_DOCUMENT)
        fake = SimpleNamespace(
            _find_chat_document=lambda: SimpleNamespace(element=root),
            _read_uia=lambda fn, element: fn(element, walker=Walker()),
            read_bound_native_account_id=Mock(side_effect=["acc-001", "acc-001", "acc-001", "other"]))
        with (patch.object(be, "extract_chat_conversations", return_value=self.rows) as read_rows,
              patch.object(be, "extract_current_chat_dialog", return_value=dict(self.d)) as read_pane):
            rows, pane = be.BossElectronAdapter.read_chat_inbox_snapshot(fake)
            self.assertIs(rows, self.rows)
            self.assertEqual(pane["conversation_id"], self.a)
            self.assertIs(read_pane.call_args.kwargs["_observed_rows"], rows)
            read_rows.assert_called_once()
            rows, pane = be.BossElectronAdapter.read_chat_inbox_snapshot(fake)
            self.assertFalse(rows)
            self.assertEqual(pane["reason"], "conversation_account_mismatch")


if __name__ == "__main__":
    unittest.main()
