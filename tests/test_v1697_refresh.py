"""Top 推荐 performance refresh, tested without a desktop."""
import threading
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock

from adapters import boss_electron as be
from electron_greeting_loop import ElectronGreetingLoop as Loop


class Adapter:
    def probe_resume_dialog(self):
        return self.dialog


class SlowListTests(TestCase):
    def setUp(self):
        self.now = 100
        loop = self.loop = Loop.__new__(Loop)
        loop._monotonic = lambda: self.now
        loop._ui_lock = threading.RLock()
        loop._config_lock = threading.RLock()
        loop.config = NS(quota_store=None)
        loop._guard_region = Mock()
        loop._checking_receipt = False
        loop._pre_action_gate = Mock()
        loop._emit_log = Mock()
        loop._interruptible_sleep = Mock()
        loop._pending_job_switch = False
        loop._recommend_job_synced = True
        loop._fresh_batch_cards_mono = self.now
        loop._filter_job = loop.boss_job_title = "测试岗位"
        loop._applied_list_filters = {"gender": "male"}
        loop.boss = self.boss = Adapter()
        self.boss.bound_window = NS(hwnd=42, pid=33)
        self.boss.bound_layers = NS(active_module="recommend", resume_frame=None)
        self.boss.read_bound_native_account_id = Mock(return_value="A")
        self.boss.dialog = None
        self.boss.refresh_recommend_tab = Mock(return_value=True)

    def slow(self):
        self.loop._observe_list_cost("A", 40, 3000)
        self.loop._observe_list_cost("A", 40, 3000)

    def test_needs_large_and_consecutively_slow_then_cooldown(self):
        loop = self.loop
        for size, ms in [(24, 9100), (29, 1200), (29, 1199), (25, 1200)]:
            loop._observe_list_cost("A", size, ms)
            self.assertFalse(loop._refresh_slow_list(set()))
        loop._observe_list_cost("A", 25, 1200)
        self.assertTrue(loop._refresh_slow_list(set()))
        self.boss.refresh_recommend_tab.assert_called_once_with("测试岗位")
        self.assertEqual(loop._filter_job, "测试岗位")
        self.assertEqual(loop._applied_list_filters, {"gender": "male"})
        self.assertFalse(loop._recommend_job_synced)
        self.assertLess(loop._fresh_batch_cards_mono, 0)
        loop._recommend_job_synced = True
        self.now += 100
        self.slow()
        self.assertFalse(loop._refresh_slow_list(set()))
        self.now += 21
        self.slow()
        self.assertTrue(loop._refresh_slow_list(set()))

    def test_proactive_at_30_does_not_loop_on_unchanged_large_batch(self):
        loop = self.loop
        loop._observe_list_cost("A", 29, 931)
        self.assertFalse(loop._refresh_slow_list(set()))
        loop._observe_list_cost("A", 30, 931)
        self.assertTrue(loop._refresh_slow_list(set()))
        self.boss.refresh_recommend_tab.assert_called_once_with("测试岗位")
        loop._recommend_job_synced = True
        for i in range(4):
            self.now += 28
            loop._observe_list_cost("A", 31, 500)
            self.assertFalse(loop._refresh_slow_list(set()))
        self.boss.refresh_recommend_tab.assert_called_once()
        self.now += 9
        loop._observe_list_cost("A", 30, 500)
        self.assertTrue(loop._refresh_slow_list(set()))

    def test_large_fast_read_is_not_a_slow_sample(self):
        loop = self.loop
        loop._observe_list_cost("A", 31, 500)
        loop._observe_list_cost("A", 25, 1200)
        self.assertFalse(loop._refresh_slow_list(set()))
        loop._observe_list_cost("A", 25, 1200)
        self.assertTrue(loop._refresh_slow_list(set()))

    def test_no_click_during_close_switch_or_pending_receipt(self):
        self.slow()
        self.assertFalse(self.loop._refresh_slow_list({"pending"}))
        for attr in ("_pending_close", "_checking_receipt", "_pending_job_switch"):
            setattr(self.loop, attr, True)
            self.assertFalse(self.loop._refresh_slow_list(set()))
            setattr(self.loop, attr, None)
        self.loop.config.quota_store = Mock()
        self.loop._quota_context = Mock(return_value=(self.loop.config.quota_store, "A", "job"))
        self.loop.config.quota_store.pending_candidates.return_value = ({"pending"}, 0)
        self.assertFalse(self.loop._refresh_slow_list(set()))
        self.boss.refresh_recommend_tab.assert_not_called()

    def test_only_stable_same_account_and_recommend_page(self):
        for obj, attr, value in [(self.boss.bound_layers,"resume_frame",object()),
                                 (self.boss.bound_layers,"active_module","chat"),
                                 (self.boss,"dialog",object()),
                                 (self.boss.bound_window,"hwnd",88),
                                 (self.loop,"boss_job_title","另一个岗位"),
                                 (self.boss.read_bound_native_account_id,"return_value","B")]:
            self.slow()
            before = getattr(obj,attr)
            setattr(obj,attr,value)
            self.assertFalse(self.loop._refresh_slow_list(set()))
            setattr(obj,attr,before)
        self.boss.refresh_recommend_tab.assert_not_called()

    def test_failed_click_unknown_delivery_disposes_old_cards(self):
        self.slow()
        self.boss.refresh_recommend_tab.side_effect = be.BossElectronError("uia3_action_dispatch_failed:unknown")
        self.assertTrue(self.loop._refresh_slow_list(set()))
        self.assertFalse(self.loop._recommend_job_synced)
        self.slow()
        self.assertFalse(self.loop._refresh_slow_list(set()))
        self.boss.refresh_recommend_tab.assert_called_once()

    def test_single_spike_and_new_job_do_not_accumulate(self):
        self.loop._observe_list_cost("A", 28, 3100)
        self.loop.boss_job_title = "新岗位"
        self.loop._observe_list_cost("A", 28, 3200)
        self.assertFalse(self.loop._refresh_slow_list(set()))
        self.now += 160
        self.loop._observe_list_cost("A", 28, 4200)
        self.assertFalse(self.loop._refresh_slow_list(set()))

    def test_pressure_refresh_keeps_seen_and_discards_stale_cards(self):
        import test_electron_greeting_loop as fixtures

        case = fixtures.ElectronGreetingLoopTests()
        case.setUp()
        self.addCleanup(case.tearDown)
        profile = fixtures._write_job_md(case.tmp_dir, min_view_s=0)
        boss = fixtures._MockBossHarness([
            fixtures._CandidateFixture(name, [text], text)
            for name, text in [("first", "电子 1年"), ("stale", "检验 2年"), ("new", "装配 3年")]
        ])
        first, stale, new = boss._cards
        boss._cards = [first, stale]
        boss.bound_layers = NS(active_module="recommend", resume_frame=None, recommend_frame=object())
        boss.read_bound_native_account_id = Mock(return_value="A")
        loop = case._build_loop(profile, boss, dry_run=True)
        loop.boss_job_title = "测试岗位"
        loop._has_resume_probe = Mock(return_value=True)
        loop._probe_for_close = Mock(return_value=None)
        loop._guard_region = Mock()
        boss.scroll_into_view = Mock(return_value={"ok": True})

        def sync(*args, **kwargs):
            loop._recommend_job_synced = True
            return {"job_switch": {"ok": True}}

        def process(card, fingerprint, summary):
            if card is first:
                loop._observe_list_cost("A", 60, 3000)
                loop._observe_list_cost("A", 65, 3500)
            return "skipped"

        def rotate(target):
            if new in boss._cards:
                return False  # unchanged at end of list
            boss._cards = [first, new]
            return True

        loop._ensure_recommend_ready = Mock(side_effect=sync)
        loop._process_single_card = Mock(side_effect=process)
        boss.refresh_recommend_tab = Mock(side_effect=rotate)
        result = loop.run()
        self.assertEqual(result.stop_reason, "cards_exhausted")
        self.assertEqual([call.args[0] for call in loop._process_single_card.call_args_list], [first, new])
        loop._probe_for_close.assert_called_once()
        self.assertEqual(boss.greet_clicks, 0)
