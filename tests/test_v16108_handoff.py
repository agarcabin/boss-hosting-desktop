"""All data and BOSS calls in these tests are synthetic and local."""
import contextlib
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from hosting_sidecar import protocol
import reply_handoffs
from test_beta23_desktop_upgrades import _make_server
import test_reply_followup_engine as fixture


class PendingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.s = _make_server(Path(temp.name))
        self.ctrl = self.s.auto_reply_controller
        self.session = self.ctrl._platform_reply_session()
        self.owner = self.s._business_record_access(strict=True, require_native=True)[2]
        self.row = dict(conversation_id="conv-fixture", native_conversation_id="fixture-thread",
                        native_account_id="fixture-account", candidate_name="合成测试甲",
                        job_title="模拟未绑定", preview="备忘不可入库", date="11:22", is_unread=True)
        self.params = dict(records_account=self.owner, scope="all")

    def submit(self, issue="job_not_mapped", **fields):
        self.ctrl._queue_skipped_handoff(dict(self.row, **fields), self.session, issue)

    def rows(self, **params):
        return self.s._rpc_reply_records_list({**self.params, **params})["takeovers"]

    def counts(self):
        with contextlib.closing(self.s._open_ledger()) as db:
            return self.s._compute_metrics_by_scope(db, record_owner=self.owner)["total"]

    def test_same_turn_single_task_persistent_silence_and_completion(self):
        for _ in range(4):
            self.submit()
        task, = self.rows()
        self.assertEqual(task["hits"], 4)
        self.assertTrue(task["conversation_key"])
        self.assertTrue(task["first_seen"])
        self.assertTrue(task["last_seen"])
        self.assertEqual(task["issue_kind"], "job_not_mapped")
        self.assertFalse(task["muted"])
        self.assertNotIn(self.row["preview"], str(task))
        self.assertEqual(self.counts()["pending_takeover_unread"], 1)
        clear = self.s._rpc_reminders_clear_manual(dict(self.params, scope="reply"))
        self.assertEqual(clear["remaining_reply_takeovers"], 0)
        self.ctrl._skip_handoff_turns.clear()
        self.submit()
        self.assertEqual(self.s._rpc_reply_takeovers_list(self.params)["handoffs"], [])
        task2, = self.rows(dashboard_metric="pending_takeover")
        self.assertTrue(task2["muted"])
        self.assertEqual((task2["token"], task2["hits"]), (task["token"], 5))
        self.assertEqual(self.counts()["pending_takeover"], 1)
        self.assertEqual(self.counts()["pending_takeover_unread"], 0)
        self.assertTrue(self.s._rpc_reply_handoff_resolve(dict(self.params, token=task2["token"]))["resolved"])
        self.submit()
        self.assertEqual(self.rows(), [])
        self.submit(preview="新问题")
        fresh, = self.rows()
        self.assertNotEqual(fresh["token"], task["token"])
        self.assertFalse(fresh["muted"])
        self.assertFalse(self.s._rpc_reply_handoff_resolve(dict(self.params, token=task["token"]))["resolved"])
        self.assertEqual(self.counts()["pending_takeover_unread"], 1)

    def test_other_account_and_protected_receipt(self):
        self.submit()
        receipt = "f" * 32
        self.submit("reply_receipt_unconfirmed", _receipt_token=receipt)
        rows = self.rows()
        self.assertEqual(len(rows), 2)
        task = next(r for r in rows if r["receipt_token"])
        self.assertEqual(task["receipt_token"], receipt)
        self.assertFalse(self.s._read_reply_takeovers("other", include_muted=True)["handoffs"])
        with self.assertRaises(protocol.ProtocolError):
            self.s._rpc_reply_handoff_resolve(dict(records_account="other", token=task["token"]))
        with self.assertRaises(protocol.ProtocolError):
            self.s._rpc_reminders_clear_manual(dict(records_account="other", scope="reply"))
        self.assertEqual(self.s._clear_reply_handoffs_in_db("", cleared_at_ts=10), 0)
        self.assertEqual(self.counts()["pending_takeover_unread"], 2)
        self.assertFalse(self.s._rpc_reply_handoff_resolve(dict(self.params, token=task["token"]))["resolved"])
        self.s._rpc_reminders_clear_manual(dict(self.params, scope="all"))
        self.assertTrue(all(r["muted"] for r in self.rows()))
        self.assertFalse(self.ctrl._clear_receipt_handoff("other", {"_receipt_token": receipt}))
        self.assertTrue(self.ctrl._clear_receipt_handoff(self.owner, {"_receipt_token": receipt}))
        self.assertEqual([r["issue_kind"] for r in self.rows()], ["job_not_mapped"])

    def test_ambiguous_issue_renewal_and_stale_token(self):
        self.submit("ambiguous_job_title")
        old, = self.rows()
        self.s._rpc_reminders_clear_manual(dict(self.params, scope="reply"))
        self.submit("ambiguous_job_title", preview="模拟下一条")
        new, = self.rows()
        self.assertFalse(new["muted"])
        self.assertEqual(old["first_seen"], new["first_seen"])
        self.assertNotEqual(old["token"], new["token"])
        self.assertFalse(self.s._rpc_reply_handoff_resolve(dict(self.params, token=old["token"]))["resolved"])
        self.assertEqual(len(self.rows()), 1)

    def test_duplicate_details_refresh_without_resetting_mute_or_creating_a_second_task(self):
        from test_v16108_mapping import card, config, platform_mod
        title = self.row["job_title"]
        a, b = card(title, "one"), card(title, "two")
        self.s._published_jobs = [a, b]
        self.s._published_jobs_date = platform_mod._china_today_iso()
        self.s._published_jobs_meta = dict(ok=True, source="job_management", management_confirmed=True)
        saved = self.s.platform_client._daily_mappings = {
            "a": config(a, company_name="模拟甲", auto_reply=False),
            "b": config(b, company_name="模拟乙", auto_reply=False)}
        self.submit("ambiguous_job_title")
        self.assertFalse(self.rows())
        saved["a"]["auto_reply"] = True
        self.submit("ambiguous_job_title")
        first, = self.rows()
        self.assertIn("模拟甲", first["reason"])
        self.assertIn("模拟乙", first["reason"])
        self.assertNotIn("备忘不可入库", first["reason"])
        self.s._rpc_reminders_clear_manual(dict(self.params, scope="all"))
        saved["b"]["company_name"] = "示例丙"
        self.submit("ambiguous_job_title")
        again, = self.rows(dashboard_metric="pending_takeover")
        self.assertTrue(again["muted"])
        self.assertEqual(first["token"], again["token"])
        self.assertIn("示例丙", again["reason"])
        self.assertNotIn("模拟乙", again["reason"])

    def test_two_exact_rows_in_large_pool_scan_and_open_are_distinct(self):
        import json
        from test_v16108_mapping import card, config, platform_mod
        case = fixture.ManualCooldownTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.rows.pop()
        ctrl = case.ctrl
        log = []
        ctrl._on_log = lambda level, msg: log.append(msg)
        def records(stage):
            data = [json.loads(m.split(" ", 1)[1]) for m in log if m.startswith("reply_job_diagnostic ")]
            return [d for d in data if d["stage"] == stage]

        title = case.rows[0]["job_title"]
        live = card(title, "mock-live")
        old = card(title, "mock-old")
        self.s._published_jobs_date = platform_mod._china_today_iso()
        self.s._published_jobs_meta = dict(ok=True, partial=True)
        self.s._published_jobs = [live]
        ctrl.project_reply_mapping = self.s._project_reply_mapping
        ctrl.reply_title_cards = self.s._reply_title_cards
        ctrl.boss_job_recruiting_status = self.s._boss_job_recruiting_status
        client = ctrl.platform_client
        client.active_mapping = {}
        saved = config(live, auto_reply=False)
        client._daily_mappings = [config(old, job_id=333), saved] + [
            config(card(f"合成岗位{i}", f"example-{i}")) for i in range(151)]
        for _ in range(2):
            case.now += 180
            ctrl.process_unread_round(trigger="after_candidate")
        self.assertFalse(case.boss.opened_conv_ids)
        self.assertFalse(case.boss.sent_batches)
        self.assertEqual(ctrl._stats["handoffs"], 0)
        self.assertFalse(records("open_result"))
        first, second = records("conversation_row")
        self.assertEqual(first["thread_ref"], second["thread_ref"])
        self.assertNotIn(case.a, first["thread_ref"])
        result = records("row_mapping")[0]
        counts = result["candidates"]
        self.assertEqual(counts["daily"]["count"], 153)
        self.assertEqual((counts["before_card_filter"], counts["after_card_filter"]), (2, 1))
        self.assertEqual([(r["kept"],r["enabled"]) for r in counts["matched_rows"]],
                         [(False,True),(True,False)])
        self.assertNotIn("mock-live", str(result))
        saved["auto_reply"] = True
        case.now += 180
        ctrl.process_unread_round(trigger="after_candidate")
        self.assertEqual(case.boss.opened_conv_ids, [case.a])
        opened, = records("open_result")
        self.assertTrue(opened["ok"])
        self.assertEqual(opened["trace_id"], records("row_mapping")[-1]["trace_id"])

    def test_diagnostics_do_not_contain_input(self):
        logs = []
        self.ctrl._on_log = lambda _, msg: logs.append(msg)
        self.submit()
        self.submit()
        self.ctrl._queue_skipped_handoff(self.row, ("other", 1), "job_not_mapped")
        self.assertIn("state=repeated", str(logs))
        self.assertIn("state=session_changed", str(logs))
        for field in ("candidate_name", "job_title", "preview", "native_conversation_id", "native_account_id"):
            self.assertNotIn(self.row[field], str(logs))

    def test_adopt_only_unresolved_legacy_issues_then_recheck_muted_on_live_observation(self):
        other = {"native_conversation_id": "another-thread"}
        self.submit()
        self.submit(**other)
        muted_key = "handoff-skip-" + reply_handoffs.thread_key(self.owner, dict(self.row, **other))
        with contextlib.closing(sqlite3.connect(self.s.reply_db_path)) as db, db:
            db.execute("DROP TABLE handoff_issues")
            db.execute("UPDATE handoffs SET cleared_at=updated WHERE conversation=?", (muted_key,))
        reply_handoffs.adopt_legacy(self.s.reply_db_path, self.ctrl._SKIP_HANDOFF_REASONS)
        item, = self.rows()
        self.assertEqual(item["issue_kind"], "job_not_mapped")
        self.assertTrue(item["token"])
        self.submit(**other)
        self.assertEqual(sorted(i["muted"] for i in self.rows()), [False, True])


