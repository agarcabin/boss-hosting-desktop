"""Restart control uses the real self-check flow and a fake BOSS launcher."""
from unittest import TestCase
from unittest.mock import patch

import boss_startup
import test_planned_boss_restart as fixtures


class RestartWaitTests(TestCase):
    def setUp(self):
        self.fixture = fixtures.PlannedRestartTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.server = self.fixture.server
        self.s = self.server
        self.win = fixtures.workbench(13, 2)
        self.new = fixtures.workbench(18, 4)

    def action(self, action, wait_id=None):
        return self.s._rpc_restart_wait_action({
            "action": action, "wait_id": wait_id or self.s._restart_wait_status()["wait_id"]})

    def run_check(self, launch=None):
        with patch.object(boss_startup, "ensure_rendering", side_effect=launch or self.fixture.launch):
            return self.s._rpc_system_self_check({"startup": True, "check_updates": False})

    def test_rejected_after_check_or_on_wrong_id(self):
        self.assertIsNone(self.s._restart_wait_status())
        self.s._begin_restart_wait()
        self.assertFalse(self.action("cancel", "other")["ok"])
        self.assertFalse(self.action("open")["ok"])
        self.assertFalse(self.action("spawn")["ok"])
        self.assertFalse(self.s._restart_cancelled())
        old = self.s._restart_wait_status()["wait_id"]
        self.s._begin_restart_wait()
        self.assertFalse(self.action("cancel", old)["ok"])

    def test_cancel_exit_does_not_launch_or_retry(self):
        self.s.boss.detect_state.return_value = self.win

        def before_launch(adapter, allowed, inform, stop, relaunch, remember, *, force):
            remember((13, 1, 2, self.fixture.path))
            inform("restarting")
            state = self.s._rpc_system_self_check_status({})["restart_wait"]
            self.assertFalse(state["can_open"])
            self.assertTrue(self.action("cancel")["ok"])
            self.assertTrue(stop.is_set())
            self.assertFalse(allowed())
            self.assertFalse(relaunch(self.fixture.path))
            return "busy"

        result = self.run_check(before_launch)
        self.assertTrue(result["cancelled"])
        self.assertFalse(self.s._render_restarting.is_set())
        self.assertIsNone(self.s._pending_render_exit)
        self.assertIsNone(self.s._restart_wait_status())
        self.s.boss.self_check.assert_not_called()
        self.assertFalse(any(x.args[0] == "event.boss_render_relaunch" for x in self.s.emit_event.call_args_list))

    def test_cancel_after_dispatch_stops_workbench_wait(self):
        self.s.boss.detect_state.side_effect = [self.win, {"state": "not_running"}]
        def tick(seconds):
            self.fixture.advance(seconds)
            if self.s._restart_wait_status():
                self.assertTrue(self.action("cancel")["ok"])
        self.s._presence_stop.wait.side_effect = tick
        self.assertTrue(self.run_check()["cancelled"])
        self.assertFalse(self.s._render_restarting.is_set())
        self.assertIsNone(self.s._restart_wait_status())
        self.s.boss.self_check.assert_not_called()
        self.assertEqual(sum(x.args[0] == "event.boss_render_relaunch" for x in self.s.emit_event.call_args_list), 1)

    def test_manual_open_only_once_reuses_verified_path(self):
        self.s.boss.detect_state.side_effect = [self.win, *([{"state":"not_running"}]*5), self.new, self.new]
        self.s._update_self_check_step = fixtures.Mock()
        def tick(seconds):
            self.fixture.advance(seconds)
            snap = self.s._restart_wait_status()
            if snap and snap["can_open"]:
                self.assertGreaterEqual(snap["elapsed_ms"], 1000)
                self.assertTrue(self.action("open")["ok"])
                self.assertFalse(self.action("open")["ok"])
        self.s._presence_stop.wait.side_effect = tick
        with patch.object(boss_startup, "ensure_rendering", side_effect=self.fixture.launch), \
                patch.object(boss_startup, "_inspect", return_value=("ready", None)):
            self.assertTrue(self.s._wait_startup_workbench())
        launches = [x.args[1] for x in self.s.emit_event.call_args_list if x.args[0] == "event.boss_render_relaunch"]
        self.assertEqual(launches, [{"path":str(self.fixture.path)}]*2)

    def test_login_hides_wait_before_qr(self):
        self.s.boss.detect_state.side_effect = [self.win, {"state":"login_page"}, self.new, self.new]
        def record(key, **kw):
            if "等待 BOSS 登录" in kw["detail"]:
                self.assertIsNone(self.s._restart_wait_status())
                self.login_seen = True
        self.s._update_self_check_step = record
        with patch.object(boss_startup, "ensure_rendering", side_effect=self.fixture.launch), \
                patch.object(boss_startup, "_inspect", return_value=("ready", None)):
            self.assertTrue(self.s._wait_startup_workbench())
        self.assertTrue(self.login_seen)
