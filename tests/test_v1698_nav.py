"""Read-only return-to-Recommend stability and filter safety."""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch
import threading

import electron_greeting_loop as egl


TARGET = "上海门店推车工"
TITLE = TARGET + " _ 示例公司 _ 宁波 5-6K"
CHAT = dict(active_module="chat", state="workbench_ready")
REC = dict(active_module="recommend", state="workbench_ready")


class ReturnTests(TestCase):
    def setUp(self):
        loop = self.loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop._ui_lock = threading.RLock()
        loop._config_lock = threading.RLock()
        loop.boss_job_title = loop._filter_job = TARGET
        loop._recommend_job_synced = loop._recommend_filters_synced = True
        loop._fresh_batch_cards_mono = 5
        loop._monotonic = Mock(return_value=10.)
        loop._pre_action_gate = Mock()
        loop._interruptible_sleep = Mock()
        loop._freeze_run_with_reason = Mock()
        loop._emit_log = Mock()
        loop.job_cfg = {"list_filters": {"age_min": 20}}
        loop._applied_list_filters = loop._panel_list_filters(loop.job_cfg)
        loop.config = NS(recommend_ready_timeout_s=5, poll_interval_s=.15)
        loop.boss = self.boss = NS(
            detect_state=Mock(return_value=REC),
            ensure_recommend_page=Mock(return_value={"ok": True, "navigated": True}),
            select_recommend_job=Mock(return_value={"ok": True, "current_job_title": TITLE}),
            read_current_recommend_job_title=Mock(return_value=TITLE),
            apply_recommend_filters=Mock(),
        )

    def test_first_stale_chat_observation_does_not_click_again(self):
        self.loop._ensure_recommend_ready(CHAT, force_job_sync=True)
        self.boss.detect_state.side_effect = [CHAT, REC]
        second = self.loop._ensure_recommend_ready(CHAT)
        self.assertFalse(second["navigated"])
        self.boss.ensure_recommend_page.assert_called_once()
        self.boss.select_recommend_job.assert_called_once()
        self.assertEqual(second["job_switch"]["reason"], "return_rechecked")
        self.assertEqual(second["job_switch"]["current_job_title"], TITLE)
        self.assertNotIn("filter_sync", second)
        self.boss.apply_recommend_filters.assert_not_called()

    def test_real_second_navigation_rechecks_title_without_filters(self):
        self.loop._ensure_recommend_ready(CHAT, force_job_sync=True)
        self.boss.detect_state.return_value = CHAT
        self.boss.read_current_recommend_job_title.side_effect = ["", "上海门店", TITLE, TITLE]
        self.assertTrue(self.loop._ensure_recommend_ready(CHAT)["navigated"])
        self.assertEqual(self.boss.ensure_recommend_page.call_count, 2)
        self.assertEqual(self.boss.select_recommend_job.call_count, 2)
        self.assertTrue(self.loop._recommend_job_synced)
        self.boss.apply_recommend_filters.assert_not_called()

    def test_wrong_or_partial_title_never_allows_scanning(self):
        for value in ["", "上海门店", "另一岗位"]:
            self.boss.read_current_recommend_job_title.return_value = value
            self.loop._recommend_job_synced = True
            with self.assertRaises(egl._LoopHalt):
                self.loop._ensure_recommend_ready(CHAT, force_job_sync=True)
            self.assertFalse(self.loop._recommend_job_synced)
            self.boss.apply_recommend_filters.assert_not_called()

    def test_nav_failure_prevents_job_selection(self):
        self.boss.ensure_recommend_page.return_value = {"ok": False}
        with self.assertRaises(egl._LoopHalt):
            self.loop._ensure_recommend_ready(CHAT)
        self.boss.select_recommend_job.assert_not_called()
        self.assertFalse(self.loop._recommend_job_synced)

    def test_navigation_even_when_synced_rejects_failed_switch(self):
        self.boss.select_recommend_job.return_value = {"ok": False}
        self.assertFalse(self.loop._ensure_recommend_ready(CHAT)["job_switch"]["ok"])
        self.assertFalse(self.loop._recommend_job_synced)
        self.boss.apply_recommend_filters.assert_not_called()

    def test_region_header_retry_only_before_batch(self):
        import test_recommend_region as regions
        case = regions.RegionTests()
        case.setUp()
        loop = case.loop
        loop._guard_region(configure=True)
        actions = list(case.adapter.actions)
        loop._interruptible_sleep = Mock()
        real = egl.recommend_region.read
        error = egl.recommend_region.RegionError("当前推荐岗位不匹配")
        with patch.object(egl.recommend_region, "read", side_effect=[error, real(loop.boss, loop.boss_job_title)]):
            loop._guard_region(configure=True)
        self.assertEqual(case.adapter.actions, actions)
        with patch.object(egl.recommend_region, "read", side_effect=error) as reader:
            with self.assertRaises(egl._LoopHalt):
                loop._guard_region()
            reader.assert_called_once()
