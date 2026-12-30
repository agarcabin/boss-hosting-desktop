"""Synthetic frames and OCR boxes only. Never use a real desktop or OCR engine."""
import unittest
from unittest.mock import Mock, patch

from tests.test_jobs_fast102 import be, box, boxes, direct_reader, frame, real_adapter, row


def repaint(*positions):
    image = frame()
    pixels = bytearray(image["bgra"])
    for x, y in positions:
        offset = (y * image["width"] + x) * 4
        pixels[offset:offset + 32] = bytes(32)
    return dict(image, bgra=bytes(pixels))


class DirectRecheckTests(unittest.TestCase):
    def setUp(self):
        self.a = a = real_adapter(["测试工种"], 1)
        a.detect_state()
        a.backend.windows[0].rect = (0, 0, 1100, 540)
        a.backend.list_render_child_hwnds = Mock(return_value=[99])
        a.backend.scroll_render_point_wheel = self.wheel = Mock(return_value=dict(ok=True))
        birth = patch.object(be, "_process_birth", return_value=17)
        self.birth = birth.start()
        self.addCleanup(birth.stop)
        self.hint = a.job_window_hint()
        self.base = frame()
        self.local = repaint((570, 210))

    def read(self, frames, pages):
        self.a.capture_window_frame = Mock(side_effect=frames)
        self.trace = []
        self.wheel.reset_mock()
        with patch("resume_ocr.run_rapidocr_on_bgra",
                   side_effect=[dict(ok=True, boxes=page) for page in pages]) as self.ocr:
            result = direct_reader(self.a, self.hint, self.trace.append)
        self.assertNotIn("测试工种", str(self.trace))
        return result

    def blocked(self, frames, pages, reason):
        result = self.read(frames, pages)
        self.assertEqual(result["code"], "boss_operation_blocked", result)
        self.assertFalse(result["jobs"])
        self.assertIn("reason=" + reason, str(self.trace))
        self.wheel.assert_not_called()

    def test_small_counter_change_needs_a_second_verified_read(self):
        updated = boxes()
        updated[5]["text"] = "35"
        for latest in (self.local, self.base):
            result = self.read([self.base, self.local, latest], [boxes(), updated])
            self.assertTrue(result["ok"], result)
            self.assertEqual(self.ocr.call_count, 2)
            self.assertIn("direct_rechecked", str(self.trace))
            self.wheel.assert_not_called()

    def test_repaint_before_wheel_still_requires_overlapping_pages(self):
        first = boxes(total=3) + row("岗位乙", y=380)
        last = boxes("岗位乙", total=3) + row("岗位丙", y=380)
        target = repaint((800, 125))
        result = self.read([self.base] + [self.local]*4 + [target]*2, [first, first, first, last])
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["jobs"]), 3)
        self.assertEqual(self.wheel.call_count, 2)

    def test_missing_total_and_stationary_list_do_not_prove_two_jobs(self):
        first = boxes() + row("岗位乙", y=380)
        first[0]["text"] = "开放中"
        result = self.read([self.base] + [self.local]*7, [first]*5)
        self.assertFalse(result["jobs"])
        self.assertEqual(result["paging"]["reason"], "unverified_bottom", result)

    def test_small_repaint_with_changed_page_or_blocker_never_scrolls(self):
        initial = boxes(total=2)
        shifted = initial[:3] + row("测试工种", y=216)
        for page, reason in [
            (boxes("其他岗位", total=2), "rows_changed"), (boxes(total=3), "rows_changed"),
            (shifted, "rows_changed"), (row(), "page_unverified"),
            (initial + [box("请重新登录", 160, 330)], "blocked"),
            (initial + [box("人机验证", 160, 330)], "blocked"),
        ]:
            self.blocked([self.base, self.local], [initial, page], reason)

    def test_busy_or_scattered_repaints_are_not_stable(self):
        self.blocked([self.base, self.local, repaint((580, 210))], [boxes()]*2, "unstable_frame")
        self.blocked([self.base, repaint((5, 5), (950, 470))], [boxes()], "surface_changed")
        self.assertEqual(self.ocr.call_count, 1)
        self.blocked([self.base, dict(self.local, width=990)], [boxes()], "frame_size")

    def test_recheck_cannot_outlive_original_process_render_or_native_state(self):
        for mock, replies, reason in [
            (self.birth, [17, 17, 22], "window_identity"),
            (self.a.backend.list_render_child_hwnds, [[99], [99], [100]], "render_changed"),
        ]:
            mock.side_effect = replies
            self.blocked([self.base, self.local], [boxes(total=2)]*2, reason)
            mock.side_effect = None
        self.a.detect_boss_app_error_window = Mock(side_effect=[None, None, True])
        self.blocked([self.base, self.local], [boxes(total=2)]*2, "blocked")
