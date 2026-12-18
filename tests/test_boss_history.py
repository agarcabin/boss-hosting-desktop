import threading
import unittest
from unittest.mock import Mock

from adapters.boss_electron import (
    MONTHLY_METRIC_COLUMNS,
    _merge_monthly_rows,
    _monthly_job_match,
    parse_boss_published_job_card,
    parse_monthly_performance_rows,
)
from hosting_sidecar.server import SidecarServer
from platform_client import PlatformClient, PlatformClientError


class BossHistoryTests(unittest.TestCase):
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
            client._request_json.side_effect = PlatformClientError("unsupported", status_code=status)
            self.assertEqual(PlatformClient.ingest_boss_history(client, "monthly", body,
                                                                 expected_person=person)["code"],
                             "endpoint_unavailable")
        client._request_json.side_effect = None
        client._request_json.return_value = {"saved_count": 1}
        self.assertTrue(PlatformClient.ingest_boss_history(client, "monthly", body, expected_person=person)["ok"])
        client._request_json.assert_called_with("POST", "/performance/boss/monthly/ingest",
                                                body=body, telemetry_owner="owner", operation_person=person,
                                                timeout_seconds=5)

    def test_published_jobs_rechecks_busy_after_acquiring_ui_lock(self):
        server = SidecarServer.__new__(SidecarServer)
        server._boss_ui_lock = threading.RLock()
        server.has_active_loop = Mock(side_effect=[False, True])
        server.boss = Mock()
        result = server._rpc_boss_fetch_published_jobs({})
        self.assertEqual(result["code"], "hosting_run_active")
        server.boss.fetch_published_jobs.assert_not_called()
