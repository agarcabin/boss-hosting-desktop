"""Offline regressions for returning from the inbox. No external calls or desktop actions."""
import threading
import unittest
from unittest.mock import Mock

import test_electron_greeting_loop as greetings
import test_recommend_region as regions
import test_reply_followup_engine as replies


class ReplyBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.g = greetings.ElectronGreetingLoopTests()
        self.g.setUp()
        self.addCleanup(self.g.tearDown)
        self.r = replies.ManualCooldownTests()
        self.r.setUp()
        self.addCleanup(self.r.doCleanups)
        self.r.rows[0].update(job_title="示例下架岗")
        self.r.ctrl.boss_job_recruiting_status = lambda title: title != "示例下架岗"
        self.loop, self.summary = self.g._loop_with_job_badge(2)
        self.loop._platform_client = self.r.ctrl.platform_client
        self.loop._auto_reply_handler = Mock(side_effect=lambda trigger: self.r.ctrl.process_unread_round(
            trigger=trigger, max_conversations=1))
        self.loop.boss.read_unread_chat_badge = self.badge = Mock(return_value=2)
        self.loop.boss.detect_state.return_value = {"state": "workbench_ready", "active_module": "chat"}
        self.loop._ensure_recommend_ready = Mock()

    def scan(self, trigger="after_candidate"):
        return self.loop._maybe_interleave_auto_reply(self.summary, trigger=trigger)

    def test_last_row_after_budget_is_not_lost_on_return(self):
        self.r.rows.reverse()  # A reply uses the opening budget before the closed role.
        self.assertTrue(self.scan())
        self.assertEqual(self.loop._retained_job_badge, 1)
        self.assertEqual(self.r.boss.opened_conv_ids, [self.r.b])
        self.badge.return_value = 1
        for trigger in ("after_candidate", "batch_boundary", "rest_interval", "unread_badge"):
            self.g.clock.sleep(3600)
            self.assertFalse(self.scan(trigger))
        self.loop.boss_job_title = "下一示例岗位"
        self.assertFalse(self.scan())
        self.loop._ensure_recommend_ready.assert_called_once()
        self.badge.return_value = 2
        self.assertTrue(self.scan())
        self.assertEqual(self.loop._auto_reply_handler.call_count, 2)

    def test_badge_hint_requires_matching_rows_and_errors_are_not_zero(self):
        self.r.rows.pop()
        self.badge.return_value = 1
        self.r.boss.read_unread_chat_badge = Mock(return_value=0)
        self.assertTrue(self.scan())
        self.assertEqual(self.loop._retained_job_badge, 1)
        self.badge.side_effect = OSError()
        self.assertFalse(self.scan())
        self.badge.side_effect = None
        self.assertFalse(self.scan())
        self.badge.return_value = 2
        self.assertTrue(self.scan())
        self.assertEqual(self.loop._retained_job_badge, 0)  # one row cannot explain two unread dots
        self.assertFalse(self.scan())
        self.g.clock.sleep(80)
        self.assertTrue(self.scan())
        self.assertEqual(self.r.boss.opened_conv_ids, [])

    def test_mixed_cooldown_is_temporary_and_decrease_rearms_immediately(self):
        self.r.ctrl._record_failed_conversation_cooldown(self.r.b, reason="conversation_open_failed", cooldown_s=70)
        self.assertTrue(self.scan())
        self.assertEqual(self.loop._retained_job_badge, 1)
        self.g.clock.sleep(30)
        self.assertFalse(self.scan())
        self.badge.return_value = 1
        self.assertFalse(self.scan())
        self.badge.return_value = 2
        self.assertTrue(self.scan())
        self.assertFalse(self.scan())
        self.assertEqual(self.r.boss.opened_conv_ids, [])
        self.g.clock.sleep(80)
        self.r.now += 80
        self.assertTrue(self.scan())
        self.assertEqual(self.r.boss.opened_conv_ids, [self.r.b])

    def blocked_pages(self):
        blocked = [dict(self.r.rows[0], conversation_id=f"demo-{i}", native_conversation_id=f"demo-{i}",
                        unread_count=2 if i % 2 else 1) for i in range(21)]
        self.r.boss.pages = [blocked[:14], blocked[10:18], blocked[16:]]
        self.r.boss.read_unread_chat_badge = self.badge
        self.badge.return_value = 21
        return blocked

    def test_twenty_one_closed_chats_count_once_across_overlaps(self):
        rows = self.blocked_pages()
        # A sum of messages on the first screen is also 21. It is not the final row count.
        self.assertEqual(sum(r["unread_count"] for r in rows[:14]), 21)
        self.assertTrue(self.scan())
        self.assertEqual(self.r.boss.page_index, 2)
        self.assertEqual(self.loop._retained_job_badge, 21)
        self.assertFalse(self.scan())
        self.g.clock.sleep(1800)
        self.assertFalse(self.scan("batch_boundary"))
        self.r.boss.pages[0].insert(0, self.r.rows[1])
        self.badge.return_value = 22
        self.assertTrue(self.scan())
        self.assertEqual(self.r.boss.opened_conv_ids, [self.r.b])
        self.badge.return_value = 21
        self.assertFalse(self.scan("batch_boundary"))

    def test_active_row_on_later_page_is_not_hidden_by_a_message_sum(self):
        self.blocked_pages()
        self.r.boss.pages[-1][-1] = self.r.rows[1]
        self.assertTrue(self.scan())
        self.assertEqual(self.r.boss.opened_conv_ids, [self.r.b])
        self.assertEqual(self.loop._retained_job_badge, 20)

    def test_cancel_and_changed_account_abort_before_scrolling(self):
        self.blocked_pages()
        self.r.boss.scroll_chat_conversation_list = Mock()
        cancel = Mock(side_effect=[None, "manual_stop"])
        result = self.r.ctrl.process_unread_round(trigger="batch_boundary", cancel_check_fn=cancel)
        self.assertFalse(result["ok"])
        self.r.ctrl._read_name_account = Mock(side_effect=["demo", "other"])
        result = self.r.ctrl.process_unread_round(trigger="batch_boundary")
        self.assertFalse(result["ok"])
        self.r.boss.scroll_chat_conversation_list.assert_not_called()
        self.assertEqual(self.r.boss.opened_conv_ids, [])

    def test_only_confirmed_unread_tab_marks_unflagged_rows(self):
        from types import SimpleNamespace
        from test_beta11_auto_reply_identity import Node, Walker, be
        b = self.r.boss
        walker = Walker()
        b._resolve_walker = lambda: walker
        def tab(active):
            root = walker.link(Node(be.CT_DOCUMENT, children=[
                Node(be.CT_TAB_ITEM, name="未读", class_name="active" if active else "")]))
            b._find_chat_document = lambda: SimpleNamespace(element=root)
        b.scan_chat_conversations = lambda **kw: [dict(self.r.rows[0],
            is_unread=bool(kw.get("recover_unread_tab")), unread_count=0)]
        tab(False)
        self.assertFalse(self.r.ctrl._scan_unread_view((), recover=True)[0]["is_unread"])
        tab(True)
        self.assertTrue(self.r.ctrl._scan_unread_view(())[0]["is_unread"])
        tab(False)
        self.assertFalse(self.r.ctrl._scan_unread_view(())[0]["is_unread"])

    def test_real_scroll_results_allow_verified_message_totals(self):
        self.r.rows[0]["unread_count"] = 2
        self.r.rows[1].update(job_title="示例下架岗", unread_count=1)
        self.r.boss.pages = [[self.r.rows[0]], [self.r.rows[1]]]
        self.r.boss.read_unread_chat_badge = Mock(return_value=3)
        for at_bottom in (True, False):
            def move(**kwargs):
                self.r.boss.page_index = 1
                return {"ok": True, "moved": True, "reached_bottom": at_bottom}
            self.r.boss.scroll_chat_conversation_list = Mock(side_effect=move)
            result = self.r.ctrl.process_unread_round(trigger="after_candidate")
            self.assertEqual(result["retained_job_badge"], 3)
            self.assertEqual(self.r.boss.scroll_chat_conversation_list.call_count, 1 if at_bottom else 3)
        self.assertEqual(self.r.boss.opened_conv_ids, [])

    def test_publication_status_change_rechecks_same_count(self):
        self.loop._reply_publications_scope = Mock(return_value=("owner", 1))
        self.r.rows.pop()
        self.badge.return_value = 1
        self.assertTrue(self.scan())
        self.assertFalse(self.scan())
        self.loop._reply_publications_scope.return_value = ("owner", 2)
        self.assertTrue(self.scan())
        self.assertFalse(self.scan())

    def test_unprocessed_eligible_row_after_budget_still_wakes(self):
        self.r.rows.append(dict(self.r.rows[1], conversation_id="another", native_conversation_id="another"))
        self.badge.return_value = 3
        self.assertTrue(self.scan())
        self.assertEqual(self.loop._retained_job_badge, 1)
        self.badge.return_value = 2
        self.assertEqual(self.loop._pending_reply_badge("batch_boundary"), 2)


