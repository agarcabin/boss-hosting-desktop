"""Only the last read-only screenshot may extend the slow UIA path."""
import unittest
from unittest.mock import patch
import test_v16102_startup as fixtures


class FinalReaderBudget(unittest.TestCase):
    def run_slow(self, elapsed):
        harness = fixtures.FastJobTests()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        clock = 100.0

        def worker(**options):
            nonlocal clock
            if options.get("visual_fallback"):
                return dict(fixtures.full(), paging=dict(direct=True))
            clock += elapsed
            raise TimeoutError()

        with patch("hosting_sidecar.server.time.monotonic", side_effect=lambda: clock):
            return harness.fetch(worker)

    def test_slow_uia_leaves_time_for_second_ocr_frame(self):
        result, calls = self.run_slow(9)
        self.assertTrue(result["ok"])
        self.assertEqual(result["job_readers"], ["uia_initial", "ocr"])
        self.assertEqual([item["timeout"] for item in calls], [9, 13])
        self.assertEqual(calls[0]["startup_window"], calls[1]["startup_window"])

    def test_no_reader_when_initial_budget_already_expired(self):
        result, calls = self.run_slow(19)
        self.assertFalse(result["ok"])
        self.assertEqual(len(calls), 1)

    def test_fast_failure_does_not_exceed_ocr_cap(self):
        _, calls = self.run_slow(.1)
        self.assertEqual(calls[-1]["timeout"], 14)
