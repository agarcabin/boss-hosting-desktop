"""Offline tests. Window snapshots, OCR text boxes and native handles are synthetic."""
import json
import subprocess
import unittest
from unittest.mock import Mock, patch

import job_paging
from tests.test_v1638_job_ocr import box, row
from tests.test_v1682_partial_jobs import be, real_adapter
from tests.test_v1692_mounted import snapshot


def frame(selected=True):
    w, h = 1100, 540
    buf = bytearray(b"\xff" * (w*h*4))
    if selected:
        buf[4*(63*w+144):4*(63*w+256)] = b"\xda\xc0\x03\xff" * 112
    return dict(ok=True, width=w, height=h, bgra=bytes(buf))


def boxes(title="测试工种", total=1):
    return [box(f"开放中({total})", 200, 40, 102), box("待开放", 360, 40, 84),
            box("已关闭", 520, 40, 84), *row(title, y=210)]


def direct_reader(a, hint, trace=None):
    return a.fetch_published_jobs(fast=True, startup=True, startup_window=hint, mounted_only=True,
                                  visual_fallback=True, trace=trace)


class DirectScreenshotTests(unittest.TestCase):
    def setUp(self):
        self.a = a = real_adapter(["测试工种"], 1)
        a.detect_state()
        a.backend.windows[0].rect = (0, 0, 1100, 540)
        a.backend.list_render_child_hwnds = Mock(return_value=[99])
        self.birth = patch.object(be, "_process_birth", return_value=17).start()
        self.addCleanup(patch.stopall)
        self.hint = a.job_window_hint()
        self.assertEqual(self.hint["birth"], 17)
        a.detect_state = a.discover_documents = a._resolve_walker = Mock(side_effect=AssertionError("UIA"))
        a.backend.scroll_render_point_wheel = Mock(return_value=dict(ok=True))
        a.capture_window_frame = Mock(return_value=frame())
        self.recognize = patch("resume_ocr.run_rapidocr_on_bgra", return_value=dict(ok=True, boxes=boxes())).start()

    def test_rendered_open_jobs_only_no_uia_or_navigation(self):
        trace = []
        result = direct_reader(self.a, self.hint, trace.append)
        self.assertTrue(result["ok"] and result["management_confirmed"] and result["paging"]["direct"], result)
        self.assertEqual([item["title"] for item in result["jobs"]], ["测试工种"])
        self.a._resolve_walker.assert_not_called()
        self.a._dispatch_left_nav_click.assert_not_called()
        self.a.backend.scroll_render_point_wheel.assert_not_called()
        self.recognize.assert_called_once()
        self.assertNotIn("测试工种", str(trace))

    def test_requires_positive_window_identity_before_capture(self):
        for bad_hint in (None, dict(self.hint, birth=77), dict(self.hint, render=[11])):
            self.assertFalse(direct_reader(self.a, bad_hint)["ok"])
        self.a.capture_window_frame.assert_not_called()
        self.a.detect_state.assert_not_called()

    def test_credential_or_security_dialog_discards_everything(self):
        for label in ("安全验证", "请重新登录"):
            self.recognize.return_value = dict(ok=True, boxes=[*boxes(), box(label, 160, 330)])
            result = direct_reader(self.a, self.hint)
            self.assertEqual(result["code"], "boss_operation_blocked")
            self.assertFalse(result["jobs"])
        self.a.backend.scroll_render_point_wheel.assert_not_called()

    def test_ambiguous_page_or_filter_does_not_scroll(self):
        self.recognize.return_value = dict(ok=True, boxes=row())
        self.assertFalse(direct_reader(self.a, self.hint)["ok"])
        self.recognize.return_value = dict(ok=True, boxes=boxes())
        self.a.capture_window_frame.return_value = frame(selected=False)
        self.assertFalse(direct_reader(self.a, self.hint)["ok"])
        self.a.backend.scroll_render_point_wheel.assert_not_called()

    def test_navigation_during_recognition_is_terminal(self):
        self.a.capture_window_frame.side_effect = [frame(), frame(selected=False)]
        self.assertEqual(direct_reader(self.a, self.hint)["code"], "boss_operation_blocked")
        self.a.backend.scroll_render_point_wheel.assert_not_called()

    def test_multiple_views_overlap_and_do_not_call_uia_for_coordinates(self):
        first = boxes(total=3) + row("测试乙", y=380)
        next_page = boxes("测试乙", total=3) + row("测试丙", y=380)
        self.recognize.side_effect = [dict(ok=True, boxes=items) for items in (first, first, next_page)]
        result = direct_reader(self.a, self.hint)
        self.assertEqual(result["total_count"], 3, result)
        self.assertEqual([c.kwargs["physical_point"] for c in self.a.backend.scroll_render_point_wheel.call_args_list],
                         [True, True])

    def test_missing_cards_not_treated_as_a_complete_list(self):
        self.recognize.return_value = dict(ok=True, boxes=boxes(total=2))
        result = direct_reader(self.a, self.hint)
        self.assertFalse(result["ok"])
        self.assertFalse(result["jobs"])


class StartupWorkerTests(unittest.TestCase):
    def test_verified_job_frame_reuses_current_detect_and_skips_left_nav(self):
        a = real_adapter(["测试工种"], 1)
        a.discover_documents = Mock(wraps=a.discover_documents)
        a.extract_left_nav = Mock(side_effect=AssertionError("no nav scan on job page"))
        trace = []
        result = a.fetch_published_jobs(fast=True, startup=True, mounted_only=True, trace=trace.append)
        self.assertTrue(result["management_confirmed"])
        self.assertEqual(a.discover_documents.call_count, 2)  # initial and final identity
        for step in ("reused=True", "account_begin", "navigation_begin", "final_account_end"):
            self.assertIn(step, str(trace))
        self.assertNotIn("测试工种", str(trace))

    def test_no_stale_window_when_document_or_process_changed(self):
        a = real_adapter(["测试工种"], 1)
        self.assertIsNone(a.job_window_hint())
        hint = dict(hwnd=111, pid=900, birth=55)
        r = a.fetch_published_jobs(fast=True, startup=True, mounted_only=True, startup_window=hint)
        self.assertEqual(r["code"], "boss_account_changed")
        self.assertFalse(r["jobs"])

    def test_early_last_reader_keeps_verified_partial_only_unless_blocked(self):
        for end, ok in [(subprocess.TimeoutExpired("reader", 2), True), (dict(ok=False, jobs=[]), False),
                        (dict(ok=False, code="boss_operation_blocked"), False)]:
            reader = Mock(side_effect=[snapshot(1, 3, "uia3"), end])
            with patch("job_paging.time.sleep"):
                result = job_paging.fetch_with_retries(reader, fast=True, confirm=True,
                                                       last_reader=lambda: reader.call_count >= 2)
            self.assertEqual(reader.call_count, 2)
            self.assertEqual(result["ok"], ok)

    def test_startup_options_passed_without_internal_account_labels(self):
        hint = dict(hwnd=111, pid=900, birth=55, render=[44])
        with patch("job_paging.subprocess.run", return_value=Mock(returncode=0, stdout=b"{}")) as run:
            job_paging.isolated_fetch(allow_navigation=True, include_closed=False, fast=True, startup=True,
                                      startup_window=hint, visual_fallback=True, timeout=8)
        opts = json.loads(run.call_args.args[0][-1])
        self.assertTrue(opts["startup"] and opts["visual_fallback"])
        self.assertEqual(opts["startup_window"], hint)
        self.assertEqual(opts["read_budget_s"], 7)