class FilterBoundaryTests(unittest.TestCase):
    def setUp(self):
        region = regions.RegionTests()
        region.setUp()
        self.loop = loop = region.loop
        self.adapter = adapter = region.adapter
        loop._ui_lock = threading.RLock()
        loop.config = Mock(recommend_ready_timeout_s=5, poll_interval_s=.1, quota_store=None)
        loop._checking_receipt = False
        loop._monotonic = Mock(return_value=1.0)
        loop._current_display_info = Mock(return_value=("", ""))
        loop._interruptible_sleep = Mock()
        loop._recommend_filters_synced = loop._pending_job_switch = False
        loop._applied_list_filters = None
        loop.job_cfg["list_filters"]["age_min"] = 23
        adapter.refresh_recommend_tab = Mock(return_value=True)
        adapter.ensure_recommend_page = Mock(return_value={"ok": True, "navigated": True})
        adapter.select_recommend_job = Mock(return_value={"ok": True, "switched": False})
        adapter.apply_recommend_filters = Mock(return_value={"ok": False, "reason": "年龄范围未确认"})

    def visit(self):
        sync = self.loop._ensure_recommend_ready({"active_module": "chat"}, force_job_sync=True)
        self.loop._guard_region(configure=True)
        return sync["filter_sync"]

    def test_degraded_panel_does_not_reopen_on_return_or_batch_refresh(self):
        self.assertFalse(self.visit()["ok"])
        actions = list(self.adapter.actions)
        self.assertTrue(self.loop._refresh_exhausted_recommendations())
        self.assertEqual(self.visit()["reason"], "preserve_card_fallback")
        self.assertFalse(self.loop._recommend_filters_synced)
        self.assertEqual(self.adapter.actions, actions)
        self.assertEqual(self.adapter.select_recommend_job.call_count, 2)
        self.adapter.apply_recommend_filters.assert_called_once()
        self.adapter.selected = "其他区域"
        with self.assertRaises(regions._LoopHalt):
            self.visit()
        self.adapter.apply_recommend_filters.assert_called_once()
        self.assertEqual(self.adapter.actions, actions)

    def test_scope_separates_card_region_and_panel_settings(self):
        self.visit()
        filters = self.loop.job_cfg["list_filters"]
        filters.update(expected_salary_min=5, region=dict(regions.CONFIG, area=""))
        self.visit()
        self.adapter.apply_recommend_filters.assert_called_once()
        self.assertEqual(self.adapter.saved, "北仑区")
        filters.update(age_min=25)
        self.visit()
        self.assertEqual(self.adapter.apply_recommend_filters.call_count, 2)
        self.loop.boss_job_title = self.adapter.title = "其他示例岗位"
        self.visit()
        self.assertEqual(self.adapter.apply_recommend_filters.call_count, 3)
        self.assertEqual(self.adapter.actions.count("confirm"), 3)
