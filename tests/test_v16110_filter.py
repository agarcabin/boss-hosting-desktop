"""Delayed Chromium list replacement and OCR repaints. Synthetic UIA trees and images only."""
import unittest
from unittest.mock import Mock, patch

import job_paging
from tests.test_v16106_filter import fixture, text, read
from tests.test_v16106_ocr import repaint
from tests.test_v1682_partial_jobs import be, card
from tests.test_v1692_mounted import snapshot
from tests.test_jobs_fast102 import boxes, direct_reader, frame, row


def delayed_list(*, selected=False):
    adapter, root, tab = fixture(mixed=True, selected=selected, total=89)
    tabs = root.children[0]
    start = adapter._monotonic()
    old_sleep = adapter._sleep

    def change(_):
        tabs.children[0].CurrentClassName = ""
        tab.CurrentClassName = "active"

    def refresh(delay):
        old_sleep(delay)
        elapsed = adapter._monotonic() - start
        if elapsed >= .95:
            root.children = [tabs, card("新招工甲"), card("新招工乙"), text("共2个职位")]
        elif elapsed >= .55:
            # Neither the old All count nor the number of currently parsed cards
            # proves coverage. The open count can disappear during a repaint.
            tab.CurrentName = "开放中"
            root.children = [tabs, card("临时旧行")]
        adapter.backend.walker.refresh(root)

    adapter.dispatch_action.side_effect = change
    adapter._sleep = refresh
    return adapter, root, tab


class FilterSettling(unittest.TestCase):
    def test_twenty_mixed_then_one_without_footer_then_two_open(self):
        for selected in (False, True):
            with self.subTest(initially_selected=selected):
                adapter, _, tab = delayed_list(selected=selected)
                start, trace = adapter._monotonic(), []
                result = adapter.fetch_published_jobs(fast=True, startup=True, mounted_only=True, trace=trace.append)
                adapter.dispatch_action.assert_called_once_with(tab)
                self.assertTrue(result["management_confirmed"], trace)
                self.assertEqual(result["paging"]["expected_rows"], 2)
                self.assertEqual([r["title"] for r in result["jobs"]], ["新招工甲", "新招工乙"])
                self.assertLess(adapter._monotonic() - start, 1.9)
                self.assertIn("mixed_status", str(trace))
                self.assertIn("no_footer", str(trace))
                self.assertIn("filter_settled", str(trace))
                self.assertNotIn("新招工", str(trace))

    def test_same_count_with_changing_titles_needs_consecutive_match(self):
        a, root, tab = fixture(selected=False)
        def confirm(_):
            tab.CurrentClassName = "active"
            root.children[0].children[0].CurrentClassName = ""
        a.dispatch_action.side_effect = confirm
        old = a._sleep
        def keep_changing(seconds):
            old(seconds)
            root.children[1] = card(f"岗位浮动{round(a._monotonic()*100)}")
            a.backend.walker.refresh(root)
        a._sleep = keep_changing
        start = a._monotonic()
        r = read(a)
        self.assertFalse(r["management_confirmed"] or r["jobs"])
        self.assertEqual(r["paging"]["reason"], "unstable")
        self.assertLessEqual(a._monotonic()-start, 2.8)
        a.dispatch_action.assert_called_once_with(tab)

    def test_replaced_iframe_can_disappear_briefly_after_guarded_reselect(self):
        a, root, tab = fixture(mixed=True, total=89)
        discover = a.discover_documents
        absent = 0
        def change(_):
            nonlocal absent
            absent = 2
            root.children = [*root.children[:3], text("共2个职位")]
            a.backend.walker.refresh(root)
        def observe(*args, **kwargs):
            nonlocal absent
            if absent:
                absent -= 1
                return []
            return discover(*args, **kwargs)
        a.dispatch_action.side_effect = change
        a.discover_documents = observe
        self.assertTrue(read(a)["management_confirmed"])
        a.dispatch_action.assert_called_once_with(tab)

    def test_existing_page_with_late_tab_group_does_not_click_a_card(self):
        a, root, _ = fixture()
        tabs = root.children.pop(0)
        a.backend.walker.refresh(root)
        start, old = a._monotonic(), a._sleep
        def load(seconds):
            old(seconds)
            if a._monotonic() - start >= .29 and tabs not in root.children:
                root.children.insert(0, tabs)
                a.backend.walker.refresh(root)
        a._sleep = load
        self.assertTrue(read(a)["management_confirmed"])
        a.dispatch_action.assert_not_called()

    def test_open_count_cannot_shrink_to_transient_one(self):
        a, root, tab = fixture(selected=False)
        def shrink(_):
            tab.CurrentClassName, tab.CurrentName = "active", "开放中(1)"
            root.children[0].children[0].CurrentClassName = ""
            root.children = [root.children[0], card("仅一条"), text("共1个职位")]
            a.backend.walker.refresh(root)
        a.dispatch_action.side_effect = shrink
        r = read(a)
        self.assertFalse(r["management_confirmed"] or r["jobs"])
        self.assertTrue(r["paging"]["filter_mismatch"])

    def test_ocr_cannot_override_open_count_with_smaller_total_or_inherit_all_footer(self):
        a, _, _ = fixture(mixed=True, total=89)
        mixed = read(a)
        self.assertEqual(mixed["paging"]["open_filter_count"], 2)
        self.assertEqual(mixed["paging"]["footer_total"], 0)
        for count in (1, 2):
            reader = Mock(side_effect=[mixed, snapshot(count, count, "visual_ocr")])
            with patch("job_paging.time.sleep"):
                result = job_paging.fetch_with_retries(reader, fast=True, confirm=True,
                                                        last_reader=lambda: reader.call_count == 2)
            self.assertEqual(result["paging"]["expected_rows"], 2)
            self.assertEqual(result["management_confirmed"], count == 2)
            self.assertEqual(result["partial"], count == 1)

    def test_preselected_complete_list_is_not_delayed_or_reclicked(self):
        a, _, _ = fixture()
        a._sleep = Mock(side_effect=AssertionError("unexpected wait"))
        with patch.object(be, "extract_published_jobs_from_document",
                          wraps=be.extract_published_jobs_from_document) as scan:
            r = read(a)
        self.assertEqual(scan.call_count, 1)
        self.assertTrue(r["management_confirmed"])
        a.dispatch_action.assert_not_called()
        a._sleep.assert_not_called()

    def test_budget_and_incomplete_list_are_never_success(self):
        a, _, _ = delayed_list()
        start = a._monotonic()
        r = a.fetch_published_jobs(fast=True, startup=True, mounted_only=True, read_budget_s=.8)
        self.assertFalse(r["management_confirmed"] or r["jobs"])
        self.assertLessEqual(a._monotonic()-start, .8)
        a, _, _ = fixture(n=1)
        r = read(a)
        self.assertFalse(r["management_confirmed"] or r["paging"]["complete"])
        self.assertEqual(r["paging"]["expected_rows"], 2)

    def test_changed_account_or_security_alert_ends_polling(self):
        a, _, tab = delayed_list()
        with patch.object(be, "_performance_account", side_effect=[("a","甲"), ("a","甲"), ("b","乙")]):
            r = read(a)
        self.assertFalse(r["ok"] or r["jobs"])
        a.dispatch_action.assert_called_once_with(tab)
        a, _, tab = delayed_list()
        a.detect_boss_app_error_window = Mock(side_effect=[False, False, True])
        self.assertEqual(read(a)["code"], "boss_operation_blocked")
        a.dispatch_action.assert_called_once_with(tab)

    def test_msaa_must_also_wait_for_selected_tab_and_equal_open_counts(self):
        a, root, tab = delayed_list()
        def scan(*args, evidence):
            mixed = a._monotonic() < start + .4
            evidence.update(mixed=mixed)
            rows = [dict(title=t, status="active", source="job_management") for t in ("岗位甲", "岗位乙")]
            return rows, 89 if mixed else 2, 2
        start = a._monotonic()
        with patch("job_msaa.read_mounted_jobs", side_effect=scan) as reader:
            r = a.fetch_published_jobs(fast=True, startup=True, mounted_only=True, msaa_fallback=True)
        self.assertTrue(r["management_confirmed"], r)
        self.assertGreaterEqual(reader.call_count, 3)
        a.dispatch_action.assert_called_once_with(tab)


