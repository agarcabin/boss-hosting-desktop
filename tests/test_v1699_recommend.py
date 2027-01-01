"""Offline live-hosting regressions. All UI actions and clocks use in-memory doubles."""
from datetime import date
from unittest import TestCase
from unittest.mock import Mock

import electron_greeting_loop as egl
import test_electron_greeting_loop as fixtures


class Recommend99(TestCase):
    def setUp(self):
        self.case = case = fixtures.ElectronGreetingLoopTests()
        case.setUp()
        self.addCleanup(case.tearDown)
        self.store = egl.GreetingQuotas(case.tmp_dir / "goals.sqlite3")
        self.store.set_target("account-a", "job", 1)
        self.boss = fixtures._MockBossHarness([
            fixtures._CandidateFixture(str(i), [f"电子测试 {i+1}年"], "电子测试与产线检验经验。") for i in range(2)])
        self.first, self.second = self.boss._cards
        self.boss._cards = [self.first]
        self.boss.scroll_into_view = Mock(return_value={"ok": True})
        self.boss.refresh_recommend_tab = Mock(return_value=True)
        self.loop = case._quota_loop(fixtures._write_job_md(case.tmp_dir, min_view_s=0),
                                     self.boss, self.store, ["job"])
        self.loop.config.wait_on_pause = True
        self.loop.config.max_scroll_rounds_without_new_cards = 2
        self.loop.config.empty_cards_retry_rounds = 0
        self.loop._process_single_card = Mock(return_value="skipped")
        self.log = []
        self.loop._on_log = lambda e: self.log.append(e["message"])
        self.steps = []
        self.loop._on_progress = self.record_wait
        self.loop._wait_while_paused = Mock(return_value=False)
        self.deadline = self.case.clock.monotonic() + 180
        self.original_sleep = self.loop._sleep
        self.loop._sleep = self.checked_sleep

    def checked_sleep(self, dt):
        self.original_sleep(dt)
        self.assertLess(self.case.clock.monotonic(), self.deadline, "unexpected endless loop")

    def record_wait(self, event):
        self.steps.append(event)
        if event["stage"] == "waiting_recommendations":
            self.loop.request_stop()

    def test_ledger_uses_sent_not_viewed_and_eta_uses_target(self):
        import sqlite3
        import daily_metrics
        import run_safety
        import run_targets
        from contextlib import closing

        self.assertEqual(run_targets.resolve(500), (500, 0))
        self.assertEqual(run_targets.resolve(20, 0), (20, 0))
        self.assertEqual(run_targets.resolve(20, 30), (20, 30))
        with self.assertRaises(ValueError):
            run_targets.resolve(20, -1)
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            db.executescript("""
                CREATE TABLE runs(run_id, target, max_views);
                CREATE TABLE candidates(run_id, status);
                CREATE TABLE candidate_progress(run_id);
                INSERT INTO runs VALUES ('test',20,0);
            """)
            db.executemany("INSERT INTO candidate_progress VALUES (?)", [("test",)] * 501)
            db.executemany("INSERT INTO candidates VALUES (?,?)", [("test", "sent")] * 14)
            self.assertIsNone(run_safety.quantity_reason(db, "test"))
            run = db.execute("SELECT * FROM runs").fetchone()
            self.assertEqual(daily_metrics.estimate(run, 501, 14, 1, 140), (1, "招呼目标"))
            db.executemany("INSERT INTO candidates VALUES (?,?)", [("test", "sent")] * 6)
            self.assertEqual(run_safety.quantity_reason(db, "test"), "run_target_reached")

    def test_limit_free_hosting_finishes_remaining_six_after_view_300(self):
        profile = fixtures._write_job_md(self.case.tmp_dir, min_view_s=0)
        boss = fixtures._MockBossHarness([fixtures._CandidateFixture(
            f"fixture-{i}", [f"电子测试工程师 第{i}号 5年经验"],
            "五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。")
            for i in range(310)])
        self.store.set_target("account-a", "job", 20)
        loop = self.case._quota_loop(profile, boss, self.store, ["job"], target=20)
        loop.config.wait_on_pause = True
        original = loop._process_single_card
        def process(card, fingerprint, summary):
            if summary.viewed < 286:
                summary.viewed += 1
                summary.skipped += 1
                return "skipped"
            if summary.viewed == 300:
                self.assertEqual(summary.sent, 14)
                self.assertEqual(self.store.snapshot("account-a", "job")["remaining"], 6)
            return original(card, fingerprint, summary)
        loop._process_single_card = process
        result = loop.run()
        self.assertEqual((result.sent, result.viewed, result.skipped), (20, 306, 286))
        self.assertEqual(result.stop_reason, "job_quotas_finished")
        self.assertEqual(boss.greet_clicks, 20)
        self.assertEqual(self.store.snapshot("account-a", "job")["remaining"], 0)

    def test_exhausted_job_keeps_its_balance_and_next_job_finishes(self):
        profile = fixtures._write_job_md(self.case.tmp_dir, min_view_s=0)
        boss = fixtures._MockBossHarness([fixtures._CandidateFixture(
            f"fixture-{i}", [f"电子测试工程师 第{i}号 5年经验"],
            "五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。")
            for i in range(3)])
        self.store.set_target("account-a", "next", 2)
        loop = self.case._quota_loop(profile, boss, self.store, ["job", "next"], target=3)
        loop.config.wait_on_pause = True
        loop.config.empty_cards_retry_rounds = 0
        loop._wait_while_paused = Mock(return_value=False)
        cards = boss.extract_recommend_cards()
        boss.extract_recommend_cards = lambda: [] if loop.boss_job_title == "job" else cards
        boss.refresh_recommend_tab = Mock(return_value=True)
        loop._sleep = self.checked_sleep
        result = loop.run()
        self.assertEqual((result.sent, result.stop_reason), (2, "cards_exhausted"))
        self.assertEqual(self.store.snapshot("account-a", "job")["remaining"], 1)
        self.assertEqual(self.store.snapshot("account-a", "next")["remaining"], 0)
        self.assertEqual(boss.greet_clicks, 2)

    def test_live_exhaustion_finishes_after_last_recheck_without_spending_goal(self):
        self.loop._on_progress = self.steps.append
        result = self.loop.run()
        self.assertEqual((result.state, result.stop_reason), ("completed", "cards_exhausted"))
        self.loop._process_single_card.assert_called_once()
        self.assertEqual(self.store.snapshot("account-a", "job")["remaining"], 1)
        self.assertTrue(any(e["stage"] == "waiting_recommendations" for e in self.steps))

    def test_old_other_job_receipt_does_not_block_refresh_or_release_duplicate(self):
        self.store.local_day = lambda: date(2026, 12, 25)
        self.store.set_target("account-a", "other", 1)
        fingerprint = egl.candidate_fingerprint(self.first)
        token, _ = self.store.reserve("account-a", "other", fingerprint)
        self.store.local_day = lambda: date(2026, 12, 29)
        self.loop.run()
        self.assertEqual(self.boss.refresh_recommend_tab.call_count, 3)
        self.loop._process_single_card.assert_not_called()
        self.assertEqual(self.store.list_pending("account-a")[0]["token"], token)
        self.assertEqual(self.store.reserve("account-a", "job", fingerprint)[1], "greeting_receipt_pending")

    def test_inflight_and_new_receipt_block_before_click(self):
        token, _ = self.store.reserve("account-a", "job", "x", defer_dispatch=True)
        self.assertFalse(self.loop._refresh_exhausted_recommendations())
        self.assertIsNone(self.store.authorize_dispatch("account-a", token))
        self.assertFalse(self.loop._refresh_exhausted_recommendations())
        self.store.defer_receipt("account-a", token)
        self.assertFalse(self.loop._refresh_exhausted_recommendations())
        self.assertTrue(any("blocked=current_run_receipt" in s for s in self.log))
        self.assertTrue(any("blocked=dispatch_in_progress" in s for s in self.log))
        self.boss.refresh_recommend_tab.assert_not_called()

    def test_pending_close_is_logged_without_click(self):
        self.loop._pending_close = object()
        self.assertFalse(self.loop._refresh_exhausted_recommendations())
        self.assertTrue(any("blocked=pending_close" in s for s in self.log))
        self.boss.refresh_recommend_tab.assert_not_called()

    def test_three_unchanged_batches_enter_running_wait_until_stopped(self):
        summary = self.loop.run()
        self.assertEqual(summary.state, "stopped")
        self.assertEqual(self.steps[-2]["stage"], "waiting_recommendations")
        self.assertEqual(self.steps[-2]["state"], "running")
        self.assertEqual(self.boss.refresh_recommend_tab.call_count, 3)
        self.loop._process_single_card.assert_called_once()
        self.assertTrue(any("moved=0 changed=0" in x for x in self.log))
        self.assertEqual(self.store.snapshot("account-a", "job")["remaining"], 1)

    def test_no_cards_and_tab_unavailable_attempts_are_bounded(self):
        self.boss._cards = []
        self.boss.refresh_recommend_tab.return_value = False
        self.assertEqual(self.loop.run().state, "stopped")
        self.assertEqual(self.boss.refresh_recommend_tab.call_count, 3)
        self.assertTrue(any("skipped=tab_or_job_unavailable" in x for x in self.log))

    def test_unchanged_tail_gets_wheel_and_replaced_rows_are_not_missed(self):
        def wheel(cards, title):
            self.assertEqual(title, "job")
            self.boss._cards = [self.second]
            return True
        def process(card, _, summary):
            if card is self.second:
                self.loop.request_stop()
            return "skipped"
        self.loop._process_single_card.side_effect = process
        self.boss.scroll_recommend_tail = Mock(side_effect=wheel)
        self.assertEqual(self.loop.run().state, "stopped")
        self.assertTrue(any("route=wheel" in s and "changed=1" in s and "unseen=1" in s for s in self.log))
        self.boss.refresh_recommend_tab.assert_not_called()

    def test_wait_polls_unread_and_recovers_without_reopening_old_card(self):
        self.loop._on_progress = self.steps.append
        checks = []
        def interleave(summary, *, trigger):
            if trigger == "waiting_recommendations":
                checks.append(self.case.clock.monotonic())
                self.boss._cards = [self.first, self.second]
            return False
        self.loop._maybe_interleave_auto_reply = interleave
        def process(card, _, summary):
            if card is self.second:
                self.loop.request_stop()
            return "skipped"
        self.loop._process_single_card.side_effect = process
        self.assertEqual(self.loop.run().state, "stopped")
        self.assertGreaterEqual(len(checks), 10)
        self.assertEqual([call.args[0] for call in self.loop._process_single_card.call_args_list],
                         [self.first, self.second])
        self.assertEqual(self.boss.refresh_recommend_tab.call_count, 3)

    def test_wait_honors_manual_pause(self):
        def pause(event):
            if event["stage"] == "waiting_recommendations":
                self.loop.request_pause()
        self.loop._on_progress = pause
        self.assertEqual(self.loop.run().stop_reason, "manual_pause")
        self.loop._wait_while_paused.assert_called_once()

    def test_goal_edit_ends_wait_without_further_refresh(self):
        def change(event):
            if event["stage"] == "waiting_recommendations":
                self.store.set_target("account-a", "job", 0)
        self.loop._on_progress = change
        self.assertEqual(self.loop.run().stop_reason, "job_quotas_finished")
        self.assertEqual(self.boss.refresh_recommend_tab.call_count, 3)

    def test_tail_refresh_checks_live_resume_probe(self):
        self.loop._has_resume_probe = Mock(return_value=True)
        self.loop._probe_for_close = Mock(return_value=object())
        self.assertFalse(self.loop._refresh_exhausted_recommendations())
        self.boss.refresh_recommend_tab.assert_not_called()
        self.assertTrue(any("blocked=resume_open" in s for s in self.log))
