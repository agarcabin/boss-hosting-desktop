"""Offline regression tests for page-level verification and partial imports."""
import threading
import unittest
from unittest.mock import Mock, patch

import job_paging as paging
from job_ocr import Page, parse_page
from tests.test_boss_scraper_and_performance import _Node, _TreeWalker
from tests.test_v1614_jobs_dashboard import adapter_for, SidecarServer, be
from tests.test_v161_job_paging_and_wordbook_versions import _FakeScrollList, _job
from tests.test_v1638_job_ocr import visual_adapter, FIRST, A, row


def card(title):
    fields = [_Node(be.CT_TEXT, name=title, cls="job-name")]
    fields += [_Node(be.CT_TEXT, name=v) for v in
               ("示例公司", "示例市", "经验不限", "5-6K", "全职", "0", "看过我", "0", "沟通过",
                "0", "感兴趣", "开放中", "编辑")]
    return _Node(be.CT_GROUP, cls="job-item-container", children=fields)


def real_adapter(titles, total=12):
    a = adapter_for()
    del a._read_job_list_paged
    root = a.backend.docs_by_hwnd[0x6100][0].element
    root.children = [card(t) for t in titles] + [_Node(be.CT_TEXT, name=f"共{total}个职位")]
    a.backend.walker = _TreeWalker(root)
    a._try_select_open_jobs_filter = Mock(return_value=True)
    return a


def import_result(raw, trigger="manual"):
    server = Mock(_use_job_worker=True, boss=adapter_for(), _boss_ui_lock=threading.Lock(),
                  _lock=threading.Lock())
    server.has_active_loop.return_value = False
    server._fetch_jobs_timing_stats.return_value = dict(sample_count=0, recommended_duration_ms=3000)
    server._sync_mapped_job_metrics_batch.return_value = None
    server._open_job_history_items.side_effect = SidecarServer._open_job_history_items
    server._daily_check_key.return_value = None
    with patch("job_paging.isolated_fetch", return_value=raw) as worker:
        result = SidecarServer._rpc_boss_fetch_published_jobs(server, {"_trigger_source": trigger})
    return server, worker, result


