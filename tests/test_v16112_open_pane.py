"""Offline polling of a visible BOSS conversation without a UIA selection or native IDs."""
from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import test_reply_followup_engine as fixtures


class OpenPaneTests(unittest.TestCase):
    def setUp(self):
        fixtures.ManualCooldownTests.setUp(self)
        self.boss.current_conv_id = self.a
        self.row = self.rows[0]
        self.d = self.dialogs[self.a]
        # The adapter derives a stable name/job ID for the header, but includes
        # preview and date in the unselected list row's local ID.
        header_id = be._make_chat_conversation_id(self.row["candidate_name"], self.row["job_title"])
        self.rows[1].update(is_unread=False, unread_count=0)
        self.row.update(is_selected=False, is_unread=False, unread_count=0,
                        native_conversation_id="", identity_source="composite",
                        identity_base_id=header_id, conversation_id="conv-list-1",
                        date="08:16", preview="工作时间是几点")
        self.d.update(selected_row_id="", native_conversation_id="", pane_native_conversation_id="",
                      conversation_id=header_id, observed_at="2026-12-24T08:16:38+08:00")
        self.d["chat_diagnostics"].update(selected_row_count=0, selected_identity_source="none",
                                          has_header_name=True, has_header_title=True,
                                          has_selected_row_title=False, title_source="header_label",
                                          same_header_identity_count=1, composer_matches=1)
        self.d["messages"][0]["text"] = self.row["preview"]
        self.generate = self.ctrl.platform_client.query_knowledge
        self.query = Mock(wraps=self.generate)
        self.ctrl.platform_client.query_knowledge = self.query
        self.boss.read_current_chat_dialog = Mock(wraps=self.boss.read_current_chat_dialog)

    def poll(self):
        return self.ctrl.process_unread_round(trigger="standalone_poll", max_conversations=1)

    def incoming(self, text):
        msg = dict(role="candidate", text=text, kind="text", id=f"msg-{len(self.d['messages'])}")
        for key in ("messages", "all_messages", "archive_messages"):
            self.d[key].append(dict(msg))
        self.row.update(preview=text, conversation_id=f"conv-list-{len(self.d['messages'])}")

    def assert_idle(self):
        self.assertFalse(self.boss.sent_batches)
        self.assertFalse(self.boss.opened_conv_ids)
        self.query.assert_not_called()

    def combined_round(self):
        self.boss.ensure_chat_page = Mock(return_value=dict(ok=True, navigated=True, previous_module="recommend"))
        self.boss.read_unread_chat_badge = Mock(return_value=1)
        return self.ctrl.process_unread_round(trigger="after_candidate:unread_badge=1")

    def test_combined_badge_consumed_on_entry_and_long_preview(self):
        self.incoming("您好，想了解一下这个岗位的具体工作地点和时间")
        self.row["preview"] = self.row["preview"][:15] + "..."
        self.assertEqual(self.combined_round()["replied_count"], 1)
        self.assertEqual(self.combined_round()["replied_count"], 0)
        self.assertEqual(len(self.boss.sent_batches), 1)

    def test_free_vip_explanation_does_not_mask_incoming_text(self):
        from test_beta11_auto_reply_identity import Node, Walker
        for notice, blocked in (("使用企业VIP回复，本条消息不消耗权益", False),
                                ("该职位是集招职位，回复需消耗沟通权益。", True),
                                ("对方撤回了一条消息", True)):
            doc = Node(be.CT_DOCUMENT, children=[
                Node(be.CT_GROUP, class_name="message-item item-friend", name="想了解工作时间"),
                Node(be.CT_GROUP, class_name="message-item item-system", name=notice),
                Node(be.CT_EDIT, class_name="boss-chat-editor-input")])
            walker = Walker()
            dialog = be.extract_current_chat_dialog(walker.link(doc), walker=walker)
            self.assertTrue(dialog["messages"])
            self.assertEqual(be.chat_ends_with_notice(dialog), blocked, notice)

    def _entitlement_dialog(self, notice):
        from test_beta11_auto_reply_identity import Node, Walker
        greeting = "希望得到贵公司的垂青，感谢！"
        doc = Node(be.CT_DOCUMENT, children=[
            Node(be.CT_GROUP, class_name="message-item item-friend", name=greeting),
            Node(be.CT_GROUP, class_name="message-item item-system", name=notice),
            Node(be.CT_EDIT, class_name="boss-chat-editor-input")])
        walker = Walker()
        parsed = be.extract_current_chat_dialog(walker.link(doc), walker=walker)
        for key in ("messages", "all_messages", "archive_messages"):
            self.d[key] = parsed[key]
        self.row["preview"] = greeting

    def test_open_chat_vip_banner_replies_once_after_badge_disappears(self):
        self._entitlement_dialog("该职位是集招职位，回复需消耗沟通权益。该牛人通过企业VIP曝光职位对您开聊，"
                                 "使用企业VIP回复，本条消息不消耗权益")
        self.assertEqual([m["role"] for m in self.d["all_messages"]], ["candidate"])
        result = self.poll()
        self.assertEqual(result["replied_count"], 1, result)
        self.assertEqual(self.poll()["replied_count"], 0)
        self.assertEqual(len(self.boss.sent_batches), 1)
        self.query.assert_called_once()

    def test_unread_with_open_chat_vip_banner_does_not_need_second_scan(self):
        self._entitlement_dialog("该职位是集招职位，回复需消耗沟通权益。该牛人通过企业VIP曝光职位对您开聊，"
                                 "使用企业VIP回复，本条消息不消耗权益")
        self.row.update(conversation_id=self.a, is_unread=True, unread_count=1)
        result = self.poll()
        self.assertEqual(result["replied_count"], 1, result)
        self.assertEqual(self.poll()["replied_count"], 0)
        self.assertEqual(len(self.boss.sent_batches), 1)
        self.query.assert_called_once()

    def test_open_chat_fee_warning_logs_skip_and_notifies_hud(self):
        self._entitlement_dialog("该职位是集招职位，回复需消耗沟通权益。该牛人通过企业VIP曝光职位对您开聊")
        self.assertTrue(be.chat_ends_with_notice(self.d))
        self.row.update(conversation_id=self.a, is_unread=True, unread_count=1)
        events, logs = [], []
        self.ctrl._on_event = lambda k, v: events.append((k, v))
        self.ctrl._on_log = lambda level, msg: logs.append(msg)
        result = self.poll()
        self.assertEqual(result["replied_count"], 0)
        self.assertFalse(self.boss.sent_batches)
        self.query.assert_not_called()
        self.assertTrue(any(k == "event.reply_queue" and v.get("notice_skipped") for k,v in events), result)
        self.assertTrue(any('"reason":"system_notice"' in line for line in logs))

    def test_combined_badge_waits_for_pane(self):
        read = self.boss.read_current_chat_dialog
        read.side_effect = lambda **kw: ({} if read.call_count == 1 else deepcopy(self.d))
        result = self.combined_round()
        self.assertEqual(result["replied_count"], 1, result)

    def test_badge_alone_never_authorizes_reply(self):
        self.boss.read_current_chat_dialog.return_value = {}
        self.assertEqual(self.combined_round()["replied_count"], 0)
        self.assertEqual(self.boss.read_current_chat_dialog.call_count, 2)
        self.assert_idle()

    def test_unique_header_and_preview_recheck_then_reply_once(self):
        prior = deepcopy(self.d)
        read = self.boss.read_current_chat_dialog
        send = Mock(wraps=self.boss.send_chat_reply_segments)
        self.boss.send_chat_reply_segments = send
        reads_at_generation = []

        def generate(*args, **kwargs):
            reads_at_generation.append(read.call_count)
            return self.generate(*args, **kwargs)

        self.query.side_effect = generate
        result = self.poll()
        self.assertEqual(result["selected_replied"], 1)
        self.assertEqual(result["badge_count"], 0)
        self.assertGreaterEqual(reads_at_generation[0], 2)
        options = send.call_args.kwargs
        self.assertEqual(options["expected_candidate_name"], prior["candidate_name"])
        self.assertEqual(options["expected_job_title"], prior["job_title"])
        self.assertTrue(options["turn_check_fn"](prior, 0))
        self.assertFalse(options["turn_check_fn"](self.d, 0))
        self.poll()
        # Old UIA snapshot reappears, with another generated row ID.
        self.dialogs[self.a] = prior
        self.row.update(date="08:17", conversation_id="conv-list-refreshed")
        self.poll()
        self.assertEqual([cid for cid, _ in self.boss.sent_batches], [self.a])
        self.assertFalse(self.boss.opened_conv_ids)
        self.assertEqual(self.query.call_count, 1)

    def test_new_messages_on_same_open_pane_and_burst(self):
        self.poll()
        self.incoming("你好")
        self.incoming("住宿怎么安排")
        self.incoming("可以介绍一下吗")
        self.poll()
        self.poll()
        self.assertEqual([cid for cid, _ in self.boss.sent_batches], [self.a, self.a])
        self.assertEqual(self.query.call_count, 2)
        self.assertIn("住宿怎么安排", self.query.call_args.args[0])
        self.assertIn("可以介绍一下吗", self.query.call_args.args[0])
        self.assertFalse(self.boss.opened_conv_ids)

    def test_no_send_on_duplicate_name_and_job_even_with_unique_preview(self):
        self.rows[1].update(candidate_name=self.row["candidate_name"], preview="另一条消息")
        self.d["chat_diagnostics"]["same_header_identity_count"] = 2
        self.poll()
        self.assert_idle()

    def test_preview_conflict_blocks_until_it_catches_up(self):
        with patch.dict(self.row, preview="不同话题"):
            self.poll()
            self.assert_idle()
        self.assertEqual(self.poll()["selected_replied"], 1)

    def test_preexisting_draft_and_disabled_mapping_never_generate(self):
        with patch.dict(self.d, draft="人工正在编辑"):
            self.poll()
        with patch.dict(self.ctrl.platform_client._daily_mappings[0], reply_enabled=False, auto_reply=False):
            self.poll()
        self.assert_idle()

    def test_stale_conversation_is_not_backfilled(self):
        self.row["date"] = "昨天"
        self.poll()
        self.assert_idle()

    def test_account_snapshot_or_title_conflict(self):
        for changes in (dict(native_account_id="other"), dict(job_title="装配…"), dict(title_conflict=True)):
            with self.subTest(changes=changes), patch.dict(self.d, changes):
                self.poll()
                self.assert_idle()

    def test_switch_between_observation_and_recheck_blocks_generation(self):
        read = self.boss.read_current_chat_dialog
        read.side_effect = [deepcopy(self.d), deepcopy(self.dialogs[self.b])]
        self.poll()
        self.assertGreaterEqual(read.call_count, 2)
        self.assert_idle()

    def test_unconfirmed_receipt_cannot_rerun_on_regenerated_list_id(self):
        send = Mock(return_value=dict(ok=False, reason="send_receipt_unconfirmed",
                                      pending_verification=True, sent_texts=["示例回复"]))
        self.boss.send_chat_reply_segments = send
        self.poll()
        self.now += 90
        self.row.update(date="08:18", conversation_id="conv-list-after-timeout")
        self.poll()
        self.assertEqual(send.call_count, 1)


    def release_stub(self):
        self.dialogs[self.row["conversation_id"]] = self.d

        def release(pane, **kwargs):
            self.assertFalse(kwargs["cancel_check_fn"]())
            self.boss.current_conv_id = None
            return dict(ok=True, clicked=True, reason="released")

        self.boss.release_chat_to_all = Mock(side_effect=release)
        self.row["preview"] = "尚未刷新"

    def test_release_after_two_failures_then_review_and_recheck_exact_turn(self):
        self.release_stub()
        self.poll()
        self.boss.release_chat_to_all.assert_not_called()
        self.poll()
        self.boss.release_chat_to_all.assert_called_once()
        self.assert_idle()
        self.row["preview"] = self.d["messages"][-1]["text"]
        self.poll()
        self.poll()
        self.assertEqual(self.boss.opened_conv_ids, [self.row["conversation_id"]])
        self.assertEqual(len(self.boss.sent_batches), 1)

    def test_no_reopen_after_expiry_or_changed_preview(self):
        self.release_stub()
        self.poll()
        self.poll()
        self.poll()
        self.assert_idle()
        self.now += 121
        self.row["preview"] = self.d["messages"][-1]["text"]
        self.poll()
        self.assert_idle()

    def test_no_release_on_draft_disabled_or_already_sent(self):
        self.release_stub()
        with patch.dict(self.d, draft="人工草稿"):
            self.poll()
            self.poll()
        with patch.dict(self.ctrl.platform_client._daily_mappings[0], reply_enabled=False, auto_reply=False):
            self.poll()
            self.poll()
        self.boss.release_chat_to_all.assert_not_called()
        self.assert_idle()

    def test_one_generation_and_no_extra_pre_submit_scan(self):
        # The adapter already checks the pane inside its send transaction.
        # No additional UIA reread is allowed between generation and submit.
        send = self.boss.send_chat_reply_segments
        reads = self.boss.read_current_chat_dialog
        seen = []
        def submit(segments, **kwargs):
            seen.append((reads.call_count, kwargs.get("allow_inbound_append")))
            self.incoming("追加的内容")
            return send(segments, **kwargs)
        self.boss.send_chat_reply_segments = submit
        self.poll()
        self.poll()
        self.assertEqual(seen, [(2, True)])
        self.assertEqual(len(self.boss.sent_batches), 1)
        self.assertEqual(self.query.call_count, 1)
        self.assertFalse(self.boss.opened_conv_ids)

    def test_matching_text_from_new_unrelated_header_cannot_authorize_recovery(self):
        self.release_stub()
        self.poll()
        self.poll()
        self.row.update(candidate_name="其他示例", preview=self.d["messages"][-1]["text"])
        self.poll()
        self.assert_idle()

if __name__ == "__main__":
    unittest.main()