class MappingRepair(unittest.TestCase):
    def setUp(self):
        case = fixture.ManualCooldownTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.ctrl, self.boss, self.rows = case.ctrl, case.boss, case.rows
        self.owner = case._reminder_reader()[1]
        self.rows.pop()
        self.first = self.rows[0]
        self.job = self.first["job_title"]
        self.plat = self.ctrl.platform_client
        self.cfg = dict(self.plat.active_mapping)
        self.plat.active_mapping = {}
        self.plat._daily_mappings.clear()
        self.first["preview"] = "模拟消息"
        self.scan()
        self.assertFalse(self.boss.opened_conv_ids)
        self.assertTrue(reply_handoffs.open_mappings(self.ctrl.reply_db_path, self.owner))

    def scan(self):
        return self.ctrl.process_unread_round(trigger="standalone_poll")

    def enable(self, **fields):
        self.plat._daily_mappings[:] = [dict(self.cfg, **fields)]
        self.ctrl.on_job_mappings_changed()
        self.assertFalse(self.boss.opened_conv_ids)
        self.assertFalse(self.boss.sent_batches)

    def test_fresh_scan_bypasses_only_same_pending_row_cooldown(self):
        self.enable()
        self.assertEqual(self.scan()["replied_count"], 1)
        self.assertEqual(self.boss.opened_conv_ids, [self.first["conversation_id"]])
        self.assertEqual(reply_handoffs.open_mappings(self.ctrl.reply_db_path, self.owner), {})
        self.ctrl.on_job_mappings_changed()
        self.scan()
        self.assertEqual(len(self.boss.sent_batches), 1)

    def test_read_or_other_account_or_disabled_cannot_replay(self):
        self.enable(auto_reply=False, reply_enabled=False)
        self.scan()
        self.assertFalse(self.boss.opened_conv_ids)
        self.enable()
        self.first["is_unread"] = False
        self.scan()
        self.assertFalse(self.boss.opened_conv_ids)
        self.first["is_unread"] = True
        self.enable()
        self.boss.read_bound_native_account_id = lambda: "different"
        self.scan()
        self.assertFalse(self.boss.opened_conv_ids)
        self.assertTrue(reply_handoffs.open_mappings(self.ctrl.reply_db_path, self.owner))

    def test_cancelled_before_rescan_no_open(self):
        self.enable()
        self.ctrl.process_unread_round(trigger="standalone_poll", cancel_check_fn=lambda: "stopped")
        self.assertFalse(self.boss.opened_conv_ids)
        self.assertTrue(reply_handoffs.open_mappings(self.ctrl.reply_db_path, self.owner))

    def test_switch_off_during_generation_preserves_task(self):
        self.enable()
        def generate(question, **kwargs):
            self.plat._daily_mappings[0].update(auto_reply=False, reply_enabled=False)
            return {"answer": "模拟回复", "matched": True}
        self.plat._kb_responder = generate
        self.scan()
        self.assertTrue(self.boss.opened_conv_ids)
        self.assertFalse(self.boss.sent_batches)
        self.assertTrue(reply_handoffs.open_mappings(self.ctrl.reply_db_path, self.owner))

    def test_explicit_completion_does_not_force_backfill(self):
        self.enable()
        server, owner = fixture.ManualCooldownTests._reminder_reader(self)
        task, = server._read_reply_takeovers(owner, preferences={}, include_muted=True)["handoffs"]
        self.assertTrue(reply_handoffs.resolve(self.ctrl.reply_db_path, owner, token=task["token"]))
        self.scan()
        self.assertFalse(self.boss.opened_conv_ids)
