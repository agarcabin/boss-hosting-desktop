"""Offline BOSS data-overview dropdown with recycled rows and a short viewport."""
from unittest import TestCase
from unittest.mock import Mock, patch

from test_boss_scraper_and_performance import _FakeBackend, _FakeClock, _Node, _TreeWalker
from adapters import boss_electron as be


class DailyMenuTests(TestCase):
    def setUp(self):
        self.clock = _FakeClock()
        self.backend = _FakeBackend()
        self.win = self.backend.windows[0]
        self.day = "2026-12-10"
        self.tomorrow = False
        self.cancelled = False
        self.offset = self.opens = 0
        self.width = 3
        self.opened = None
        self.delay = .20
        self.titles = ["装配工", "包装工", "电子质检员", "理货员", "配送员", "搬运工", "操作员"]
        self.selected = []
        self.fail_title = ""
        self.moves = []
        self.occluded = False
        self.stop_on_wheel = False
        self.popup = _Node(be.CT_GROUP, cls="ui-select-dropdown",
                           bounds=dict(x=680, y=60, width=280, height=230))
        self.scope = _Node(be.CT_BUTTON, cls="ui-select", name="全部职位",
                           bounds=dict(x=680, y=15, width=280, height=35))
        self.date = _Node(be.CT_BUTTON, cls="ui-select", name="昨日",
                          bounds=dict(x=300, y=15, width=220, height=35))
        self.root = _Node(be.CT_DOCUMENT, bounds=dict(x=0, y=0, width=1000, height=700))
        self.walker = self.backend.walker = _TreeWalker(self.root)
        self.doc = be.DocumentInfo(runtime_id=(1, 2), url="https://www.zhipin.com/web/client/data-recruit",
                                   source_hwnd=self.win.hwnd, element=self.root)
        self.backend.verify_popup_row = self.verify
        self.backend.scroll_render_point_wheel = self.wheel
        self.adapter = be.BossElectronAdapter(backend=self.backend, sleep_fn=self.sleep,
                                              monotonic_fn=self.clock.monotonic)
        self.adapter.bound_window = self.win
        self.adapter.detect_state = Mock(return_value={"state": "workbench_ready"})
        self.adapter.detect_boss_app_error_window = Mock(return_value=None)
        self.adapter.discover_documents = Mock(return_value=[self.doc])
        self.adapter.dispatch_action = self.click
        self.adapter.dispatch_action_once = self.click
        self.enterContext(patch.object(be, "yesterday_china_iso",
                                       side_effect=lambda: "2026-12-11" if self.tomorrow else self.day))
        self.enterContext(patch.object(be, "extract_performance_metrics_from_document", side_effect=self.metrics))
        self.enterContext(patch.object(be, "_resolve_invoke_action", return_value=None))
        self.enterContext(patch.object(be, "Win32BossBackend", _FakeBackend))
        self.remount()

    def metrics(self, doc, **kwargs):
        value = 99 if self.scope.CurrentName == "全部职位" else self.titles.index(self.scope.CurrentName) + 1
        keys = be._PERFORMANCE_METRIC_KEYS
        return {"metrics": dict.fromkeys(keys, value), "raw_metrics": dict.fromkeys(keys, str(value)),
                "metric_status": dict.fromkeys(keys, "observed"), "found_count": len(keys),
                "busy": False, "metrics_cleared_while_loading": False, "content_date": self.day}

    def remount(self):
        self.root.children = [self.date, self.scope]
        self.popup.children = []
        if self.opened is not None and self.clock.now - self.opened >= self.delay:
            self.root.children.append(self.popup)
            options = self.titles[self.offset:self.offset + self.width]
            if self.offset == 0:
                options = ["全部职位"] + options
            for i, title in enumerate(options):
                self.popup.children.append(_Node(
                    be.CT_LIST_ITEM, cls="ui-select-item", name=title,
                    aid="jobId:" + title.encode().hex() if title != "全部职位" else "",
                    bounds=dict(x=690, y=65 + 30 * i, width=240, height=28)))
            if self.offset + self.width >= len(self.titles):
                self.popup.children.append(_Node(be.CT_TEXT, name="已到底",
                    bounds=dict(x=690, y=65 + 30 * len(options), width=240, height=28)))
        self.walker.refresh(self.root)

    def click(self, node, **_):
        if node is self.scope:
            self.opens += 1
            self.opened = self.clock.now if self.opened is None else None
        else:
            self.assertIn(node, self.popup.children, "cannot select a stale or background row")
            title = node.CurrentName
            self.selected.append(title)
            if title == self.fail_title:
                return {"ok": False}
            self.scope.CurrentName = title
            self.opened = None
        self.remount()
        return {"ok": True}

    def verify(self, hwnd, row, x, y):
        self.assertEqual(hwnd, self.win.hwnd)
        self.assertIn(row, self.popup.children)
        return not self.occluded

    def wheel(self, hwnd, x, y, *, delta, notches, popup_only):
        self.assertTrue(popup_only)
        self.assertEqual(notches, 1)
        self.assertIsNotNone(self.opened)
        self.moves.append(delta)
        if self.stop_on_wheel:
            self.cancelled = True
        self.offset = max(0, min(len(self.titles) - self.width, self.offset + (1 if delta < 0 else -1)))
        self.remount()
        return {"ok": True, "posted": 1}

    def sleep(self, seconds):
        self.clock.sleep(seconds)
        self.remount()

    def collect(self, **kwargs):
        return self.adapter.collect_daily_performance(
            stat_date=self.day, allow_navigation=False, cancel=lambda: self.cancelled, **kwargs)

    def test_short_first_page_discovers_all_and_restores_aggregate_from_last_viewport(self):
        data = self.collect()
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["discovered_job_titles"], self.titles)
        self.assertEqual(data["per_job_count"], len(self.titles))
        self.assertEqual([i["viewed_by_me"] for i in data["records"]], [99, *range(1, 8)])
        self.assertEqual(self.selected, self.titles + ["全部职位"])
        self.assertIn(-120, self.moves)
        self.assertIn(120, self.moves)

    def test_one_failed_selection_does_not_discard_later_jobs(self):
        self.fail_title = self.titles[1]
        data = self.collect()
        self.assertEqual(data["skipped_jobs"], [self.fail_title])
        self.assertEqual(data["records"][2]["collection_status"], "failed")
        self.assertNotIn("viewed_by_me", data["records"][2])
        self.assertEqual(data["per_job_count"], len(self.titles) - 1)
        self.assertEqual(self.selected[-2:], [self.titles[-1], "全部职位"])

    def test_one_two_and_four_visible_rows_do_not_limit_discovery(self):
        for width in (1, 2, 4):
            with self.subTest(width=width):
                self.width = width
                self.selected.clear()
                self.offset = 0
                self.remount()
                data = self.collect()
                self.assertEqual(data["discovered_job_titles"], self.titles)
                self.assertEqual(data["per_job_count"], len(self.titles))
                self.assertEqual(self.selected, self.titles + ["全部职位"])

    def test_missing_target_after_discovery_does_not_drop_remaining_jobs(self):
        page = self.adapter._page_data_recruit_dropdown

        def changed(*args, **kwargs):
            jobs = page(*args, **kwargs)
            if kwargs.get("target") is None and not kwargs.get("top_only"):
                self.titles.remove("电子质检员")
                self.offset = 0
                self.remount()
            return jobs

        self.adapter._page_data_recruit_dropdown = changed
        data = self.collect()
        self.assertIn("电子质检员", data["skipped_jobs"])
        self.assertNotIn("电子质检员", self.selected)
        self.assertEqual(data["per_job_count"], len(self.titles))
        self.assertEqual(self.selected[-2:], [self.titles[-1], "全部职位"])

    def test_closed_rows_are_skipped_and_cap_limits_only_collection(self):
        self.titles[1] += "(关闭)"
        data = self.collect(max_jobs=2)
        self.assertEqual(data["per_job_count"], 2)
        self.assertNotIn(self.titles[1], data["discovered_job_titles"])
        self.assertEqual(self.selected, [self.titles[0], self.titles[2], "全部职位"])
        self.assertIn(self.titles[-1], data["discovered_job_titles"])

    def test_occlusion_must_not_scroll_or_toggle_again(self):
        self.occluded = True
        data = self.collect()
        self.assertEqual(self.opens, 1)
        self.assertEqual((self.moves, self.selected), ([], []))
        self.assertTrue(data["ok"])
        self.assertFalse(data["job_paging"]["complete"])
        self.assertEqual(data["per_job_count"], 0)

    def test_cancellation_during_scroll_stops_all_further_dispatch(self):
        # The first page can remember the last selection. Cancel during rewind.
        self.offset = len(self.titles) - self.width
        self.stop_on_wheel = True
        self.collect()
        self.assertEqual(self.moves, [120])
        self.assertEqual(self.opens, 1)
        self.assertEqual(self.selected, [])

    def test_summary_only_does_not_open_a_menu(self):
        data = self.collect(collect_per_job=False)
        self.assertTrue(data["ok"])
        self.assertEqual(self.opens, 0)
        self.assertEqual(len(data["records"]), 1)