class PartialJobs(unittest.TestCase):
    def test_clipped_row_keeps_all_twelve_without_retry(self):
        titles = [f"示例岗位{i}" for i in range(11)] + ["短期工…"]
        a = real_adapter(titles)
        raw = a.fetch_published_jobs(fast=True)
        self.assertEqual(raw["paging"]["expected_rows"], 12)
        for trigger in ("self_check", "manual", "schedule"):
            server, worker, result = import_result(raw, trigger)
            self.assertTrue(result["ok"] and not result["partial"])
            self.assertEqual([j["title"] for j in server._published_jobs], titles)
            self.assertNotIn("待核对", result["message"])
            self.assertEqual(worker.call_count, 1)
            server._save_boss_history.assert_not_called()
            server._daily_check_save.assert_not_called()

    def test_total_from_footer_detects_entire_missing_card(self):
        a = real_adapter([f"岗位{i}" for i in range(11)])
        raw = a.fetch_published_jobs(fast=True)
        self.assertEqual(raw["paging"]["footer_total"], 12)
        self.assertFalse(raw["paging"]["complete"])
        self.assertEqual(len(raw["jobs"]), 11)

    def test_complete_twelve_without_duplicate_full_visit(self):
        a = real_adapter([f"岗位{i}" for i in range(12)])
        with patch.object(a, "_read_job_list_paged", wraps=a._read_job_list_paged) as reader:
            raw = a.fetch_published_jobs(fast=True)
        self.assertEqual(reader.call_count, 1)
        self.assertTrue(raw["management_confirmed"])
        _, worker, result = import_result(raw)
        self.assertFalse(result["partial"])
        self.assertEqual((worker.call_count, result["total_count"]), (1, 12))

    def test_account_changes_and_blocks_discard_everything(self):
        a = real_adapter(["甲工种", "乙工种"], 2)
        with patch.object(be, "_performance_account", side_effect=[("a", "甲"), ("b", "乙")]):
            result = a.fetch_published_jobs(fast=True)
        self.assertEqual(result["code"], "boss_account_changed")
        self.assertFalse(result["jobs"])
        a = real_adapter(["甲工种"])
        with patch.object(a, "detect_boss_app_error_window", side_effect=[False, True, True]):
            result = a.fetch_published_jobs(fast=True)
        self.assertFalse(result["jobs"])

    def test_ocr_preserves_previously_verified_page_on_missing_overlap(self):
        a = visual_adapter()
        other = Page(("岗位丙",), (80,), 4, False)
        with patch("job_ocr.recognize", side_effect=[FIRST, other]):
            raw = a.fetch_published_jobs(fast=True, visual_fallback=True)
        result = paging.fetch_with_retries(lambda: raw, fast=True, confirm=True)
        self.assertTrue(result["partial"])
        self.assertEqual(result["total_count"], 2)

    def test_ocr_accepts_no_counters(self):
        cells = row()
        page = parse_page([cells[0], cells[7]], 300)
        self.assertEqual(page.rows, (A,))
        self.assertFalse(page.gaps)

    def test_slow_page_returns_only_verified_rows(self):
        fake = _FakeScrollList([_job(i) for i in range(12)], 4)
        a = real_adapter(["占位"])
        def extract(*args, scan, **kwargs):
            scan["total"] = 12
            a._sleep(.7)
            return fake.visible()
        with patch.object(be, "_performance_scroller", return_value=fake), \
                patch.object(be, "extract_published_jobs_from_document", side_effect=extract):
            raw = a.fetch_published_jobs(fast=True, read_budget_s=3.5)
        self.assertEqual(raw["paging"]["reason"], "time")
        _, worker, result = import_result(raw)
        self.assertTrue(result["partial"])
        self.assertTrue(0 < result["total_count"] < 12)
        self.assertEqual(worker.call_count, 4)

    def test_multiple_screens_one_bad_row(self):
        jobs = [_job(i) for i in range(12)]
        jobs[4]["title"] = "…"
        fake = _FakeScrollList(jobs, 3, start_percent=55)
        a = real_adapter(["占位"])
        def extract(*args, scan, **kwargs):
            scan["total"] = 12
            return fake.visible()
        with patch.object(be, "_performance_scroller", return_value=fake), \
                patch.object(be, "extract_published_jobs_from_document", side_effect=extract):
            raw = a.fetch_published_jobs(fast=True)
        self.assertEqual([j["title"] for j in raw["jobs"]], [j["title"] for j in jobs if j != jobs[4]])
        self.assertEqual(fake.set_calls.count(0), 1)
        self.assertFalse(raw["paging"]["complete"])

    def test_changing_titles_excluded_and_counts_allowed_to_change(self):
        jobs = [_job(i) for i in range(12)]
        other = [dict(j, viewed_me_count=4) for j in jobs]
        other[2]["title"] += "新"
        rows = paging.stable_open_rows(jobs, other)
        self.assertEqual(len(rows), 11)
        self.assertTrue(all(j["viewed_me_count"] == 4 for j in rows))

    def test_ocr_retains_readable_cards_on_both_sides_of_missing_title(self):
        page = parse_page([*row(), *row("岗位乙", 300)[1:], *row("岗位丙", 510)], 700, allow_gaps=True)
        self.assertTrue(page.gaps)
        a = visual_adapter()
        with patch("job_ocr.recognize", return_value=page):
            raw = a.fetch_published_jobs(fast=True, visual_fallback=True)
        result = paging.fetch_with_retries(lambda: raw, fast=True, confirm=True)
        self.assertTrue(result["partial"])
        self.assertEqual([j["title"] for j in result["jobs"]], ["岗位甲", "岗位丙"])

    def test_fallback_never_combines_different_accounts(self):
        empty = dict(ok=True, jobs=[], source_counts={}, boss_account_id="a")
        rows = dict(ok=True, jobs=[_job(1)], source="job_management",
                    source_counts={}, boss_account_id="b", rows_verified=True)
        with patch("job_paging.time.sleep"):
            result = paging.fetch_with_retries(Mock(side_effect=[empty, rows]), fast=True, confirm=True)
        self.assertEqual(result["code"], "boss_account_changed")
        self.assertEqual(result["jobs"], [])

    def test_time_budget_propagates_to_real_worker(self):
        import json
        with patch("job_paging.subprocess.run", return_value=Mock(returncode=0, stdout=b"{}")) as run:
            paging.isolated_fetch(allow_navigation=True, include_closed=False, fast=True, timeout=27)
        self.assertEqual(run.call_args.kwargs["timeout"], 27)
        opts = json.loads(run.call_args.args[0][-1])
        self.assertEqual(opts["read_budget_s"], 22)
        self.assertTrue(opts["fast"])

    def test_uia_never_starts_per_card_ocr(self):
        a = real_adapter(["岗位甲…", "另外岗位"], 2)
        root = a.backend.docs_by_hwnd[0x6100][0].element
        root.CurrentBoundingRectangle = dict(x=0, y=0, width=1300, height=850)
        root.children[0].CurrentBoundingRectangle = rect = dict(x=100, y=130, width=1100, height=220)
        a.capture_region_frame = Mock(return_value={"ok": True})
        with patch("job_ocr.recognize") as recognize:
            raw = a.fetch_published_jobs(fast=True)
        recognize.assert_not_called()
        a.capture_region_frame.assert_not_called()
        self.assertEqual([j["title"] for j in raw["jobs"]], ["岗位甲…", "另外岗位"])
        self.assertTrue(raw["paging"]["complete"])
