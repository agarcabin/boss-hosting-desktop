"""Offline restart and login transitions. Never start the native client."""
from unittest import TestCase
from unittest.mock import Mock, patch

import boss_startup
import startup_uia
import test_planned_boss_restart as fixtures


class LoginHandoffTests(TestCase):
    def setUp(self):
        self.f = fixtures.PlannedRestartTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.s = self.f.server
        self.s._workbench_probe = Mock()
        self.s._tray_metrics = {}
        self.qr = dict(state="login_page", window={"pid": 13, "hwnd": 3},
                       documents=[{"url": "file:///app/index.html#/login"}])
        self.business = fixtures.workbench(13, 4)
        self.launch = self.enterContext(patch.object(boss_startup, "ensure_rendering",
                                                     side_effect=self.f.launch))

    def reader(self):
        reader = startup_uia.Reader(self.s._tray_metrics, self.s.log, self.s._restart_cancelled)
        self.addCleanup(reader.close)
        reader._exchange = Mock()
        return reader

    def test_formal_probe_timeout_refreshes_reader_on_same_identity(self):
        reader = self.reader()
        result = {"result": "ready", "ms": 50}
        reader._exchange.side_effect = [result, TimeoutError(), TimeoutError(), result]
        self.assertEqual(self.s._read_surface((13, 4), "manual_overlay"), "ready")
        reader.identity = (13, 4, 99)
        self.assertEqual(self.s._confirm_surface((13, 4), allow_recovery=False), "ready")
        self.assertEqual([c.args[1] for c in reader._exchange.call_args_list], [1.5, 1.5, 1.5, 4.0])
        for call in reader._exchange.call_args_list[1:]:
            self.assertEqual(call.args[0]["identity"], (13, 4, 99))
        self.assertEqual(reader.metrics["uia_retries"], 2)
        self.assertEqual(reader.metrics["uia_recovered"], 1)
        self.assertNotIn("uia_failed_stage", reader.metrics)
        self.assertEqual(reader.metrics.get("surface_recovered", 0), 0)
        self.launch.assert_not_called()

    def test_stable_read_timeout_supersedes_speculative_success(self):
        reader = self.reader()
        reader._exchange.return_value = {"result": "ready", "ms": 0}
        self.assertEqual(self.s._read_surface((13, 4), "manual_overlay"), "ready")
        reader.identity = (13, 4, 99)

        def timeout(request, budget):
            self.f.advance(budget)
            raise TimeoutError()

        reader._exchange.side_effect = timeout
        with self.assertRaises(startup_uia.ReadTimeout):
            self.s._confirm_surface((13, 4), allow_recovery=True)
        m = reader.metrics
        self.assertEqual((m["checks"], m["last"], m["surface_stage"]), (2, "unknown", "stable"))
        self.assertEqual((m["surface_reason"], m["probe_ms"]), ("reader_timeout", 7000))
        self.assertEqual((m["uia_timeouts"], m["uia_recovered"]), (3, 0))
        self.launch.assert_not_called()

    def test_longer_read_never_bypasses_identity_or_login(self):
        reader = self.reader()
        reader.identity = (13, 4, 99)
        reader._exchange.side_effect = [TimeoutError(), TimeoutError(), {}]
        with self.assertRaises(startup_uia.Unverified):
            self.s._confirm_surface((13, 4), allow_recovery=True)
        reader._exchange.side_effect = [TimeoutError(), TimeoutError(), {"result": "protected", "ms": 1}]
        self.assertEqual(self.s._confirm_surface((13, 4), allow_recovery=True), "failed")
        self.assertEqual(self.s._render_startup_status, "surface_protected")
        self.launch.assert_not_called()

    def test_unbound_overlay_never_uses_extended_budget(self):
        reader = self.reader()
        reader._exchange.side_effect = TimeoutError()
        with self.assertRaises(startup_uia.ReadTimeout):
            self.s._read_surface((13, 4), "manual_overlay")
        self.assertEqual(reader._exchange.call_count, 2)

    def test_login_window_disappears_retry_only_unbound_state(self):
        reader = self.reader()
        reader._exchange.side_effect = [{}, {"result": self.business, "ms": 1}, {}]
        self.assertEqual(reader.read("state"), self.business)
        reader.identity = (13, 4, 99)
        with self.assertRaises(startup_uia.Unverified):
            reader.read("state")
        self.assertEqual(reader._exchange.call_count, 3)

    def test_blank_shell_and_interrupted_read_preserve_manual_open_and_cancel(self):
        s = self.s
        reader = self.reader()
        blank = dict(self.qr, documents=[])
        shell = dict(self.business, document_layers={})
        reader.read = Mock(side_effect=[self.business, blank, startup_uia.Unverified(), shell, blank])
        actions = []

        def tick(seconds):
            self.f.advance(seconds)
            wait = s._restart_wait_status()
            if not wait:
                return
            if not actions and wait["can_open"]:
                actions.append("open")
            elif actions == ["open"] and s._restart_wait.get("handled"):
                actions.append("cancel")
            else:
                return
            self.assertTrue(s._rpc_restart_wait_action({"action": actions[-1], "wait_id": wait["wait_id"]})["ok"])

        s._presence_stop.wait.side_effect = tick
        result = s._rpc_system_self_check({"startup": True, "check_updates": False})
        self.assertEqual(actions, ["open", "cancel"])
        self.assertTrue(result["cancelled"])
        self.assertIsNone(s._restart_wait_status())
        s.boss.self_check.assert_not_called()
        self.launch.assert_called_once()

    def test_cancel_while_waiting_for_worker_reply_is_not_a_probe_failure(self):
        s = self.s
        reader = self.reader()

        def read(stage):
            wait = s._restart_wait_status()
            if wait is None:
                return self.business
            self.assertTrue(s._rpc_restart_wait_action({"action": "cancel", "wait_id": wait["wait_id"]})["ok"])
            raise startup_uia.Unverified()

        reader.read = Mock(side_effect=read)
        result = s._rpc_system_self_check({"startup": True, "check_updates": False})
        self.assertTrue(result["cancelled"])
        self.assertIsNone(s._restart_wait_status())
        s.boss.self_check.assert_not_called()
        self.launch.assert_called_once()

    def test_first_business_surface_after_qr_can_recheck_without_mask_or_restart(self):
        s = self.s
        s._update_self_check_step = Mock()
        s.boss.detect_state.side_effect = [self.qr, self.business, self.business]

        def check(*_):
            self.assertTrue(s._check_mask_blocked)
            return "unknown:link_missing" if s._workbench_probe.call_count == 1 else "ready"

        s._workbench_probe.side_effect = check
        self.assertTrue(s._wait_startup_workbench())
        self.assertEqual(s._tray_metrics["surface_recovered"], 1)
        self.assertFalse(s._check_mask_blocked)
        self.launch.assert_not_called()

    def test_scan_near_deadline_gets_two_stable_business_samples(self):
        s = self.s
        s._update_self_check_step = Mock()
        s.boss.detect_state.side_effect = lambda **_: self.qr if self.f.elapsed < 59.5 else self.business
        s._workbench_probe.return_value = "ready"
        self.assertTrue(s._wait_startup_workbench())
        self.assertEqual(self.f.elapsed, 60.5)
        self.launch.assert_not_called()

    def test_real_login_timeout_never_starts_base_or_cache(self):
        self.s.boss.detect_state.return_value = self.qr
        result = self.s._rpc_system_self_check({"startup": True, "check_updates": False})
        self.assertFalse(result["ok"])
        self.assertIn("登录超时", result["items"][0]["detail"])
        self.s.boss.self_check.assert_not_called()
        self.launch.assert_not_called()

    def test_challenge_on_qr_page_stops_immediately(self):
        self.qr["documents"].append({"url": "https://www.zhipin.com/safe/verify"})
        self.s.boss.detect_state.return_value = self.qr
        self.assertFalse(self.s._wait_startup_workbench())
        self.assertEqual(self.s._render_startup_status, "surface_protected")
        self.assertEqual(self.f.elapsed, 0)
        self.launch.assert_not_called()
