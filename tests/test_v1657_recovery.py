"""Offline regressions for cleared BOSS badges. No real window or network."""
import unittest
from unittest.mock import Mock
import test_reply_followup_engine as fixtures
import test_beta6_codex_15_findings as live
import test_electron_greeting_loop as loop_tests
import platform_client as pc


class RecoveryTests(unittest.TestCase):
    setUp = fixtures.ManualCooldownTests.setUp

    def prepare(self, failures=2, composite=False, native_message=True):
        self.rows[1]["is_unread"] = False
        if composite:
            old = self.a
            self.a = "conv-row-test"
            self.dialogs[self.a] = self.dialogs.pop(old)
            self.rows[0].update(conversation_id=self.a, native_conversation_id="", identity_source="composite")
            self.dialogs[self.a].update(conversation_id="conv-pane", selected_row_id="", native_conversation_id="")
        if native_message:
            self.dialogs[self.a]["messages"][0]["native_id"] = "fixture-original"
        self.boss.on_open_hook = lambda cid: self.rows[0].update(is_unread=False)
        platform = self.ctrl.platform_client
        query = platform.query_knowledge
        self.failures = failures
        def respond(*args, **kwargs):
            if self.failures > 0:
                self.failures -= 1
                raise pc.PlatformClientError("synthetic", code="network_error", retryable=True)
            return query(*args, **kwargs)
        platform.query_knowledge = Mock(side_effect=respond)
        self.ctrl.process_unread_round(max_conversations=1)
        self.assertFalse(self.rows[0]["is_unread"])
        self.boss.current_conv_id = self.b
        self.now += 30

    def test_inline_same_pane_no_native_no_second_click(self):
        self.prepare(1, True, False)
        self.assertEqual(self.boss.opened_conv_ids, [self.a])
        self.assertEqual([cid for cid,_ in self.boss.sent_batches], [self.a])
        self.assertFalse(self.ctrl.recovery_due())

    def test_retry_unselected_composite_with_native_message_and_no_badge(self):
        self.prepare(composite=True)
        self.assertTrue(self.ctrl.recovery_due())
        self.assertEqual(self.ctrl.status()["recovery_items"][0]["attempts"], 2)
        self.ctrl.process_unread_round()
        self.ctrl.process_unread_round()
        self.assertEqual([cid for cid,_ in self.boss.sent_batches], [self.a])
        self.assertFalse(self.ctrl.status()["recovery_items"])

    def test_weak_composite_never_reopens_and_expires(self):
        self.prepare(2,True,False)
        self.ctrl.process_unread_round()
        self.assertEqual(self.boss.opened_conv_ids, [self.a])
        self.now += 601
        self.assertFalse(self.ctrl.recovery_due())
        self.assertTrue(self.ctrl.status()["recovery_items"][0]["review"])

    def test_cross_account(self):
        self.prepare()
        self.boss.read_bound_native_account_id = lambda: "other"
        self.ctrl.process_unread_round()
        self.assertEqual(self.boss.opened_conv_ids,[self.a])
        self.assertFalse(self.boss.sent_batches)

    def test_same_name_and_job_collision(self):
        self.prepare(composite=True)
        self.rows[1]["candidate_name"] = self.rows[0]["candidate_name"]
        self.ctrl.process_unread_round()
        self.assertEqual(self.boss.opened_conv_ids,[self.a])
        self.assertFalse(self.boss.sent_batches)

    def test_mapping_change(self):
        self.prepare()
        self.ctrl.platform_client._daily_mappings[0]["job_id"] += 1
        self.ctrl.process_unread_round()
        self.assertFalse(self.boss.sent_batches)

    def test_partial_and_unknown_not_retried(self):
        self.boss.send_chat_reply_segments = Mock(return_value=dict(ok=False,reason="send_receipt_unconfirmed",
            pending_verification=True, sent_texts=["测试"]))
        self.prepare(0)
        self.ctrl.process_unread_round()
        self.assertEqual(self.boss.send_chat_reply_segments.call_count,1)
        self.assertFalse(self.ctrl.recovery_due())
        self.assertTrue(self.ctrl.status()["recovery_items"][0]["review"])

    def test_retry_limit(self):
        self.prepare(9)
        for i in range(5):
            self.ctrl.process_unread_round()
            self.now += 100
        self.assertEqual(self.ctrl.platform_client.query_knowledge.call_count,3)
        self.assertTrue(self.ctrl.status()["recovery_items"][0]["review"])
        self.assertFalse(self.ctrl.recovery_due())

    def test_unauthorized_no_retry(self):
        self.ctrl.platform_client.query_knowledge=Mock(side_effect=pc.PlatformClientError("test",status_code=403))
        self.prepare(0)
        self.assertFalse(self.ctrl.recovery_due())
        self.assertFalse(self.boss.sent_batches)

    def test_own_message(self):
        self.prepare()
        self.dialogs[self.a]["messages"].append(dict(role="recruiter", text="已回复"))
        self.ctrl.process_unread_round()
        self.assertFalse(self.boss.sent_batches)

    def test_new_candidate_turn(self):
        self.prepare()
        self.dialogs[self.a]["messages"].append(dict(role="candidate", text="新消息"))
        self.ctrl.process_unread_round()
        self.assertFalse(self.boss.sent_batches)

    def test_draft(self):
        self.prepare()
        self.dialogs[self.a]["draft"] = "人工输入"
        self.ctrl.process_unread_round()
        self.assertFalse(self.boss.sent_batches)

    def test_closed(self):
        self.prepare()
        self.dialogs[self.a]["closed"] = True
        self.ctrl.process_unread_round()
        self.assertFalse(self.boss.sent_batches)

    def test_same_text_other_message_id(self):
        self.prepare(composite=True)
        self.dialogs[self.a]["messages"][0]["native_id"]="other"
        self.ctrl.process_unread_round()
        self.assertFalse(self.boss.sent_batches)

    def test_session_change(self):
        self.prepare()
        self.ctrl.platform_client.reply_session_stamp=lambda:("owner-test",2)
        self.ctrl.process_unread_round()
        self.assertFalse(self.boss.sent_batches)
        self.assertFalse(self.ctrl.status()["recovery_items"])

    def test_badge_still_visible_send_once(self):
        self.prepare()
        self.rows[0]["is_unread"]=True
        self.ctrl.process_unread_round()
        self.rows[0]["is_unread"]=True
        self.ctrl.process_unread_round()
        self.assertEqual(len(self.boss.sent_batches),1)


