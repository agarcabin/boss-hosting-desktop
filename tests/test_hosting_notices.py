import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
from hosting_notices import HostingNotices


class NoticeTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.client = Mock()
        self.client.candidate_name_scope.return_value = "a"
        self.client.hosting_request.return_value = {"queued": True}
        def connect():
            db = sqlite3.connect(d.name + "/test.db")
            db.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
            return db
        self.n = HostingNotices(self.client, connect, Mock())
        worker = patch("hosting_notices.threading.Thread")
        worker.start()
        self.addCleanup(worker.stop)

    def events(self):
        self.n._drain()
        return [c.kwargs["body"]["event"] for c in self.client.hosting_request.call_args_list]

    def begin(self):
        self.n.preferences("a", "schedule", True)
        self.n.track("1", True, False, window="09:00–11:00", jobs=[
            dict(title="示例岗甲", target=20, remaining=14),
            dict(title="示例岗乙", target=10, remaining=10),
        ], target=24, combined=True)
        self.n.started("1")

    def test_schedule(self):
        self.begin()
        stats = {"sent": 3, "viewed": 7, "skipped": 2, "replied": 4, "detail": "private"}
        self.n.progress("1", active=299, eta=400, stats=stats)
        self.n.progress("1", active=300, eta=None, stats=stats)
        self.assertEqual(self.events(), [])
        for t in (312, 324):
            self.n.progress("1", active=t, eta=420, stats=stats)
        self.assertEqual(self.events(), ["started"])
        data = self.client.hosting_request.call_args.kwargs["body"]["details"]
        self.assertEqual((data["target"], data["jobs"][0]["target"], data["sent"]), (24,20,3))
        self.assertEqual((data["window"], data["eta"], data["active"]), ("09:00–11:00",420,312))
        self.assertNotIn("detail", data)
        self.n.notify("finished","1", stats={"sent":24}, active=880)
        self.n.notify("stopped","1")
        self.assertEqual(self.events(), ["started","finished"])
        self.assertFalse(self.n.preferences("b")["schedule_enabled"])

    def test_manual_stop_before_five_minutes_is_silent_even_after_slow_shutdown(self):
        for reason in ("manual_stop", "schedule_disabled"):
            self.begin()
            self.n.stopping("1", reason, active=299)
            self.n.notify("stopped", "1", active=305)
            self.assertNotIn("1", self.n.runs)
        self.assertEqual(self.events(), [])
        self.begin()
        self.n.stopping("1", "manual_stop", active=300)
        self.n.notify("stopped", "1")
        self.assertEqual(self.events(), ["stopped"])

    def test_early_error_still_notifies(self):
        self.begin()
        self.n.notify("runtime_error", "1", active=42)
        self.n.notify("stopped", "1", active=42, reason="login_expired")
        self.assertEqual(self.events(), ["runtime_error", "stopped"])

    def test_early_finish_and_queued_start(self):
        self.begin()
        self.n.notify("finished","1")
        self.n.progress("1", active=600, eta=30, stats={})
        self.assertEqual(self.events(), ["finished"])
        self.begin()
        self.n.progress("1", active=300, eta=30, stats={})
        self.n.stopping("1", "schedule_window_ended")
        self.n.notify("stopped","1", reason="manual_stop")
        self.assertEqual(self.events(), ["finished", "stopped"])
        self.assertEqual(self.client.hosting_request.call_args.kwargs["body"]["details"]["reason"],
                         "schedule_window_ended")

    def test_manual_dry_and_unstarted_are_silent(self):
        self.n.preferences("a", "schedule", True)
        for run, scheduled, dry in [("1", True, False), ("2", False, False), ("3", True, True)]:
            self.n.track(run, scheduled, dry)
            if run != "1":
                self.n.started(run)
            self.n.progress(run, active=300, eta=30, stats={})
            self.n.notify("stopped",run)
        self.assertEqual(self.events(), [])

    def test_old_server_and_preference_change(self):
        self.begin()
        self.n.progress("1", active=300, eta=42, stats={})
        self.n.preferences("a","schedule",False)
        self.assertEqual(self.events(), [])
        self.n.preferences("a","schedule",True)
        error = RuntimeError()
        error.status_code = 422
        self.client.hosting_request.side_effect = [error, {"queued": True}]
        self.n.notify("finished","1")
        self.n._drain()
        full, legacy = (c.kwargs["body"] for c in self.client.hosting_request.call_args_list)
        self.assertEqual(legacy, {"event":"finished","event_id":full["event_id"]})

    def test_sidecar_uses_loop_eta_and_current_run(self):
        from hosting_sidecar.server import SidecarServer
        from threading import RLock
        self.begin()
        server = SidecarServer.__new__(SidecarServer)
        server._lock = RLock()
        server._active_run_id = server._loop_run_id = "1"
        server._hosting_notices = self.n
        server._active_loop = loop = Mock()
        loop.active_seconds.return_value = 301
        loop.greeting_eta.return_value = 50
        loop.config.target = 24
        server._active_loop_stats = {"sent": 3}
        server._stopping_run_ids = {"1"}
        server._schedule_progress_notice()
        self.assertEqual(self.events(), [])
        server._stopping_run_ids.clear()
        server._schedule_progress_notice()
        loop.greeting_eta.assert_called_once_with(21)
        self.assertEqual(self.events(), ["started"])

    def test_fault_only_default_and_silence(self):
        self.n.track("1", True, False)
        self.n.started("1")
        self.n.notify("runtime_error","1")
        self.n.notify("runtime_error","1")
        self.assertEqual(self.events(), ["runtime_error"])
        self.n.preferences("a","anomaly",False)
        self.n.notify("schedule_error")
        self.assertEqual(self.events(), ["runtime_error"])

    def test_logout_before_dispatch(self):
        self.n.track("1",True,False)
        self.n.notify("verification","1")
        self.client.candidate_name_scope.return_value = "b"
        self.n.notify("runtime_error","1")
        self.assertEqual(self.events(), [])
