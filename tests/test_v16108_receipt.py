"""Offline synthetic submissions only. Never use desktop automation or a live network."""
from __future__ import annotations

from copy import deepcopy
from contextlib import closing
import sqlite3
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
import uuid

from test_beta12_eight_improvements import _DummyPlatform, _make_provider, am, ear
from hosting_sidecar.server import SidecarServer, protocol
from operation_counts import OperationCounts
import reply_receipts as rr


def seed_receipt(db_path, records_account, dialog, text, confirmed=(), age=0, person=""):
    """Add one encrypted record to an explicitly supplied isolated test database."""
    token = uuid.uuid4().hex
    rr.ReceiptBook(db_path).put(records_account, token, dialog, text, confirmed=confirmed,
                               total=len(confirmed)+1, person=person, created=time.time()-age)
    return token


def dialog():
    return dict(ok=True, candidate_name="匿名甲", job_title="测试岗位", native_account_id="acc",
                native_candidate_id="uid", native_conversation_id="native", conversation_id="local",
                selected_row_id="conv-test", messages=[
                    dict(id="aid:anchor", native_id="fixture-in", role="candidate", text="想了解排班")],
                draft="")


def after(before, text="请看时间安排"):
    return dict(before, messages=before["messages"]+[
        dict(id="aid:new", native_id="fixture-out", role="recruiter", text=text)])


