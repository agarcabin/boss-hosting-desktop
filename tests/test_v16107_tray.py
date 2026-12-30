"""No desktop access. Fake native windows and an inert child with anonymous pipes."""
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

import anomaly_monitor as am
import boss_startup
import startup_uia as uia
import test_planned_boss_restart as fixtures


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.m = {}
        self.reader = uia.Reader(self.m, Mock(), lambda: False)
        self.addCleanup(self.reader.close)

    def test_timeout_kills_only_stuck_helper_rebuilds_and_reuses(self):
        popen = subprocess.Popen
        helpers = []

        def spawn(args, **kwargs):
            program = ("import time; time.sleep(30)" if not helpers else
                       'import sys\nfor line in sys.stdin: print(\'{"result":"ready","ms":0}\', flush=True)')
            proc = popen([sys.executable, "-B", "-c", program], **kwargs)
            helpers.append(proc)
            return proc

        with patch.object(uia.subprocess, "Popen", side_effect=spawn):
            self.assertEqual(self.reader.read("surface", pid=1, hwnd=3), "ready")
            self.assertEqual(self.reader.read("surface", pid=1, hwnd=3), "ready")
        self.assertEqual(len(helpers), 2)
        self.assertIsNotNone(helpers[0].poll())
        self.assertIsNone(helpers[1].poll())
        self.assertGreaterEqual(self.m["uia_ms"]["surface"], 1400)
        for k in ("uia_recovered", "uia_retries", "uia_timeouts"):
            self.assertEqual(self.m[k], 1)

    def test_failure_after_retry_is_unverified_never_stale(self):
        self.reader._exchange = Mock(side_effect=TimeoutError)
        with self.assertRaises(uia.Unverified):
            self.reader.read("state")
        self.assertEqual(self.m["uia_failed_stage"], "state")
        self.assertEqual(self.m["uia_recovered"], 0)
        self.assertEqual(self.m["uia_timeouts"], 2)
        self.assertEqual(self.m["uia_retries"], 1)

    def test_safety_collection_uses_read_only_worker_and_preserves_login_review(self):
        adapter = Mock()
        self.reader._exchange = Mock(return_value={"ms": 1, "result": {
            "snapshot": {"boss_state": "login_page", "verification_review_ready": False},
            "timings": {"detect": 13}}})
        timings = {}
        result = am.BossElectronSignalCollector(adapter).collect(
            verification_review=True, startup_timings=timings)
        self.assertTrue(self.reader._exchange.call_args.args[0]["review"])
        self.assertFalse(result.verification_review_ready)
        self.assertEqual(result.boss_state, "login_page")
        self.assertEqual(timings["detect"], 13)
        adapter.detect_state.assert_not_called()

    def test_identity_is_checked_again_after_account_read(self):
        adapter = Mock()
        adapter.find_main_windows.return_value = [Mock(pid=1, hwnd=2)]
        request = dict(stage="account", identity=[1, 2, 3])
        with patch("adapters.boss_electron._process_birth", side_effect=[3, 4]):
            with self.assertRaises(uia.Unverified):
                uia._observe(adapter, request)
        adapter.read_current_native_account_id.assert_called_once_with(daily_check=True)

    def test_watchdog_lock_timeout_never_clears_pending_review(self):
        monitor = am.AnomalyMonitor(collector=Mock())
        monitor._sample_lock = Mock()
        monitor._sample_lock.acquire.return_value = False
        with self.assertRaises(uia.Unverified):
            monitor.clear_if_resolved()
        monitor._sample_lock.acquire.assert_called_once_with(timeout=2)
        self.assertEqual(self.m["uia_failed_stage"], "anomaly_lock")
        monitor.collector.collect.assert_not_called()


class NativeWakeTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PlannedRestartTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        s = self.s = self.fixture.server
        self.identity = (13, 7, self.fixture.path)
        s._workbench_probe = Mock()
        s._update_self_check_step = Mock()
        self.reader = uia.Reader({}, s.log, lambda: False)
        self.addCleanup(self.reader.close)
        self.enterContext(patch.object(boss_startup, "tray_identity", return_value=self.identity))
        self.ensure = self.enterContext(patch.object(boss_startup, "ensure_rendering", return_value="ready"))
        self.visibility = self.enterContext(patch.object(boss_startup, "tray_visibility", side_effect=[
            {"state": "tray_hidden"}, {"state": "native_visible", "hwnd": 2}]))
        self.tray = dict(state="tray_hidden", main_process_count=1, window_unavailable_reason="hidden")

    def test_visible_is_not_ready_until_business_and_safety_probes_pass(self):
        ready = fixtures.workbench(13, 2)
        self.reader.read = Mock(side_effect=[self.tray, ready, ready, "ready"])
        self.assertTrue(self.s._wait_startup_workbench())
        self.assertEqual(self.reader.identity, (13, 2, 7))
        self.assertEqual(self.s._confirmed_workbench, (13, 2))
        self.assertEqual(self.visibility.call_count, 2)
        self.assertTrue(self.reader.metrics["native_sent"])
        self.assertIn("native_ms", self.reader.metrics)
        self.s.boss.detect_state.assert_not_called()

    def test_unverified_after_native_wake_never_restarts(self):
        self.reader.read = Mock(side_effect=[self.tray, uia.Unverified()])
        with self.assertRaises(uia.Unverified):
            self.s._wait_startup_workbench()
        self.ensure.assert_called_once()
        self.assertFalse(self.ensure.call_args.kwargs["tray_stuck"])
        self.assertFalse(self.reader.metrics.get("restart_reason"))
        self.s.boss.detect_state.assert_not_called()

    def test_transient_second_instance_cannot_be_used_as_a_wake_target(self):
        with patch("boss_startup._client_identity", side_effect=[("unknown",None),("present",self.identity)]):
            self.assertEqual(self.native(self.s.boss, self.identity)["state"], "native_pending")
        with patch("boss_startup._client_identity", side_effect=[("unknown",None),("unknown",None)]):
            self.assertEqual(self.native(self.s.boss, self.identity)["state"], "changed")
        self.s.boss.find_main_windows.assert_not_called()

    def test_after_dispatch_wait_for_unique_window_only(self):
        self.visibility.side_effect = [
            {"state": "tray_hidden"}, {"state": "native_pending", "reason": "multiple_roots"},
            {"state": "native_pending", "reason": "window_transition"},
            {"state": "native_visible", "hwnd": 2}]
        ready = fixtures.workbench(13, 2)
        self.reader.read = Mock(side_effect=[self.tray, ready, ready, "ready"])
        with patch.object(self.s, "_send_tray_wake") as wake:
            self.assertTrue(self.s._wait_startup_workbench())
            wake.assert_called_once()
        self.ensure.assert_called_once()
        self.assertEqual(self.reader.metrics["native_waits"], 2)

    def test_ambiguous_wake_expires_without_restart(self):
        self.visibility.side_effect = lambda *a: ({"state": "tray_hidden"} if self.visibility.call_count == 1
            else {"state": "native_pending", "reason": "multiple_roots"})
        self.reader.read = Mock(return_value=self.tray)
        with patch.object(self.s, "_send_tray_wake") as wake:
            self.assertFalse(self.s._wait_startup_workbench())
            wake.assert_called_once()
        self.ensure.assert_called_once()
        self.assertEqual(self.s._render_startup_status, "tray_unverified")
        self.assertFalse(self.reader.metrics.get("restart_reason"))

    def test_native_identity_change_vetoes_detection(self):
        with patch("boss_startup._client_identity", return_value=("changed", None)):
            self.assertEqual(self.native(self.s.boss, self.identity)["state"], "changed")
        self.s.boss.find_main_windows.assert_not_called()

    native = staticmethod(boss_startup.tray_visibility)
