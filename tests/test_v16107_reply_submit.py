"""Offline tests. Submit controls, clocks and generation results are synthetic."""
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import followup_reply as fr
from test_beta13_dialog_identity import _FakeClock, _MockUiaNode
from test_v16107_reply import NOW, card, ear, _DummyPlatform, _make_provider, am

be = ear.be


class SubmitGate(TestCase):
    def exercise(self, mode):
        clock = _FakeClock()
        backend = SimpleNamespace(click_chat_point_direct=Mock())
        adapter = be.BossElectronAdapter(backend=backend, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)
        adapter.bound_window = SimpleNamespace(hwnd=1)
        messages = [dict(id="a", role="candidate", text="还在招吗", kind="text")]
        original = dict(ok=True, candidate_name="甲示例", job_title="示例岗位", conversation_id="conv-pane",
                        selected_row_id="conv-original", messages=messages,
                        all_messages=messages + ([card(3599)] if mode == "expire" else []),
                        chat_diagnostics=dict(selected_row_count=1, same_header_identity_count=1),
                        editor_element=_MockUiaNode(be.CT_GROUP), send_button=_MockUiaNode(be.CT_GROUP))
        draft = ""
        reads = 0

        def write(_, value):
            nonlocal draft
            draft = value
            return True

        def read():
            nonlocal reads
            reads += 1
            events = list(original["all_messages"])
            if reads >= 3 and mode == "card":
                events.append(card())
            elif reads >= 3 and mode == "notice":
                events.append(dict(kind="system", role="system", text="对方刚收藏了您的职位"))
            return dict(original, all_messages=events, draft=draft)

        def now():
            return NOW + timedelta(seconds=int(reads >= 3))

        guard = ear.reply_turn_guard(original, ack_clock=now if mode == "expire" else None)
        with (patch.object(adapter, "detect_state", return_value={"state": "workbench_ready"}),
              patch.object(adapter, "read_current_chat_dialog", side_effect=read),
              patch.object(adapter, "_noactivate_scope", side_effect=nullcontext),
              patch.object(adapter, "_write_chat_editor_text", side_effect=write),
              patch.object(be, "_invoke_chat_submit") as submit):
            result = adapter.send_chat_reply_segments(
                ["测试文本"], expected_candidate_name="甲示例", expected_job_title="示例岗位",
                expected_conversation_id="conv-pane", expected_selected_row_id="conv-original",
                turn_check_fn=guard, expected_messages=be._chat_message_identity(original))
        self.assertGreaterEqual(reads, 3)
        self.assertEqual(result.get("detail_reason", result["reason"]), "chat_turn_changed")
        submit.assert_not_called()
        backend.click_chat_point_direct.assert_not_called()

    def test_notice_card_or_expired_before_click(self):
        for mode in ("notice", "card", "expire"):
            with self.subTest(mode=mode):
                self.exercise(mode)

    def test_unknown_lingering_request_blocks_ack(self):
        request = dict(kind="contact_exchange", role="candidate", card_type="wechat_exchange",
                       exchange_state="request", native_id="new")
        self.assertFalse(ear.has_unacknowledged_wechat_exchange(
            dict(all_messages=[dict(request, native_id="old"), card(), request]), now=NOW))

    def test_wechat_receipt_db_scoped_after_restart(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            boss = Mock()
            def controller(folder):
                return ear.ElectronAutoReplyController(
                    boss_adapter=boss, anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
                    platform_client=_DummyPlatform(), config_provider=_make_provider(root),
                    reply_prefs_root=root / folder, reply_db_path=root / "test.db")
            controller("before")._update_conversation_exchange_flags(
                record_owner="one", keys=["shared"], flags={"wechat_exchanged": True}, wechat_ack_sent=True)
            fresh = controller("after")
            self.assertTrue(fresh._has_sent_wechat_ack("shared", record_owner="one"))
            self.assertFalse(fresh._has_sent_wechat_ack("shared", record_owner="two"))

    def test_followup_generation_guard(self):
        target = object.__new__(fr.FollowUpController)
        ar = target.auto_reply = Mock()
        ar._platform_reply_session.return_value = ("owner", 1)
        ar.manual_cooling.return_value = False
        mapping = dict(mapped=True, auto_followup=True, company_id=8, job_id=1)
        ar._resolve_job_mapping.return_value = mapping
        dialog = dict(ok=True, candidate_name="候选人甲", job_title="装配普工", conversation_id="conv-pane",
                      selected_row_id="conv-original", messages=[dict(role="recruiter", text="您好")])
        check = target._followup_send_guard(dialog, mapping, ("owner", 1), lambda: None)
        self.assertIsNone(check())
        ar._resolve_job_mapping.return_value = dict(mapping, auto_followup=False)
        self.assertEqual(check(), "followup_disabled")
        ar._platform_reply_session.return_value = ("owner", 2)
        self.assertEqual(check(), "platform_session_changed")
        cloud = Mock()
        ar._candidate_already_provided_kinds.return_value = set()
        ar._build_cloud_engine.return_value = cloud, Mock()
        for action in ("skip", "manual", "handoff"):
            cloud._generate_via_platform_knowledge.return_value = {"action": action}
            segs, result = target._generate_peer_read_followup_reply(
                dialog=dialog, mapping_info=mapping, conv_id="conv-pane", name_owner="owner")
            self.assertFalse(segs)
            self.assertEqual(result["action"], action)
        for notice in (card(), dict(role="system", text="对方刚收藏了您的职位")):
            result = target._execute_peer_read_followup(
                dialog=dict(dialog, all_messages=dialog["messages"] + [notice]), mapping_info=mapping,
                target_row={}, today_date="", now_iso="", archive_scope="", name_owner="owner",
                run_id="test", cancel_check_fn=lambda: None, operation_session=None)
            self.assertEqual(result["reason"], "system_notice")
