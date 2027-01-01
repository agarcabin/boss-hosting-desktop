"""Real job read contract, with synthetic management cards only."""
import threading
import unittest
from unittest.mock import Mock, patch

import job_ocr
import job_paging
from tests.test_v1614_jobs_dashboard import adapter_for, SidecarServer, be
from tests.test_v1638_job_ocr import row, box, visual_adapter
from tests.test_v1682_partial_jobs import real_adapter


def empty():
    return dict(ok=True, code="no_published_jobs_found", jobs=[], source_counts={})


def full():
    return dict(ok=True, source="job_management", sources=["job_management"], management_confirmed=True,
                jobs=[dict(title="岗位甲", status="active", status_label="开放中", source="job_management")],
                source_counts={"job_management": 1}, rows_verified=True, total_count=1)


def run_plan(results):
    server = Mock(_use_job_worker=True, boss=adapter_for(), _boss_ui_lock=threading.Lock(), _lock=threading.Lock())
    server.has_active_loop.return_value = False
    server._fetch_jobs_timing_stats.return_value = dict(sample_count=0, recommended_duration_ms=3000)
    server._open_job_history_items.side_effect = SidecarServer._open_job_history_items
    server._sync_mapped_job_metrics_batch.return_value = None
    server._daily_check_key.return_value = None
    with patch("job_paging.time.sleep"), patch("job_paging.isolated_fetch", side_effect=results) as worker:
        result = SidecarServer._rpc_boss_fetch_published_jobs(server, {"_trigger_source": "self_check"})
    server._save_boss_history.assert_not_called()
    return result, [c.kwargs.get("visual_fallback", False) for c in worker.call_args_list]


class Tests(unittest.TestCase):
    def test_stops_on_first_success(self):
        self.assertEqual(run_plan([full()])[1], [False])

    def test_recheck_only(self):
        self.assertEqual(run_plan([empty(), full()])[1], [False, False])

    def test_two_misses_msaa(self):
        result, modes = run_plan([empty(), empty(), full()])
        self.assertEqual(modes, [False, False, False])
        self.assertEqual(result["total_count"], 1)

    def test_worker_failure_does_not_skip_recheck(self):
        result, modes = run_plan([dict(ok=False, code="reader_failed"), TimeoutError(), full()])
        self.assertEqual(modes, [False, False, False])
        self.assertTrue(result["ok"])

    def test_no_fifth_call(self):
        result, modes = run_plan([empty(), empty(), empty(), empty()])
        self.assertEqual(modes, [False, False, False, True])
        self.assertFalse(result["ok"])

    def test_safety_blocks_are_terminal(self):
        for code in ("boss_login_required", "boss_account_changed", "boss_operation_blocked"):
            result, modes = run_plan([empty(), dict(ok=False, jobs=[], code=code)])
            self.assertEqual((result["ok"], modes), (False, [False, False]))

    def test_full_footer_needs_one_uia_read_and_no_counters(self):
        a = real_adapter(["岗位甲", "岗位乙"], 2)
        with patch.object(be, "extract_published_jobs_from_document", wraps=be.extract_published_jobs_from_document) as read, \
                patch.object(be, "_extract_job_card_metrics", side_effect=AssertionError), \
                patch("job_ocr.recognize") as ocr:
            r = a.fetch_published_jobs(fast=True)
        self.assertTrue(r["management_confirmed"])
        self.assertEqual(read.call_count, 1)
        ocr.assert_not_called()
        self.assertEqual(len(r["jobs"]), 2)
        self.assertEqual(SidecarServer._open_job_history_items(r["jobs"]), [])
        for item in r["jobs"]:
            for key in ("viewed_me_count", "chatted_count", "interested_count"):
                self.assertIsNone(item[key])

    def test_missing_status_is_not_open(self):
        self.assertIsNone(be.parse_boss_published_job_card(["岗位甲", "编辑", "5-6K"], read_metrics=False))

    def test_ocr_only_one_frame_without_any_numbers_or_labels(self):
        a = visual_adapter()
        cells = [r[i] for r in (row(), row("岗位乙", 300)) for i in (0, 7)]
        page = job_ocr.parse_page(cells + [box("共2个职位", 100, 465, 160)], 540)
        with patch("job_ocr.recognize",return_value=page) as recognize:
            r = a.fetch_published_jobs(fast=True, visual_fallback=True)
        self.assertEqual(recognize.call_count, 1)
        self.assertEqual(a.capture_region_frame.call_count, 1)
        self.assertEqual([j["title"] for j in r["jobs"]], ["岗位甲", "岗位乙"])
        self.assertTrue(all(j["viewed_me_count"] is None for j in r["jobs"]))

    def test_ocr_unreadable_page_does_not_loop(self):
        a = visual_adapter()
        with patch("job_ocr.recognize", side_effect=job_ocr.VisualReadError("no_complete_rows")) as recognize:
            r = a.fetch_published_jobs(fast=True, visual_fallback=True)
        self.assertFalse(r["ok"])
        self.assertEqual(recognize.call_count, 1)
        self.assertNotIn("三项数据", r["message"])

    def test_no_missing_counters_uploaded_as_zero(self):
        server = Mock()
        server.platform_client.offline_mode = server.platform_client.is_guest = False
        server.platform_client.is_authenticated = True
        server.platform_client.daily_mappings_list.return_value = []
        self.assertIsNone(SidecarServer._sync_mapped_job_metrics_batch(server, full()["jobs"]))
        server.platform_client.sync_daily_mappings_batch.assert_not_called()

        server._published_job_titles = SidecarServer._published_job_titles
        server.platform_client.daily_mappings_list.return_value = [
            {"boss_published_title": "岗位甲", "job_id": 7}
        ]
        SidecarServer._sync_mapped_job_metrics_batch(server, full()["jobs"])
        sync = server.platform_client.sync_daily_mappings_batch
        sync.assert_called_once()
        item, = sync.call_args.args[0]
        self.assertEqual(item["job_id"], 7)
        self.assertFalse({"viewed_me_count", "chatted_count", "interested_count"}.intersection(item))

    def test_counter_confidence_and_missing_digits_do_not_change_identity(self):
        cells = row()
        for item in cells[2:5]:
            item.update(text="?", score=.01)
        self.assertEqual(job_ocr.parse_page(cells, 300).rows, ("岗位甲",))
        self.assertEqual(job_ocr.parse_page(cells[:2]+cells[5:], 300).rows, ("岗位甲",))
