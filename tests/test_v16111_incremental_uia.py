"""Offline month backfill with synthetic UIA trees and clocks."""
from unittest import TestCase
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import test_v16111_monthly_menu as menu_fixture
from test_boss_scraper_and_performance import _Node, _TreeWalker


def day(number):
    return f"2026-12-{number:02d}"


def row(number, value):
    return {"stat_date": day(number), **{key: value for key in be.MONTHLY_METRIC_COLUMNS.values()}}


class IncrementalMonthlyTests(TestCase):
    def setUp(self):
        self.ui = menu_fixture.MonthlyMenuTests()
        self.ui.setUp()
        self.addCleanup(self.ui.doCleanups)
        self.adapter = self.ui.adapter
        self.job = {"title": "装配工 23元/小时"}
        self.other = {"title": "未被选中的岗位"}
        self.summary = [row(1, 6), row(2, 4), row(3, 1)]
        self.detail = [row(1, 2), row(2, 1), row(3, 0)]
        self.parse = self.enterContext(patch.object(
            be, "parse_monthly_performance_rows", side_effect=lambda *a, **kw:
            self.summary if self.ui.trigger.CurrentName == "全部职位" else self.detail))
        self.scroller = self.enterContext(patch.object(be, "_performance_scroller", return_value=None))

    def read(self, missing, jobs=None, **kw):
        return self.adapter.collect_monthly_performance(
            [self.job] if jobs is None else jobs, today=day(4), missing_dates=missing, **kw)

    def test_no_missing_dates_does_not_even_detect_boss(self):
        with patch.object(self.adapter.backend, "list_boss_processes") as processes:
            result = self.read([[], []])
            self.assertEqual(result["scopes"], [])
            self.assertEqual(result["uia_stats"]["scopes_skipped"], 2)
            self.assertEqual(self.read([[day(4), "2025-12-01"], []])["scopes"], [])
            self.assertFalse(self.read([[day(1)]]))
            self.assertFalse(self.read([[], [day(2)]], jobs_deadline=0))
            processes.assert_not_called()
        self.adapter.detect_state.assert_not_called()
        self.assertEqual(self.ui.triggers, 0)

    def test_summary_only_exact_dates_no_menu_no_extra_wait_no_scroll(self):
        result = self.read([[day(2), day(2), day(4), day(1)], []])
        self.assertEqual(result["scopes"], [{"scope_index": 0, "items": self.summary[:2]}])
        metrics = result["uia_stats"]
        self.assertTrue(all(type(value) is int for value in metrics.values()))
        self.assertEqual((metrics["scopes_requested"], metrics["scopes_read"], metrics["scopes_skipped"]),
                         (1, 1, 1))
        self.assertEqual((metrics["dates_requested"], metrics["dates_read"]), (2, 2))
        self.assertEqual((metrics["page_reads"], metrics["menu_opens"], metrics["wait_ms"]), (1, 0, 0))
        self.assertFalse(self.ui.chosen)
        self.scroller.assert_not_called()

    def test_original_index_and_real_zero_survive_without_job_discovery_or_aggregate(self):
        progress = Mock()
        with patch.object(be, "_performance_account", return_value=("", "")):
            result = self.read([[], [], [day(3)]], [self.other, self.job], discover_jobs=True, progress=progress)
        self.assertEqual(result["scopes"], [{"scope_index": 2, "boss_job_title": self.job["title"],
                                             "items": [row(3, 0)]}])
        self.assertNotIn("zero_count", result)
        self.assertEqual(result["skipped_count"], 0)
        self.assertEqual(self.ui.chosen, [self.ui.option, self.ui.aggregate])
        self.scroller.assert_not_called()
        progress.assert_called_once_with(1, 1)

    def test_small_gap_first_keeps_original_scope_and_dates(self):
        # The first job has no menu entry. Its failure must not strand the short gap.
        selected = []
        match = be._monthly_option
        def observe(job, pairs):
            selected.append(job["title"])
            return match(job, pairs)
        with patch.object(be, "_monthly_option", side_effect=observe):
            result = self.read([[], [day(1), day(2), day(3)], [day(3)]], [self.other, self.job])
        self.assertEqual(selected[0], self.job["title"])
        self.assertEqual(result["scopes"], [{"scope_index": 2, "boss_job_title": self.job["title"],
                                             "items": [row(3, 0)]}])

    def test_only_older_day_needed_no_yesterday_requirement(self):
        self.detail = [row(1, 0)]
        result = self.read([[], [day(1)]])
        self.assertEqual(result["scopes"][0]["items"], self.detail)
        self.assertEqual(result["skipped_count"], 0)
        self.scroller.assert_not_called()

    def test_partial_result_cannot_invent_missing_days(self):
        self.detail = [row(1, 2), row(3, 0)]
        result = self.read([[day(3)], [day(1), day(2)]])
        self.assertEqual([s["scope_index"] for s in result["scopes"]], [0, 1])
        self.assertEqual(result["scopes"][1]["items"], [row(1, 2)])
        self.assertEqual(result["skip_reasons"], {"missing_dates": 1})
        self.assertEqual(result["uia_stats"]["dates_read"], 2)

    def test_zero_tail_still_reaches_older_target_then_stops(self):
        self.detail = [row(3, 0)]
        pattern = Mock()
        self.scroller.return_value = pattern

        def move(axis, percent):
            self.detail = [row(1, 2)]

        pattern.SetScrollPercent.side_effect = move
        result = self.read([[], [day(1), day(3)]])
        self.assertEqual(result["scopes"][0]["items"], [row(1, 2), row(3, 0)])
        self.assertEqual(result["uia_stats"]["table_scrolls"], 1)
        self.assertEqual(pattern.SetScrollPercent.call_count, 2)  # Seek, then restore.

    def test_budget_preserves_only_verified_rows(self):
        self.summary = [row(1, 5)]
        pattern = Mock()
        self.scroller.return_value = pattern
        result = self.read([[day(1), day(3)], [day(3)]], jobs_deadline=.08)
        self.assertEqual(result["scopes"], [{"scope_index": 0, "items": [row(1, 5)]}])
        self.assertEqual(result["skip_reasons"], {"budget": 2})
        self.assertEqual(result["uia_stats"]["wait_ms"], 80)
        self.assertEqual(self.ui.triggers, 0)

    def test_even_skipped_jobs_must_participate_in_uniqueness_check(self):
        for jobs, reason in (([{"title": "装配工２３元／小时"}, self.job], "ambiguous_title"),
                             ([dict(self.other, boss_job_id="abc"), dict(self.job, boss_job_id="abc")], "ambiguous_id")):
            result = self.read([[], [], [day(2)]], jobs)
            self.assertEqual(result["skip_reasons"], {reason: 1})
            self.assertFalse(result["scopes"])
        self.assertFalse(self.ui.chosen)

    def test_account_contradiction_never_returns_summary_or_job(self):
        self.assertFalse(self.read([[day(1)], [day(2)]], job_account=("wrong", "")))
        with patch.object(be, "_performance_account", return_value=("", "known")):
            self.assertFalse(self.read([[day(1)], []], job_account=("missing-id", "known")))
            self.assertFalse(self.read([[day(1)], []], job_account=("", "different")))
        with patch.object(be, "_performance_account", side_effect=[
                ("fake", ""), ("fake", ""), ("fake", ""), ("other", "")]):
            self.assertFalse(self.read([[day(1)], [day(2)]], job_account=("fake", "")))
        self.assertFalse(self.ui.chosen)

    def test_stale_aggregate_not_attributed_to_new_job(self):
        observed = []

        def changing_table(*args, **kwargs):
            observed.append(self.ui.trigger.CurrentName)
            return self.summary if len(observed) <= 2 else self.detail

        self.parse.side_effect = changing_table
        result = self.read([[], [day(2)]])
        self.assertEqual(result["scopes"][0]["items"], [row(2, 1)])
        self.assertGreaterEqual(len(observed), 3)

    def test_slow_switch_does_not_copy_zero_from_previous_aggregate(self):
        self.parse.side_effect = lambda *a, **kw: [row(3, 0 if self.ui.now < 3 else 2)]
        result = self.read([[], [day(3)]])
        self.assertEqual(result["scopes"][0]["items"], [row(3, 2)])
        self.assertGreaterEqual(self.ui.now, 3)

    def test_legacy_full_month_keeps_original_scope_shape_and_zero_tail(self):
        result = self.read(None)
        self.assertEqual(result["scopes"], [{"items": self.summary}])
        self.assertEqual(result["zero_count"], 1)


