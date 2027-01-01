"""Self-contained monthly reconciliation. No UI, files, network, or real clock dates."""
from copy import deepcopy
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import Mock, patch

import monthly_sync as flow
import platform_client as pc


TODAY = "2026-12-04"
D1, D2, YESTERDAY = ("2026-12-01", "2026-12-02", "2026-12-03")
PERSON = ("owner-A", 2)
KEY = (TODAY, PERSON[0], "account-A")
ACCOUNT = {"boss_account_label": "合成账号", "boss_account_id": KEY[2]}
SCOPES = [{}, {"boss_job_title": "甲岗", "boss_job_id": "A"}, {"boss_job_title": "乙岗"}]


def row(day, **patches):
    return {"stat_date": day, **dict.fromkeys(flow.MONTHLY_METRIC_COLUMNS.values(), 0), **patches}


def scope(i, *days):
    return {"scope_index": i, **SCOPES[i], "items": [row(d) for d in days]}


class BatchesTests(unittest.TestCase):
    def batches(self, *records):
        return list(flow._batches({"scopes": list(records)}, SCOPES, [[D1, YESTERDAY], [D2], []]))

    def test_zero_is_data_only_requested_rows_and_metrics_survive(self):
        job = scope(1, D1, D2)
        job["items"][1]["ui_debug"] = "omit"
        self.assertEqual(self.batches(scope(2, D1, D2), job, scope(0, D2, YESTERDAY)),
                         [(1, [row(D2)]), (0, [row(YESTERDAY)])])

    def test_duplicate_scope_or_day_never_chooses_one_of_two(self):
        self.assertEqual(self.batches(scope(1, D2), scope(1, D2), scope(0, D1, D1, YESTERDAY)),
                         [(0, [row(YESTERDAY)])])

    def test_bad_scope_index_wrong_title_or_id_rejected(self):
        for changes in ({"scope_index": i} for i in (None, "1", True, 1., -1, 100)):
            self.assertEqual(self.batches(dict(scope(1, D2), **changes)), [])
        for changes in [dict(boss_job_title="别岗"), dict(boss_job_id="B"), dict(boss_job_id="")]:
            self.assertEqual(self.batches(dict(scope(1, D2), **changes)), [])
        self.assertEqual(self.batches(dict(scope(0, D1), boss_job_id="A")), [])

    def test_invalid_metric_not_counted_as_zero_or_complete(self):
        for bad in (None, {"stat_date": D1}, *[row(D1, viewed_by_me=v) for v in (-1, "0", False, 0., None)]):
            self.assertEqual(self.batches(dict(scope(0), items=[bad, row(YESTERDAY)])),
                             [(0, [row(YESTERDAY)])])


