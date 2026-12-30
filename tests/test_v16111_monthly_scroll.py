"""Twelve synthetic BOSS positions. Never operate the desktop or post input."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import test_v16111_monthly_menu as fixtures


class MenuPattern:
    def __init__(self, menu):
        self.menu = menu
        self.seeks = []

    @property
    def CurrentVerticalScrollPercent(self):
        return 100 * self.menu.start / (12 - self.menu.size)

    @property
    def CurrentVerticalViewSize(self):
        return 100 * self.menu.size / 12

    def SetScrollPercent(self, axis, value):
        self.menu.assertEqual(axis, -1.)
        self.seeks.append(value)
        if self.menu.pattern_mode == "raises":
            raise OSError("stale")
        if self.menu.pattern_mode != "stuck":
            self.menu.start = round((12 - self.menu.size) * value / 100)


class MonthlyScrollingTests(TestCase):
    def setUp(self):
        self.ui = fixtures.MonthlyMenuTests()
        self.ui.setUp()
        self.addCleanup(self.ui.doCleanups)
        self.adapter = self.ui.adapter
        self.jobs = [dict(title=f"装配工第{n}车间", boss_job_id=f"role-{n}") for n in range(1, 13)]
        self.rows = [self.ui.row(job["title"]) for job in self.jobs]
        for item, node in zip(self.jobs, self.rows):
            node.CurrentAutomationId = "jobId:" + item["boss_job_id"]
        self.start, self.size = 0, 4
        self.open_at = 0
        self.pattern_mode = "active"
        self.menu = self.ui.menu
        self.pattern = MenuPattern(self)
        self.ui.scroll.side_effect = lambda node: self.pattern if node is self.menu and self.pattern_mode else None
        self.ui.aggregate.CurrentBoundingRectangle.update(y=65)
        self.opened = False
        self.chosen = []
        self.show_resume = False
        self.on_wheel = lambda: None
        self.adapter.dispatch_action_once = self.click
        self.adapter.discover_documents = self.read
        self.hit = self.adapter.backend.verify_popup_row = Mock(side_effect=self.verify)
        self.wheel = self.adapter.backend.scroll_render_point_wheel = Mock(side_effect=self.move)
        self.enterContext(patch.object(be, "parse_monthly_performance_rows", side_effect=lambda *a, **kw: [
            {"stat_date": "2026-12-01", "value": 0 if self.ui.trigger.CurrentName == "全部职位"
             else next(i for i, j in enumerate(self.jobs, 1) if j["title"] == self.ui.trigger.CurrentName)}]))

    def read(self, *args, **kw):
        self.menu.CurrentIsOffscreen = not self.opened
        visible = self.rows[self.start:self.start + self.size] if self.opened else []
        for i, node in enumerate(visible):
            node.CurrentBoundingRectangle.update(y=102 + 38 * i)
        self.menu.children = ([self.ui.aggregate] if self.opened and self.start == 0 else []) + visible
        self.adapter.backend.walker.refresh(self.ui.root)
        docs = [self.ui.doc]
        if self.show_resume:
            docs.append(SimpleNamespace(is_offscreen=False, url="https://www.zhipin.com/web/frame/c-resume"))
        return docs

    def click(self, node):
        if node is self.ui.trigger:
            self.opened = not self.opened
            if self.opened:
                self.start = self.open_at
            return
        self.assertIn(node, self.menu.children)
        self.assertTrue(self.opened)
        if node is not self.ui.aggregate:
            self.chosen.append(self.rows.index(node))
        self.ui.trigger.CurrentName = node.CurrentName
        self.ui.trigger.CurrentAutomationId = node.CurrentAutomationId
        self.opened = False

    def verify(self, hwnd, node, x, y):
        rect = node.CurrentBoundingRectangle
        return (hwnd == self.adapter.bound_window.hwnd and self.opened and node in self.menu.children
                and rect["x"] < x < rect["x"] + rect["width"]
                and rect["y"] < y < rect["y"] + rect["height"])

    def move(self, hwnd, x, y, *, delta, notches, popup_only):
        self.assertEqual((hwnd, x, y), (self.hit.call_args.args[0], *self.hit.call_args.args[2:]))
        self.assertEqual((notches, popup_only), (1, True))
        self.assertIn(delta, (-120, 120))
        distance = self.size - 1 if delta < 0 else 1 - self.size
        self.start = min(12 - self.size, max(0, self.start + distance))
        self.on_wheel()
        return {"ok": True}

    def collect(self, discover=False, **kw):
        return self.adapter.collect_monthly_performance(
            [] if discover else self.jobs, today="2026-12-02", discover_jobs=discover, **kw)

    def assert_all(self, result):
        self.assertEqual(self.chosen, list(range(12)))
        self.assertEqual(result["skipped_count"], 0)
        self.assertEqual([scope["boss_job_id"] for scope in result["scopes"][1:]],
                         [job["boss_job_id"] for job in self.jobs])
        self.assertEqual([scope["items"][0]["value"] for scope in result["scopes"]], list(range(13)))
        self.assertFalse(self.opened)

    def test_discovery_with_only_four_visible_at_a_time(self):
        result = self.collect(discover=True)
        self.assert_all(result)
        self.assertEqual(len(self.pattern.seeks), 11)
        self.wheel.assert_not_called()

    def test_discovery_rewinds_previously_scrolled_menu(self):
        self.open_at = 5
        result = self.collect(discover=True)
        self.assert_all(result)
        self.assertEqual(self.pattern.seeks[0], 0.)
        self.wheel.assert_not_called()

    def test_discovery_rewinds_without_a_scroll_pattern(self):
        self.open_at, self.pattern_mode = 6, None
        result = self.collect(discover=True)
        self.assert_all(result)
        self.assertEqual(self.wheel.call_args_list[0].kwargs["delta"], 120)

    def test_wrong_order_jump_miss_rewinds_only_once(self):
        different_order = [*self.jobs[:4], *self.jobs[5:], self.jobs[4]]
        result = self.adapter.collect_monthly_performance(
            different_order, today="2026-12-02", missing_dates=[[] for _ in range(12)] + [["2026-12-01"]])
        self.assertEqual(self.chosen, [4])
        self.assertEqual(result["scopes"][0]["scope_index"], 12)
        self.assertEqual(self.pattern.seeks[:2], [100., 0.])
        self.assertEqual(self.pattern.seeks.count(0.), 1)
        self.assertEqual(len(self.pattern.seeks), 3)

    def test_ordered_list_jumps_to_live_job_instead_of_five_percent_replays(self):
        result = self.collect()
        self.assert_all(result)
        self.assertEqual(len(self.pattern.seeks), 8)
        self.assertEqual(result["uia_stats"]["menu_jump_hits"], 8)
        self.wheel.assert_not_called()

    def test_three_visible_without_scroll_pattern_or_css_container(self):
        self.size, self.pattern_mode = 3, None
        self.menu.CurrentClassName = ""
        result = self.collect()
        self.assert_all(result)
        self.assertEqual(self.wheel.call_count, 25)
        self.assertEqual(self.hit.call_count, self.wheel.call_count)
        self.assertEqual(result["uia_stats"]["menu_wheels"], 25)

    def test_four_visible_without_scroll_pattern(self):
        self.pattern_mode = None
        result = self.collect()
        self.assert_all(result)
        self.assertEqual(self.wheel.call_count, 15)

    def test_discovery_with_three_visible_and_missing_menu_container(self):
        self.size, self.pattern_mode = 3, None
        self.menu.CurrentClassName = ""
        result = self.collect(discover=True)
        self.assert_all(result)
        self.assertLessEqual(self.wheel.call_count, 32)

    def test_stagnant_pattern_uses_confirmed_wheel_and_preserves_original_index(self):
        self.pattern_mode = "stuck"
        result = self.collect(missing_dates=[[] for _ in range(12)] + [["2026-12-01"]])
        self.assertEqual(self.chosen, [11])
        self.assertEqual(result["scopes"][0]["scope_index"], 12)
        self.assertEqual(result["uia_stats"]["menu_stagnant"], 1)
        self.assertEqual(self.wheel.call_count, 3)

    def test_broken_pattern_cannot_scroll_through_occluder(self):
        self.pattern_mode = "raises"
        self.hit.side_effect = lambda *_: False
        result = self.collect(missing_dates=[[] for _ in range(12)] + [["2026-12-01"]])
        self.assertFalse(self.chosen)
        self.assertFalse(result.get("scopes"))
        self.wheel.assert_not_called()

    def test_resume_appearing_after_first_tick_stops_all_input(self):
        self.pattern_mode = None
        self.on_wheel = lambda: setattr(self, "show_resume", True)
        result = self.collect(missing_dates=[[] for _ in range(12)] + [["2026-12-01"]])
        self.assertFalse(self.chosen)
        self.assertFalse(result.get("scopes"))
        self.assertEqual(self.wheel.call_count, 1)
        self.assertTrue(self.opened)

    def test_account_transition_after_first_tick_stops_all_input(self):
        self.pattern_mode = None
        with patch.object(be, "_performance_account", side_effect=lambda *a: (
                "another" if self.wheel.call_count else "fake", "")):
            result = self.collect(missing_dates=[[] for _ in range(12)] + [["2026-12-01"]])
        self.assertFalse(result.get("scopes"))
        self.assertEqual(self.wheel.call_count, 1)
        self.assertFalse(self.chosen)
        self.assertTrue(self.opened)

    def test_absent_scroll_evidence_not_reported_as_complete_discovery(self):
        self.pattern_mode = None
        self.wheel.side_effect = lambda *a, **kw: {"ok": True}
        result = self.collect(discover=True)
        self.assertEqual(result["skip_reasons"]["option_discovery_incomplete"], 1)
        self.assertEqual(self.chosen, list(range(4)))

    def test_classless_scattered_rows_never_get_wheel_input(self):
        self.pattern_mode = None
        self.menu.CurrentClassName = ""
        self.rows[0].CurrentBoundingRectangle["x"] = 100
        result = self.collect(missing_dates=[[] for _ in range(12)] + [["2026-12-01"]])
        self.assertFalse(result["scopes"])
        self.assertFalse(self.chosen)
        self.wheel.assert_not_called()

    def test_zero_progress_no_endless_ticks_or_fabricated_rows(self):
        self.pattern_mode = None
        self.wheel.side_effect = lambda *a, **kw: {"ok": True}
        result = self.collect(missing_dates=[[] for _ in range(12)] + [["2026-12-01"]])
        self.assertEqual(self.wheel.call_count, 1)
        self.assertEqual(result["skipped_count"], 1)
        self.assertFalse(result["scopes"])

    def test_expired_job_budget_prevents_any_wheel(self):
        self.pattern_mode = None
        result = self.collect(missing_dates=[[] for _ in range(12)] + [["2026-12-01"]], jobs_deadline=.08)
        self.wheel.assert_not_called()
        self.assertEqual(result["skip_reasons"], {"budget": 1})
