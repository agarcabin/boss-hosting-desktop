"""Synthetic monthly menu and table. No desktop or live BOSS account."""
from unittest import TestCase
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from test_boss_scraper_and_performance import _FakeBackend, _Node, _TreeWalker


class MonthlyOptionTests(TestCase):
    def test_exact_id_has_priority_without_case_or_width_folding(self):
        job = {"title": "旧岗位", "boss_job_id": "ABC"}
        renamed = {"title": "新岗位", "boss_job_id": "ABC"}
        pair = (renamed, object())
        self.assertEqual(be._monthly_option(job, [({"title": "旧岗位"}, object()), pair]), (pair, ""))
        for mismatch in ("abc", "ＡＢＣ"):
            self.assertFalse(be._monthly_job_match(job, dict(job, boss_job_id=mismatch)))

    def test_ocr_spaces_and_full_width_only_no_fuzzy_match(self):
        job = {"title": "装配工 ２３ 元／小时（Ａ）"}
        self.assertTrue(be._monthly_job_match(job, {"title": "装配工23元/小时(A)"}))
        for other in ("装配工23元/小时", "装配工23元/小时(a)", "装配工23元/小时(A)...", "装配工24元/小时(A)"):
            self.assertFalse(be._monthly_job_match(job, {"title": other}))
        self.assertFalse(be._monthly_job_match({}, {}))
        self.assertFalse(be._monthly_job_match({"title": "质检①"}, {"title": "质检1"}))
        self.assertFalse(be._monthly_job_match({"title": "质检…"}, {"title": "质检…"}))

    def test_duplicate_rows_preserved_only_when_requested(self):
        root = _Node(be.CT_GROUP, children=[_Node(be.CT_LIST_ITEM, name="总装操作员") for _ in range(2)])
        walker = _TreeWalker(root)
        self.assertEqual(len(be._extract_data_recruit_dropdown_elements(root, walker=walker)), 1)
        pairs = be._extract_data_recruit_dropdown_elements(root, walker=walker, keep_duplicates=True)
        self.assertEqual(len(pairs), 2)
        self.assertEqual(be._monthly_option({"title": "总装操作员"}, pairs), (None, "option_duplicate_title"))
        for job, _ in pairs:
            job["boss_job_id"] = "abc"
        self.assertEqual(be._monthly_option(pairs[0][0], pairs), (None, "option_duplicate_id"))


