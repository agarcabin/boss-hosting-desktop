"""Synthetic list scope, no input to BOSS or external services."""
import threading
import unittest
from unittest.mock import Mock, patch

import job_paging
from hosting_sidecar.server import SidecarServer
from tests.test_v1682_partial_jobs import real_adapter, be
from tests.test_v1690_job_read import run_plan


def snapshot(count, total, method):
    return dict(ok=True, code="ok", source="job_management", sources=["job_management"],
                source_counts={"job_management": count}, rows_verified=True, management_confirmed=count == total,
                paging=dict(method=method, complete=count == total, expected_rows=total),
                jobs=[dict(title=f"岗位{i}", status="active", source="job_management") for i in range(count)])


class MountedReader(unittest.TestCase):
    def test_real_shape_twenty_mounted_of_ninety_two(self):
        a = real_adapter([f"岗位{i}" for i in range(20)], 92)
        root = a.backend.docs_by_hwnd[0x6100][0].element
        for item in root.children[4:]:
            item.CurrentIsOffscreen = True
            for field in item.children:
                field.CurrentIsOffscreen = True
        with patch.object(a, "_read_job_list_paged", side_effect=AssertionError("scroll")), \
                patch.object(be, "_extract_job_card_metrics", side_effect=AssertionError("metrics")):
            raw = a.fetch_published_jobs(fast=True, mounted_only=True)
        self.assertEqual((raw["total_count"], raw["paging"]["footer_total"]), (20, 92))
        self.assertFalse(raw["management_confirmed"])
        self.assertEqual(raw["paging"]["scroll_calls"], [])

    def test_all_four_incomplete_keep_first_at_equal_coverage(self):
        p = snapshot(20, 92, "uia3")
        result, modes = run_plan([p, p, snapshot(20, 92, "msaa"), snapshot(4, 4, "visual_ocr")])
        self.assertEqual(modes, [False, False, False, True])
        self.assertTrue(result["partial"])
        self.assertEqual((result["total_count"], result["paging"]["expected_rows"]), (20, 92))
        self.assertEqual(result["paging"]["method"], "uia3")

    def test_different_employers_same_title(self):
        a = real_adapter(["装配工", "装配工"], 2)
        rows = a.backend.docs_by_hwnd[0x6100][0].element.children
        rows[1].children[1].CurrentName = "第二示例公司"
        result = a.fetch_published_jobs(fast=True, mounted_only=True)
        self.assertEqual(result["total_count"], 2)
        self.assertTrue(result["management_confirmed"])

    def test_completed_visual_replaces_short_list(self):
        p = snapshot(20, 92, "uia3")
        result, _ = run_plan([p, p, snapshot(20, 92, "msaa"), snapshot(92, 92, "visual_ocr")])
        self.assertFalse(result["partial"])
        self.assertEqual(result["total_count"], 92)

    def test_rejected_ocr_does_not_discard_verified_structured_rows(self):
        p = snapshot(20, 92, "uia3")
        result, _ = run_plan([p, p, p, dict(ok=False, code="job_ocr_unverified")])
        self.assertTrue(result["partial"])
        self.assertEqual(result["total_count"], 20)

    def test_changed_account_or_block_clears_partial(self):
        p = dict(snapshot(20, 92, "uia3"), boss_account_id="a")
        for next_read in [dict(p, boss_account_id="b"), dict(ok=False, code="boss_operation_blocked", jobs=[])]:
            result, calls = run_plan([p, next_read])
            self.assertFalse(result["ok"])
            self.assertFalse(result["jobs"])
            self.assertEqual(len(calls), 2)

    def test_start_cancels_inflight_without_join(self):
        server = SidecarServer.__new__(SidecarServer)
        server.log = Mock()
        server._monthly_reading = threading.Event()
        server._monthly_cancel = threading.Event()
        server._check_stop_boundary = Mock(side_effect=RuntimeError("stop before new run"))
        server._yield_monthly_to_hosting()
        self.assertFalse(server._monthly_cancel.is_set())
        server._monthly_reading.set()
        with self.assertRaisesRegex(RuntimeError, "stop before new run"):
            server._rpc_run_start({})
        self.assertTrue(server._monthly_cancel.is_set())

    def test_heartbeat_cannot_enqueue_navigation(self):
        s = SidecarServer.__new__(SidecarServer)
        s._queue_monthly = Mock()
        self.assertFalse(s.schedule_background_yesterday_performance_sync(force=True))
        s._queue_monthly.assert_not_called()