class ClosedTests(unittest.TestCase):
    def test_history_versus_live_banner(self):
        adapter,*_=live._build_live_chat_adapter(initial_question="沟通职位已关闭是什么意思")
        self.assertFalse(adapter.read_current_chat_dialog()["closed"])
        doc=adapter.backend.element_from_hwnd(1)
        doc._children[-1]._children.append(live._MockUiaNode(live.be.CT_TEXT,name="对方已关闭沟通",
            bounds=dict(x=570,y=690,width=190,height=30)))
        adapter.backend.get_raw_view_walker().link(doc)
        self.assertTrue(adapter.read_current_chat_dialog()["closed"])


class CombinedTests(unittest.TestCase):
    setUp=loop_tests.ElectronGreetingLoopTests.setUp
    tearDown=loop_tests.ElectronGreetingLoopTests.tearDown
    _build_loop=loop_tests.ElectronGreetingLoopTests._build_loop

    def test_due_without_badge(self):
        h=loop_tests._MockBossHarness([])
        loop=self._build_loop(loop_tests._write_job_md(self.tmp_dir), h)
        loop.config.auto_reply_enabled=True
        h.read_unread_chat_badge=Mock(return_value=0)
        loop._auto_reply_due=lambda: True
        loop._auto_reply_handler=Mock(return_value={"navigated_chat":False})
        loop._ensure_recommend_ready=Mock()
        summary=loop_tests.egl.LoopSummary(loop.run_id,"","running","",1,False)
        loop._maybe_interleave_auto_reply(summary,trigger="batch_boundary")
        loop._auto_reply_handler.assert_called_once()

    def test_pre_followup_once_then_restore_recommend(self):
        h=loop_tests._MockBossHarness([])
        loop=self._build_loop(loop_tests._write_job_md(self.tmp_dir), h)
        summary=loop_tests.egl.LoopSummary(loop.run_id,"","running","",1,False)
        sequence=[]
        loop._ensure_recommend_ready=lambda *a,**kw: sequence.append("recommend")
        loop._run_before_greeting(summary)
        self.assertEqual(sequence,[])
        loop.before_greeting=lambda cancelled: sequence.append("followup") or "completed"
        loop._run_before_greeting(summary)
        loop._run_before_greeting(summary)
        self.assertEqual(sequence,["followup","recommend"])

    def test_failed_pre_followup_never_continues_to_greet(self):
        h=loop_tests._MockBossHarness([])
        loop=self._build_loop(loop_tests._write_job_md(self.tmp_dir), h)
        summary=loop_tests.egl.LoopSummary(loop.run_id,"","running","",1,False)
        loop.before_greeting=lambda cancelled: "frozen"
        loop._ensure_recommend_ready=Mock()
        with self.assertRaises(loop_tests.egl._LoopHalt):
            loop._run_before_greeting(summary)
        loop._ensure_recommend_ready.assert_not_called()

    def test_start_hook_waits_and_forwards_cancel(self):
        import threading
        from types import SimpleNamespace
        runner=Mock()
        fake=SimpleNamespace(_terminating=threading.Event(),log=Mock(),followup_controller=runner,
            platform_client=SimpleNamespace(is_guest=False),anomaly_monitor=Mock(active_alert_dict=lambda:None))
        def start(trigger, on_finished):
            self.assertEqual(trigger,"before_greeting")
            runner.signal_stop.side_effect=lambda: on_finished({"state":"stopped"})
            return {"state":"running"}
        runner.start.side_effect=start
        stop=iter([None, "cancelled"])
        self.assertEqual(fixtures.SidecarServer._before_greeting_followup(fake,lambda:next(stop)), "stopped")
        runner.signal_stop.assert_called_once()
