"""Offline guards for the job popup above the recommendation list."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from test_v161_recommend_dropdown_switch import _Harness, _job, be


class PopupTests(unittest.TestCase):
    def setUp(self):
        self.h = _Harness([_job(i) for i in range(10)], current=_job(0), open_=True)
        self.adapter = self.h.adapter
        self.backend = self.adapter.backend
        self.hwnd = self.adapter.bound_window.hwnd
        self.backend.verify_popup_row = Mock(return_value=True)
        self.backend.scroll_render_point_wheel = Mock(wraps=self.backend.scroll_render_point_wheel)
        self.backend.send_escape_key_to_renderer = Mock(wraps=self.backend.send_escape_key_to_renderer)

    def switch(self, title="未出现在菜单的合成岗位"):
        return self.adapter.select_recommend_job(
            title, wait_cards_timeout_s=1.5, poll_interval_s=.05, max_attempts=1)

    def missing(self):
        result = self.switch()
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "target_job_not_in_dropdown")
        self.assertEqual((self.h.selector_clicks, self.h.option_clicks), (0, 0))
        self.assertEqual(self.h.current, _job(0))
        return result

    def test_visible_match_no_wheel_no_escape(self):
        result = self.switch("合成岗位乙")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.h.current, _job(1))
        self.assertEqual((self.h.selector_clicks, self.h.option_clicks), (0, 1))
        self.backend.verify_popup_row.assert_not_called()
        self.backend.scroll_render_point_wheel.assert_not_called()
        self.backend.send_escape_key_to_renderer.assert_not_called()

    def test_occluded_row_no_wheel_and_verified_close_only_once(self):
        self.backend.verify_popup_row.return_value = False
        self.backend.last_escape_trace = lambda: "esc:queued:z1>1:rect_changed=0"
        result = self.missing()
        self.assertEqual(result["popup_scroll"], "hit_unverified")
        self.backend.scroll_render_point_wheel.assert_not_called()
        self.backend.send_escape_key_to_renderer.assert_called_once_with(self.hwnd)
        self.assertEqual(result["popup_close"], "not_seen")
        self.assertEqual(result["popup_escape"], self.backend.last_escape_trace())
        self.assertFalse(self.h.open)

    def test_frozen_menu_one_notch_per_direction_only_at_verified_rows_inside_popup(self):
        self.backend.scroll_render_point_wheel = Mock(return_value={"ok": True, "posted": 1})
        result = self.missing()
        self.assertEqual(result["popup_scroll"], "unchanged")
        self.assertFalse(result["popup_complete"])
        hits = self.backend.verify_popup_row.call_args_list
        wheels = self.backend.scroll_render_point_wheel.call_args_list
        self.assertEqual((len(hits), len(wheels)), (2, 2))
        for hit, post, delta in zip(hits, wheels, (-120, 120)):
            hwnd, row, x, y = hit.args
            self.assertEqual(hwnd, self.hwnd)
            self.assertEqual(post.args, (self.hwnd, x, y))
            self.assertEqual(post.kwargs, {"delta": delta, "notches": 1})
            b = row.CurrentBoundingRectangle
            self.assertTrue(b.left < x < b.right and b.top < y < b.bottom)
            # Search box ends at y=205 and the reorder footer starts at y=471.
            self.assertTrue(3306 < x < 4107 and 205 < y < 471)
        self.assertEqual(self.h.escape_calls, 1)

    def test_no_scroll_target_without_both_anchors_or_visible_menu_row(self):
        root = self.adapter.bound_layers.recommend_frame.element
        walker = self.h.walker
        selector = be.extract_recommend_header(root, walker=walker)["job_selector"]
        options = be.extract_recommend_job_dropdown_options(root, walker=walker, job_selector=selector)
        hint = be.detect_recommend_job_dropdown_open([root], walker=walker)
        self.assertIsNotNone(be._job_popup_scroll_target(options, hint, walker))
        for key in ("search", "order", "open"):
            self.assertIsNone(be._job_popup_scroll_target(options, dict(hint, **{key: None}), walker))
        for row in options:
            row["element"].CurrentIsOffscreen = True
        self.assertIsNone(be._job_popup_scroll_target(options, hint, walker))
        # UIA can return rows from below the popup when it is being rebuilt.
        for row in options:
            item = row["element"]
            item.CurrentIsOffscreen = False
            item.CurrentBoundingRectangle.top = 460
            item.CurrentBoundingRectangle.bottom = 502
        self.assertIsNone(be._job_popup_scroll_target(options, hint, walker))

    def test_rejected_wheel_never_reposts(self):
        self.backend.scroll_render_point_wheel = Mock(return_value={"ok": False, "posted": 0})
        result = self.missing()
        self.assertEqual(result["popup_scroll"], "wheel_rejected")
        self.backend.scroll_render_point_wheel.assert_called_once()

    def test_verify_still_fails_after_one_recheck_no_wheel_for_next_page(self):
        self.backend.verify_popup_row.side_effect = [True, False, False]
        result = self.missing()
        self.assertEqual(result["popup_scroll"], "hit_unverified")
        self.assertFalse(result["popup_complete"])
        self.assertEqual(self.h.wheel_calls, 1)
        self.assertEqual(self.h.offset, 3)
        self.assertEqual(self.backend.verify_popup_row.call_count, 3)

    def test_real_backend_requires_popup_only_route(self):
        backend = Mock(spec=be.Win32BossBackend)
        backend.verify_popup_row = Mock(return_value=True)
        backend.scroll_render_point_wheel = Mock(return_value={"ok": False})
        backend.send_escape_key_to_renderer = Mock(return_value=False)
        backend.visible_zoom_state = Mock(return_value=False)
        backend.maximize_window = Mock()
        backend.noactivate_window_scope = None
        backend.snapshot_raw_tree = None
        self.adapter.backend = backend
        self.missing()
        backend.scroll_render_point_wheel.assert_called_once()
        self.assertTrue(backend.scroll_render_point_wheel.call_args.kwargs["popup_only"])
        backend.maximize_window.assert_not_called()

    def test_window_rebound_after_verified_hit_no_wheel_or_escape(self):
        def rebound(*args):
            self.adapter.bound_window = SimpleNamespace(
                hwnd=self.hwnd + 1, bounds=self.adapter.bound_window.bounds)
            return True
        self.backend.verify_popup_row.side_effect = rebound
        result = self.missing()
        self.assertEqual(result["popup_scroll"], "window_changed")
        self.backend.scroll_render_point_wheel.assert_not_called()
        self.backend.send_escape_key_to_renderer.assert_not_called()

    def attach_pattern(self, position=0., outside=False):
        h = self.h
        pattern = SimpleNamespace(CurrentVerticalScrollPercent=position,
                                  CurrentVerticallyScrollable=True, CurrentVerticalViewSize=40.)
        refresh = h.refresh

        def with_pattern():
            state = refresh()
            if h.open:
                root = h.adapter.bound_layers.recommend_frame.element
                popup = root._children[-1]
                node = root if outside else next(
                    c for c in popup._children if c.CurrentControlType == be.CT_LIST)
                original = node.GetCurrentPattern
                node.GetCurrentPattern = lambda n: pattern if n == be.PAT_SCROLL else original(n)
            return state

        def move(horizontal, vertical):
            pattern.CurrentVerticalScrollPercent = vertical
            h.offset = 0 if vertical == 0 else 3
            h.refresh()

        h.refresh = with_pattern
        pattern.SetScrollPercent = Mock(side_effect=move)
        h.refresh()
        return pattern

    def test_pattern_inside_list_preferred_over_wheel(self):
        pattern = self.attach_pattern()
        result = self.switch("合成岗位辛")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.h.current, _job(7))
        pattern.SetScrollPercent.assert_called_once_with(-1., 30.)
        self.backend.verify_popup_row.assert_not_called()
        self.backend.scroll_render_point_wheel.assert_not_called()
        self.backend.send_escape_key_to_renderer.assert_not_called()

    def test_initial_nonzero_pattern_can_find_job_above_current_view(self):
        self.h.offset = 3
        self.h.current = _job(3)
        pattern = self.attach_pattern(position=45.)
        result = self.switch("合成岗位乙")
        self.assertTrue(result["ok"], result)
        pattern.SetScrollPercent.assert_called_once_with(-1., 0.)
        self.backend.scroll_render_point_wheel.assert_not_called()

    def test_document_pattern_never_scrolls_feed(self):
        pattern = self.attach_pattern(outside=True)
        self.backend.verify_popup_row.return_value = False
        self.assertEqual(self.missing()["popup_scroll"], "hit_unverified")
        pattern.SetScrollPercent.assert_not_called()
        self.backend.scroll_render_point_wheel.assert_not_called()

    def test_stale_pattern_is_not_retried_by_wheel(self):
        pattern = self.attach_pattern()
        pattern.SetScrollPercent.side_effect = RuntimeError("stale list")
        result = self.missing()
        self.assertEqual(result["popup_scroll"], "popup_changed")
        pattern.SetScrollPercent.assert_called_once()
        self.backend.scroll_render_point_wheel.assert_not_called()

    def test_popup_gone_before_dismiss_no_escape(self):
        def detach(*args):
            self.h.open = False
            self.h.refresh()
            return False
        self.backend.verify_popup_row.side_effect = detach
        result = self.missing()
        self.assertEqual(result["popup_close"], "not_mounted")
        self.backend.send_escape_key_to_renderer.assert_not_called()
        self.backend.scroll_render_point_wheel.assert_not_called()

    def test_rejected_escape_never_toggles_selector_or_maximizes_normal_window(self):
        self.backend.verify_popup_row.return_value = False
        self.backend.send_escape_key_to_renderer = Mock(return_value=False)
        self.backend.visible_zoom_state = Mock(return_value=False)
        self.backend.maximize_window = Mock()
        result = self.missing()
        self.assertEqual(result["popup_close"], "not_sent")
        self.assertTrue(self.h.open)
        self.backend.send_escape_key_to_renderer.assert_called_once_with(self.hwnd)
        self.backend.maximize_window.assert_not_called()

    def test_queued_escape_popup_still_open_no_second_escape(self):
        self.backend.verify_popup_row.return_value = False
        self.backend.send_escape_key_to_renderer = Mock(return_value=True)
        result = self.missing()
        self.assertEqual(result["popup_close"], "still_open")
        self.backend.send_escape_key_to_renderer.assert_called_once_with(self.hwnd)
        self.assertTrue(self.h.open)


if __name__ == "__main__":
    unittest.main()
