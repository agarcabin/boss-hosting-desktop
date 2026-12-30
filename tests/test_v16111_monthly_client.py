"""Offline tests for owner-bound, insert-only monthly history."""
from copy import deepcopy
from datetime import date, timedelta
import unittest
from unittest.mock import Mock, patch

import platform_client as pc


METRICS = ("viewed_by_me", "viewed_me", "chatted_by_me", "greeted_by_me",
           "candidate_new_greetings", "resumes_received", "exchanged_phone", "exchanged_wechat")


def sample(day):
    return {"stat_date": day, **dict.fromkeys(METRICS, 0)}


class MonthlyIncrementTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(pc, "_china_today_iso", return_value="2024-03-02")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = c = pc.PlatformClient(in_memory=True)
        c._user = {"id": 12, "role": "recruiter"}
        c._access_token = "synthetic-token"
        c._request_json = self.request = Mock()
        c._enqueue_retry = Mock()
        self.person = c.operation_person_stamp()
        self.scopes = [{}, {"boss_job_title": "甲"}, {"boss_job_id": "J2"},
                       {"boss_job_id": "J3", "boss_job_title": "甲"}]
        self.query = dict(date_from="2024-02-28", date_to="2024-03-01",
                          account_label=" 测试账号 ", account_id=" A ", scopes=self.scopes)
        self.reply = dict(date_from="2024-02-28", date_to="2024-03-01", scopes=[
            {"index": 0, "missing_dates": ["2024-02-28", "2024-02-29", "2024-03-01"]},
            {"index": 1, "missing_dates": []},
            {"index": 2, "missing_dates": ["2024-02-29"]},
            {"index": 3, "missing_dates": ["2024-03-01"]}])
        self.body = dict(boss_account_label=" 测试账号 ", boss_account_id=" A ", boss_job_id=" J2 ",
                         items=[sample("2024-03-01"), sample("2024-02-29")])

    def tearDown(self):
        self.client._enqueue_retry.assert_not_called()
        for call in self.request.call_args_list:
            self.assertIn(call.args, [
                ("POST", "/performance/boss/monthly/missing"),
                ("POST", "/performance/boss/monthly/ingest-missing")])

    def missing(self, **changes):
        return self.client.boss_monthly_missing(**{**self.query, "expected_person": self.person, **changes})

    def ingest(self, body=None, **changes):
        return self.client.ingest_boss_monthly_missing(
            self.body if body is None else body, **{"expected_person": self.person, **changes})

    def test_missing_maps_all_jobs_title_id_and_distinct_same_title(self):
        self.request.return_value = self.reply
        self.assertEqual(self.missing(), [item["missing_dates"] for item in self.reply["scopes"]])
        self.request.assert_called_once()
        call = self.request.call_args
        self.assertEqual(call.args, ("POST", "/performance/boss/monthly/missing"))
        self.assertEqual(call.kwargs["body"], dict(
            date_from="2024-02-28", date_to="2024-03-01", scopes=self.scopes,
            boss_account_label="测试账号", boss_account_id="A"))
        self.assertEqual(call.kwargs["operation_person"], self.person)
        self.assertEqual(call.kwargs["expected_revision"], self.person[1])
        self.assertEqual(call.kwargs["telemetry_owner"], self.client._performance_owner())

    def test_query_366_days_and_500_scopes_with_no_account_id(self):
        scopes = [{"boss_job_id": str(i)} for i in range(500)]
        self.request.return_value = dict(
            date_from="2023-03-02", date_to="2024-03-01",
            scopes=[{"index": i, "missing_dates": []} for i in range(500)])
        self.assertEqual(self.missing(date_from="2023-03-02", scopes=scopes, account_id=None),
                         [[] for _ in range(500)])
        self.assertNotIn("boss_account_id", self.request.call_args.kwargs["body"])

    def test_invalid_query_never_posts(self):
        for params in (dict(date_from="2024-2-28"), dict(date_from="2024-02-30"),
                       dict(date_from="2023-03-01"), dict(date_from="2024-03-02"),
                       dict(date_to="2024-03-02"), dict(date_to="2024-03-03"),
                       dict(date_to="2024-02-27"), dict(date_to=None), dict(scopes=[]),
                       dict(scopes=[{}] * 501), dict(scopes=[None]), dict(scopes=[{"job_id": "bad"}]),
                       dict(scopes=[{"boss_job_id": 2}]), dict(scopes=[{"boss_job_title": "x" * 181}]),
                       dict(account_label=" "), dict(account_label="x" * 129), dict(account_id="x" * 181)):
            with self.subTest(params=list(params)), self.assertRaises(ValueError):
                self.missing(**params)
        self.request.assert_not_called()

    def test_query_fails_closed_on_wrong_range_index_order_or_count(self):
        rows = self.reply["scopes"]
        for result in [None, [], {}, dict(self.reply, ok=False), dict(self.reply, date_from="2024-02-27"),
                       dict(self.reply, date_to="2024-03-02"), dict(self.reply, scopes=rows[:3]),
                       dict(self.reply, scopes=rows + [rows[0]]), dict(self.reply, scopes=rows[::-1]),
                       *[dict(self.reply, scopes=[bad, *rows[1:]]) for bad in
                         (None, {}, {"index": 0}, dict(rows[0], index=False),
                          dict(rows[0], index="0"), dict(rows[0], index=1))]]:
            with self.subTest(result=result), self.assertRaises(pc.PlatformClientError) as error:
                self.request.return_value = result
                self.missing()
            self.assertEqual(error.exception.code, "missing_unverified")

    def test_query_only_accepts_unique_ascending_dates_in_range(self):
        for values in (None, "2024-02-29", [None], [{}], ["2024-02-30"], ["2024-03-02"],
                       ["2024-02-27"], ["2024-02-28", "2024-02-28"], ["2024-03-01", "2024-02-28"]):
            with self.subTest(values=values), self.assertRaises(pc.PlatformClientError):
                result = deepcopy(self.reply)
                result["scopes"][0]["missing_dates"] = values
                self.request.return_value = result
                self.missing()

    def test_insert_only_exact_counts_and_whitelisted_payload(self):
        self.body["items"][1]["exchanged_wechat"] = 10
        self.body["items"][1]["private"] = "never"
        self.body["debug"] = "never"
        for saved in (2, 1, 0):
            self.request.return_value = {"saved_count": saved, "existing_count": 2 - saved}
            self.assertEqual(self.ingest(), {"ok": True, **self.request.return_value})
        call = self.request.call_args
        self.assertEqual(call.args, ("POST", "/performance/boss/monthly/ingest-missing"))
        self.assertEqual(call.kwargs["body"], dict(
            boss_account_label="测试账号", boss_account_id="A", boss_job_id="J2",
            items=[sample("2024-03-01"), dict(sample("2024-02-29"), exchanged_wechat=10)]))
        self.assertEqual(call.kwargs["operation_person"], self.person)
        self.assertEqual(call.kwargs["expected_revision"], self.person[1])
        self.assertEqual(call.kwargs["telemetry_owner"], self.client._performance_owner())

    def test_aggregate_and_per_job_title_batch_boundaries(self):
        items = [sample((date(2024, 1, 1) + timedelta(days=i)).isoformat()) for i in range(32)]
        self.request.return_value = {"saved_count": 31, "existing_count": 0}
        body = dict(boss_account_label="合成", items=items[:31])
        for payload in (body, dict(body, boss_job_title="甲")):
            self.assertTrue(self.ingest(payload)["ok"])
            self.assertEqual(self.request.call_args.kwargs["body"], payload)
        self.assertFalse(self.ingest(dict(body, items=items))["ok"])
        self.assertEqual(self.request.call_count, 2)

    def test_invalid_days_or_metrics_never_submit_even_valid_subset(self):
        valid = sample("2024-03-01")
        for bad in (None, {}, "x", valid, sample("2024-02-30"), sample("2024-03-02"), sample("2024-03-03"),
                    {"stat_date": "2024-02-29"}, *[dict(sample("2024-02-29"), viewed_me=value)
                                                 for value in (False, True, -1, 1.0, "2", None)]):
            with self.subTest(bad=bad):
                self.assertFalse(self.ingest(dict(self.body, items=[valid, bad]))["ok"])
        for bad in ([], {}, dict(self.body, items=[]), dict(self.body, boss_account_label=" "),
                    dict(self.body, boss_job_id=99)):
            self.assertFalse(self.ingest(bad)["ok"])
        self.request.assert_not_called()

    def test_receipt_missing_negative_boolean_or_sum_mismatch_is_uncertain(self):
        for reply in [None, [], {}, {"saved_count": 2}, {"existing_count": 2},
                      {"ok": False, "saved_count": 2, "existing_count": 0},
                      *[dict(saved_count=a, existing_count=b) for a, b in (
                          (1, False), (True, 1), (2., 0), ("2", 0), (-1, 3), (3, -1), (0, 1), (2, 1))]]:
            self.request.return_value = reply
            self.assertEqual(self.ingest(), {"ok": False, "code": "receipt_unverified"})

    def test_expired_budget_never_requests(self):
        for deadline in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(pc.PlatformClientError) as error:
                self.missing(deadline=deadline)
            self.assertEqual(error.exception.code, "upload_budget")
            self.assertEqual(self.ingest(deadline=deadline), {"ok": False, "code": "upload_budget"})
        self.request.assert_not_called()

    def test_shared_budget_bounds_timeout_and_rejects_late_response(self):
        now = [10.]
        self.request.return_value = self.reply
        with patch.object(pc.time, "monotonic", side_effect=lambda: now[0]):
            self.missing(deadline=10.25)
            self.assertEqual(self.request.call_args.kwargs["timeout_seconds"], .25)

            def late(*args, **kwargs):
                now[0] += 4
                return {"saved_count": 2, "existing_count": 0}

            self.request.side_effect = late
            self.assertEqual(self.ingest(deadline=13), {"ok": False, "code": "upload_budget"})
            self.assertEqual(self.request.call_args.kwargs["timeout_seconds"], 2.)
            self.assertIs(self.request.call_args.kwargs["renew_on_expiry"], False)

    def test_wrong_owner_offline_or_guest_no_network(self):
        c = self.client
        for wrong in (None, ("", 0), ("else", self.person[1]), (self.person[0], self.person[1]+1)):
            with self.assertRaises(pc.PlatformClientError):
                self.missing(expected_person=wrong)
            self.assertFalse(self.ingest(expected_person=wrong)["ok"])
        for field, value in (("_user", {"id": 12, "role": "guest"}), ("_offline_mode", True), ("_access_token", "")):
            with patch.object(c, field, value):
                with self.assertRaises(pc.PlatformClientError):
                    self.missing()
                self.assertFalse(self.ingest()["ok"])
        self.request.assert_not_called()

    def test_session_change_in_flight_invalidates_both_responses(self):
        def change(*args, **kwargs):
            self.client._reply_session_revision += 1
            return self.reply if args[1].endswith("/missing") else {"saved_count": 2, "existing_count": 0}
        self.request.side_effect = change
        with self.assertRaises(pc.PlatformClientError) as error:
            self.missing()
        self.assertEqual(error.exception.code, "performance_owner_changed")
        self.person = self.client.operation_person_stamp()
        self.assertEqual(self.ingest(), {"ok": False, "code": "performance_owner_changed"})

    def test_errors_are_redacted_and_never_fall_back_or_enqueue(self):
        for status in (401, 403, 404, 405, 500):
            self.request.side_effect = pc.PlatformClientError(
                "secret-text", code="secret-tag", detail="secret-data", status_code=status, retryable=True)
            with self.assertRaises(pc.PlatformClientError) as error:
                self.missing()
            self.assertNotIn("secret", str(error.exception.to_dict()))
            self.assertIsNone(error.exception.detail)
            self.assertEqual(self.ingest(), {"ok": False, "status_code": status, "code":
                "endpoint_unavailable" if status in (404, 405) else "upload_failed"})
        self.assertEqual(self.request.call_count, 10)

    def test_non_http_failure_has_no_status_or_detail(self):
        for status in (None, False, "403", 600):
            self.request.side_effect = pc.PlatformClientError("private", code="private", status_code=status)
            self.assertEqual(self.ingest(), {"ok": False, "code": "upload_failed"})


if __name__ == "__main__":
    unittest.main()
