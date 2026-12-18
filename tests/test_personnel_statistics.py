"""Synthetic desktop/HTTP fixtures for the current-session contract (#74)."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from threading import Event
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from adapters.boss_electron import BossElectronAdapter, DocumentInfo, yesterday_china_iso
from current_performance import SnapshotIntent
from hosting_sidecar import protocol
from hosting_sidecar.server import SidecarServer
from platform_client import PlatformClient, PlatformClientError, _normalize_user, _PERFORMANCE_COUNTS


class SessionEndpoint:
    def __init__(self):
        self.revision = 0
        self.session_id = None
        self.calls = []
        self.metrics = None

    def request(self, method, url, *, body, operation_person, **kwargs):
        route = url.removeprefix("/performance/current-session/")
        self.calls.append((method, route, body))
        if (method, route) == ("GET", "state"):
            return {"revision": self.revision, "session_id": self.session_id}
        if (method, route) == ("PUT", "state"):
            if body["expected_revision"] != self.revision:
                raise PlatformClientError("stale", status_code=409)
            self.revision += 1
            self.session_id = f"{self.revision:032x}" if body["state"] == "active" else None
            self.metrics = None
            self.snapshot_seq = self.heartbeat_seq = 0
            return {"revision": self.revision, "session_id": self.session_id}
        if (body["session_id"], body["revision"]) != (self.session_id, self.revision) or not self.session_id:
            raise PlatformClientError("stale", status_code=409)
        if (method, route) == ("POST", "snapshot"):
            assert set(body["metrics"]) == set(_PERFORMANCE_COUNTS)
            assert all(v is None or type(v) is int and v >= 0 for v in body["metrics"].values())
            assert body["stat_date"] == yesterday_china_iso()
            applied = body["snapshot_seq"] > self.snapshot_seq
            if applied:
                self.snapshot_seq = body["snapshot_seq"]
                self.metrics = body["metrics"]
        elif (method, route) == ("POST", "heartbeat"):
            applied = body["heartbeat_seq"] > self.heartbeat_seq
            if applied:
                self.heartbeat_seq = body["heartbeat_seq"]
        else:
            raise AssertionError((method, route))
        return {"applied": applied}


class PersonnelStatisticsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.client = PlatformClient("http://127.0.0.1:9", in_memory=True)
        self.client._user = {"id": 1, "display_name": "合成同名", "role": "recruiter"}
        self.client._access_token = "fixture"
        self.endpoint = SessionEndpoint()
        self.client._request_json = self.endpoint.request
        self.client.ingest_daily_performance = Mock(return_value={"ok": True})
        self.control_id = 1
        self.account_label = "相同显示名"
        self.native_id = ""
        self.boss = BossElectronAdapter(backend=SimpleNamespace(list_boss_processes=lambda: []))
        self.boss.find_main_windows = Mock(return_value=[SimpleNamespace(pid=4, hwnd=3)])
        self.boss.discover_documents = self.documents
        self.boss._resolve_walker = lambda: None
        self.srv = SidecarServer(
            bearer_token=protocol.generate_bearer_token(), platform_client=self.client, boss_adapter=self.boss,
            db_path=root / "run.db", reply_db_path=root / "replies.db", reply_prefs_root=root,
        )
        self.counts = self.srv.operation_counts
        self.publish = self.srv.current_performance
        self.now = 0
        self.publish.clock = lambda: self.now

    def documents(self, *args, **kwargs):
        if not self.control_id:
            return [DocumentInfo((2,), "file:///fixture/#/login", 3)]
        control = SimpleNamespace(CurrentClassName="ui-dropmenu-label", CurrentName=self.account_label,
                                  CurrentAutomationId=self.native_id, CurrentIsOffscreen=False, GetRuntimeId=lambda: (10, self.control_id))
        return [DocumentInfo((1,), "https://www.zhipin.com/web/client/", 3,
                             element=SimpleNamespace(children=[control]))]

    def collect(self, metrics, *, coverage=None):
        day = yesterday_china_iso()
        self.boss.collect_daily_performance = Mock(return_value={
            "ok": True, "date_selected": True, "captured_stat_date": day,
            "records": [{"scope_type": "all_jobs", "collection_status": "partial",
                         "metric_status": coverage or {}, **metrics}],
        })
        return self.srv.dispatch("boss.sync_yesterday_performance", {"force": True})

    def test_two_accounts_one_person_replay_late_logout_and_denied_details(self):
        first = self.counts.observe()
        self.assertIsNotNone(first)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: self.counts.confirm(first, "greeted", "event-one"), range(2)))
        self.control_id = 2
        second = self.counts.observe()
        self.assertNotEqual(second, first)
        self.counts.confirm(first, "replied", "late")
        self.counts.confirm(second, "replied", "event-two")
        self.control_id = 0
        self.assertIsNone(self.counts.observe())
        self.control_id = 2
        self.counts.confirm(second, "greeted", "before-logout")
        self.control_id = 1
        self.counts.confirm(first, "greeted", "before-switch-back")
        self.assertEqual(self.srv.dispatch("statistics.operations", {"person_id": 2}),
                         {"owner": first.person[0], "greeted": 1, "replied": 1})
        for method in ("run.greeting_records", "reply.records.list"):
            with self.assertRaisesRegex(protocol.ProtocolError, "records_identity_changed"):
                self.srv.dispatch(method, {"scope": "all", "records_account": first.person[0]})
            res = self.srv.dispatch(method, {"scope": "all"})
            self.assertTrue(res["ok"])
        self.client._user["id"] = 2
        self.assertEqual(self.client.user["display_name"], "合成同名")
        other = self.srv.dispatch("statistics.operations", {"owner": first.person[0]})
        self.assertNotEqual(other["owner"], first.person[0])
        self.assertEqual((other["greeted"], other["replied"]), (0, 0))
        self.client._user.pop("id")
        self.assertIsNone(self.counts.observe())
        self.assertIsNone(self.srv.dispatch("statistics.operations"))

    def test_reused_control_text_change_invalidates_old_work_and_accepts_new_account(self):
        first = self.counts.observe()
        self.assertIsNotNone(first)
        self.counts.confirm(first, "greeted", "shared-event")
        self.assertTrue(self.collect(dict.fromkeys(_PERFORMANCE_COUNTS, 7))["dashboard_uploaded"])
        old_collector = self.boss.collect_daily_performance.return_value
        started, release = Event(), Event()

        def delayed_collection(**kwargs):
            started.set()
            self.assertTrue(release.wait(5))
            return old_collector

        self.client.ingest_daily_performance.reset_mock()
        self.boss.collect_daily_performance = delayed_collection
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.srv.dispatch, "boss.sync_yesterday_performance")
            try:
                self.assertTrue(started.wait(5))
                stale_intent = SnapshotIntent(self.publish.lease, self.publish.snapshot_seq)
                self.account_label = "合成切换名称"
                fresh = self.counts.observe()
                self.assertIsNotNone(fresh)
                self.assertNotEqual(first, fresh)
                self.assertEqual(first.person, fresh.person)
                status = self.srv.dispatch("boss.performance_sync_status")
                self.assertEqual(status["all_jobs_metrics"], dict.fromkeys(_PERFORMANCE_COUNTS))
                self.counts.confirm(first, "replied", "late-old-event")
                self.counts.confirm(fresh, "greeted", "shared-event")
                self.counts.confirm(fresh, "replied", "new-event")
                self.assertEqual((self.counts.current()["greeted"], self.counts.current()["replied"]), (1, 1))
                snapshots = sum(route == "snapshot" for _, route, _ in self.endpoint.calls)
                self.assertFalse(self.publish.publish(stale_intent, yesterday_china_iso(),
                                                      dict.fromkeys(_PERFORMANCE_COUNTS, 77)))
                self.assertEqual(sum(route == "snapshot" for _, route, _ in self.endpoint.calls), snapshots)
                self.assertNotIn(self.account_label, repr(self.boss._operation_surface))
            finally:
                release.set()
            self.assertEqual(pending.result(timeout=5)["code"], "performance_session_unavailable")
        self.client.ingest_daily_performance.assert_not_called()
        expected = dict.fromkeys(_PERFORMANCE_COUNTS)
        expected["viewed_me"] = 0
        self.assertTrue(self.collect({"viewed_me": 0})["dashboard_uploaded"])
        self.assertEqual(self.endpoint.metrics, expected)
        self.assertEqual(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"], expected)
        res = self.srv.dispatch("reply.records.list", {"scope": "all"})
        self.assertTrue(res["ok"])

    def test_text_continuity_loss_with_reused_control_requires_fresh_collection(self):
        first = self.counts.observe()
        self.assertTrue(self.collect({"viewed_me": 7})["dashboard_uploaded"])
        # An indistinguishable same-name switch has no observable signal.
        self.assertEqual(self.counts.observe(), first)
        self.account_label = ""
        no_label = self.counts.observe()
        self.assertNotEqual(first, no_label)
        self.assertIsNotNone(no_label)
        self.assertIsNone(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"]["viewed_me"])
        # An always-unreadable label is also supported for fresh collection.
        self.assertTrue(self.collect({"viewed_me": 0})["dashboard_uploaded"])
        self.assertEqual(no_label, self.counts.observe())
        self.account_label = "相同显示名"
        self.assertNotEqual(first, self.counts.observe())
        self.assertIsNone(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"]["viewed_me"])

    def test_same_label_across_distinct_native_ids_and_rename_with_same_id(self):
        self.native_id = "boss_account_id=fixture-first"
        first = self.counts.observe()
        self.account_label = "合成更名"
        self.assertEqual(first, self.counts.observe())
        self.native_id = "boss_account_id=fixture-second"
        self.assertNotEqual(first, self.counts.observe())

    def test_switch_during_snapshot_ack_retires_old_session(self):
        self.assertTrue(self.collect({"viewed_me": 7})["dashboard_uploaded"])

        def change_on_ack(method, url, **kwargs):
            receipt = self.endpoint.request(method, url, **kwargs)
            if url.endswith("/snapshot"):
                self.account_label = "合成切换名称"
            return receipt

        self.client._request_json = change_on_ack
        self.assertEqual(self.collect({"viewed_me": 8})["code"], "performance_session_unavailable")
        self.assertIsNone(self.endpoint.metrics)
        self.assertIsNone(self.endpoint.session_id)
        self.assertIsNone(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"]["viewed_me"])
        self.client._request_json = self.endpoint.request
        self.assertTrue(self.collect({"viewed_me": 0})["dashboard_uploaded"])

    def test_reads_expire_lease_before_maintenance_without_http(self):
        self.assertTrue(self.collect({"viewed_me": 12})["dashboard_uploaded"])
        self.now = self.publish.expires_at - 1
        self.assertEqual(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"]["viewed_me"], 12)
        calls = list(self.endpoint.calls)
        self.now += 1
        result = self.srv.dispatch("boss.performance_sync_status")
        self.assertFalse(result["synced"])
        self.assertEqual(result["all_jobs_metrics"], dict.fromkeys(_PERFORMANCE_COUNTS))
        self.assertEqual(self.endpoint.calls, calls)
        self.assertIsNone(self.srv._last_performance)

    def test_platform_employee_name_and_legacy_login_fallback(self):
        for fields, expected in (
            ({"display_name": "合成员工"}, "合成员工"),
            ({"employee_name": "合成员工", "full_name": "合成全名", "display_name": "fixture-login"}, "合成员工"),
            ({"employee_name": " ", "full_name": "合成全名"}, "合成全名"),
            ({"display_name": "  Fixture-Login  "}, ""),
            ({}, ""),
        ):
            with self.subTest(fields=fields):
                normalized = _normalize_user({"id": 17, "username": "fixture-login", **fields})
                self.assertEqual(normalized["display_name"], expected)
                self.assertEqual((normalized["id"], normalized["username"]), (17, "fixture-login"))

    def test_replace_without_merging_or_replaying_previous_session(self):
        self.collect({"viewed_me": 7, "chatted_by_me": 2})
        intent_a = self.publish.start_snapshot(self.counts.observe())
        self.assertEqual(self.endpoint.metrics["viewed_me"], 7)
        self.collect({"chatted_by_me": 0, "viewed_me": 99}, coverage={"viewed_me": "unreadable"})
        self.assertIsNone(self.endpoint.metrics["viewed_me"])
        self.assertEqual(self.endpoint.metrics["chatted_by_me"], 0)
        self.control_id = 2
        self.assertTrue(all(v is None for v in self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"].values()))
        self.publish.maintain()
        self.assertIsNone(self.endpoint.metrics)
        self.collect({"interview_accepted": 0})
        expected = dict.fromkeys(_PERFORMANCE_COUNTS)
        expected["interview_accepted"] = 0
        self.assertEqual(self.endpoint.metrics, expected)
        self.assertFalse(self.publish.publish(intent_a, yesterday_china_iso(), dict.fromkeys(_PERFORMANCE_COUNTS, 9)))
        self.assertEqual(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"], expected)
        self.control_id = 0
        self.publish.maintain()
        self.assertIsNone(self.endpoint.metrics)
        self.assertIsNone(self.endpoint.session_id)
        self.assertEqual(self.client.pending_queue_size, 0)

    def test_collection_switch_or_platform_relogin_while_reading_drops_receipt(self):
        saved = self.collect({"viewed_me": 1})
        self.assertTrue(saved["dashboard_uploaded"])
        self.client.ingest_daily_performance.reset_mock()
        source = self.boss.collect_daily_performance.return_value
        def change_during_read(**kwargs):
            self.control_id += 1
            return source
        self.boss.collect_daily_performance = change_during_read
        self.assertEqual(self.srv.dispatch("boss.sync_yesterday_performance")["code"],
                         "performance_session_unavailable")
        self.client.ingest_daily_performance.assert_not_called()
        stamp = self.counts.observe()
        self.client.set_offline_mode(True)
        self.client.set_offline_mode(False)
        self.counts.confirm(stamp, "replied", "pre-relogin")
        self.assertEqual(self.counts.current()["replied"], 0)

    def test_lease_heartbeat_conflict_and_expiry(self):
        first = self.publish.maintain()
        intent = self.publish.start_snapshot(self.counts.observe())
        self.now = 14
        self.publish.maintain()
        self.assertEqual(self.endpoint.heartbeat_seq, 0)
        self.now = 15
        self.publish.maintain()
        self.assertEqual(self.endpoint.heartbeat_seq, 1)
        self.endpoint.revision += 1
        self.endpoint.session_id = "other-device"
        self.now = 31
        self.assertIsNone(self.publish.maintain())
        self.now = 46
        self.assertIsNone(self.publish.maintain())
        self.assertEqual(self.endpoint.session_id, "other-device")
        self.endpoint.session_id = None
        self.endpoint.revision += 1
        self.now = 61
        self.assertIsNone(self.publish.maintain())
        self.control_id += 1
        fresh = self.publish.maintain()
        self.assertIsNotNone(fresh)
        self.assertNotEqual(first, fresh)
        self.assertFalse(self.publish.publish(intent, yesterday_china_iso(), dict.fromkeys(_PERFORMANCE_COUNTS)))
        self.assertIsNone(self.endpoint.metrics)

    def test_expired_own_lease_requires_new_snapshot(self):
        self.collect({"viewed_me": 6})
        old = self.publish.start_snapshot(self.counts.observe())
        self.now = 46
        self.endpoint.session_id = None
        self.endpoint.metrics = None
        current = self.publish.maintain()
        self.assertNotEqual(current, old.lease)
        self.assertIsNotNone(current)
        self.assertIsNone(self.endpoint.metrics)
        self.assertFalse(self.publish.publish(old, yesterday_china_iso(), dict.fromkeys(_PERFORMANCE_COUNTS, 6)))
        self.assertIsNone(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"]["viewed_me"])

    def test_activation_delay_does_not_block_expiry_recovery(self):
        self._assert_expiry_recovery("state")

    def test_heartbeat_delay_does_not_block_expiry_recovery(self):
        self._assert_expiry_recovery("heartbeat")

    def _assert_expiry_recovery(self, delayed_route):
        endpoint = self.endpoint
        remote_deadline = 0

        def request(method, url, **kwargs):
            nonlocal remote_deadline
            route = url.rsplit("/", 1)[-1]
            if method == "GET" and self.now >= remote_deadline:
                endpoint.session_id = endpoint.metrics = None
            result = endpoint.request(method, url, **kwargs)
            if method == "PUT" or route == "heartbeat":
                remote_deadline = self.now + 45 + (2 if route == delayed_route else 0)
            return result

        self.client._request_json = request
        full = {key: index + 1 for index, key in enumerate(_PERFORMANCE_COUNTS)}
        self.assertTrue(self.collect(full)["dashboard_uploaded"])
        if delayed_route == "heartbeat":
            self.now = 15
            self.assertIsNotNone(self.publish.maintain())
        old = self.publish.start_snapshot(self.counts.observe())
        queued = self.srv._begin_performance_request()
        self.now = self.publish.expires_at
        self.assertEqual(remote_deadline, self.now + 2)
        empty = dict.fromkeys(_PERFORMANCE_COUNTS)
        calls = len(endpoint.calls)
        self.assertEqual(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"], empty)
        self.assertEqual(len(endpoint.calls), calls)
        self.assertIsNone(self.publish.maintain())
        self.assertEqual(endpoint.metrics, full)
        self.assertEqual(len(endpoint.calls), calls + 1)
        for _ in range(3):
            self.now += 1
            self.assertIsNone(self.publish.maintain())
        self.assertEqual(len(endpoint.calls), calls + 1)
        self.now = remote_deadline + 15
        self.assertIsNotNone(self.publish.maintain())
        self.assertFalse(self.publish.accepts(old))
        self.assertFalse(self.publish.publish(old, yesterday_china_iso(), full))
        self.assertFalse(self.srv._sync_yesterday_performance(request=queued)["ok"])
        self.assertTrue(self.collect({"viewed_me": 0, "chatted_by_me": 9},
                                     coverage={"chatted_by_me": "unreadable"})["dashboard_uploaded"])
        self.assertEqual(endpoint.metrics, {**empty, "viewed_me": 0})

    def test_expiry_recovery_does_not_take_over_newer_device(self):
        self._assert_expiry_competition("active")

    def test_expiry_recovery_respects_newer_disconnect(self):
        self._assert_expiry_competition("disconnected")

    def test_expiry_recovery_uses_cas_when_another_device_takes_over(self):
        self._assert_expiry_competition("races_activation")

    def _assert_expiry_competition(self, competitor):
        lease = self.publish.maintain()
        self.now = self.publish.expires_at
        self.assertIsNone(self.publish.maintain())
        endpoint = self.endpoint

        def take_over(state):
            endpoint.request("PUT", "/performance/current-session/state", operation_person=None,
                             body={"expected_revision": lease.revision, "state": state})

        if competitor == "races_activation":
            endpoint.session_id = None  # Natural expiry keeps the revision.

            def race(method, url, **kwargs):
                if method == "PUT":
                    take_over("active")
                return endpoint.request(method, url, **kwargs)

            self.client._request_json = race
        else:
            take_over(competitor)
        self.now += 15
        self.assertIsNone(self.publish.maintain())
        self.assertEqual(endpoint.revision, lease.revision + 1)
        self.assertEqual(endpoint.session_id is None, competitor == "disconnected")
        endpoint.session_id = None
        calls = len(endpoint.calls)
        self.now += 60
        self.assertIsNone(self.publish.maintain())
        self.assertEqual(len(endpoint.calls), calls)

    def test_snapshot_ack_arriving_after_local_expiry_does_not_restore_status(self):
        self.assertTrue(self.collect({"viewed_me": 7})["dashboard_uploaded"])
        empty = dict.fromkeys(_PERFORMANCE_COUNTS)

        def delayed_ack(method, url, **kwargs):
            receipt = self.endpoint.request(method, url, **kwargs)
            if url.endswith("/snapshot"):
                self.now = self.publish.expires_at
            return receipt

        self.client._request_json = delayed_ack
        result = self.collect({"viewed_me": 9})
        self.assertEqual(result["code"], "performance_session_unavailable")
        self.assertEqual(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"], empty)
        self.client._request_json = self.endpoint.request
        self.assertIsNone(self.publish.maintain())
        self.assertEqual(self.endpoint.metrics["viewed_me"], 9)
        self.endpoint.session_id = self.endpoint.metrics = None
        self.now += 15
        self.assertIsNotNone(self.publish.maintain())
        self.assertEqual(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"], empty)
        self.assertTrue(self.collect({"viewed_me": 0})["dashboard_uploaded"])
        self.assertEqual(self.endpoint.metrics, {**empty, "viewed_me": 0})

    def test_failed_heartbeat_during_collection_discards_result_then_reactivates(self):
        self.collect({"viewed_me": 8})
        old = self.publish.start_snapshot(self.counts.observe())
        result = self.boss.collect_daily_performance.return_value
        self.client.ingest_daily_performance.reset_mock()

        def fail_heartbeat(**kwargs):
            self.now = 15
            self.client._request_json = Mock(side_effect=PlatformClientError("offline", retryable=True))
            self.assertIsNone(self.publish.maintain())
            self.client._request_json = self.endpoint.request
            return result

        self.boss.collect_daily_performance = Mock(side_effect=fail_heartbeat)
        for _ in range(2):
            self.assertEqual(self.srv.dispatch("boss.sync_yesterday_performance")["code"],
                             "performance_session_unavailable")
        self.boss.collect_daily_performance.assert_called_once()
        self.client.ingest_daily_performance.assert_not_called()
        self.assertIsNone(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"]["viewed_me"])
        self.assertFalse(self.publish.accepts(old))
        self.now = 30
        fresh = self.publish.maintain()
        self.assertGreater(fresh.revision, old.lease.revision)
        self.assertNotEqual(fresh.session_id, old.lease.session_id)
        self.assertIsNone(self.endpoint.metrics)
        self.assertFalse(self.publish.publish(old, yesterday_china_iso(), dict.fromkeys(_PERFORMANCE_COUNTS, 77)))
        self.assertEqual(self.collect({"viewed_me": 0})["dashboard_result"], "applied")
        self.assertEqual(self.endpoint.metrics["viewed_me"], 0)
        self.assertEqual(self.endpoint.snapshot_seq, 1)
        self.assertEqual(self.client.pending_queue_size, 0)

    def test_unapplied_heartbeat_does_not_extend_or_take_over_another_lease(self):
        old = self.publish.start_snapshot(self.counts.observe())
        queued = self.srv._begin_performance_request()
        self.endpoint.heartbeat_seq = 1
        self.now = 15
        self.assertIsNone(self.publish.maintain())
        self.assertFalse(self.publish.accepts(old))
        self.endpoint.revision += 1
        self.endpoint.session_id = "newer-device"
        self.now = 30
        self.assertIsNone(self.publish.maintain())
        self.assertEqual(self.endpoint.session_id, "newer-device")
        self.assertEqual(sum(method == "PUT" for method, _, _ in self.endpoint.calls), 1)
        self.boss.collect_daily_performance = Mock()
        self.assertFalse(self.srv._sync_yesterday_performance(force=True, request=queued)["ok"])
        self.boss.collect_daily_performance.assert_not_called()

    def test_duplicate_snapshot_receipt_preserves_first_values_and_status(self):
        self.collect({"viewed_me": 1})
        intent = self.publish.start_snapshot(self.counts.observe())
        values = dict.fromkeys(_PERFORMANCE_COUNTS, 1)
        self.assertTrue(self.publish.publish(intent, yesterday_china_iso(), values))
        self.assertFalse(self.publish.publish(intent, yesterday_china_iso(), dict.fromkeys(_PERFORMANCE_COUNTS, 2)))
        self.assertEqual(self.endpoint.metrics, values)
        self.endpoint.snapshot_seq += 1  # Platform already accepted this sequence.
        duplicate = self.collect({"viewed_me": 2})
        self.assertEqual(duplicate["dashboard_result"], "not_applied")
        self.assertFalse(duplicate["dashboard_uploaded"])
        self.assertEqual(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"]["viewed_me"], 1)
        self.assertEqual(self.endpoint.metrics, values)

    def test_malformed_acknowledgement_never_confirms_a_write(self):
        intent = self.publish.start_snapshot(self.counts.observe())
        for receipt in ({}, {"applied": 1}, {"applied": "false"}):
            with self.subTest(receipt=receipt):
                self.client._request_json = Mock(return_value=receipt)
                self.assertEqual(self.publish.publish_result(intent, yesterday_china_iso(),
                                                             dict.fromkeys(_PERFORMANCE_COUNTS)), "unconfirmed")

    def test_same_session_late_snapshot_cannot_overwrite_newer_observation(self):
        origin = self.counts.observe()
        first = self.publish.start_snapshot(origin)
        second = self.publish.start_snapshot(origin)
        self.assertEqual((first.sequence, second.sequence), (1, 2))
        day = yesterday_china_iso()
        latest = dict.fromkeys(_PERFORMANCE_COUNTS)
        latest["viewed_me"] = 0
        self.assertTrue(self.publish.publish(second, day, latest))
        self.assertFalse(self.publish.publish(first, day, dict.fromkeys(_PERFORMANCE_COUNTS, 8)))
        self.assertEqual(self.endpoint.metrics, latest)
        self.assertEqual(self.endpoint.snapshot_seq, 2)

    def test_lost_activation_ack_does_not_rebase_over_another_writer(self):
        def uncertain(method, url, **kwargs):
            result = self.endpoint.request(method, url, **kwargs)
            if method == "PUT":
                raise PlatformClientError("fixture_timeout", retryable=True)
            return result
        self.client._request_json = uncertain
        self.assertIsNone(self.publish.maintain())
        self.endpoint.revision += 1
        self.endpoint.session_id = "newer-device"
        self.client._request_json = self.endpoint.request
        self.now = 16
        self.assertIsNone(self.publish.maintain())
        self.assertEqual(self.endpoint.session_id, "newer-device")
        self.assertEqual(sum(method == "PUT" for method, _, _ in self.endpoint.calls), 1)

    def test_transport_refuses_changed_person_before_selecting_credentials(self):
        person = self.client.operation_person_stamp()
        self.client._user["id"] = 2
        del self.client._request_json
        with self.assertRaisesRegex(PlatformClientError, "operation_person_changed"):
            self.client.current_performance_request(person, "GET", "state")

    def test_history_request_cannot_replace_yesterday_or_start_a_late_collection(self):
        self.collect({"viewed_me": 4})
        older = self.srv._begin_performance_request()
        self.collect({"viewed_me": 9})
        self.boss.collect_daily_performance.reset_mock()
        self.assertFalse(self.srv._sync_yesterday_performance(force=True, request=older)["ok"])
        self.boss.collect_daily_performance.assert_not_called()
        self.srv.dispatch("boss.sync_yesterday_performance", {"stat_date": "2001-02-03", "force": True})
        self.assertEqual(self.srv.dispatch("boss.performance_sync_status")["all_jobs_metrics"]["viewed_me"], 9)
        self.assertEqual(self.endpoint.metrics["viewed_me"], 9)