class MonthlyMenuTests(TestCase):
    def setUp(self):
        self.now = self.delay = 0.
        self.opened = None
        self.selected_id = ""
        self.selected_text = ""
        self.triggers = 0
        self.chosen = []
        self.option = self.row("装配工２３元／小时")
        self.aggregate = self.row("全部职位")
        self.menu = _Node(be.CT_GROUP, cls="ui-select-dropdown",
                          bounds=dict(x=650, y=60, width=330, height=240), children=[self.aggregate, self.option])
        self.trigger = _Node(be.CT_BUTTON, name="全部职位", cls="ui-select",
                             bounds=dict(x=650, y=25, width=330, height=35))
        self.root = _Node(be.CT_DOCUMENT, bounds=dict(x=0, y=0, width=1000, height=700), children=[
            self.trigger, _Node(be.CT_BUTTON, name="月报"), _Node(be.CT_BUTTON, name="明细数据"),
            _Node(be.CT_TEXT, name="2026-12"), self.menu,
        ])
        self.doc = be.DocumentInfo(runtime_id=(2,), source_hwnd=2, element=self.root,
                                   url="https://www.zhipin.com/web/chat/data-recruit")
        backend = _FakeBackend()
        backend.walker = _TreeWalker(self.root)
        self.adapter = be.BossElectronAdapter(backend=backend, sleep_fn=self.sleep, monotonic_fn=lambda: self.now)
        self.adapter.bound_window = backend.windows[0]
        self.adapter.detect_state = Mock(return_value={"state": "workbench_ready"})
        self.adapter.detect_boss_app_error_window = Mock(return_value=None)
        self.adapter.discover_documents = self.discover
        self.adapter.dispatch_action_once = self.click
        self.enterContext(patch.object(be, "_performance_account", return_value=("fake", "")))
        self.enterContext(patch.object(be, "_is_element_selected", return_value=True))
        self.enterContext(patch.object(be, "_monthly_visible_table", return_value=(self.root, [], [])))
        self.enterContext(patch.object(be, "parse_monthly_performance_rows", side_effect=lambda *a, **kw: [
            {"stat_date": "2026-12-01", "value": 1 if self.trigger.CurrentName == "全部职位" else 2}
        ]))
        self.enterContext(patch.object(be.time, "monotonic", lambda: self.now))
        self.scroll = self.enterContext(patch.object(be, "_vertical_scroll_pattern", return_value=None))

    @staticmethod
    def row(title):
        return _Node(be.CT_LIST_ITEM, name=title, bounds=dict(x=670, y=80, width=250, height=30))

    def sleep(self, seconds):
        self.now += seconds

    def discover(self, *args, **kwargs):
        self.menu.CurrentIsOffscreen = self.opened is None or self.now - self.opened < self.delay
        for item in self.menu.children:
            item.CurrentIsOffscreen = self.menu.CurrentIsOffscreen
        self.adapter.backend.walker.refresh(self.root)
        return [self.doc]

    def click(self, node):
        if node is self.trigger:
            self.triggers += 1
            self.opened = self.now if self.opened is None else None
        else:
            self.chosen.append(node)
            self.trigger.CurrentName = self.selected_text if self.selected_text and node is self.option else node.CurrentName
            self.trigger.CurrentAutomationId = self.selected_id if node is self.option else ""
            self.opened = None

    def collect(self, jobs=None, **options):
        return self.adapter.collect_monthly_performance(
            jobs or [{"title": "装配工 23元/小时"}], today="2026-12-02", **options)

    def test_delayed_menu_one_open_then_restore_no_wheel(self):
        self.delay = .21
        self.selected_text = "装配工 23 元 / 小时"
        result = self.collect()
        self.assertEqual(result["skipped_count"], 0)
        self.assertEqual(len(result["scopes"]), 2)
        self.assertEqual(self.chosen, [self.option, self.aggregate])
        self.assertEqual(self.triggers, 2)
        self.scroll.assert_not_called()

    def test_same_id_renamed_title_rechecks_actual_selected_header(self):
        self.option.CurrentAutomationId = self.selected_id = "jobId:ABC"
        result = self.collect([{"title": "装配员旧标题", "boss_job_id": "ABC"}])
        self.assertEqual(result["scopes"][1]["boss_job_id"], "ABC")
        self.assertEqual(self.chosen, [self.option, self.aggregate])

    def test_header_id_conflict_cannot_attribute_any_detail(self):
        self.option.CurrentAutomationId = "jobId:ABC"
        self.selected_id = "jobId:DEF"
        result = self.collect([{"title": "装配工23元/小时", "boss_job_id": "ABC"}])
        self.assertEqual(result["skip_reasons"], {"unverified_table": 1})
        self.assertEqual(len(result["scopes"]), 1)

    def test_no_click_when_id_conflicts_or_bounds_escape_menu(self):
        self.option.CurrentAutomationId = "jobId:ABC"
        result = self.collect([{"title": "装配工23元/小时", "boss_job_id": "DEF"}])
        self.assertEqual(result["skip_reasons"], {"option_id_conflict": 1})
        self.option.CurrentBoundingRectangle["x"] = 10
        result = self.collect()
        self.assertEqual(result["skip_reasons"], {"option_click_unavailable": 1})
        self.assertFalse(self.chosen)
        self.scroll.assert_not_called()

    def test_normalized_collisions_never_choose_a_job(self):
        result = self.collect([{"title": "装配工23元/小时"}, {"title": "装配工 ２３元／小时"}])
        self.assertEqual(result["skip_reasons"], {"ambiguous_title": 2})
        self.assertEqual(self.triggers, 0)
        self.menu.children.append(self.row("装配工23元/小时"))
        result = self.collect()
        self.assertEqual(result["skip_reasons"], {"option_duplicate_title": 1})
        self.assertFalse(self.chosen)

    def test_deadline_stops_retries_and_preserves_aggregate(self):
        self.delay = .22
        result = self.collect(jobs_deadline=.42)
        self.assertEqual(result["skip_reasons"], {"budget": 1})
        self.assertEqual(len(result["scopes"]), 1)
        self.assertFalse(self.chosen)
        self.scroll.assert_not_called()
        self.assertLessEqual(self.now, .42)

    def test_ocr_row_does_not_claim_known_renamed_job(self):
        self.option.CurrentAutomationId = "jobId:ABC"
        result = self.collect([{"title": "装配工23元/小时"}, {"title": "旧标题", "boss_job_id": "ABC"}])
        self.assertEqual(result["skip_reasons"], {"option_id_conflict": 1})
        self.assertEqual(self.chosen, [self.option, self.aggregate])
        self.assertEqual(result["scopes"][1]["boss_job_id"], "ABC")

    def historical(self, history=True):
        return self.collect([{"title": "临时工普工", "monthly_history_only": history}],
                            job_account=None, missing_dates=[[], ["2026-12-01"]])

    def test_history_reads_closed_label_without_city_salary_or_badge(self):
        self.option.CurrentName = ""
        self.option.children = [_Node(be.CT_TEXT, name=t)
                                for t in ("临时工普工(关闭)", "集", "温州", " (6000-7000元)")]
        self.selected_text = "临时工普工（关闭）"
        result = self.historical()
        self.assertEqual(self.chosen, [self.option, self.aggregate])
        self.assertEqual(result["scopes"], [{"boss_job_title": "临时工普工", "scope_index": 1,
                                             "items": [{"stat_date": "2026-12-01", "value": 2}]}])

    def test_history_does_not_require_status_in_header(self):
        self.option.CurrentName = "临时工普工(已关闭)"
        self.selected_text = "临时工普工"
        self.assertEqual(len(self.historical()["scopes"]), 1)

    def test_closed_job_unavailable_to_normal_read(self):
        self.option.CurrentName = "临时工普工(关闭)"
        self.assertFalse(self.historical(False)["scopes"])
        self.assertFalse(self.chosen)

    def test_history_no_attribution_if_header_stays_aggregate(self):
        self.option.CurrentName = "临时工普工(关闭)"
        self.selected_text = "全部职位"
        result = self.historical()
        self.assertFalse(result["scopes"])
        self.assertEqual(result["skip_reasons"], {"unverified_table": 1})

    def test_history_checks_clipped_duplicate_before_selecting(self):
        self.option.CurrentName = "临时工普工(关闭)"
        other = self.row("临时工普工（关闭）")
        other.CurrentBoundingRectangle["y"] = 430
        self.menu.children.append(other)
        result = self.historical()
        self.assertEqual(result["skip_reasons"], {"option_duplicate_title": 1})
        self.assertFalse(self.chosen)

    def test_history_reuses_open_popup_after_interruption(self):
        self.option.CurrentName = "临时工普工(关闭)"
        self.opened = self.now
        with patch.object(be, "_monthly_anchored_popup",
                          side_effect=lambda *args: self.menu if self.opened is not None else None):
            self.assertEqual(len(self.historical()["scopes"]), 1)
        self.assertEqual(self.triggers, 1)
        self.assertEqual(self.chosen, [self.option, self.aggregate])

    def test_cancel_during_load_never_clicks_a_job(self):
        self.delay = .22
        self.collect(cancel=lambda: self.now > .42)
        self.assertFalse(self.chosen)
        self.scroll.assert_not_called()
