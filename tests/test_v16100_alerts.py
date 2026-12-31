"""Count actual attempts, independent of reminder creation order, without sending reports."""
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import electron_auto_reply as ar
from hosting_sidecar import server
import test_reply_followup_engine as fixtures


class InlineThread:
    def __init__(self, *, target, kwargs, **_):
        self.invoke = lambda: target(**kwargs)

    def start(self):
        self.invoke()


class AlertTests(unittest.TestCase):
    def setUp(self):
        f = self.fixture = fixtures.ManualCooldownTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        s = self.s = server.SidecarServer.__new__(server.SidecarServer)
        s._lock = threading.RLock()
        s._logs, s._log_seq = [], 0
        s._skip_recent, s._skip_report_at, s._skip_alert_at = {}, {}, {}
        s.emit_event = Mock()
        self.reports = []
        s._safe_auto_report = lambda **kw: self.reports.append(kw)
        self.ctrl = f.ctrl
        self.ctrl._on_log = lambda level, msg: s.log(level, "auto_reply", msg)
        self.enterContext(patch.object(server, "threading", SimpleNamespace(Thread=InlineThread)))

    def test_coworker_alert_carries_only_allowlisted_evidence(self):
        for detail in ("panel_unavailable", "unknown_detail", "time_unreadable"):
            self.s.log("warning", "electron_greeting_loop",
                       f"已跳过当前候选人 coworker_detail={detail} skip_issue=coworker_incomplete")
        self.assertEqual(len(self.reports), 2)
        self.assertEqual(self.reports[0]["context_json"]["coworker_detail"], "panel_unavailable")
        self.assertEqual(self.reports[1]["context_json"]["coworker_detail"], "time_unreadable")
        self.assertEqual(len(self.reports[1]["context_json"]["trigger_times"]), 3)
        self.assertNotIn("unknown_detail", str(self.reports))

    def test_open_failure_not_counted_twice_even_when_handoff_precedes_skip(self):
        f = self.fixture
        f.boss.open_chat_conversation = Mock(return_value={
            "ok":False, "reason":"conversation_switch_timeout", "detail_reason":"no_open_chat_dialog",
        })
        self.ctrl.process_unread_round(max_conversations=2)
        self.assertEqual(self.ctrl._stats["handoffs"], 2)
        self.assertEqual(self.ctrl._stats["skipped"], 2)
        self.assertEqual(len(self.s._skip_recent["conversation_open_failed"]), 2)
        self.assertEqual(len(self.reports), 1)
        self.assertEqual(self.reports[0]["context_json"]["open_detail"], "no_open_chat_dialog")
        self.assertIn("未出现对话内容", self.reports[0]["title"])
        f.now += 200
        self.ctrl.process_unread_round(max_conversations=1)
        self.assertEqual([r["context_json"]["repeat_window"] for r in self.reports], ["single","3in30"])
        self.assertEqual(self.reports[1]["context_json"]["open_detail"], "no_open_chat_dialog")

    def test_receipt_lock_and_handoff_are_one_attempt(self):
        f = self.fixture
        f.boss.send_chat_reply_segments = Mock(return_value={
            "ok":False, "reason":"conversation_changed_during_send", "detail_reason":"conversation_id_mismatch",
            "receipt_state":"selection_missing_unstable", "sent_texts":[], "pending_verification":True,
        })
        self.ctrl.process_unread_round(max_conversations=2)
        self.assertEqual(f.boss.send_chat_reply_segments.call_count, 2)
        self.assertEqual(self.ctrl._stats["handoffs"], 2)
        self.assertEqual(len(self.ctrl._unconfirmed_turns), 2)
        self.assertEqual(len(self.s._skip_recent["reply_receipt_unconfirmed"]), 2)
        self.assertEqual(len(self.reports), 1)
        self.assertEqual(self.reports[0]["context_json"]["receipt_detail"], "selection_missing_unstable")
        self.assertFalse(self.reports[0]["include_recent_logs"])
        self.assertNotIn("甲示例", str(self.reports))
        f.now += 200
        self.ctrl.process_unread_round(max_conversations=2)
        self.assertEqual(f.boss.send_chat_reply_segments.call_count, 2)
        self.assertEqual(len(self.s._skip_recent["reply_receipt_unconfirmed"]), 2)

    def test_wechat_handoff_before_technical_skip(self):
        f = self.fixture
        f.rows[1]["is_unread"] = False
        f.boss.send_chat_reply_segments = Mock(return_value={
            "ok":False, "reason":"conversation_changed_during_send", "detail_reason":"conversation_id_mismatch",
            "sent_texts":[], "submit_unconfirmed":True,
        })
        with patch.object(ar, "has_unacknowledged_wechat_exchange", return_value=True):
            self.ctrl.process_unread_round(max_conversations=1)
        self.assertEqual(len(self.ctrl._uncertain_acks), 1)
        self.assertEqual(self.ctrl._stats["handoffs"], 1)
        self.assertEqual(len(self.s._skip_recent["reply_receipt_unconfirmed"]), 1)
        self.assertEqual(self.reports[0]["context_json"]["receipt_detail"], "conversation_id_mismatch")

    def test_untrusted_detail_does_not_escape_or_increment_from_info(self):
        self.s.log("info", "auto_reply", "已加入人工待办 skip_issue=conversation_open_failed")
        self.assertEqual(self.s._skip_recent, {})
        self.s.log("warning", "auto_reply", "已跳过 receipt_detail=不应上传 skip_issue=reply_receipt_unconfirmed")
        self.assertNotIn("不应上传", str(self.reports))
        self.assertNotIn("receipt_detail", self.reports[0]["context_json"])
        self.assertEqual(ar._receipt_detail({"receipt_state":"read_error_fakeSecret"}), "read_error")
        self.assertEqual(ar._receipt_detail({"reason":"chat_editor_write_failed","sent_texts":["示例"]}), "partial_sent")
        self.assertEqual(ar._receipt_detail({"detail_reason":"unsafe"}), "other")

    def test_standalone_unmapped_still_reported_once(self):
        self.fixture.rows[0].update(job_title="未绑定岗位", preview="原始描述")
        self.ctrl.process_unread_round(max_conversations=1)
        self.assertEqual(len(self.s._skip_recent["job_not_mapped"]), 1)
        self.assertEqual(self.reports[0]["context_json"]["code"], "job_not_mapped")
        self.assertNotIn("原始描述", str(self.reports))
