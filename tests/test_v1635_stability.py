
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import anomaly_monitor as am
import platform_client as pc
from error_reporter import ErrorReporter
from hosting_sidecar import protocol
from hosting_sidecar.server import SidecarServer
from electron_greeting_loop import ElectronGreetingLoop


class StabilityTests(unittest.TestCase):
    def client(self):
        c = pc.PlatformClient(in_memory=True)
        c._access_token = "fixture"
        c._user = {"id": 7, "username": "test", "role": "recruiter"}
        c._bind_mapping_owner(c.base_url, c.user, "test")
        c._daily_mappings["A"] = {"job_id": 42}
        return c

    def test_invalid_session_vs_transient_network(self):
        c = self.client()
        c.notice_log = Mock()
        for status in (503, 401):
            error = pc.PlatformClientError("offline", status_code=status, retryable=status == 503)
            with patch.object(c, "_request_json", side_effect=error), self.assertRaises(pc.PlatformClientError):
                c.maintain_session()
            self.assertEqual(c.is_authenticated, status == 503)
        c.notice_log.assert_called_once_with("session_invalid")

    def test_schedule_check_reuses_only_fresh_validation(self):
        c = self.client()
        with patch.object(c, "_request_json", return_value={}) as request:
            c.verify_schedule_session()
            c.verify_schedule_session()
            request.assert_called_once()
            c._reply_session_revision += 1
            c.verify_schedule_session()
            self.assertEqual(request.call_count, 2)

    def test_mapping_and_offline_upload_cannot_cross_accounts(self):
        c = self.client()
        c._enqueue_retry("daily_mappings_batch", {"items": []}, "")
        c._bind_mapping_owner(c.base_url, {"id": 8}, "next")
        c._user = {"id": 8, "username": "next", "role": "recruiter"}
        self.assertFalse(c.daily_mappings_list())
        with patch.object(c, "_request_json", return_value={}) as send:
            self.assertEqual(c.flush_retry_queue()["deferred"], 1)
            send.assert_not_called()
            c._user = {"id": 7, "username": "test", "role": "recruiter"}
            self.assertEqual(c.flush_retry_queue()["succeeded"], 1)
        c.logout(revoke_remote=False)
        self.assertFalse(c.daily_mappings_list())

    def test_stop_timeout_is_not_a_success_and_blocks_restart(self):
        s = SidecarServer.__new__(SidecarServer)
        s._monthly_reading = threading.Event()
        s._terminating = threading.Event()
        s._lock = threading.RLock()
        s._stopping_run_ids = set()
        s._loop_run_id = s._active_run_id = "busy"
        s._loop_thread = Mock()
        s._loop_thread.is_alive.return_value = True
        s._active_loop = Mock()
        s.log = s._open_ledger = Mock()
        with patch("ledger.control"), patch("run_safety.request_stop"):
            with self.assertRaises(protocol.ProtocolError):
                s._stop_active_loop("busy", timeout_seconds=0.1)
        self.assertEqual(s._active_run_id, "busy")
        with self.assertRaises(protocol.ProtocolError):
            s._rpc_run_start({})

    def test_specific_recheck_cannot_clear_missing_evidence(self):
        for kind in ("frame", "selector"):
            collector = Mock()
            snap = am.BossSignalSnapshot(boss_state="workbench_ready")
            collector.collect.return_value = snap
            mon = am.AnomalyMonitor(collector=collector, is_window_lost_check_enabled=lambda: False)
            if kind == "frame":
                mon.report_capture_failure({"reason": "blank_or_flat_frame"})
            else:
                mon.report_selector_mismatch("fixture")
            self.assertFalse(mon.clear_if_resolved()["resolved"])
            self.assertFalse(mon.check_before_resume()["can_resume"])
            self.assertEqual(collector.collect.call_args.kwargs,
                             dict(check_screenshot=kind == "frame", check_selectors=kind == "selector"))
            collector.collect.return_value = am.BossSignalSnapshot(
                boss_state="workbench_ready", screenshot_result={"ok": True}, selector_check_ok=True)
            self.assertTrue(mon.check_before_resume()["can_resume"])

    def test_reports_survive_interruption_and_are_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "reports.json"
            sender = Mock(side_effect=[{"ok": True}, KeyboardInterrupt()])
            r = ErrorReporter(sender=sender, queue_path=path)
            r.owner_getter = lambda: "a"
            for name in ("one", "two", "three"):
                r._enqueue({"title":name}, owner="a")
            with self.assertRaises(KeyboardInterrupt):
                r.flush_queue()
            restored = ErrorReporter(sender=Mock(), queue_path=path)
            self.assertEqual(restored.pending_count, 2)
            restored.owner_getter = lambda: "b"
            restored._enqueue({"title":"mine"}, owner="b")
            self.assertEqual(restored.flush_queue(max_items=1)["succeeded"], 1)
            self.assertEqual(restored.pending_count, 2)

    def test_idle_gate_and_memory_budget(self):
        loop = object.__new__(ElectronGreetingLoop)
        loop._stop_event = threading.Event()
        loop._pause_event = threading.Event()
        now = [0.]
        loop._monotonic = lambda: now[0]
        loop._sleep = lambda step: now.__setitem__(0, now[0]+step)
        loop._pre_action_gate = Mock()
        loop._interruptible_sleep(10)
        calls = loop._pre_action_gate.call_args_list
        self.assertEqual(len(calls), 20)
        self.assertEqual(sum(not c.kwargs.get("passive_read") for c in calls), 2)
        r = object.__new__(pc.PlatformTelemetryReporter)
        r._closed, r._frame_lock = threading.Event(), threading.Lock()
        r._pending_frame_bytes = 48 * 1024 * 1024
        r.client, r._queue, r._on_warning = self.client(), Mock(), Mock()
        self.assertTrue(r._enqueue("candidate", {"record":{"id":7},"capture_frame":(b"data",1,1)}))
        saved = r._queue.put_nowait.call_args.args[0][1]
        self.assertIsNone(saved["capture_frame"])
        self.assertEqual(saved["record"], {"id":7})
