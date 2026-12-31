"""Integration of the background job search with the original guarded popup switch."""
from contextlib import contextmanager
from unittest import TestCase
from unittest.mock import Mock, patch

from test_v161_recommend_dropdown_switch import _Harness, _job, be


class JobSearchIntegration(TestCase):
    def setUp(self):
        self.jobs = [_job(i) for i in range(11)]
        self.h = _Harness(self.jobs, current=self.jobs[0], open_=True)
        self.a = self.h.adapter
        self.a.dispatch_action_once = Mock(side_effect=self.h._dispatch)

    def run_switch(self, target=None):
        return self.a.select_recommend_job(target or self.jobs[-1], max_attempts=1)

    def hit(self, adapter, target, *, guard):
        self.assertTrue(guard())
        frame = adapter.bound_layers.recommend_frame
        self.h.offset = 5
        self.h.refresh()
        frame.element._children = adapter.bound_layers.recommend_frame.element._children
        adapter.bound_layers.recommend_frame = frame
        options = be.extract_recommend_job_dropdown_options(
            adapter.bound_layers.recommend_frame.element,
            walker=self.h.walker)
        return dict(status="matched", reason="exact", option=options[-1], clear=Mock())

    def test_first_page_bypasses_search_and_scroll(self):
        with patch("recommend_job_search.search_job") as search:
            self.assertTrue(self.run_switch(self.jobs[2])["ok"])
            search.assert_not_called()
        self.assertEqual(self.h.wheel_calls, 0)

    def test_remote_hit_uses_existing_card_confirmation_and_one_dispatch(self):
        with patch("recommend_job_search.search_job", side_effect=self.hit):
            result = self.run_switch()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["option_route"], "search_uia")
        self.assertEqual(result["popup_scroll"], "not_attempted")
        self.assertEqual(result["popup_search"], "exact")
        self.assertEqual(self.h.current, self.jobs[-1])
        self.assertEqual((self.a.dispatch_action_once.call_count, self.h.wheel_calls), (1, 0))

    def test_no_text_or_wheel_after_ambiguous_hit(self):
        with patch("recommend_job_search.search_job", return_value=dict(status="blocked",reason="ambiguous")):
            result = self.run_switch()
        self.assertFalse(result["ok"])
        self.assertEqual(result["popup_search"], "ambiguous")
        self.assertEqual((self.h.escape_calls,self.h.option_clicks,self.h.wheel_calls), (0, 0, 0))

    def test_unconfirmed_search_dispatch_does_not_retry_with_bounds(self):
        self.a.dispatch_action_once = Mock(side_effect=RuntimeError("stale"))
        self.a._click_element_bounds_safe = Mock()
        with patch("recommend_job_search.search_job", side_effect=self.hit):
            self.assertFalse(self.run_switch()["ok"])
        self.a.dispatch_action_once.assert_called_once()
        self.a._click_element_bounds_safe.assert_not_called()
        self.assertEqual((self.h.option_clicks, self.h.wheel_calls), (0,0))

    def test_employer_conflict_is_not_a_current_or_visible_match(self):
        target = self.jobs[0].replace("合成企业", "示例分厂")
        with patch("recommend_job_search.search_job", return_value=dict(status="blocked",reason="identity_conflict")):
            self.assertFalse(self.run_switch(target)["ok"])
        self.assertEqual(self.h.option_clicks, 0)

    def test_failed_protection_returns_without_opening(self):
        calls=[]
        class Guarded:
            @contextmanager
            def protect_job_window(self, hwnd, pid):
                calls.append("guarded")
                try:
                    yield lambda:False
                finally:
                    calls.append("restored")
        self.a.backend=Guarded()
        self.a.bound_window.pid=42
        self.assertEqual(self.run_switch()["reason"], "job_window_unavailable")
        self.assertEqual(calls, ["guarded","restored"])
        self.assertEqual((self.h.selector_clicks, self.h.option_clicks), (0,0))
