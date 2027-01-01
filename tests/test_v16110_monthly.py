"""Self-check completion and monthly deadlines, with synthetic clients only."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from hosting_sidecar.server import MONTHLY_METRIC_COLUMNS, SidecarServer
import platform_client as pc
import test_v16109_check_overlay as check_fixture


class MonthlyCheckTests(unittest.TestCase):
    def setUp(self):
        fixture = check_fixture.CheckOverlayTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.check = fixture.check
        s = self.s = fixture.server
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.path = Path(td.name)
        s._self_check_timings_path = self.path / "timing.json"
        s._daily_check_read = Mock(return_value={})
        s._daily_check_save = Mock(return_value=True)
        self.person = s.platform_client.operation_person_stamp()
        self.key = (pc._china_today_iso(), self.person[0], "synthetic")
        s._daily_check_key.return_value = self.key
        s._has_yesterday_monthly = Mock(return_value=False)
        s._sync_self_check_history = Mock(return_value={
            "code": "ok", "monthly_synced": True, "uploaded": True,
            "history_days": 1, "history_complete": True})
        s._sync_mapped_job_metrics_batch = Mock(return_value=None)

    def metrics(self):
        return json.loads((self.path / "last_check_metrics.json").read_text(encoding="utf8"))

    def test_missing_account_manual_review_without_cache_or_upload(self):
        s = self.s
        s._daily_check_key.return_value = None
        result = self.check()
        self.assertTrue(result["ok"])
        self.assertFalse(result["complete"])
        self.assertEqual(len(result["published_jobs"]), 1)
        self.assertTrue(result["published_jobs_meta"]["scope_unverified"])
        steps = {i["id"]: i for i in result["check_items"]}
        self.assertTrue(steps["boss_published_jobs"]["scope_unverified"])
        self.assertEqual(steps["monthly_data"]["monthly_outcome"], "skipped")
        self.assertEqual(result["performance_sync"]["code"], "account_unverified")
        self.assertFalse(s._rpc_system_self_check_status({})["complete"])
        self.assertFalse(self.metrics()["jobs_complete"])
        self.assertEqual(self.metrics()["account_reason"], "account_unverified")
        s._daily_check_save.assert_not_called()
        s._sync_mapped_job_metrics_batch.assert_not_called()
        s._sync_self_check_history.assert_not_called()
        s._has_yesterday_monthly.assert_not_called()

    def test_cloud_failure_skips_read_and_report_queueing(self):
        s = self.s
        s.platform_client.get_selector_catalog = Mock(side_effect=TimeoutError())
        result = self.check()
        self.assertFalse(result["ok"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["monthly_outcome"], "skipped")
        self.assertEqual(result["performance_sync"]["code"], "cloud_unavailable")
        self.assertEqual(self.metrics()["monthly_code"], "cloud_unavailable")
        self.assertFalse(self.metrics()["complete"])
        s._sync_mapped_job_metrics_batch.assert_not_called()
        s._sync_self_check_history.assert_not_called()
        s._has_yesterday_monthly.assert_not_called()

    def test_cloud_failure_never_claims_old_summary_proves_detail_coverage(self):
        s = self.s
        s.platform_client.get_selector_catalog = Mock(side_effect=TimeoutError())
        s._daily_check_read.return_value = {"monthly": {"monthly_synced": True}}
        result = self.check()
        self.assertEqual(result["monthly_outcome"], "skipped")
        self.assertEqual(result["performance_sync"]["code"], "cloud_unavailable")
        self.assertFalse(result["complete"])
        s._sync_self_check_history.assert_not_called()
        s._has_yesterday_monthly.assert_not_called()

    def test_partial_and_unconfirmed_are_not_success(self):
        for payload, expected, code in [
            ({"code": "ok", "monthly_synced": True, "history_days": 1, "monthly_jobs_skipped": 1},
             "partial", "partial_details"),
            ({"code": "ok", "uploaded": False, "history_days": 2}, "incomplete", "upload_unconfirmed"),
            ({"code": "monthly_timeout", "uploaded": False}, "incomplete", "monthly_timeout")]:
            with self.subTest(expected=expected):
                self.s._sync_self_check_history.return_value = payload
                result = self.check()
                self.assertTrue(result["ok"])
                self.assertFalse(result["complete"])
                self.assertEqual(result["monthly_outcome"], expected)
                self.assertEqual(result["performance_sync"]["code"], code)
                self.assertEqual(self.metrics()["monthly_outcome"], expected)
                self.assertFalse(self.metrics()["complete"])

    def test_complete_requires_confirmed_scope_and_monthly_data(self):
        result = self.check()
        self.assertTrue(result["complete"])
        self.assertTrue(self.metrics()["complete"])
        self.assertTrue(self.metrics()["account_verified"])
        self.assertTrue(self.s._rpc_system_self_check_status({})["complete"])
        self.s._daily_check_key.side_effect = [self.key, self.key, (*self.key[:2], "other")]
        result = self.check()
        self.assertFalse(result["complete"])
        self.assertEqual(result["performance_sync"]["code"], "scope_changed")
        self.assertFalse(self.metrics()["account_verified"])
        self.assertEqual(self.metrics()["account_reason"], "account_changed")
        self.assertTrue(result["published_jobs_meta"]["scope_unverified"])


class UploadDeadlineTests(unittest.TestCase):
    def test_negative_history_receipt_and_missing_daily_ack_are_not_success(self):
        c = pc.PlatformClient(in_memory=True)
        c._user = {"id": 12, "role": "recruiter"}
        c._access_token = "fixture"
        c._request_json = Mock(return_value={"ok": False, "saved_count": 1})
        row = {"stat_date": "2027-01-01", **dict.fromkeys(MONTHLY_METRIC_COLUMNS.values(), 0)}
        result = c.ingest_boss_history("monthly", {"items": [row]}, expected_person=c.operation_person_stamp())
        self.assertEqual(result["code"], "receipt_unverified")
        body = {"stat_date": "2027-01-01", "boss_account_label": "demo", "records": [
            {"scope_type": "all_jobs", **dict.fromkeys(pc._PERFORMANCE_COUNTS, 0)}]}
        c._request_json.return_value = {}
        result = c._post_performance(c._performance_owner(), body, deadline=time.monotonic()+1)
        self.assertEqual(result["code"], "performance_receipt_unverified")
        self.assertFalse(c._performance_receipts)

    def test_expired_deadline_queues_daily_under_verified_owner_without_network(self):
        c = pc.PlatformClient(in_memory=True)
        c._user = {"id": 12, "role": "recruiter"}
        c._access_token = "fixture"
        c._request_json = Mock()
        c._enqueue_retry = Mock()
        result = c.ingest_daily_performance(
            stat_date="2027-01-01", captured_stat_date="2027-01-01", boss_account_label="demo",
            records=[{"scope_type": "all_jobs", **dict.fromkeys(pc._PERFORMANCE_COUNTS, 0)}],
            expected_person=c.operation_person_stamp(), deadline=0)
        self.assertEqual(result["code"], "upload_budget")
        self.assertTrue(result["queued"])
        self.assertEqual(c._enqueue_retry.call_args.args[1]["owner"], c._performance_owner())
        c._request_json.assert_not_called()

    @patch("platform_client._china_today_iso", new=lambda: "2027-01-02")
    def test_first_failed_receipt_defers_remaining_scopes_under_same_owner(self):
        s = SidecarServer.__new__(SidecarServer)
        s._boss_history_lock = threading.Lock()
        s.log = Mock()
        s.platform_client = c = Mock()
        person = ("demo", 1)
        c.operation_person_stamp.return_value = person
        c.boss_monthly_missing.return_value = [["2027-01-01"]]
        c.ingest_boss_monthly_missing.return_value = {"ok": False, "code": "receipt_unverified"}
        row = {"stat_date": "2027-01-01", **dict.fromkeys(MONTHLY_METRIC_COLUMNS.values(), 0)}
        monthly = {"boss_account_label": "fixture", "scopes": [{"items": [row]}] + [
            {"items": [row], "boss_job_title": str(n)} for n in range(12)]}
        budget = {"deadline": time.monotonic() + 4}
        with tempfile.TemporaryDirectory() as td, patch("state_paths.state_dir", return_value=Path(td)):
            self.assertFalse(s._save_monthly_backfill(monthly, person, "2027-01-02", upload=budget))
            self.assertTrue(budget["deferred"])
            c.ingest_boss_monthly_missing.assert_called_once()
            c.ingest_boss_history.assert_not_called()
            pending = list((Path(td)/"boss_history").glob("*.pending.json"))
            self.assertEqual(len(pending), 13)
            self.assertTrue(all(json.loads(p.read_text("utf8"))["owner"] == "demo" for p in pending))

    def test_deadline_is_shared_and_does_not_touch_other_requests(self):
        c = pc.PlatformClient(in_memory=True)
        c._user = {"id": 12, "role": "recruiter"}
        c._access_token = "fixture"
        c._request_json = Mock(return_value={"saved_count": 1})
        c._performance_request("POST", "/sample", deadline=time.monotonic()+8)
        self.assertEqual(c._request_json.call_args.kwargs["timeout_seconds"], 2)
        c._performance_request("POST", "/sample", deadline=time.monotonic()+0.5)
        self.assertLessEqual(c._request_json.call_args.kwargs["timeout_seconds"], 0.5)
        with self.assertRaises(pc.PlatformClientError):
            c._performance_request("POST", "/sample", deadline=0.0)
        self.assertEqual(c._request_json.call_count, 2)
        c._performance_request("POST", "/sample", timeout_seconds=10)
        self.assertEqual(c._request_json.call_args.kwargs["timeout_seconds"], 10)
