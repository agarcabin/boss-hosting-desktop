"""Anonymous startup orchestration checks. Never call the real platform."""
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import platform_client
import startup_cloud
from hosting_sidecar.server import SidecarServer
from hosting_sidecar import protocol


class TestStartupCloudFlow(unittest.TestCase):
    def setUp(self):
        self.s = SidecarServer.__new__(SidecarServer)
        self.s._lock = threading.RLock()
        self.http = Mock()
        self.client = self.s.platform_client = platform_client.PlatformClient(
            in_memory=True, startup_http=self.http)
        self.client._user = {"role": "recruiter", "id": 9}
        self.client._access_token = "fixture"
        self.s._cloud_round = "this"
        self.s._exit_cleaned_up = False
        self.s._terminating = threading.Event()
        self.s._self_check_in_progress = 0
        self.s._cloud_blocked = self.client.reply_session_stamp()
        self.s._self_check_state = {"items": [{"id": "cloud_jobs", "status": "failed"}]}
        self.s._rpc_system_self_check_status = Mock(return_value={"items": []})
        self.s.has_active_loop = Mock(return_value=False)
        self.s._build_job_configs_snapshot = Mock(return_value={"items": [], "total_greet_target": 0})
        self.s.emit_event = Mock()
        self.s.log = Mock()
        self.key = (platform_client._china_today_iso(), "person", "workbench:synthetic")
        self.s._daily_check_key = Mock(return_value=self.key)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s._self_check_timings_path = Path(tmp.name)/"timing.json"

    def run_cloud(self):
        stamp, c, m, t = self.s._start_check_cloud()
        return t.collect(c, m), t

    def test_three_concurrent_requests_and_budget(self):
        barrier = threading.Barrier(3, timeout=1.5)
        def get(req, *, stage, first, budget, context, metrics):
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(first, 4 if stage == 'wordbooks' else 3)
            self.assertLessEqual(budget, 8 if stage == 'wordbooks' else 6)
            self.assertGreater(budget, first)
            barrier.wait()
            metrics.update(attempts=1, recovered=False)
            return io.BytesIO(b'{"items":[]}')
        self.http.open.side_effect = get
        results, t = self.run_cloud()
        self.assertIn("catalog", results)
        self.assertEqual(results['mappings']['source'], "cloud")
        self.assertEqual(len(t.network), 3)
        self.assertEqual(self.http.open.call_count, 3)
        self.assertEqual(t.raw_mappings["items"], [])

    def test_login_transport_policy(self):
        def send(req, **kw):
            self.assertEqual(req.get_method(), "POST")
            self.assertEqual(kw["stage"], "login")
            self.assertEqual(kw["first"], 8.)
            self.assertLessEqual(kw["budget"], 12.)
            self.assertGreater(kw["budget"], 11.)
            kw["metrics"].update(attempts=2, recovered=True)
            raise TimeoutError()
        self.http.open.side_effect = send
        with self.assertRaises(platform_client.PlatformClientError):
            self.client.login("test", "synthetic")
        self.assertEqual(self.http.open.call_count, 1)

    def test_failure_does_not_promote_mapping_and_rejects_start(self):
        def failure(req, **kw):
            if kw['stage'] == 'mappings':
                kw['metrics'].update(retryable=True, error="timeout", attempts=2)
                raise TimeoutError()
            return io.BytesIO(b'{"items":[]}')
        self.http.open.side_effect = failure
        results, t = self.run_cloud()
        self.assertNotIn("mappings", results)
        self.assertTrue(t.transient)
        with self.assertRaises(protocol.ProtocolError):
            self.s._require_confirmed_cloud()

    def test_no_preview_for_auth_denied(self):
        self.client._request_json = Mock(side_effect=platform_client.PlatformClientError(
            "denied", code="forbidden", status_code=403))
        results, t = self.run_cloud()
        self.assertFalse(t.transient)
        self.assertEqual(results, {})

    def test_late_round_does_not_update_live_state(self):
        gate = threading.Event()
        def get(*a, **kw):
            gate.wait(1)
            return {"items":[{"boss_published_title":"synthetic","job_id": 8}]}
        self.client._request_json = get
        _, c, m, t = self.s._start_check_cloud()
        self.s._cloud_round = "new"
        gate.set()
        self.assertNotIn("mappings", t.collect(c, m))
        self.assertNotIn("synthetic", self.client._daily_mappings)

    def test_recovery_clears_block_only_after_matching_response(self):
        self.client._request_json = Mock(return_value={"items":[]})
        with patch("threading.Timer") as timer, patch("startup_cloud_cache.save") as snapshot:
            self.s._schedule_cloud_recovery("this", self.s._cloud_blocked, self.key, True)
            timer.call_args.args[1]()
            snapshot.assert_called_once()
        self.s._require_confirmed_cloud()
        event, payload = self.s.emit_event.call_args.args
        self.assertEqual(event, "event.self_check_progress")
        self.assertEqual(payload["cloud_recovery"]["id"], "this")
        self.assertEqual(self.s._self_check_state['items'][0]['status'], "passed")
        self.assertTrue(self.s._self_check_state['ok'])

    def test_recovery_ignores_identical_account_in_new_session(self):
        with patch("threading.Timer") as timer:
            self.s._schedule_cloud_recovery("this", self.s._cloud_blocked, self.key, True)
            self.client._reply_session_revision += 1
            timer.call_args.args[1]()
        self.s.emit_event.assert_not_called()
        self.http.open.assert_not_called()

    def test_no_secret_in_telemetry(self):
        net = startup_cloud.network_summary(dict(error="unsafe fixture", stage="login",
            request_id="unsafe fixture", headers={"value":"unsafe fixture"}, attempts=1, proxy=True))
        self.assertNotIn("unsafe", json.dumps(net))
        self.assertEqual(net["attempts"], 1)
