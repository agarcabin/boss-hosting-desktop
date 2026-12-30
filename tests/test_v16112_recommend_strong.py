"""Synthetic recommendations. No desktop or network."""
import unittest
from unittest.mock import Mock

from electron_greeting_loop import ElectronGreetingLoop
from test_v161_recommend_dropdown_switch import _Harness, _job


class DropdownStrong(unittest.TestCase):
    def test_weak_match_in_header_and_first_page_never_prevents_paging(self):
        jobs = [_job(i) for i in range(10)]
        jobs[0] = "示例前缀" + jobs[8]
        harness = _Harness(jobs, current=jobs[0], open_=True)
        result = harness.adapter.select_recommend_job("合成岗位壬", max_attempts=1)
        self.assertTrue(result["ok"], result)
        self.assertGreater(harness.wheel_calls, 0)
        self.assertEqual(harness.current, jobs[8])
        self.assertEqual(harness.option_clicks, 1)

    def test_prefix_and_frozen_dropdown_are_not_confirmation(self):
        h = _Harness([_job(i) for i in range(6)], current=_job(0), open_=True)
        result = h.adapter.select_recommend_job("合成岗位甲扩展", max_attempts=1)
        self.assertFalse(result["ok"])
        self.assertFalse(result["popup_complete"])
        self.assertEqual(h.option_clicks, 0)

    def test_mismatch_records_title_score_and_pages_before_pause(self):
        loop = Mock()
        loop.boss.read_current_recommend_job_title.return_value = "示例前缀" + _job(0)
        ElectronGreetingLoop._verify_return_title(loop, "合成岗位甲", _job(0),
                                                 switch=dict(popup_pages=3, popup_scroll="popup_wheel"))
        lines = " ".join(str(c) for c in loop.mock_calls)
        self.assertIn("score=1", lines)
        self.assertIn("pages=3", lines)
        self.assertLess(lines.index("recommend_title_unconfirmed"), lines.index("_halt_bad_return"))
