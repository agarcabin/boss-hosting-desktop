"""Offline interleaved unread coverage. No real accounts, windows or sends."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

import test_retained_reply_boundaries as boundary
from test_beta11_auto_reply_identity import Node, Walker, be


class UnreadCoverageTests(TestCase):
    def setUp(self):
        f = boundary.ReplyBoundaryTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.f, self.loop, self.ctrl, self.boss = f, f.loop, f.r.ctrl, f.r.boss
        self.ctrl._log = Mock()
        self.loop._emit_log = Mock()
        self.f.badge.return_value = 20
        self.boss.read_unread_chat_badge = self.f.badge
        self.blocked = [dict(f.r.rows[0], conversation_id=f"id-{i}", native_conversation_id=f"id-{i}",
                             job_title="示例下架岗" if i < 3 else "未绑定岗位",
                             unread_count=(5 if i < 2 else 3 if i < 4 else 2)) for i in range(6)]
        self.read = [dict(f.r.rows[0], conversation_id=f"read-{i}", native_conversation_id=f"read-{i}",
                          is_unread=False, unread_count=0) for i in range(2)]
        self.boss.pages = [self.blocked + self.read]

    def test_six_passive_rows_twenty_messages_no_revisit(self):
        self.assertTrue(self.f.scan())
        self.assertEqual(self.loop._retained_job_badge, 20)
        self.f.g.clock.sleep(86400)
        self.assertFalse(self.f.scan())
        self.f.badge.return_value = 21
        self.assertTrue(self.f.scan("batch_boundary"))
        self.assertEqual(self.boss.opened_conv_ids, [])

    def test_incomplete_scroll_never_locks_even_if_sum_matches(self):
        self.boss.scroll_chat_conversation_list = None
        self.assertTrue(self.f.scan())
        self.assertEqual(self.loop._retained_job_badge, 0)
        for delay in [75, 150, 300, 300]:
            self.f.g.clock.sleep(delay - 1)
            self.assertFalse(self.f.scan())
            self.f.g.clock.sleep(2)
            self.assertTrue(self.f.scan())
        diagnostics = [c.args[1] for c in self.ctrl._log.call_args_list if "未读未完全核实" in c.args[1]]
        self.assertIn("rows=6 bottom=0", diagnostics[-1])
        self.assertNotIn("示例", diagnostics[-1])
        self.assertIn("300 秒", self.loop._emit_log.call_args.args[1])

    def test_unknown_counts_even_at_bottom_do_not_hide_missing_dots(self):
        for r in self.blocked:
            r["unread_count"] = 1
        self.assertTrue(self.f.scan())
        self.assertEqual(self.loop._retained_job_badge, 0)
        self.f.g.clock.sleep(80)
        self.assertTrue(self.f.scan())
        self.f.g.clock.sleep(90)
        self.assertFalse(self.f.scan())
        self.f.badge.return_value = 21
        self.assertTrue(self.f.scan())

    def test_changed_scope_and_explicit_recovery_bypass_partial_delay(self):
        self.boss.reset_chat_conversation_list_top = Mock(return_value=False)
        self.loop._reply_publications_scope = Mock(return_value=("scope", 1))
        self.assertTrue(self.f.scan())
        self.assertFalse(self.f.scan())
        self.loop._reply_publications_scope.return_value = ("scope", 2)
        self.assertTrue(self.f.scan())
        self.assertFalse(self.f.scan())
        self.loop._auto_reply_due = lambda: True
        self.assertTrue(self.f.scan())

    def tab(self, node_type=be.CT_TAB_ITEM):
        walker = Walker()
        tab = Node(node_type, name="未读")
        doc = walker.link(Node(be.CT_DOCUMENT, children=[tab]))
        self.boss._resolve_walker = lambda: walker
        self.boss._find_chat_document = lambda: SimpleNamespace(element=doc)
        return tab

    def test_mixed_screen_selects_verified_unread_once_and_rechecks_live_rows(self):
        tab = self.tab()

        def switch(node):
            self.assertIs(node, tab)
            node.CurrentClassName = "active"
            self.boss.pages = [self.blocked[:3], self.blocked[3:]]
            return {"ok": True}

        self.boss.dispatch_action_once = Mock(side_effect=switch)
        self.assertTrue(self.f.scan())
        self.boss.dispatch_action_once.assert_called_once_with(tab)
        self.assertEqual(self.boss.page_index, 1)
        self.assertEqual(self.loop._retained_job_badge, 20)
        self.assertFalse(self.f.scan())

    def test_never_click_contact_named_unread(self):
        self.tab(be.CT_LIST_ITEM)
        self.boss.dispatch_action_once = Mock()
        self.assertTrue(self.f.scan())
        self.boss.dispatch_action_once.assert_not_called()

    def test_active_row_on_next_page_still_replied_to(self):
        self.boss.pages.append([self.f.r.rows[1]])
        def scroll(**kwargs):
            self.boss.page_index = 1
            return {"ok": True, "moved": True, "reached_bottom": True}
        self.boss.scroll_chat_conversation_list = scroll
        self.f.badge.return_value = 21
        self.assertTrue(self.f.scan())
        self.assertEqual(self.boss.opened_conv_ids, [self.f.r.b])
        self.assertEqual(self.loop._retained_job_badge, 20)

    def test_scroll_error_cannot_confirm_totals(self):
        self.boss.scroll_chat_conversation_list = Mock(return_value={"ok": False, "at_end": True})
        self.assertTrue(self.f.scan())
        self.assertEqual(self.loop._retained_job_badge, 0)

    def test_no_relabel_when_mixed_view_has_not_updated_after_click(self):
        tab = self.tab()
        old_read = self.read[0]
        old_read.update(self.f.r.rows[1], is_unread=False, unread_count=0)
        self.boss.dispatch_action_once = Mock(side_effect=lambda node: setattr(tab, "CurrentClassName", "active"))
        self.assertTrue(self.f.scan())
        self.boss.dispatch_action_once.assert_called_once()
        self.assertEqual(self.boss.opened_conv_ids, [])
        self.assertEqual(self.loop._retained_job_badge, 0)

    def test_dispatched_wheel_without_movement_is_not_bottom(self):
        self.boss.scroll_chat_conversation_list = Mock(return_value={"ok": True, "moved": True})
        self.assertTrue(self.f.scan())
        self.assertEqual(self.loop._retained_job_badge, 0)
        self.assertEqual(self.boss.scroll_chat_conversation_list.call_count, 2)
