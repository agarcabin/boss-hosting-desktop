"""Account boundaries for chat details. Synthetic data, no cloud requests."""
import contextlib
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_beta23_desktop_upgrades import _make_server


class ChatOwnerTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.server = _make_server(Path(tmp.name))
        self.addCleanup(self.server.shutdown, timeout_seconds=.3)
        self.server.platform_client.fetch_candidate_chat_history = None
        self.ctrl = self.server.auto_reply_controller
        _, _, self.owner = self.server._business_record_access(strict=True, require_native=True)
        self.params = dict(records_account=self.owner, conversation_id="chat-a",
                           conversation_key="chat-a", candidate_uid="uid-a",
                           candidate_name="同名示例", job_title="合成岗位", record_id="entry-a")

    def exchange(self, user, **flags):
        self.ctrl._update_conversation_exchange_flags(
            record_owner=user, keys=["chat-a"], candidate_uid="uid-a",
            candidate_name="同名示例", job_title="合成岗位", flags=flags)

    def test_owned_list_and_opened_chat_agree_despite_legacy_key_collision(self):
        self.exchange(self.owner, phone_exchanged=True)
        self.exchange("other", wechat_exchanged=True, exchanged_wechat="other_wx")
        self.exchange("", wechat_exchanged=True, exchanged_wechat="legacy_wx")
        row = self.server._rpc_reply_records_list(dict(
            records_account=self.owner, dashboard_metric="exchanged", scope="all"))["sent_records"][0]
        self.assertTrue(row["phone_exchanged"])
        self.assertFalse(row["wechat_exchanged"])
        for key in (self.owner, ""):
            detail = self.server._rpc_reply_conversation_detail(
                dict(self.params, record_id=row["id"], records_account=key))
            self.assertTrue(detail["phone_exchanged"])
            self.assertFalse(detail["wechat_exchanged"])
            self.assertIsNone(detail["exchanged_wechat"])
        self.exchange(self.owner, wechat_exchanged=True, exchanged_wechat="owned_wx")
        self.assertEqual(self.server._rpc_reply_conversation_detail(self.params)["exchanged_wechat"], "owned_wx")

    def test_messages_receipts_resumes_and_handoffs(self):
        for user, text in [(self.owner, "当前账号可见"), ("", "无主记录"), ("other", "其他账号")]:
            self.ctrl.record_conversation_messages(
                messages=[dict(client_message_id="m-" + user, direction="candidate", content=text)],
                conv_id="chat-a", candidate_name="同名示例", record_owner=user)
            self.ctrl.record_auto_sent_ledger(dialog={}, conv_id="chat-a", segments=[text + "回执"],
                                              full_text=text + "回执", record_owner=user)
        with contextlib.closing(sqlite3.connect(self.server.reply_db_path)) as db, db:
            # Today's ledger writer fills in a missing owner from the session.
            # Simulate rows created before that owner field existed.
            db.execute("UPDATE auto_sent_ledger SET record_owner='' WHERE raw_text=?", ("无主记录回执",))
            db.execute("""INSERT INTO resume_backfill_cache
                (record_owner,dedup_key,candidate_uid,resume_image_url,updated_at)
                VALUES ('','legacy','uid-a','https://invalid.test/legacy','2026-12-29')""")
            db.execute("""CREATE TABLE IF NOT EXISTS handoffs
                (conversation TEXT, question TEXT, reason TEXT, source TEXT,
                 created REAL, updated REAL, candidate_name TEXT)""")
            db.execute("""INSERT INTO handoffs
                (conversation,question,reason,source,created,updated,candidate_name)
                VALUES ('chat-a','无主记录','待核对','合成岗位',123,123,'同名示例')""")
        result = self.server._rpc_reply_conversation_detail(self.params)
        self.assertIn("当前账号可见", str(result["messages"]))
        self.assertIn("当前账号可见回执", str(result["messages"]))
        self.assertNotIn("无主记录", str(result))
        self.assertNotIn("其他账号", str(result))
        self.assertFalse(result["has_resume_image"])
        self.assertFalse(result["handoff"])

    def test_legacy_preferences_filtered_before_merge(self):
        for user in ("", "other", self.owner):
            data = dict(conversation_exchange_status={
                "chat-a": dict(record_owner=user, wechat_exchanged=True, exchanged_wechat="example_wx")})
            with patch.object(self.server, "_open_reply_preferences") as prefs:
                prefs.return_value.data = data
                result = self.server._rpc_reply_conversation_detail(self.params)
                self.assertEqual(result["wechat_exchanged"], user == self.owner)

    def test_scoped_chat_cannot_match_by_display_name_alone(self):
        self.ctrl.record_conversation_messages(
            messages=[dict(client_message_id="other-key", direction="candidate", content="另一个人")],
            conv_id="different", candidate_name="同名示例", job_title="合成岗位", record_owner=self.owner)
        detail = self.server._rpc_reply_conversation_detail(
            dict(records_account=self.owner, candidate_name="同名示例", job_title="合成岗位"))
        self.assertFalse(detail["messages"])
