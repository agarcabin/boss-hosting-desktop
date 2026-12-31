"""Replay a classless monthly dropdown at 175% using a synthetic RawView tree."""
from unittest import TestCase
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from test_boss_scraper_and_performance import _Node
import test_v16111_monthly_menu as fixtures


class ClasslessMonthlyMenuTests(TestCase):
    def setUp(self):
        ui = self.ui = fixtures.MonthlyMenuTests()
        ui.setUp()
        self.addCleanup(ui.doCleanups)
        ui.root.CurrentBoundingRectangle.update(width=2020, height=1440)
        ui.root.children.remove(ui.menu)
        ui.trigger.CurrentBoundingRectangle.update(x=1417, y=86, width=460, height=67)
        ui.trigger.children = [ui.menu]
        ui.menu.CurrentClassName = ""
        ui.menu.CurrentBoundingRectangle.update(x=1417, y=154, width=458, height=368)
        self.rows = [ui.row(f"装配测试岗{i}") for i in range(1, 5)]
        self.group = _Node(be.CT_LIST, bounds=dict(x=1417, y=163, width=451, height=1711),
                           children=[ui.aggregate, *self.rows])
        ui.menu.children = [self.group]
        self.move(0)
        backend = ui.adapter.backend
        self.hit = backend.verify_popup_row = Mock(side_effect=lambda hwnd, row, x, y: 154 <= y < 522)
        self.wheel = backend.scroll_render_point_wheel = Mock(side_effect=self.scroll)

    def move(self, offset):
        for row, y in zip(self.group.children, (163, 230, 322, 414, 506)):
            row.CurrentBoundingRectangle.update(x=1417, y=y-offset, width=451, height=92)

    def scroll(self, hwnd, x, y, *, delta, notches, popup_only):
        self.assertEqual((notches, popup_only), (1, True))
        self.assertIn(delta, (-120, 120))
        self.move(184 if delta < 0 else 0)
        return {"ok": True, "posted": 1}

    def collect(self):
        return self.ui.collect(jobs=[{"title": self.rows[-1].CurrentName}])

    def test_fourth_row_must_scroll_before_selection(self):
        result = self.collect()
        self.assertEqual(result["skipped_count"], 0)
        self.assertIn(self.rows[-1], self.ui.chosen)
        self.assertEqual(self.hit.call_args_list[0].args[1:], (self.rows[1], 1642, 368))
        self.assertEqual([c.kwargs['delta'] for c in self.wheel.call_args_list], [-120, 120])
        self.assertEqual(self.ui.chosen, [self.rows[-1], self.ui.aggregate])
        self.assertIsNone(self.ui.opened)

    def test_scroll_pattern_only_on_selector_viewport(self):
        pattern = Mock(CurrentVerticalScrollPercent=0, CurrentVerticalViewSize=30)
        def seek(axis, percent):
            pattern.CurrentVerticalScrollPercent = percent
            self.move(184 if percent else 0)
        pattern.SetScrollPercent.side_effect = seek
        self.ui.scroll.side_effect = lambda n: pattern if n is self.ui.menu else None
        self.assertEqual(self.collect()["skipped_count"], 0)
        self.assertEqual(pattern.SetScrollPercent.call_count, 2)
        self.assertEqual(pattern.CurrentVerticalScrollPercent, 0)
        self.assertEqual(self.ui.chosen, [self.rows[-1], self.ui.aggregate])
        self.wheel.assert_not_called()

    def test_unrelated_list_must_not_receive_input(self):
        self.ui.trigger.children.clear()
        self.ui.root.children.append(self.ui.menu)
        self.assertIn("option_scroll_unverified", self.collect()["skip_reasons"])
        self.assertFalse(self.ui.chosen)
        self.wheel.assert_not_called()
        self.hit.assert_not_called()

    def replace_selector_on_open(self, label):
        ui = self.ui
        def replace(node):
            ui.click(node)
            if node is ui.trigger and ui.opened is not None:
                old = ui.trigger
                ui.trigger = _Node(be.CT_BUTTON, name=label, cls="ui-select",
                                   bounds=dict(old.CurrentBoundingRectangle), children=[ui.menu])
                ui.root.children[ui.root.children.index(old)] = ui.trigger
                old.CurrentBoundingRectangle.clear()
                old.children.clear()
        ui.adapter.dispatch_action_once = replace

    def test_replaced_selector_with_identical_label_and_bounds(self):
        self.replace_selector_on_open("全部职位")
        result = self.collect()
        self.assertIn(self.rows[-1], self.ui.chosen)
        self.assertEqual(len(result["scopes"]), 2)
        self.wheel.assert_called_once()

    def test_replaced_selector_with_different_label_blocks_scroll(self):
        self.replace_selector_on_open("不相关部门")
        result = self.collect()
        self.assertEqual(result["uia_stats"]["menu_unverified"], 1)
        self.assertFalse(self.ui.chosen)
        self.wheel.assert_not_called()


class PopupHitTests(TestCase):
    def setUp(self):
        import sys
        from types import ModuleType
        modules = {s: ModuleType(s) for s in ("comtypes", "comtypes.gen", "comtypes.gen.UIAutomationClient")}
        modules["comtypes"].gen = modules["comtypes.gen"]
        modules["comtypes.gen"].UIAutomationClient = modules["comtypes.gen.UIAutomationClient"]
        modules["comtypes.gen.UIAutomationClient"].tagPOINT = lambda x, y: (x, y)
        self.enterContext(patch.dict(sys.modules, modules))
        self.sleep = self.enterContext(patch.object(be.time, "sleep"))
        self.backend = be.Win32BossBackend()
        self.backend.map_uia_point_to_physical_screen = lambda hwnd, x, y: (x, y)
        self.uia = Mock()
        self.backend._get_uia = lambda: self.uia
        self.doc = _Node(be.CT_DOCUMENT)
        self.row = _Node(be.CT_LIST_ITEM, bounds=dict(x=1417, y=322, width=451, height=92))
        self.row.CurrentProcessId = self.doc.CurrentProcessId = 52
        self.uia.CompareElements.side_effect = lambda a, b: a is b

    def test_chromium_one_stale_hit_then_same_row(self):
        self.uia.ElementFromPoint.side_effect = [self.doc, self.row]
        self.assertTrue(self.backend.verify_popup_row(1, self.row, 1642, 368))
        self.assertEqual(self.uia.ElementFromPoint.call_count, 2)
        self.sleep.assert_called_once_with(.03)

    def test_clipped_row_never_matches_underlying_table(self):
        self.uia.ElementFromPoint.return_value = self.doc
        self.assertFalse(self.backend.verify_popup_row(1, self.row, 1642, 368))
        self.assertEqual(self.uia.ElementFromPoint.call_count, 2)

    def test_foreign_window_stops_without_retry(self):
        self.doc.CurrentProcessId = 63
        self.uia.ElementFromPoint.side_effect = [self.doc, self.row]
        self.assertFalse(self.backend.verify_popup_row(1, self.row, 1642, 368))
        self.sleep.assert_not_called()
