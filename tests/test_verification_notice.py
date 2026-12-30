"""Local-only verification notification tests with a deferred worker and fake transport."""
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import hosting_notices
from hosting_sidecar.server import SidecarServer


VERIFY = "human_verification_required"


class VerificationNoticeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        def connect():
            db = sqlite3.connect(Path(tmp.name) / "prefs.sqlite")
            db.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
            return db

        self.client = Mock(spec=["candidate_name_scope", "hosting_request"])
        self.client.candidate_name_scope.return_value = "owner-a"
        self.client.hosting_request.return_value = {"queued": True}
        self.notices = hosting_notices.HostingNotices(self.client, connect, Mock())
        self.workers = []

        def defer(*, target, args=(), **kwargs):
            return SimpleNamespace(start=lambda: self.workers.append((target, args)))

        clock = Mock()
        clock.time.return_value = 123456
        clock.monotonic.return_value = 200
        self.sleep = clock.sleep
        mocks = patch.multiple(
            hosting_notices, threading=SimpleNamespace(Thread=defer), time=clock,
            socket=SimpleNamespace(gethostname=lambda: "TEST-DESKTOP"),
        )
        mocks.start()
        self.addCleanup(mocks.stop)
        self.notices.track("run", scheduled=False, dry=False, jobs=[{"title": "PRIVATE-JOB"}])
        self.notices.started("run")
        self.server = s = SidecarServer.__new__(SidecarServer)
        s._hosting_notices = self.notices
        s._lock = threading.RLock()
        s._terminating = threading.Event()
        s._exit_cleaned_up = False
        s._active_run_id = s._loop_run_id = "run"
        s._active_loop = None
        s._active_loop_stats = {"candidate": "PRIVATE-STATS"}
        s._published_jobs_meta = {"ok": True, "account_label": "测试账号", "extra": "PRIVATE-META"}
        s._health_alerts = []
        s.emit_event = Mock()
        s.log = Mock()
        self.alert = {"code": VERIFY, "severity": "critical", "run_id": "run",
                      "detail": "PRIVATE-DIALOG", "candidate": "PRIVATE-CANDIDATE"}

    def dispatch(self):
        while self.workers:
            target, args = self.workers.pop(0)
            target(*args)
        return [c.kwargs["body"] for c in self.client.hosting_request.call_args_list]

    def test_one_incident_despite_both_callbacks_and_optional_feed_disabled(self):
        prefs = self.notices.preferences("owner-a", "anomaly", False)
        self.assertFalse(prefs["anomaly_enabled"])
        self.server._notice_fault({"code": "window_lost"}, "run")
        self.server._notice_fault(self.alert, "run")
        self.server.emit_health_alert(self.alert)
        self.dispatch()
        self.server.emit_health_alert(dict(self.alert, reminder=True))
        self.server._notice_fault(self.alert, "run")
        body, = self.dispatch()
        self.assertEqual(set(body), {"event", "event_id", "details"})
        self.assertEqual(body["event"], "verification")
        self.assertRegex(body["event_id"], "^[0-9a-f]{64}$")
        self.assertEqual(body["details"], {
            "observed": 123456, "computer": "TEST-DESKTOP", "boss_account": "测试账号",
        })
        self.client.hosting_request.assert_called_once_with(
            "POST", "/xiaoba/hosting", candidate_owner="owner-a", timeout_seconds=6, body=body,
        )
        self.assertNotIn("PRIVATE", repr(self.client.hosting_request.call_args_list))

    def test_only_live_verification_clear_rearms_immediately(self):
        s = self.server
        s._notice_fault(self.alert, "run")
        self.dispatch()
        s._on_anomaly_cleared({"cleared_code": "window_lost"})
        s._notice_fault(self.alert, "run")
        self.assertEqual(len(self.dispatch()), 1)
        s._on_anomaly_cleared({"cleared_codes": ["window_lost", VERIFY]})
        s._notice_fault(dict(self.alert, reminder=True), "run")
        self.assertEqual(len(self.dispatch()), 1)
        s._notice_fault(self.alert, "run")
        first, second = self.dispatch()
        self.assertNotEqual(first["event_id"], second["event_id"])
        self.assertEqual(first["details"]["observed"], second["details"]["observed"])

    def test_self_check_omits_unconfirmed_account(self):
        self.server._published_jobs_meta = {"ok": False, "account_label": "PRIVATE-STALE"}
        self.server._notice_fault({"code": VERIFY}, None)
        body, = self.dispatch()
        self.assertFalse(body["details"].get("boss_account"))
        self.assertNotIn("PRIVATE", repr(body))

    def test_retry_reuses_event_id_and_stops_on_duplicate(self):
        ids = []

        def attempt(*args, body, **kwargs):
            ids.append(body["event_id"])
            if len(ids) == 1:
                return {"reason": "unreachable"}
            if len(ids) == 2:
                raise TimeoutError()
            return {"reason": "duplicate"}

        self.client.hosting_request.side_effect = attempt
        self.server._notice_fault(self.alert, "run")
        bodies = self.dispatch()
        self.assertEqual(len(bodies), 3)
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(self.sleep.call_args_list, [call(2), call(6)])
        self.notices.log.assert_called_once_with("info", "xiaoba", "人机验证提醒已入队")

    def test_clear_during_retry_cancels_old_incident(self):
        self.client.hosting_request.return_value = {"reason": "unreachable"}
        self.sleep.side_effect = lambda _: self.server._on_anomaly_cleared({"cleared_code": VERIFY})
        self.server._notice_fault(self.alert, "run")
        self.assertEqual(len(self.dispatch()), 1)

    def test_owner_change_during_retry_cancels_old_incident(self):
        self.client.hosting_request.return_value = {"reason": "unreachable"}
        self.sleep.side_effect = lambda _: setattr(self.client.candidate_name_scope, "return_value", "owner-b")
        self.server._notice_fault(self.alert, "run")
        self.assertEqual(len(self.dispatch()), 1)
        self.assertEqual(self.client.hosting_request.call_args.kwargs["candidate_owner"], "owner-a")

    def test_rejected_credentials_do_not_retry(self):
        unauthorized = RuntimeError()
        unauthorized.status_code = 401
        self.client.hosting_request.side_effect = unauthorized
        self.server._notice_fault(self.alert, "run")
        self.assertEqual(len(self.dispatch()), 1)
        self.sleep.assert_not_called()

    def test_clear_before_first_dispatch_drops_obsolete_worker(self):
        self.server._notice_fault(self.alert, "run")
        self.server._on_anomaly_cleared({"cleared_code": VERIFY})
        self.assertEqual(self.dispatch(), [])
        self.server._notice_fault(self.alert, "run")
        self.assertEqual(len(self.dispatch()), 1)

    def test_dry_unknown_logged_out_or_switched_account_is_silent(self):
        self.notices.track("dry", scheduled=True, dry=True)
        self.server._notice_fault(self.alert, "dry")
        self.server._notice_fault(self.alert, "missing")
        self.assertEqual(self.dispatch(), [])
        self.server._notice_fault(self.alert, "run")
        self.client.candidate_name_scope.return_value = ""
        self.server._notice_fault({"code": VERIFY}, None)
        self.assertEqual(self.dispatch(), [])
        self.client.candidate_name_scope.return_value = "owner-b"
        self.server._notice_fault(self.alert, "run")
        self.assertEqual(self.dispatch(), [])

    def test_shutdown_does_not_queue_a_new_notice(self):
        self.server._exit_cleaned_up = True
        self.server._notice_fault(self.alert, "run")
        self.server._notice_fault({"code": VERIFY}, None)
        self.assertEqual(self.dispatch(), [])