class IncrementalTableTests(TestCase):
    def test_local_cache_uses_raw_subtree_and_rejects_ambiguous_or_stale_controls(self):
        backend = Mock()
        uia = backend._get_uia.return_value
        doc = Mock()
        hits = doc.FindAllBuildCache.return_value
        hits.Length = 1
        node = hits.GetElement.return_value
        node.CachedIsOffscreen = False
        node.CachedClassName = "ui-select-dropdown menu"
        node.CachedName = "明细数据"
        node.CachedControlType = be.CT_BUTTON
        tree = be._RawViewRead(Mock())
        self.assertIs(be._monthly_cached_control(backend, doc, tree), node)
        request = uia.CreateCacheRequest.return_value
        self.assertEqual(request.TreeScope, 7)
        self.assertIs(request.TreeFilter, uia.RawViewCondition)
        self.assertTrue({30003, 30005, 30012, 30022, 30045, 30079}.issubset(
            {call.args[0] for call in request.AddProperty.call_args_list}))
        self.assertIn(id(node), tree.children)
        tree.snapshot.assert_not_called()
        self.assertIs(be._monthly_cached_control(backend, doc, tree, label="明细数据"), node)
        self.assertIsNone(be._monthly_cached_control(backend, doc, tree, label="月报"))
        hits.Length = 2
        self.assertIsNone(be._monthly_cached_control(backend, doc, tree))
        hits.Length = 1
        node.CachedIsOffscreen = True
        self.assertIsNone(be._monthly_cached_control(backend, doc, tree))
        doc.FindAllBuildCache.side_effect = RuntimeError("provider unavailable")
        self.assertIsNone(be._monthly_cached_control(backend, doc, tree))
        self.assertIsNone(be._monthly_cached_control(backend, doc, None))

    def test_same_observation_reuses_document_without_second_provider_query(self):
        doc, backend = Mock(), Mock()
        tree = be._RawViewRead(Mock())
        tree.bind(doc)
        self.assertIsNone(be._monthly_cached_control(backend, doc, tree, label="月报"))
        doc.FindAllBuildCache.assert_not_called()

    def test_sparse_table_reads_all_dates_but_skips_unneeded_metrics(self):
        def cells(values):
            return _Node(be.CT_GROUP, offscreen=True, children=[_Node(be.CT_TEXT, name=v) for v in values])

        headings = list(be.MONTHLY_METRIC_COLUMNS)
        header = cells(["日期", *headings])
        data = [cells([f"12.{n}", *([str(n)] * len(headings))]) for n in range(1, 30)]
        for split in (False, True):
            tables = ([_Node(50036, children=[header]), _Node(50036, children=data)] if split
                      else [_Node(50036, children=[header, *data])])
            doc = _Node(be.CT_DOCUMENT, children=tables)
            stats = {"row_reads_saved": 0}
            _, labels, rows = be._monthly_visible_table(doc, _TreeWalker(doc), wanted_days={29}, stats=stats)
            parsed = be.parse_monthly_performance_rows(labels, rows, month="2026-12", today=day(30))
            self.assertEqual(parsed, [row(1, 1), row(2, 2), row(29, 29)])
            self.assertEqual(stats["row_reads_saved"], 26)

    def test_descending_table_prefers_top_for_latest_day_and_stops(self):
        seek = Mock(return_value=[row(29, 1)])
        rows = be._collect_monthly_pages([row(18, 2), row(17, 3)], day(30), job=True, targets={day(29)},
                                         scroller=lambda: "table", scroll_read=seek, restore=Mock())
        self.assertEqual(rows, [row(29, 1)])
        seek.assert_called_once_with("table", 0)

    def test_static_scroll_and_conflicts_leave_the_gap_open(self):
        seek = Mock(return_value=[row(1, 5)])
        rows = be._collect_monthly_pages([row(1, 2)], day(30), job=True, targets={day(1), day(29)},
                                         scroller=Mock, scroll_read=seek, restore=Mock())
        self.assertEqual(rows, [])
        self.assertEqual(seek.call_count, 3)