class Evidence(unittest.TestCase):
    def test_only_same_native_and_genuine_addition(self):
        before = dialog()
        proof = rr.snapshot(before, "请看时间安排")
        good = after(before)
        self.assertEqual(rr.evidence(proof, good)[0], "sent")
        for key in ("native_account_id", "native_conversation_id", "native_candidate_id",
                    "candidate_name", "job_title"):
            for value in ("other", ""):
                self.assertNotEqual(rr.evidence(proof, dict(good, **{key:value}))[0], "sent")
        for changed in (before, after(before, "不同消息"), after(good), dict(good, draft="草稿"),
                        dict(good, closed=True), dict(good, native_identity_conflict=True)):
            self.assertNotEqual(rr.evidence(proof, changed)[0], "sent")
        for key, value in (("native_id", "fixture-in"), ("role", "candidate"), ("kind", "contact_exchange")):
            altered = deepcopy(good)
            altered["messages"][-1][key] = value
            self.assertNotEqual(rr.evidence(proof, altered)[0], "sent")
        self.assertFalse(rr.eligible(rr.snapshot(dict(before, messages=[]), "请看时间安排")))

    def test_probe_never_opens_and_requires_two_samples(self):
        before = dialog()
        proof = rr.snapshot(before, "请看时间安排")
        adapter = Mock()
        adapter.detect_state.return_value = {"state": "workbench_ready"}
        adapter.detect_boss_app_error_window.return_value = False
        adapter.read_current_chat_dialog.side_effect = [after(before), after(before),
                                                       after(before), dict(after(before), draft="编辑中")]
        with patch.object(ear.be.BossElectronAdapter, "monitor_view", return_value=adapter), patch("time.sleep"):
            self.assertEqual(rr._probe(proof), "sent")
            self.assertEqual(rr._probe(proof), "draft")
        adapter.open_chat_conversation.assert_not_called()
        adapter.send_chat_reply_segments.assert_not_called()


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.boss = Mock()
        self.person = ("synthetic-person", 1)
        self.counts = OperationCounts(self.root/"counts.db", lambda:self.person, lambda:1)
        self.platform = _DummyPlatform()
        self.enterContext(patch.object(rr, "recheck", return_value="account"))
        self.platform.notify_xiaoba = Mock()
        self.start()
        self.before = dialog()
        self.sent = "请看时间安排"

    def start(self):
        self.c = ear.ElectronAutoReplyController(
            boss_adapter=self.boss, anomaly_monitor=am.AnomalyMonitor(boss_adapter=self.boss),
            platform_client=self.platform, config_provider=_make_provider(self.root),
            reply_prefs_root=self.root/"prefs", reply_db_path=self.root/"reply.db",
            operation_counts=self.counts)
        self.book = self.c.receipts
        self.owner = self.book._owner()
        self.s = SidecarServer.__new__(SidecarServer)
        self.s.auto_reply_controller = self.c
        self.s._assert_not_guest_for_reply = Mock()
        self.s._business_record_access = Mock(return_value=(None, "owner-beta12", self.owner))
        self.s._broadcast_live_run_state = Mock()

    def send(self, prior=(), *, ack=False):
        self.token = uuid.uuid4().hex
        def submit(parts, *, on_submitting, **kwargs):
            on_submitting(self.before, self.sent, list(prior))
            return dict(ok=False, reason="send_receipt_unconfirmed", pending_verification=True,
                        sent_texts=list(prior), receipt_state="bubble_not_visible", receipt_polls=3)
        self.boss.send_chat_reply_segments = Mock(side_effect=submit)
        result = rr.submit(self.c, self.boss, self.before, [*prior,self.sent], token=self.token,
                           fp="fixture-turn", run_id="run", source="auto_rag", row=self.before,
                           question="想了解排班", ack=ack)
        self.assertEqual(result["receipt_token"], self.token)
        self.c._review_skipped_result(self.before, self.c._platform_reply_session(), result)
        self.assertEqual(self.boss.send_chat_reply_segments.call_count, 1)

    def resolve(self, action):
        return self.s._rpc_reply_receipt_resolve(dict(
            records_account=self.owner, token=self.token, action=action))

    def test_restart_recovers_submission_without_handoff_once(self):
        seed_receipt(self.book.path, self.owner, self.before, self.sent, age=60)
        self.start()
        self.book.restore()
        self.book.restore()
        with closing(sqlite3.connect(self.book.path)) as db, db:
            self.assertEqual(db.execute("SELECT issue_kind,hits FROM handoff_issues").fetchall(),
                             [("reply_receipt_unconfirmed", 1)])
        self.boss.send_chat_reply_segments.assert_not_called()

    def test_corrupt_receipt_cannot_starve_other_rows_or_loop(self):
        broken = seed_receipt(self.book.path, self.owner, self.before, self.sent, age=60)
        with closing(sqlite3.connect(self.book.path)) as db, db:
            db.execute("UPDATE reply_receipts SET payload=X'' WHERE token=?", (broken,))
        seed_receipt(self.book.path, self.owner, dict(self.before, native_account_id=""), self.sent, age=80)
        self.book._tick()
        self.book._tick()
        self.assertEqual(len(self.book.items(self.owner)), 2)
        self.assertTrue(self.book.items(self.owner)[0]["unavailable"])
        with closing(sqlite3.connect(self.book.path)) as db, db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reply_receipts WHERE detail='manual_only'").fetchone()[0], 2)
        self.boss.send_chat_reply_segments.assert_not_called()

    def test_encrypted_list_and_manual_sent_replay_once(self):
        self.send()
        self.assertNotIn(self.sent.encode(), self.book.path.read_bytes())
        self.assertNotIn(json.dumps(self.sent).encode(), self.book.path.read_bytes())
        with self.assertRaises(protocol.ProtocolError):
            self.s._rpc_reply_receipts({"records_account": "other"})
        listing = self.s._rpc_reply_receipts({"records_account": self.owner})["items"]
        self.assertEqual(listing[0]["preview"], self.sent)
        self.assertEqual(listing[0]["submitted"], 1)
        self.assertTrue(self.resolve("sent")["resolved"])
        self.assertFalse(self.resolve("sent")["resolved"])
        self.assertEqual(len(self.c._open_preferences().data["sent_replies"]), 1)
        self.assertEqual(self.counts.current()["replied"], 1)
        self.assertEqual(self.c._stats["replied"], 1)
        self.assertFalse(self.book.items(self.owner))
        self.assertEqual(self.boss.send_chat_reply_segments.call_count, 1)
        self.platform.notify_xiaoba.assert_not_called()

    def test_not_sent_suppresses_original_turn_only_after_restart(self):
        self.send()
        self.assertTrue(self.resolve("not_sent")["resolved"])
        self.start()
        self.assertEqual(self.counts.current()["replied"], 0)
        self.assertEqual(self.c._receipt_block(self.before), "resolved")
        changed = deepcopy(self.before)
        changed["messages"][0]["native_id"] = "new-turn"
        self.assertFalse(self.c._receipt_block(changed))
        self.assertFalse(self.book.items(self.owner))
        self.assertFalse(self.c._open_preferences().data.get("sent_replies"))

    def test_partial_confirmation_keeps_only_delivered_parts(self):
        self.send(["第一段"])
        item = self.book.items(self.owner)[0]
        self.assertEqual((item["state"],item["confirmed"],item["segments"]), ("partial",1,2))
        self.assertTrue(self.resolve("not_sent")["resolved"])
        saved = self.c._open_preferences().data["sent_replies"][0]
        self.assertEqual(saved["reply_text"], "第一段")
        self.assertEqual(self.counts.current()["replied"], 1)

    def test_restart_delayed_10_20_only_verify_never_submit(self):
        self.send()
        self.start()
        self.assertTrue(self.c._receipt_locked(self.before, "other-fp"))
        created = self.book.rows(self.owner)[0]["created"]
        with patch.object(rr, "recheck", side_effect=["missing", "sent"]) as check:
            with patch.object(rr.time, "time", return_value=created+9):
                self.book._tick()
                check.assert_not_called()
            with patch.object(rr.time, "time", return_value=created+10):
                self.book._tick()
                self.assertEqual(self.book.items(self.owner)[0]["attempts"], 1)
            with patch.object(rr.time, "time", return_value=created+20):
                self.book._tick()
                self.book._tick()
            self.assertEqual(check.call_count, 2)
        self.assertEqual(self.boss.send_chat_reply_segments.call_count, 1)
        self.assertEqual(self.counts.current()["replied"], 1)
        self.assertEqual(self.c._open_preferences().data["sent_replies"][0]["reply_text"], self.sent)

    def test_unverified_keeps_lock_and_does_not_replay(self):
        self.send()
        with patch.object(rr, "recheck", return_value="identity"):
            self.assertFalse(self.resolve("verify")["resolved"])
        self.assertTrue(self.c._receipt_locked(self.before, "fixture-turn"))
        self.assertEqual(self.counts.current()["replied"], 0)
        self.assertEqual(self.boss.send_chat_reply_segments.call_count, 1)

    def test_manual_action_requires_original_boss_account(self):
        self.send()
        with patch.object(rr, "recheck", return_value="identity") as check:
            for action in ("sent", "not_sent"):
                self.assertFalse(self.resolve(action)["ok"])
                check.assert_called_with({"account": "acc"})
        self.assertEqual(self.book.items(self.owner)[0]["token"], self.token)
        self.assertEqual(self.counts.current()["replied"], 0)

    def test_ack_lock_survives_restart(self):
        self.before["all_messages"] = self.before["messages"] + [
            dict(role="system", kind="contact_exchange", native_id="test-card", exchange_state="exchanged")]
        self.send(ack=True)
        self.start()
        self.assertEqual(self.c._receipt_block(self.before, ack=True), self.token)
        self.assertTrue(self.resolve("sent")["resolved"])
        self.assertTrue(self.c._has_sent_wechat_ack("native", record_owner=self.owner))

    def test_no_original_native_id_requires_manual_same_person_no_boss_access(self):
        self.before["native_account_id"] = ""
        self.send()
        with patch.object(rr, "recheck", side_effect=AssertionError("no BOSS access")):
            self.assertFalse(self.resolve("verify")["resolved"])
            self.person = ("another", 2)
            self.assertFalse(self.resolve("sent")["resolved"])
            self.person = ("synthetic-person", 3)
            self.assertTrue(self.resolve("sent")["resolved"])
        self.assertEqual(self.counts.current()["replied"], 1)
        self.assertEqual(self.boss.send_chat_reply_segments.call_count, 1)
        self.platform.notify_xiaoba.assert_not_called()

    def test_confirmed_before_postcheck_error_is_not_unconfirmed(self):
        def interrupted(parts, on_submitting):
            on_submitting(self.before, parts[0], [])
            return dict(ok=False, reason="receipt_postcheck_failed", confirmed_after_interrupt=True, sent_texts=parts)
        self.boss.send_chat_reply_segments = Mock(side_effect=interrupted)
        result = rr.submit(self.c, self.boss, self.before, [self.sent], token=uuid.uuid4().hex,
                           fp="turn", run_id="run", source="auto_rag", row=self.before, question="")
        self.assertTrue(result["confirmed_only"])
        self.assertFalse(result["pending_verification"])
        self.assertFalse(self.book.items(self.owner))
        self.assertEqual(self.counts.current()["replied"], 1)
