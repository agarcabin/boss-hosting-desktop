"""No real platform account, relay or Windows power change is used."""
import threading
import time
import unittest
from unittest.mock import Mock, patch

from hosting_sidecar.server import SidecarServer
from keep_awake import KeepAwake
from platform_client import PlatformClient, PlatformClientError
from electron_auto_reply import extract_dialog_exchange_details


class TestPresence(unittest.TestCase):
    def client(self):
        pc = PlatformClient(in_memory=True)
        pc._user = dict(id=101, username="synthetic", role="recruiter")
        pc._access_token = "stale"
        pc._saved_username, pc._saved_password = "synthetic", "synthetic"
        pc._remember_password = True
        return pc

    def test_expired_renew_and_route_once(self):
        pc = self.client()
        owner = pc.candidate_name_scope()
        event = threading.Event()
        pc.notice_log = lambda r: event.set() if r == "queued" else None
        pc._request_json = Mock(side_effect=[
            PlatformClientError("expired", status_code=401, code="session_expired"),
            {"access_token": "new", "user": pc._user},
            {"queued": True},
        ])
        dialog = {"ok": True, "exchanged_wechat": "demo_contact", "messages": []}
        details = extract_dialog_exchange_details(dialog)
        pc.notify_xiaoba(dialog, details, candidate_owner=owner)
        self.assertTrue(event.wait(2))
        pc.notify_xiaoba(dialog, details, candidate_owner=owner)
        self.assertEqual([c.args[1] for c in pc._request_json.call_args_list],
                         ["/xiaoba/exchange", "/auth/login", "/xiaoba/exchange"])
        self.assertEqual(pc._access_token, "new")

    def test_revocation_and_routing(self):
        pc = self.client()
        owner = pc.candidate_name_scope()
        pc._request_json = Mock(side_effect=PlatformClientError("revoked", status_code=401, code="invalid_session"))
        with self.assertRaises(PlatformClientError):
            pc.hosting_request("GET", "/xiaoba/me", candidate_owner=owner)
        self.assertEqual(pc._request_json.call_count, 1)
        pc._user = dict(id=202, username="another", role="recruiter")
        with self.assertRaises(PlatformClientError):
            pc.hosting_request("GET", "/xiaoba/me", candidate_owner=owner)

    def test_expiry_without_saved_login_queues_for_same_user(self):
        pc = self.client()
        pc._remember_password = False
        pc._request_json = Mock(side_effect=PlatformClientError("expired", status_code=401, code="session_expired"))
        event = threading.Event()
        pc.notice_log = lambda reason: event.set() if reason == "login_required" else None
        pc.notify_xiaoba({}, {"exchanged_wechat": "demo_contact"}, candidate_owner=pc.candidate_name_scope())
        self.assertTrue(event.wait(2))
        self.assertEqual(len(pc._retry_queue), 1)
        self.assertEqual(pc._request_json.call_count, 1)
        pc._retry_queue[0].payload["observed"] = int(time.time()) - 1801
        pc.flush_retry_queue(ignore_backoff=True)
        self.assertEqual(len(pc._retry_queue), 0)
        self.assertEqual(pc._request_json.call_count, 1)

    def test_watch_status(self):
        srv = SidecarServer.__new__(SidecarServer)
        srv._loop_starting = False
        srv._schedule_notice = ""
        srv._schedule_account_key = lambda: "demo"
        srv._has_blocking_anomaly_for_schedule = lambda: False
        srv.schedule_store = Mock()
        srv.schedule_store.evaluate.return_value = dict(armed=True, next_slot={"start_time":"06:00","is_tomorrow":True})
        srv._current_hosting_runtime_state = lambda: ("idle", None)
        self.assertEqual(srv._hosting_snapshot(), (True, dict(state="waiting", next_start="06:00", tomorrow=True)))
        srv.schedule_store.evaluate.return_value = dict(armed=False)
        self.assertFalse(srv._hosting_snapshot()[0])
        srv._current_hosting_runtime_state = lambda: ("running", "reply_only")
        self.assertEqual(srv._hosting_snapshot()[1]["state"], "reply_only")
        srv._has_blocking_anomaly_for_schedule = lambda: True
        self.assertEqual(srv._hosting_snapshot()[1]["state"], "alert")

    def test_power_on_same_thread_and_release(self):
        srv = SidecarServer.__new__(SidecarServer)
        srv.platform_client = Mock()
        srv.platform_client.candidate_name_scope.return_value = ""
        srv._presence_stop = threading.Event()
        events = []
        def snapshots():
            srv._presence_stop.set()
            return True, {}
        srv._hosting_snapshot = snapshots
        power = KeepAwake(lambda flags: events.append((threading.get_ident(), flags)) or 1)
        with patch("hosting_sidecar.server.KeepAwake", return_value=power):
            srv._watch_hosting()
        self.assertEqual([f for _, f in events], [0x80000003, 0x80000000])
        self.assertEqual(events[0][0], events[1][0])


