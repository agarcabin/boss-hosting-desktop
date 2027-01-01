import threading
import unittest
from unittest.mock import Mock

from adapters.boss_electron import (
    MONTHLY_METRIC_COLUMNS,
    _merge_monthly_rows,
    _collect_monthly_pages,
    _monthly_zero_tail,
    _monthly_job_match,
    parse_boss_published_job_card,
    parse_monthly_performance_rows,
)
from hosting_sidecar.server import SidecarServer
from platform_client import PlatformClient, PlatformClientError


class BossHistoryTests(unittest.TestCase):
    def test_monthly_bottom_first_and_no_scroll_for_full_tree(self):
        rows = [{"stat_date": f"2026-12-{day:02d}", **dict.fromkeys(MONTHLY_METRIC_COLUMNS.values(), 0)}
                for day in range(1, 24)]
        rows[-2]["viewed_by_me"] = 17
        rows[-1]["viewed_by_me"] = 24
        scroller, restore = Mock(return_value="table"), Mock()
        def collect(first, job=True):
            return _collect_monthly_pages(first, "2026-12-24", job=job, scroller=scroller,
                                          scroll_read=read, restore=restore)
        read = Mock(return_value=rows[12:])
        self.assertEqual(collect(rows), rows)
        scroller.assert_not_called()
        self.assertEqual(collect(rows[:12]), rows)
        read.assert_called_once_with("table", 100)
        restore.assert_called_once_with("table")
        self.assertFalse(_monthly_zero_tail(rows[:12], "2026-12-23"))
        self.assertFalse(_monthly_zero_tail(rows, "2026-12-23"))
        rows[-1]["viewed_by_me"] = 0
        self.assertTrue(_monthly_zero_tail(rows, "2026-12-23"))
        read = Mock(side_effect=[rows[-1:], rows[:12], rows[12:]])
        self.assertEqual(collect(rows[:12], job=False), rows)
        self.assertEqual(read.call_count, 3)
        read = Mock(return_value=rows[-1:])
        self.assertTrue(_monthly_zero_tail(collect(rows[:12]), "2026-12-23"))
        read.assert_called_once_with("table", 100)
        rows[-1].pop("exchanged_wechat")
        self.assertFalse(_monthly_zero_tail(rows, "2026-12-23"))

    def test_history_requires_yesterday_and_upload_receipt(self):
        server = Mock()
        server._save_boss_history.return_value = True
        rows = [{"stat_date": f"2026-12-{day:02d}", **dict.fromkeys(MONTHLY_METRIC_COLUMNS.values(), 0)}
                for day in range(1, 24)]
        def save(items):
            return SidecarServer._save_monthly_backfill(
                server, {"scopes": [{"items": items}]}, ("synthetic", 1), "2026-12-24")
        self.assertTrue(save(rows[-1:]))
        self.assertFalse(save(rows[:-1]))
        self.assertTrue(save(rows))
        self.assertEqual(server._save_boss_history.call_args.args[1]["items"], rows[-1:])
        self.assertTrue(SidecarServer._save_monthly_backfill(
            server, {"scopes": [{"items": rows}], "skipped_count": 5}, ("synthetic", 1), "2026-12-24"))
        server._save_boss_history.return_value = False
        self.assertFalse(save(rows))

    def test_account_discovery_only_reuses_a_confirmed_absence(self):
        from adapters.boss_electron import DocumentInfo, _performance_account
        element = Mock()
        doc = DocumentInfo((1,), "example", 1, element=element)
        adapter = Mock()
        finder = adapter.backend.find_account_controls
        finder.return_value = []
        self.assertEqual(_performance_account(adapter, [doc], None), ("", ""))
        finder.assert_called_once()
        doc.account_absent_at_discovery = True
        self.assertEqual(_performance_account(adapter, [doc], None), ("", ""))
        finder.assert_called_once()

    def test_self_check_watchdog_falls_back_for_inline_verification(self):
        from types import SimpleNamespace
        server = Mock()
        server.is_self_check_running.return_value = True
        server.has_active_loop.return_value = False
        server._active_run_id = None
        server._boss_ui_lock.acquire.return_value = False
        server.anomaly_monitor.active_alert = None
        server.boss.backend.list_top_windows.return_value = []
        doc = SimpleNamespace(is_offscreen=False, element=object(), name="", url="https://example.invalid/data")
        server.boss.discover_documents.return_value = [doc]
        server.boss.detect_boss_app_error_window.return_value = None
        sample = server.anomaly_monitor.collector._sample_element_texts
        sample.return_value = ["月报"]
        self.assertTrue(SidecarServer._foreground_inspecting(server))
        sample.return_value = ["请完成验证"]
        self.assertFalse(SidecarServer._foreground_inspecting(server))
        sample.return_value = []
        doc.url = "https://example.invalid/captcha"
        self.assertFalse(SidecarServer._foreground_inspecting(server))
        server._active_run_id = "synthetic_run"
        self.assertFalse(SidecarServer._foreground_inspecting(server))

    def test_open_job_payload_requires_observed_counts(self):
        job = parse_boss_published_job_card([
            "Example role", "Example company · 杭州 · 6k-8k", "开放中", "0", "看过我",
            "2", "沟通过", "3", "感兴趣",
        ])
        job["boss_job_id"] = "job-a"
        self.assertEqual(SidecarServer._open_job_history_items([job]), [{
            "boss_job_title": "Example role", "company_name": "Example company",
            "city": "杭州", "salary": "6k-8k", "boss_job_id": "job-a", "status": "open",
            "viewed_me_count": 0, "chatted_count": 2, "interested_count": 3,
        }])
        self.assertEqual(SidecarServer._open_job_history_items([{**job, "chatted_count": None}]), [])
        self.assertTrue(_monthly_job_match(job, {"title": "Renamed role", "boss_job_id": "job-a"}))
        self.assertFalse(_monthly_job_match(job, {**job, "boss_job_id": "job-b"}))

    def test_monthly_headers_dates_paged_deduplication_and_legacy_mapping(self):
        columns = list(reversed(MONTHLY_METRIC_COLUMNS))
        headers = ["日期", *columns]
        values = list(map(str, range(8)))

        def page(*days):
            return parse_monthly_performance_rows(
                headers, [[day, *values] for day in days], month="2026-12", today="2026-12-18",
            )

        rows = _merge_monthly_rows([page("12.01", "12.07"), page("12.07", "12.17", "12.18", "11.17", "12.32")])
        self.assertEqual([row["stat_date"] for row in rows], ["2026-12-01", "2026-12-07", "2026-12-17"])
        self.assertEqual(rows[-1]["exchanged_wechat"], 0)
        self.assertEqual(rows[-1]["viewed_by_me"], 7)
        self.assertEqual(_merge_monthly_rows([rows, [{**rows[0], "viewed_me": 99}]]), rows[1:])
        self.assertEqual(SidecarServer._monthly_legacy_snapshot({"scopes": [{"items": rows}]}, "2026-12-17"), {})
        legacy = [{**row, "exchanged_contact": 1, "interview_accepted": 0} for row in rows]
        snapshot = SidecarServer._monthly_legacy_snapshot({"scopes": [
            {"items": legacy},
            {"boss_job_title": "Example role", "boss_job_id": "job-a", "items": legacy},
        ]}, "2026-12-17")
        self.assertEqual(snapshot["captured_stat_date"], "2026-12-17")
        self.assertEqual(snapshot["records"][1]["boss_job_id"], "job-a")

    def test_supported_receipt_and_older_endpoints(self):
        client = Mock(offline_mode=False, is_guest=False)
        client._performance_owner.return_value = "owner"
        person = ("person", 1)
        client.operation_person_stamp.return_value = person
        body = {"boss_account_label": "Example account", "boss_account_id": "account-a",
                "boss_job_id": "job-a", "boss_job_title": "Example role", "items": [
                    {"stat_date": "2026-12-17", **dict.fromkeys(MONTHLY_METRIC_COLUMNS.values(), 0)},
                ]}
        for status in (404, 405):
            client._performance_request.side_effect = PlatformClientError("unsupported", status_code=status)
            self.assertEqual(PlatformClient.ingest_boss_history(client, "monthly", body,
                                                                 expected_person=person)["code"],
                             "endpoint_unavailable")
        client._performance_request.side_effect = None
        client._performance_request.return_value = {"saved_count": 1}
        self.assertTrue(PlatformClient.ingest_boss_history(client, "monthly", body, expected_person=person)["ok"])
        client._performance_request.assert_called_with("POST", "/performance/boss/monthly/ingest",
                                                body=body, telemetry_owner="owner", operation_person=person,
                                                timeout_seconds=5)

    def test_published_jobs_rechecks_busy_after_acquiring_ui_lock(self):
        server = SidecarServer.__new__(SidecarServer)
        server._boss_ui_lock = threading.RLock()
        server.has_active_loop = Mock(side_effect=[False, True])
        server.boss = Mock()
        server._resolve_boss_window_rect = Mock(return_value=None)
        server._fetch_jobs_timing_stats = Mock(return_value={"recommended_duration_ms": 1200, "sample_count": 0})
        server._record_fetch_jobs_timing = Mock(return_value={})
        server.log = server.emit_event = server._safe_auto_report = Mock()
        result = server._rpc_boss_fetch_published_jobs({})
        self.assertEqual(result["code"], "hosting_run_active")
        server.boss.fetch_published_jobs.assert_not_called()
