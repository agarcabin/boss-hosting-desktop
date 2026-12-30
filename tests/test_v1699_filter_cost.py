"""No UIA, network, or user configuration. Exercise the real confirmation loop."""
from types import MethodType
from unittest import TestCase
from unittest.mock import Mock, call

from adapters import boss_electron as be
import test_retained_reply_boundaries as boundaries


class FilterCostTests(TestCase):
    def setUp(self):
        fixture = boundaries.FilterBoundaryTests()
        fixture.setUp()
        self.loop = fixture.loop
        self.adapter = adapter = fixture.adapter
        self.loop.job_cfg = {"list_filters": {}}
        self.loop._emit_log = Mock()
        self.now = 0.
        adapter._monotonic = lambda: self.now
        adapter._sleep = self.sleep
        adapter.apply_recommend_filters = MethodType(be.BossElectronAdapter.apply_recommend_filters, adapter)
        adapter._extract_live_recommend_header = Mock(return_value={"filter_button": "filter"})
        adapter._click_filter_control = Mock(return_value=True)
        self.panel = {"open": True, "clear_button": "clear", "confirm_button": "confirm"}
        adapter._scan_recommend_filter_panel = Mock(side_effect=[self.panel] * 3 + [{"open": False}])
        adapter.extract_recommend_cards = Mock(return_value=[object(), object()])

    def sleep(self, duration):
        self.now += duration

    def sync(self):
        return self.loop._ensure_recommend_ready({"active_module": "chat"}, force_job_sync=True)["filter_sync"]

    def test_hosting_still_confirms_after_delayed_close_without_extra_card_scan(self):
        result = self.sync()
        self.assertTrue(result["ok"], result)
        self.assertNotIn("cards_count", result)
        self.assertEqual(self.adapter._click_filter_control.call_args_list,
                         [call(key, walker=None) for key in ("filter", "clear", "confirm")])
        self.assertEqual(self.adapter._scan_recommend_filter_panel.call_count, 4)
        self.adapter.extract_recommend_cards.assert_not_called()
        timing, = [args[1] for args, _ in self.loop._emit_log.call_args_list
                   if args[1].startswith("recommend_filter_timing")]
        fields = dict(pair.split("=") for pair in timing.split()[1:])
        self.assertEqual(fields["scans"], "4")
        for key in ("total_ms", "scan_ms", "scan_max_ms", "open_ms", "clear_ms", "age_ms",
                    "gender_activity_ms", "education_ms", "salary_ms", "confirm_ms"):
            self.assertGreaterEqual(int(fields[key]), 0)
        self.assertTrue(all(value.isdecimal() for value in fields.values()))

    def test_hosting_does_not_report_success_for_still_open_panel(self):
        self.adapter._scan_recommend_filter_panel = Mock(return_value=self.panel)
        result = self.sync()
        self.assertFalse(result["ok"])
        self.assertIn("筛选面板未关闭", result["reason"])
        self.adapter.extract_recommend_cards.assert_not_called()
        self.assertFalse(self.loop._recommend_filters_synced)

    def test_default_adapter_contract_includes_card_count(self):
        result = self.adapter.apply_recommend_filters({})
        self.assertEqual(result["cards_count"], 2)
        self.assertTrue(result["ok"])
        self.assertEqual(self.adapter.extract_recommend_cards.call_count, 2)

    def test_other_adapters_do_not_receive_new_keywords(self):
        def legacy(filters, *, force_clear, timeout_s, poll_interval_s):
            return {"ok": True, "cards_count": 7}
        self.adapter.apply_recommend_filters = legacy
        self.assertEqual(self.sync()["cards_count"], 7)