class LockGuardTests(unittest.TestCase):
    def setUp(self):
        from keep_awake import IdleLockGuard
        self.user = Mock()
        self.kernel = Mock()
        self.kernel.GetTickCount.return_value = 45000
        self.user.GetLastInputInfo.side_effect = lambda p: setattr(p._obj, "tick", self.last_input) or 1
        self.last_input = 1000
        self.allowed = Mock(return_value=True)
        self.interactive = Mock(return_value=True)
        self.guard = IdleLockGuard(self.user, self.kernel, self.allowed, self.interactive)
        self.events = []
        def send(n, ptr, size):
            event = ptr._obj
            self.events.append((n, event.kind, event.mouse.flags, event.mouse.dx, event.mouse.dy, event.mouse.data, size))
            return 1
        self.user.SendInput.side_effect = send

    def test_inactive_recent_and_rate_limit(self):
        self.guard.tick(False)
        self.user.GetLastInputInfo.assert_not_called()
        self.last_input = 40000
        self.guard.tick(True)
        self.last_input = 45001
        self.guard.tick(True)
        self.assertFalse(self.events)
        self.last_input = 5000
        self.guard.tick(True)
        self.guard.tick(True)
        self.assertEqual(self.events[0][:6], (1, 0, 1, 0, 0, 0))
        self.assertIn(self.events[0][-1], (28, 40))
        self.assertEqual(len(self.events), 1)
        self.kernel.GetTickCount.return_value = 66000
        self.guard.tick(False)
        self.assertEqual(len(self.events), 1)
        self.guard.tick(True)
        self.assertEqual(len(self.events), 2)

    def test_policy_and_secure_desktop(self):
        self.interactive.return_value = False
        self.guard.tick(True)
        self.allowed.assert_not_called()
        self.interactive.return_value = True
        self.allowed.return_value = False
        self.kernel.GetTickCount.return_value = 70000
        with self.assertRaises(OSError):
            self.guard.tick(True)
        self.assertFalse(self.events)

    def test_presence_lifecycle(self):
        srv = SidecarServer.__new__(SidecarServer)
        srv.platform_client = Mock()
        srv.platform_client.candidate_name_scope.return_value = ""
        srv._presence_stop = Mock()
        srv._prevent_lock = True
        srv._keep_awake = False
        states = ["idle", "starting", "waiting", "greeting_only", "combined", "reply_only",
                  "paused", "alert", "retrying", "idle"]
        srv._presence_stop.is_set.side_effect = [False]*len(states)+[True]
        srv._hosting_snapshot = Mock(side_effect=[(s != "idle", {"state":s}) for s in states])
        with patch("hosting_sidecar.server.IdleLockGuard") as guard, patch("hosting_sidecar.server.KeepAwake") as power:
            srv._watch_hosting()
        self.assertEqual([c.args[0] for c in guard.return_value.tick.call_args_list],
                         [False]*3+[True]*3+[False]*4)
        self.assertFalse(any(c.args[0] for c in power.return_value.set_running.call_args_list))