class RepaintTests(unittest.TestCase):
    def read(self, frames, pages):
        a, _, _ = fixture()
        a.detect_state()
        a.backend.windows[0].rect = (0, 0, 1100, 540)
        a.backend.list_render_child_hwnds = Mock(return_value=[99])
        a.backend.scroll_render_point_wheel = self.wheel = Mock(return_value=dict(ok=True))
        a.capture_window_frame = Mock(side_effect=frames)
        self.trace = []
        with patch.object(be, "_process_birth", return_value=17), patch(
                "resume_ocr.run_rapidocr_on_bgra",
                side_effect=[dict(ok=True, boxes=page) for page in pages]) as self.ocr:
            return direct_reader(a, a.job_window_hint(), self.trace.append)

    def test_brief_repaint_must_end_on_a_fully_verified_image(self):
        one, two = repaint((570, 210)), repaint((580, 210))
        r = self.read([frame(), one, two, one], [boxes()]*2)
        self.assertTrue(r["management_confirmed"], r)
        self.assertEqual(self.ocr.call_count, 2)
        self.assertIn("direct_settle", str(self.trace))
        self.wheel.assert_not_called()
        r = self.read([frame(), one, two, two, two], [boxes()]*3)
        self.assertTrue(r["management_confirmed"], r)
        self.assertEqual(self.ocr.call_count, 3)
        self.wheel.assert_not_called()

    def test_ocr_one_of_two_never_accepts_new_title_or_moving_frame(self):
        one, two = repaint((570, 210)), repaint((580, 210))
        first = boxes(total=2)
        for frames, pages in [
            ([frame(), one, two, repaint((585, 210))], [first]*2),
            ([frame(), one, two, two], [first, first, boxes("另一岗", 2)]),
            ([frame(), one, two, two], [first, first, first + row("新岗位", y=380)]),
            ([frame(), one, two, two, one], [first]*3),
        ]:
            r = self.read(frames, pages)
            self.assertFalse(r["jobs"] or r["ok"], r)
            self.wheel.assert_not_called()
