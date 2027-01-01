"""Offline self-check tests. No BOSS windows, sessions or network are used."""
import threading
import unittest
from unittest.mock import Mock, patch

import platform_client as pc
from hosting_sidecar.server import SidecarServer, MONTHLY_METRIC_COLUMNS


class YesterdayCheck(unittest.TestCase):
    def setUp(self):
        s = self.s = SidecarServer.__new__(SidecarServer)
        self.c = c = s.platform_client = pc.PlatformClient.__new__(pc.PlatformClient)
        c._lock = s._lock = threading.RLock()
        c._base_url = "https://example.invalid"
        c._offline_mode, c._access_token = False, "synthetic"
        c._user = {"id": 17, "role": "recruiter", "display_name": "平台测试"}
        c.operation_person_stamp = Mock(return_value=("same", 5))
        self.key = ("2027-01-01", "same", "workbench:local")
        self.cancel = threading.Event()
        self.clock = patch.object(pc, "_china_today_iso", return_value=self.key[0])
        self.clock.start()
        self.addCleanup(self.clock.stop)
        s._monthly_reading = threading.Event()
        s._published_jobs_meta = {"ok": True, "account_label": "当前BOSS账号"}
        s._daily_check_key = Mock(return_value=self.key)
        s._daily_check_save = Mock(return_value=True)
        s._sync_self_check_history = Mock(return_value={"uploaded": False, "code": "unavailable"})
        s._update_self_check_step = Mock()
        s.log = Mock()
        self.row = dict.fromkeys(MONTHLY_METRIC_COLUMNS.values(), 0)
        self.row["stat_date"] = "2026-12-31"
        c._request_json = Mock(return_value={"items": [self.row]})

    def check(self, prior=None, eligible=True):
        report = {}
        self.s._check_monthly(report, self.key, {"monthly": prior}, eligible, self.cancel, None)
        return report["performance_sync"]

    def test_all_zero_previous_year_and_in_memory_retry(self):
        result = self.check()
        self.assertEqual(result["code"], "yesterday_exists")
        self.c._request_json.assert_called_once_with(
            "GET", "/performance/boss/monthly", query={"date_from":"2026-12-31", "date_to":"2026-12-31",
            "boss_account_label":"平台测试"}, expected_revision=5, operation_person=("same", 5),
            renew_on_expiry=False, timeout_seconds=1.5)
        self.s._daily_check_save.assert_called_once_with(self.key, "monthly", result)
        self.assertNotIn("history_complete", result)
        self.assertTrue(self.check(result)["daily_cached"])
        self.c._request_json.assert_called_once()
        self.s._sync_self_check_history.assert_not_called()

    def test_platform_first_checks_full_month_despite_daily_cache_and_no_open_jobs(self):
        self.key = (*self.key[:2], "platform-session:fixture")
        self.s._sync_self_check_history.return_value = dict(code="monthly_current", incremental=True,
            history_days=31, monthly_synced=True, history_complete=True)
        result = self.check(dict(uploaded=True, server_stat_date="2026-12-31"))
        self.s._sync_self_check_history.assert_called_once_with(self.cancel, self.key)
        self.assertEqual(result["code"], "monthly_current")
        self.c._request_json.assert_not_called()
        self.assertIn("2026-12", self.s._update_self_check_step.call_args.kwargs["detail"])

    def test_native_owner_id_with_platform_label(self):
        self.key = (*self.key[:2], "current-id")
        self.s._daily_check_key.return_value = self.key
        self.s._published_jobs_meta.update(boss_account_id="current-id",observed_account_label="当前账号")
        self.assertEqual(self.check()["code"], "yesterday_exists")
        query = self.c._request_json.call_args.kwargs["query"]
        self.assertEqual(query["boss_account_id"], "current-id")
        self.assertEqual(query["boss_account_label"], "平台测试")

    def test_first_of_month_only_daily_is_marked_on_confirmed_gap(self):
        self.c._request_json.return_value = {"items": []}
        self.s._sync_self_check_history.return_value = {"ok": True, "uploaded": True}
        result = self.check()
        self.s._sync_self_check_history.assert_called_once()
        self.assertEqual(result["code"], "daily_only")
        self.assertFalse(result["monthly_synced"] or result["history_complete"])
        self.assertTrue(self.check(result)["daily_cached"])
        self.s._sync_self_check_history.assert_called_once()

    def test_wrong_day_missing_fields_and_boolean_are_not_gaps(self):
        for rows in [[self.row, self.row], [{"stat_date":"2026-12-31"}],
                     [dict(self.row, stat_date="2027-01-01")], [dict(self.row, viewed_me=False)],
                     [dict(self.row, viewed_me=None)], [dict(self.row, viewed_me=-1)]]:
            with self.subTest(rows=rows):
                self.s._sync_self_check_history.reset_mock()
                self.c._request_json.return_value = {"items":rows}
                self.assertEqual(self.check()["code"], "missing_query_failed")
                self.s._sync_self_check_history.assert_not_called()
                self.s._daily_check_save.assert_not_called()

    def test_network_failure_defers_without_caching_failure(self):
        self.c._request_json.side_effect = TimeoutError()
        self.assertEqual(self.check()["code"], "missing_query_failed")
        self.s._sync_self_check_history.assert_not_called()
        self.s._daily_check_save.assert_not_called()

    def test_valid_local_cache_avoids_both_network_and_uia(self):
        self.assertTrue(self.check({"monthly_synced":True})["daily_cached"])
        self.c._request_json.assert_not_called()
        self.s._sync_self_check_history.assert_not_called()

    def test_changed_scope_or_date_cannot_mark_present(self):
        self.s._daily_check_key.return_value = ("2027-01-01", "other", "workbench:local")
        self.assertNotEqual(self.check()["code"], "yesterday_exists")
        self.s._daily_check_save.assert_not_called()

    def test_cancel_during_lookup_does_not_navigate(self):
        def stop(*a, **kw):
            self.cancel.set()
            return {"items":[self.row]}
        self.c._request_json.side_effect = stop
        self.assertEqual(self.check()["code"], "cancelled")
        self.s._sync_self_check_history.assert_not_called()
        self.s._daily_check_save.assert_not_called()

    def test_ineligible_does_not_lookup(self):
        self.check(eligible=False)
        self.c._request_json.assert_not_called()
        self.s._sync_self_check_history.assert_not_called()
