"""Offline recommendation job selector tests. Synthetic UIA, no desktop actions."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_v161_recommend_dropdown_switch import _Harness, _job, be


class PopupRewindTests(unittest.TestCase):
    def make_menu(self, *, offset=6, rows=6, opened=True):
        self.jobs = [_job(i) for i in range(12)]
        h = self.h = _Harness(self.jobs, current=self.jobs[offset + rows - 1],
                              open_=opened, window=rows)
        h.offset = offset
        h.refresh()
        self.backend = h.adapter.backend
        self.backend.verify_popup_row = Mock(return_value=True)
        self.raw_wheel = self.backend.scroll_render_point_wheel
        self.backend.scroll_render_point_wheel = Mock(wraps=self.raw_wheel)
        return h

    def switch(self, index):
        return self.h.adapter.select_recommend_job(
            self.jobs[index].split(" _ ")[0], wait_cards_timeout_s=1.5, poll_interval_s=.05, max_attempts=1)

    def directions(self):
        return [c.kwargs["delta"] for c in self.backend.scroll_render_point_wheel.call_args_list]

    def test_bottom_to_top_does_not_require_row_object_replacement_at_boundary(self):
        for opened in (True, False):
            with self.subTest(opened=opened):
                h = self.make_menu(opened=opened)

                def no_redraw_at_bottom(*args, **kwargs):
                    if kwargs["delta"] < 0:
                        return {"ok": True, "posted": 1}
                    return self.raw_wheel(*args, **kwargs)

                self.backend.scroll_render_point_wheel.side_effect = no_redraw_at_bottom
                result = self.switch(0)
                self.assertTrue(result["ok"], result)
                self.assertEqual(h.current, self.jobs[0])
                self.assertEqual(h.option_clicks, 1)
                self.assertEqual(self.directions(), [-120, 120, 120])
                hits = self.backend.verify_popup_row.call_args_list
                self.assertEqual(len(hits), 3)
                self.assertIs(hits[0].args[1], hits[1].args[1])
                self.assertIn("up", result["popup_scroll"])

    def test_every_target_from_first_middle_and_last_page(self):
        for rows in (3, 4, 5, 6):
            for offset in (0, 4, 12 - rows):
                for target in range(12):
                    with self.subTest(rows=rows, offset=offset, target=target):
                        h = self.make_menu(offset=offset, rows=rows)
                        already = h.current == self.jobs[target]
                        result = self.switch(target)
                        self.assertTrue(result["ok"], result)
                        self.assertEqual(h.current, self.jobs[target])
                        self.assertEqual(h.option_clicks, int(not already))
                        self.assertEqual(self.backend.verify_popup_row.call_count, h.wheel_calls)
                        if offset <= target < offset + rows:
                            self.assertEqual(h.wheel_calls, 0)

    def test_failed_hit_waits_for_repaint_then_verifies_again_before_wheel(self):
        h = self.make_menu(offset=0)
        hits = []

        def hit(_hwnd, row, *_):
            hits.append(row)
            if len(hits) == 2:
                h.refresh()
                return False
            return True

        self.backend.verify_popup_row.side_effect = hit
        result = self.switch(11)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.directions(), [-120, -120])
        self.assertEqual(len(hits), 3)
        self.assertIsNot(hits[1], hits[2])
        self.assertEqual(h.option_clicks, 1)

    def test_same_hit_can_become_valid_only_after_recheck(self):
        self.make_menu(offset=0)
        self.backend.verify_popup_row.side_effect = [False, True]
        result = self.switch(7)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.directions(), [-120])
        first, second = self.backend.verify_popup_row.call_args_list
        self.assertIs(first.args[1], second.args[1])

    def test_pattern_throws_or_does_nothing_falls_back_without_retrying_pattern(self):
        for error in (None, OSError("scroll unsupported")):
            with self.subTest(error=error):
                h = self.make_menu()
                pattern = SimpleNamespace(CurrentVerticalScrollPercent=100., CurrentVerticalViewSize=50.,
                                          SetScrollPercent=Mock(side_effect=error))
                with patch.object(be, "_vertical_scroll_pattern", return_value=pattern):
                    result = self.switch(0)
                self.assertTrue(result["ok"], result)
                pattern.SetScrollPercent.assert_called_once_with(-1., 0.)
                self.assertIn("pattern_", result["popup_scroll"])
                self.assertEqual(self.directions(), [-120, 120, 120])
                self.assertEqual(self.backend.verify_popup_row.call_count, 3)
                self.assertEqual(h.option_clicks, 1)

    def test_late_update_does_not_post_a_reverse_wheel_when_target_appears(self):
        h = self.make_menu(offset=0)
        self.backend.scroll_render_point_wheel = Mock(return_value={"ok": True, "posted": 1})
        waits = []

        def render(_):
            waits.append(True)
            if len(waits) == 2:
                h.offset = 3
                h.refresh()

        h.adapter._sleep = render
        result = self.switch(7)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.directions(), [-120])
        self.assertEqual(h.option_clicks, 1)

    def test_retry_aborts_if_window_header_or_popup_changes(self):
        for change in ("window", "header", "popup", "anchor"):
            with self.subTest(change=change):
                h = self.make_menu()

                def invalidate(_):
                    if change == "window":
                        h.adapter.bound_window.pid = 51
                    elif change == "header":
                        h.current = self.jobs[2]
                        h.refresh()
                    elif change == "popup":
                        h.open = False
                        h.refresh()
                    elif h.open:
                        root = h.adapter.bound_layers.recommend_frame.element
                        root._children[-1]._children[-1].CurrentIsOffscreen = True

                h.adapter._sleep = invalidate
                self.backend.verify_popup_row.return_value = False
                result = self.switch(0)
                self.assertFalse(result["ok"])
                self.assertFalse(result["popup_complete"])
                self.assertEqual(self.directions(), [])
                self.assertEqual(h.option_clicks, 0)
                if change in ("window", "popup"):
                    self.assertEqual(h.escape_calls, 0)

    def test_target_appearing_during_failed_hit_is_not_clicked_through_an_overlay(self):
        for visible in (True, False):
            with self.subTest(visible=visible):
                h = self.make_menu(offset=0)

                def reveal(_):
                    h.offset = 6
                    h.refresh()

                h.adapter._sleep = reveal
                self.backend.verify_popup_row.side_effect = [False, visible]
                result = self.switch(11)
                self.assertEqual(result["ok"], visible, result)
                self.assertEqual(h.option_clicks, int(visible))
                self.assertEqual(self.backend.verify_popup_row.call_count, 2)
                self.assertEqual(self.directions(), [])

    def test_header_disappears_during_rebind(self):
        h = self.make_menu()

        def expire_header(_):
            h.adapter._extract_live_recommend_header = Mock(side_effect=RuntimeError("stale header"))

        h.adapter._sleep = expire_header
        self.backend.verify_popup_row.return_value = False
        result = self.switch(0)
        self.assertFalse(result["ok"])
        self.assertEqual(h.option_clicks, 0)
        self.assertEqual(self.directions(), [])
