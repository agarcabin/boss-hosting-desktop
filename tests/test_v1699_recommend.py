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
