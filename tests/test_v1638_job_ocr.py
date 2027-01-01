"""Offline visual retry tests, with synthetic text bounds and a fake BOSS window."""
import json
import threading
import unittest
from unittest.mock import Mock, patch

from tests.test_v1614_jobs_dashboard import adapter_for, SidecarServer, be
from job_ocr import Page, VisualReadError, parse_page, read_visual_jobs
import job_paging


def box(text, x, y, width=30, score=.99):
    return dict(text=text, score=score, box=[x-width/2, y-14, x+width/2, y+14])


def row(name="岗位甲", y=90):
    return [
        box(name, 140, y-15, 120), box("示例公司...", 140, y+30, 120),
        box("34", 570, y), box("29", 660, y), box("0", 750, y),
        box("看过我沟通过", 615, y+48, 164), box("感兴趣", 750, y+48, 76),
        box("·开放中", 910, y+23, 90),
    ]


A, B, C = "岗位甲", "岗位乙", "岗位丙"
FIRST = Page((A, B), (90, 300), None, False)
LAST = Page((B, C), (55, 265), 3, False)


def collect(pages):
    return read_visual_jobs(Mock(side_effect=pages), Mock(), Mock())[0]


class VisualPageTests(unittest.TestCase):
    def test_company_ellipsis_merged_labels_real_zero_and_total(self):
        page = parse_page([*row(), box("共 1 个职位", 100, 270, 160)], 320)
        self.assertEqual(page.rows, (A,))
        self.assertEqual(page.total, 1)
        self.assertIsNone(collect([page, page])[0]["interested_count"])

    def test_closed_empty_or_low_confidence_identity_is_rejected(self):
        for i, value in [(0, "..."), (7, "已关闭")]:
            cells = row()
            cells[i]["text"] = value
            with self.assertRaises(VisualReadError):
                parse_page(cells, 300)
        for i in (0, 7):
            cells = row()
            cells[i]["score"] = .3
            with self.assertRaises(VisualReadError):
                parse_page(cells, 300)
        with self.assertRaises(VisualReadError):
            parse_page(row()[1:], 300)

    def test_missing_middle_row_and_same_titles_are_ambiguous(self):
        for middle in (row("岗位乙", 300)[1:], row("岗位甲", 300)):
            with self.assertRaises(VisualReadError):
                parse_page([*row(), *middle, *row("岗位丙", 510)], 700)

    def test_overlap_verification_and_stuck_wheel(self):
        self.assertEqual([c["title"] for c in collect([FIRST]*2+[LAST]*2)], [A, B, C])
        cropped = Page(LAST.rows, LAST.positions, None, False)
        self.assertEqual(len(collect([FIRST]*2+[cropped]*6)), 3)
        for pages in ([FIRST]*6, [FIRST, LAST], [FIRST]*2+[Page((C,), (85,), 3, False)]*2,
                      [FIRST]*2+[Page(LAST.rows, LAST.positions, 4, False)]*6,
                      [FIRST]*2+[Page(LAST.rows, LAST.positions, None, True)]*6):
            with self.assertRaises(VisualReadError):
                collect(pages)


def visual_adapter():
    adapter = adapter_for()
    adapter.backend.docs_by_hwnd[0x6100][0].element.CurrentBoundingRectangle = dict(
        x=55, y=77, width=1100, height=800)
    adapter.backend.scroll_render_point_wheel = Mock(return_value=dict(ok=True))
    adapter.capture_region_frame = Mock(return_value=dict(ok=True))
    return adapter


class VisualAdapterTests(unittest.TestCase):
    def test_ocr_confirms_without_uia_card_pass_and_traces_only_counts(self):
        a, traces = visual_adapter(), []
        with patch("job_ocr.recognize", side_effect=[FIRST]*2+[LAST]*2):
            result = a.fetch_published_jobs(visual_fallback=True, trace=traces.append)
        self.assertTrue(result["management_confirmed"])
        self.assertEqual(result["paging"]["method"], "visual_ocr")
        self.assertEqual(result["source_counts"]["job_management"], 3)
        self.assertEqual(a.capture_region_frame.call_count, 4)
        a._read_job_list_paged.assert_not_called()
        self.assertNotIn(A, str(traces))

    def test_no_partial_import_or_recommendation_fallback(self):
        with patch("job_ocr.recognize", side_effect=[FIRST, LAST]):
            result = visual_adapter().fetch_published_jobs(visual_fallback=True)
        self.assertEqual(result["code"], "job_ocr_unverified")
        self.assertEqual(result["jobs"], [])

    def test_account_and_anomaly_guards(self):
        with patch.object(be, "_performance_account", side_effect=[("1","甲"), ("2","乙")]), \
                patch("job_ocr.recognize", side_effect=[FIRST]*2+[LAST]*2):
            result = visual_adapter().fetch_published_jobs(visual_fallback=True)
        self.assertEqual(result["code"], "boss_account_changed")
        a = visual_adapter()
        a.detect_boss_app_error_window = Mock(side_effect=[False, True])
        self.assertEqual(a.fetch_published_jobs(visual_fallback=True)["code"], "boss_operation_blocked")
        a.capture_region_frame.assert_not_called()
        a.backend.scroll_render_point_wheel.assert_not_called()

    def test_visual_flag_reaches_isolated_process(self):
        with patch("job_paging.subprocess.run", return_value=Mock(returncode=0, stdout=b"{}")) as run:
            job_paging.isolated_fetch(allow_navigation=True, include_closed=False, visual_fallback=True)
        self.assertTrue(json.loads(run.call_args.args[0][-1])["visual_fallback"])

    def test_single_fallback_after_timeout_in_self_check_and_manual(self):
        for trigger in ("manual", "self_check", "schedule"):
            server = Mock(_use_job_worker=True, boss=adapter_for(), _boss_ui_lock=threading.Lock(),
                          _lock=threading.Lock())
            server.has_active_loop.return_value = False
            server._daily_check_key.return_value = None
            server._fetch_jobs_timing_stats.return_value = dict(sample_count=0, recommended_duration_ms=3000)
            with patch("job_paging.time.sleep"), patch("job_paging.isolated_fetch", side_effect=[
                    TimeoutError(), TimeoutError(), TimeoutError(), dict(ok=False, code="job_ocr_unverified", jobs=[])
            ]) as worker:
                SidecarServer._rpc_boss_fetch_published_jobs(server, {"_trigger_source": trigger})
            self.assertEqual([c.kwargs.get("visual_fallback", False) for c in worker.call_args_list],
                             [False, False, False, True])
            self.assertTrue(worker.call_args_list[2].kwargs["msaa_fallback"])
            self.assertTrue(all(c.kwargs["fast"] for c in worker.call_args_list))
            self.assertLessEqual(worker.call_args_list[0].kwargs["timeout"], 27)
            self.assertLessEqual(worker.call_args_list[1].kwargs["timeout"], 17)
