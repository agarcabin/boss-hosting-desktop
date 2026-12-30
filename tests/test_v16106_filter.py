"""Synthetic status tabs and mounted job lists, without desktop input."""
import unittest
from unittest.mock import Mock

from tests.test_boss_scraper_and_performance import _Node
from tests.test_v1682_partial_jobs import be, card, real_adapter


def text(label, **kwargs):
    return _Node(be.CT_TEXT, name=label, **kwargs)


def fixture(*, mixed=False, count=2, total=2, selected=True, n=2):
    adapter = real_adapter([], 0)
    del adapter._try_select_open_jobs_filter
    root = adapter.backend.docs_by_hwnd[0x6100][0].element
    tab = text("开放中" if count is None else f"开放中（{count}）", cls="active" if selected else "")
    other = text("全部(89)", cls="" if selected else "current")
    tabs = _Node(be.CT_GROUP, children=[other, tab, text("已关闭")])
    rows = [card(f"测试岗位{i}") for i in range(n)]
    if mixed:
        for index in range(18):
            closed = card(f"示例职位{index}")
            closed.children[-2].CurrentName = "已关闭"
            rows.append(closed)
    root.children = [tabs, *rows, text(f"共{total}个职位")]
    adapter.backend.walker.refresh(root)
    adapter.dispatch_action = Mock()
    return adapter, root, tab


def read(adapter):
    return adapter.fetch_published_jobs(fast=True, startup=True, mounted_only=True)


class OpenFilterTests(unittest.TestCase):
    def test_selected_marker_does_not_override_mixed_cards_and_all_jobs_footer(self):
        a, root, tab = fixture(mixed=True, total=89)
        result = read(a)
        a.dispatch_action.assert_called_once_with(tab)
        self.assertFalse(result["management_confirmed"] or result["jobs"])
        meta = result["paging"]
        self.assertTrue(meta["filter_mismatch"] and meta["repeated_mismatch"])
        self.assertEqual((meta["expected_rows"], meta["footer_total"]), (0, 0))

    def test_reselect_discards_old_list_and_reads_new_frame(self):
        a, root, tab = fixture(mixed=True, total=89)
        def change(_):
            root.children = [*root.children[:3], text("共2个职位")]
            a.backend.walker.refresh(root)
        a.dispatch_action.side_effect = change
        result = read(a)
        a.dispatch_action.assert_called_once_with(tab)
        self.assertTrue(result["management_confirmed"])
        self.assertEqual(result["paging"]["expected_rows"], 2)
        self.assertEqual(len(result["jobs"]), 2)

    def test_other_filter_still_selected_after_click_fails_closed(self):
        a, root, tab = fixture(selected=False)
        self.assertFalse(read(a)["management_confirmed"])
        self.assertTrue(all(call.args == (tab,) for call in a.dispatch_action.call_args_list))

    def test_inactive_and_toolbar_totals_do_not_override_visible_footer(self):
        a, root, tab = fixture(count=None)
        root.children.insert(0, text("共89个职位"))
        root.children.append(_Node(be.CT_GROUP, offscreen=True, children=[text("共89个职位")]))
        a.backend.walker.refresh(root)
        result = read(a)
        self.assertEqual(result["paging"]["footer_total"], 2)
        self.assertTrue(result["management_confirmed"])
        a.dispatch_action.assert_not_called()

    def test_explicit_all_count_cannot_override_selected_open_count(self):
        a, root, tab = fixture(total=89)
        result = read(a)
        self.assertTrue(result["management_confirmed"])
        self.assertEqual(result["paging"]["expected_rows"], 2)
        a.dispatch_action.assert_not_called()

    def test_unexplained_totals_and_unread_rows_cannot_pass(self):
        a, root, tab = fixture(total=7)
        self.assertFalse(read(a)["management_confirmed"])
        a, root, tab = fixture(count=None)
        root.children[-1].CurrentIsOffscreen = True
        self.assertFalse(read(a)["management_confirmed"])
        a, root, tab = fixture(count=92, total=92, n=20)
        result = read(a)
        self.assertEqual(result["paging"]["expected_rows"], 92)
        self.assertFalse(result["management_confirmed"])
        a.dispatch_action.assert_not_called()

    def test_block_during_reselection_must_not_dispatch(self):
        a, root, tab = fixture(mixed=True, total=89)
        a.detect_boss_app_error_window = Mock(side_effect=[False, True, True])
        self.assertFalse(read(a)["jobs"])
        a.dispatch_action.assert_not_called()

    def test_force_cannot_click_card_status_without_sibling_filter(self):
        a, root, tab = fixture()
        root.children = [text("开放中"), card("示例职位")]
        a.backend.walker.refresh(root)
        self.assertFalse(a._try_select_open_jobs_filter(root, walker=a.backend.walker, force_reselect=True))
        a.dispatch_action.assert_not_called()