class DeltaFlowTests(unittest.TestCase):
    def setUp(self):
        today = patch.object(pc, "_china_today_iso", return_value=TODAY)
        self.today = today.start()
        self.addCleanup(today.stop)
        self.deadline = time.monotonic() + 60
        self.client = client = SimpleNamespace(
            operation_person_stamp=Mock(return_value=PERSON),
            boss_monthly_missing=Mock(return_value=[[], [], []]),
            ingest_boss_monthly_missing=Mock(side_effect=self.write),
            ingest_boss_history=Mock(side_effect=AssertionError("no full ingest")))
        self.raw = {**ACCOUNT, "scopes": [scope(i, D1, D2, YESTERDAY) for i in range(3)],
                    "uia_stats": {"table_scrolls": 1, "page_reads": 2, "wait_ms": False, "private": "omit"}}
        self.collect = Mock(return_value=self.raw)
        self.saved = Mock(side_effect=self.save)
        self.server = SimpleNamespace(
            platform_client=client, _lock=threading.RLock(), _boss_ui_lock=threading.Lock(),
            _daily_check_key=Mock(return_value=KEY), _published_jobs_date=TODAY,
            _published_jobs_meta={"ok": True, "observed_account_label": ACCOUNT["boss_account_label"],
                                  "boss_account_id": KEY[2]},
            _published_jobs=[{"title": "甲岗", "boss_job_id": "A"}, {"boss_published_title": "乙岗"}],
            _effective_boss_account_label=lambda label: label, _save_boss_history=self.saved,
            _update_self_check_step=Mock(), boss=SimpleNamespace(collect_monthly_performance=self.collect), log=Mock())
        self.yesterday = Mock()
        self.progress = Mock()
        self.cancel = Mock(return_value=False)

    def tearDown(self):
        self.client.ingest_boss_history.assert_not_called()
        self.assertFalse(self.server._boss_ui_lock.locked())

    def run_delta(self, **changes):
        options = dict(person=PERSON, today=TODAY, yesterday=YESTERDAY, key=KEY, deadline=self.deadline,
                       in_check=True, collect_jobs=True, non_blocking=True, current=lambda: True,
                       cancelled=self.cancel, progress=self.progress, on_yesterday=self.yesterday)
        return flow.reconcile(self.server, **{**options, **changes})

    def write(self, body, *, expected_person, deadline):
        self.assertFalse(self.server._boss_ui_lock.locked())
        self.assertEqual(expected_person, PERSON)
        self.assertLessEqual(deadline, self.deadline)
        return dict(ok=True, saved_count=len(body["items"]), existing_count=0)

    def save(self, kind, body, person, period, *, upload_deadline, monthly_receipt):
        self.assertEqual((kind, person, period), ("monthly", PERSON, TODAY[:7]))
        self.assertFalse(self.server._boss_ui_lock.locked())
        if not upload_deadline:
            return False
        response = self.client.ingest_boss_monthly_missing(
            body, expected_person=person, deadline=upload_deadline)
        monthly_receipt.update(attempted=True, **response)
        return response["ok"]

    def test_new_year_only_last_day_uses_current_titles_and_rechecks_only_the_gap(self):
        today = self.today.return_value = self.server._published_jobs_date = "2027-01-01"
        key = self.server._daily_check_key.return_value = (today, PERSON[0], "platform-session:fixture")
        self.server._published_jobs_meta = dict(ok=True, partial=True, platform_scoped=True, total_count=12)
        self.server._published_jobs = [{"title": f"模拟岗位{i}"} for i in range(1, 13)]
        days = [f"2026-12-{i:02}" for i in range(1, 32)]
        pending = [days[-1:] for i in range(13)]
        self.client.boss_monthly_missing.side_effect = lambda *a, **k: deepcopy(pending)
        queue = Mock(return_value=True)

        def collect(indices):
            self.collect.return_value = {"scopes": [
                dict(scope_index=i, items=[row(d) for d in pending[i]],
                     **({"boss_job_title": f"模拟岗位{i}"} if i else {})) for i in indices]}
            result = self.run_delta(today=today, yesterday=days[-1], key=key, enqueue=queue)
            for i in indices:
                pending[i] = []
            return result

        first = collect(range(6))
        self.assertEqual((first["missing"], first["queued"], first["remaining"]), (13, 6, 7))
        self.assertEqual(first["monthly_jobs_skipped"], 7)
        self.assertEqual(collect(range(6, 12))["remaining"], 1)
        self.assertEqual(collect([12])["code"], "queued")
        self.assertEqual(self.collect.call_args.kwargs["missing_dates"], [[]] * 12 + [days[-1:]])
        self.assertEqual(queue.call_args.args[1][0]["boss_job_title"], "模拟岗位12")
        # Both partial reads have time for one retry. Already queued rows
        # must be filtered out even before the platform records the upload.
        self.assertEqual((self.collect.call_count, queue.call_count), (5, 3))
        self.collect.reset_mock()
        queue.reset_mock()
        self.assertEqual(collect([])["code"], "monthly_current")
        self.collect.assert_not_called()
        queue.assert_not_called()
        self.saved.assert_not_called()

    def test_leap_day_summary_without_current_jobs_skips_old_inventory(self):
        today = self.today.return_value = self.server._published_jobs_date = "2028-03-01"
        key = self.server._daily_check_key.return_value = (today, PERSON[0], "platform-session:fixture")
        self.server._published_jobs_meta = dict(ok=True, platform_scoped=True)
        self.server._published_jobs = []
        self.client.closed_month_titles = Mock(return_value=("历史岗位",))
        day = "2028-02-29"
        self.client.boss_monthly_missing.return_value = [[day]]
        self.collect.return_value = {"scopes": [scope(0, "2028-02-01", day, today)]}
        queue = Mock(return_value=True)
        result = self.run_delta(today=today, yesterday=day, key=key, enqueue=queue)
        self.assertEqual(result["code"], "queued")
        self.client.closed_month_titles.assert_not_called()
        self.assertEqual(self.client.boss_monthly_missing.call_args.args, (day, day))
        self.assertEqual(queue.call_args.args[1][0]["items"], [row(day)])
        self.assertFalse(self.server._published_jobs)

    def test_out_of_window_input_or_gap_never_read_or_written(self):
        self.assertEqual(self.run_delta(yesterday=D1)["code"], "scope_changed")
        self.client.boss_monthly_missing.assert_not_called()
        for days in ([D1], [YESTERDAY, YESTERDAY], [YESTERDAY, TODAY]):
            self.client.boss_monthly_missing.return_value = [days, [], []]
            self.assertEqual(self.run_delta()["code"], "missing_query_failed")
        self.collect.assert_not_called()
        self.saved.assert_not_called()

    def test_same_day_requeries_gaps_even_if_previous_probe_was_complete(self):
        self.client.boss_monthly_missing.side_effect = [[[], [], []], [[], [YESTERDAY], []]]
        before = self.run_delta()
        self.assertTrue(before["ok"] and before["skipped_cached"])
        self.assertEqual((before["code"], before["history_days"]), ("monthly_current", 1))
        self.collect.assert_not_called()
        self.saved.assert_not_called()
        after = self.run_delta()
        self.assertEqual(self.client.boss_monthly_missing.call_count, 2)
        self.assertTrue(after["ok"])
        self.assertEqual((after["requested_scopes"], after["inserted"]), (1, 1))
        self.assertEqual(self.saved.call_args.args[1], {**ACCOUNT, **SCOPES[1], "items": [row(YESTERDAY)]})

    def test_partial_gaps_reach_reader_and_only_those_zero_rows_are_written(self):
        gaps = [[YESTERDAY], [], [YESTERDAY]]

        def query(*args, **kwargs):
            self.assertFalse(self.server._boss_ui_lock.locked())
            self.assertEqual(args, (YESTERDAY, YESTERDAY))
            self.assertEqual(kwargs["account_label"], ACCOUNT["boss_account_label"])
            self.assertEqual(kwargs["account_id"], KEY[2])
            self.assertEqual(kwargs["expected_person"], PERSON)
            self.assertEqual(kwargs["scopes"], SCOPES)
            self.assertLessEqual(kwargs["deadline"], time.monotonic() + 4)
            return gaps

        self.client.boss_monthly_missing.side_effect = query
        outcome = self.run_delta()
        self.assertTrue(outcome["ok"] and outcome["monthly_synced"] and outcome["history_complete"])
        self.assertEqual(outcome["code"], "monthly_inserted")
        self.assertEqual([outcome[k] for k in ("missing", "requested_scopes", "read_rows", "submitted",
                                             "inserted", "existing", "remaining")], [2, 2, 2, 2, 2, 0, 0])
        self.assertEqual(outcome["uia_stats"], {"table_scrolls": 1, "page_reads": 2})
        self.collect.assert_called_once()
        args = self.collect.call_args
        self.assertEqual(args.args[0], self.server._published_jobs)
        self.assertEqual(args.kwargs["missing_dates"], gaps)
        self.assertEqual(args.kwargs["job_account"], (KEY[2], ACCOUNT["boss_account_label"]))
        self.assertIs(args.kwargs["progress"], self.progress)
        self.assertEqual([c.args[1] for c in self.saved.call_args_list],
                         [{**ACCOUNT, "items": [row(YESTERDAY)]},
                          {**ACCOUNT, **SCOPES[2], "items": [row(YESTERDAY)]}])
        self.yesterday.assert_called_once_with(self.raw)

    def test_query_incomplete_or_unavailable_never_opens_or_uploads(self):
        for gap_response in [None, [], [[]], [[], "bad", []], pc.PlatformClientError("offline")]:
            self.client.boss_monthly_missing.side_effect = [gap_response]
            result = self.run_delta()
            self.assertEqual(result["code"], "missing_query_failed")
            self.assertFalse(result["ok"])
        self.collect.assert_not_called()
        self.saved.assert_not_called()

    def test_partial_job_list_duplicate_identity_and_stale_date_block_probe(self):
        s = self.server
        for patcher in (patch.dict(s._published_jobs_meta, partial=True),
                        patch.dict(s._published_jobs_meta, scope_unverified=True),
                        patch.object(s, "_published_jobs", [s._published_jobs[0]] * 2),
                        patch.object(s, "_published_jobs_date", YESTERDAY)):
            with patcher:
                self.assertEqual(self.run_delta()["code"], "jobs_unverified")
        self.assertEqual(self.run_delta(key=(TODAY, PERSON[0], "wrong"))["code"], "account_unverified")
        self.client.boss_monthly_missing.assert_not_called()
        self.collect.assert_not_called()

    def test_aggregate_only_does_not_read_jobs_or_replay_yesterday_after_race(self):
        self.client.boss_monthly_missing.return_value = [[YESTERDAY]]
        self.client.ingest_boss_monthly_missing.side_effect = [
            dict(ok=True, saved_count=0, existing_count=1)]
        result = self.run_delta(collect_jobs=False, in_check=False)
        self.assertTrue(result["ok"])
        self.assertEqual((result["inserted"], result["existing"], result["remaining"]), (0, 1, 0))
        self.assertEqual(self.collect.call_args.args[0], [])
        self.assertIsNone(self.collect.call_args.kwargs["progress"])
        self.assertEqual(self.client.boss_monthly_missing.call_args.kwargs["scopes"], [{}])
        self.yesterday.assert_not_called()

    def test_busy_ui_does_not_hold_or_skip_cloud_probe(self):
        self.client.boss_monthly_missing.return_value = [[YESTERDAY], [], []]
        with self.server._boss_ui_lock:
            self.assertEqual(self.run_delta()["code"], "boss_ui_busy")
        self.client.boss_monthly_missing.assert_called_once()
        self.collect.assert_not_called()

    def test_recollect_only_unfilled_job_days_after_summary_and_count_real_zero(self):
        self.client.boss_monthly_missing.side_effect = [
            [[YESTERDAY], [YESTERDAY], [YESTERDAY]], [[], [YESTERDAY], []]]
        with patch.dict(self.raw, scopes=[scope(0, YESTERDAY), scope(2, YESTERDAY)]):
            self.raw["scopes"][1]["items"][0][next(iter(flow.MONTHLY_METRIC_COLUMNS.values()))] = 2
            self.collect.side_effect = [self.raw, {**ACCOUNT, "scopes": [scope(1, YESTERDAY), scope(2, YESTERDAY)]}]
            result = self.run_delta()
        self.assertTrue(result["history_complete"])
        self.assertEqual(self.collect.call_count, 2)
        self.assertEqual(self.collect.call_args.kwargs["missing_dates"], [[], [YESTERDAY], []])
        self.assertEqual([c.args[0]["items"][0]["stat_date"] for c in self.client.ingest_boss_monthly_missing.call_args_list],
                         [YESTERDAY] * 3)
        self.assertEqual([result[k] for k in ("job_expected", "job_success", "job_zero", "job_failed",
                                             "job_retried", "job_recovered", "submitted")], [2, 2, 1, 0, 1, 1, 3])

    def test_concurrent_completion_avoids_reopening_or_resending_job(self):
        self.client.boss_monthly_missing.side_effect = [[[], [YESTERDAY], []], [[], [], []]]
        self.raw["scopes"] = []
        result = self.run_delta()
        self.assertTrue(result["history_complete"])
        self.assertEqual((result["job_retried"], result["job_zero"], result["job_failed"]), (0, 0, 0))
        self.collect.assert_called_once()
        self.saved.assert_not_called()

    def test_low_budget_defers_missing_job_without_an_extra_menu(self):
        self.client.boss_monthly_missing.return_value = [[], [], [YESTERDAY]]
        self.raw["scopes"] = []
        result = self.run_delta(deadline=time.monotonic() + 7)
        self.assertFalse(result["history_complete"])
        self.assertEqual((result["job_failed"], result["job_retried"]), (1, 0))
        self.collect.assert_called_once()
        self.client.boss_monthly_missing.assert_called_once()

    def test_unverified_legacy_dropdown_cache_cannot_define_complete_scope_list(self):
        from hosting_sidecar.server import SidecarServer
        instance = SidecarServer.__new__(SidecarServer)
        instance._lock = threading.RLock()
        entry = {"ok": True, "jobs": [{"title": "甲岗"}], "sources": ["data_recruit_dropdown"]}
        self.assertIsNone(instance._restore_daily_jobs({"jobs": entry}))
        self.assertTrue(instance._restore_daily_jobs({"jobs": dict(entry, dropdown_verified=True)})["daily_cached"])

    def test_missing_job_rows_keep_history_partial_aggregate_can_be_complete(self):
        self.client.boss_monthly_missing.return_value = [[], [YESTERDAY], [YESTERDAY]]
        self.raw["scopes"] = [scope(1, YESTERDAY)]
        result = self.run_delta()
        self.assertEqual(result["code"], "history_incomplete")
        self.assertTrue(result["monthly_synced"])
        self.assertFalse(result["ok"] or result["history_complete"])
        self.assertEqual((result["monthly_jobs_skipped"], result["remaining"]), (1, 1))

    def test_unconfirmed_receipt_stops_more_requests_and_fresh_probe_prevents_replay(self):
        self.client.boss_monthly_missing.side_effect = [
            [[YESTERDAY], [YESTERDAY], []], [[], [YESTERDAY], []]]
        self.client.ingest_boss_monthly_missing.side_effect = [
            dict(ok=False, code="receipt_unverified"), dict(ok=True, saved_count=1, existing_count=0)]
        result = self.run_delta()
        self.assertFalse(result["ok"] or result["monthly_synced"] or result["uploaded"])
        self.assertEqual((result["code"], result["submitted"], result["remaining"]), ("upload_unconfirmed", 1, 2))
        self.assertEqual(self.saved.call_args.kwargs["upload_deadline"], 0.)
        self.client.ingest_boss_monthly_missing.assert_called_once()
        self.yesterday.assert_not_called()
        self.assertTrue(self.run_delta()["ok"])
        self.assertEqual([c.args[0]["items"] for c in self.client.ingest_boss_monthly_missing.call_args_list],
                         [[row(YESTERDAY)], [row(YESTERDAY)]])
        self.yesterday.assert_not_called()

    def test_person_and_date_change_after_query_prevent_read(self):
        for attr, changed in [(self.today, "2026-12-05"),
                              (self.client.operation_person_stamp, (PERSON[0], PERSON[1] + 1)),
                              (self.cancel, True)]:
            with patch.object(attr, "return_value", attr.return_value):
                def query(*args, **kwargs):
                    attr.return_value = changed
                    return [[YESTERDAY], [], []]
                self.client.boss_monthly_missing.side_effect = query
                self.assertEqual(self.run_delta()["code"], "scope_changed")
        self.collect.assert_not_called()
        self.saved.assert_not_called()

    def test_wrong_native_identity_or_workbench_change_after_read_never_writes(self):
        self.client.boss_monthly_missing.return_value = [[YESTERDAY], [], []]
        with patch.dict(self.raw, boss_account_id="other"):
            self.assertEqual(self.run_delta()["code"], "scope_changed")
        self.server._daily_check_key.side_effect = [KEY, (TODAY, PERSON[0], "other")]
        self.assertEqual(self.run_delta()["code"], "scope_changed")
        self.saved.assert_not_called()
        self.yesterday.assert_not_called()

    def test_job_metadata_without_id_uses_verified_native_key_for_query_and_reader(self):
        self.server._published_jobs_meta["boss_account_id"] = None
        self.client.boss_monthly_missing.return_value = [[YESTERDAY], [], []]
        result = self.run_delta()
        self.assertEqual(self.client.boss_monthly_missing.call_args.kwargs["account_id"], KEY[2])
        self.assertEqual(self.collect.call_args.kwargs["job_account"], (KEY[2], ACCOUNT["boss_account_label"]))
        self.assertTrue(result["ok"])
        self.assertEqual(self.saved.call_args.args[1]["boss_account_id"], KEY[2])
        self.saved.reset_mock()
        self.raw["boss_account_id"] = "other"
        self.assertEqual(self.run_delta()["code"], "scope_changed")
        self.saved.assert_not_called()

    def test_workbench_fingerprint_is_local_only_when_boss_exposes_no_identity(self):
        key = (TODAY, PERSON[0], "workbench:local-only")
        self.server._daily_check_key.return_value = key
        self.server._published_jobs_meta.update(boss_account_id=None, observed_account_label="")
        self.server._effective_boss_account_label = lambda observed: observed or "合成平台用户"
        self.raw.update(boss_account_id=None, boss_account_label="")
        self.client.boss_monthly_missing.return_value = [[], [YESTERDAY], []]
        result = self.run_delta(key=key)
        self.assertTrue(result["ok"], result)
        query = self.client.boss_monthly_missing.call_args
        self.assertFalse(query.kwargs.get("account_id"))
        self.assertEqual(query.kwargs["account_label"], "合成平台用户")
        self.assertNotIn(key[2], repr(query))
        self.assertEqual(self.collect.call_args.kwargs["job_account"], ("", ""))
        upload = self.client.ingest_boss_monthly_missing.call_args
        self.assertEqual(upload.args[0], {"boss_account_label": "合成平台用户", **SCOPES[1], "items": [row(YESTERDAY)]})
        self.assertNotIn(key[2], repr(upload))

    def test_zero_gaps_rechecks_workbench_after_query_before_declaring_complete(self):
        def switch_during_probe(*args, **kwargs):
            self.server._daily_check_key.return_value = (TODAY, PERSON[0], "other")
            return [[], [], []]
        self.client.boss_monthly_missing.side_effect = switch_during_probe
        result = self.run_delta()
        self.client.boss_monthly_missing.assert_called_once()
        self.assertEqual(result["code"], "scope_changed")
        self.assertFalse(result["ok"] or result["history_complete"] or result["monthly_synced"])
        self.collect.assert_not_called()
        self.saved.assert_not_called()
        self.client.ingest_boss_monthly_missing.assert_not_called()
        self.yesterday.assert_not_called()

    def test_retry_filters_pending_and_checks_again_before_replaying_unknown_receipt(self):
        body = {**ACCOUNT, **SCOPES[1], "items": [row(D1), row(D2), row(YESTERDAY)]}
        original = deepcopy(body)
        self.client.boss_monthly_missing.side_effect = [[[YESTERDAY]], [[]]]
        self.client.ingest_boss_monthly_missing.side_effect = [
            dict(ok=False, code="receipt_unverified")]
        result = flow.retry_pending(self.client, PERSON, body, deadline=self.deadline)
        self.assertFalse(result["ok"])
        self.client.boss_monthly_missing.assert_called_once_with(
            YESTERDAY, YESTERDAY, account_label=ACCOUNT["boss_account_label"], account_id=KEY[2],
            scopes=[SCOPES[1]], expected_person=PERSON, deadline=self.deadline)
        self.client.ingest_boss_monthly_missing.assert_called_once_with(
            {**body, "items": [row(YESTERDAY)]}, expected_person=PERSON, deadline=self.deadline)
        self.assertEqual(flow.retry_pending(self.client, PERSON, body)["code"], "monthly_current")
        self.assertEqual(body, original)
        self.assertEqual(self.client.boss_monthly_missing.call_count, 2)
        self.client.ingest_boss_monthly_missing.assert_called_once()

    def test_midnight_during_retry_blocks_write(self):
        body = {**ACCOUNT, "items": [row(YESTERDAY)]}
        def rollover(*args, **kwargs):
            self.today.return_value = "2026-12-05"
            return [[YESTERDAY]]
        self.client.boss_monthly_missing.side_effect = rollover
        self.assertFalse(flow.retry_pending(self.client, PERSON, body)["ok"])
        self.assertEqual(flow.retry_pending(self.client, PERSON, body)["code"], "outside_window")
        self.client.boss_monthly_missing.assert_called_once()
        self.client.ingest_boss_monthly_missing.assert_not_called()

    def test_foreign_pending_files_do_not_starve_current_owner(self):
        import json
        import tempfile
        from pathlib import Path
        from hosting_sidecar import server

        sidecar = server.SidecarServer.__new__(server.SidecarServer)
        sidecar._boss_history_lock = threading.RLock()
        sidecar.platform_client = self.client
        self.client.is_authenticated = True
        self.client.offline_mode = self.client.is_guest = False
        sidecar.log = Mock()
        with tempfile.TemporaryDirectory() as tmp, patch.object(server.state_paths, "state_dir", return_value=Path(tmp)), \
                patch.object(flow, "retry_pending", return_value={"ok": True}) as retry:
            root = Path(tmp) / "boss_history"
            root.mkdir()
            for name, owner in (("a", "other"), ("b", PERSON[0]), ("c", PERSON[0])):
                (root / (name + ".pending.json")).write_text(json.dumps({"owner": owner, "kind": "monthly"}))
                (root / (name + ".json")).write_text(json.dumps({"items": [name]}))
            out = sidecar.flush_boss_history_cache(max_files=1)
            self.assertEqual((out["attempted"], out["uploaded"]), (1, 1))
            retry.assert_called_once_with(self.client, PERSON, {"items": ["b"]})
            self.assertEqual(sorted(p.name for p in root.glob("*.pending.json")), ["a.pending.json", "c.pending.json"])

    def test_retry_rejects_unreachable_query_or_changed_person(self):
        body = {**ACCOUNT, "items": [row(YESTERDAY)]}
        self.client.boss_monthly_missing.side_effect = [
            pc.PlatformClientError("offline", status_code=404), [[YESTERDAY]]]
        self.assertEqual(flow.retry_pending(self.client, PERSON, body)["code"], "missing_query_failed")
        self.client.operation_person_stamp.return_value = ("owner-B", 1)
        self.assertEqual(flow.retry_pending(self.client, PERSON, body)["code"], "performance_owner_changed")
        self.client.ingest_boss_monthly_missing.assert_not_called()


if __name__ == "__main__":
    unittest.main()
