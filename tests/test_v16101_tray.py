"""Anonymous Windows startup scenarios. No desktop, UI inputs or network."""
from unittest import TestCase
from unittest.mock import Mock, patch
import boss_startup
import test_planned_boss_restart as fixtures


class TraySelfCheckTests(TestCase):
    def setUp(self):
        self.f = fixtures.PlannedRestartTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.s = s = self.f.server
        self.tray = dict(state="tray_hidden", main_process_count=5, window_unavailable_reason="hidden")
        self.ready = fixtures.workbench(14, 3)
        self.login = dict(state="login_page")
        self.instance = (13, 1, self.f.path)
        self.ident = self.enterContext(patch.object(boss_startup, "tray_identity", return_value=self.instance))
        self.show = self.enterContext(patch.object(boss_startup, "wake_tray_window", return_value=True))
        self.check = self.enterContext(patch.object(boss_startup, "ensure_rendering", side_effect=self.inspect))
        self.enterContext(patch.object(boss_startup, "_inspect", return_value=("ready", self.instance)))
        s._update_self_check_step = Mock()
        self.calls = []
        self.flags = "ready"
        self.started = None
        s.boss.detect_state.side_effect = lambda **_: self.tray if self.started is None else self.ready

    def inspect(self, adapter, allowed, inform, stop, relaunch, remember, *, force, tray_instance=None, tray_stuck=False):
        self.assertTrue(force)
        self.assertTrue(allowed())
        self.assertFalse(stop.is_set())
        self.calls.append((tray_instance, tray_stuck, round(self.f.elapsed, 3)))
        if not tray_stuck and self.flags == "ready":
            return "ready"
        self.started = self.f.elapsed
        remember((13, 1, 2, self.f.path))
        return "launched" if relaunch(self.f.path) else "launch_failed"

    def test_existing_hidden_restored_no_restart(self):
        s=self.s
        s.boss.detect_state.side_effect=lambda **_: self.tray if self.f.elapsed < .8 else self.ready
        self.assertTrue(s._wait_startup_workbench())
        self.show.assert_not_called()
        self.assertEqual(sum(c.args[0]=="event.boss_tray_wake" for c in s.emit_event.call_args_list),1)
        self.assertEqual(self.calls, [(self.instance, False, 0)])
        self.assertLess(self.f.elapsed, 3)
        self.assertFalse(s._render_restarting.is_set())
        self.assertFalse(any(c.args[0]=="event.boss_render_relaunch" for c in s.emit_event.call_args_list))

    def test_stuck_hidden_even_with_flags_restarts_once_after_three_seconds(self):
        self.assertTrue(self.s._wait_startup_workbench())
        self.assertEqual(self.calls, [(self.instance,False,0),(self.instance,True,3)])
        self.show.assert_not_called()
        self.assertEqual(sum(c.args[0]=="event.boss_tray_wake" for c in self.s.emit_event.call_args_list),1)
        self.assertEqual(self.s._render_startup_status,"restarted")

    def test_tray_without_any_hwnd_does_not_spin_or_double_start(self):
        self.tray.update(window_unavailable_reason="main_window_missing")
        self.assertTrue(self.s._wait_startup_workbench())
        self.assertEqual(self.calls,[(self.instance,True,3)])
        self.show.assert_not_called()
        self.s.boss.wake_from_tray.assert_not_called()

    def test_manually_opened_hidden_client_is_restarted_immediately(self):
        self.flags="missing"
        self.assertTrue(self.s._wait_startup_workbench())
        self.assertEqual(self.calls,[(self.instance,False,0)])
        self.show.assert_not_called()

    def test_ambiguous_instance_fails_closed(self):
        self.ident.return_value=None
        self.assertFalse(self.s._wait_startup_workbench())
        self.assertEqual(self.s._render_startup_status,"tray_unverified")
        self.assertFalse(self.calls)
        self.show.assert_not_called()

    def test_headless_test_cannot_force_restart_or_stall(self):
        self.s._desktop_connections.clear()
        self.assertFalse(self.s._wait_startup_workbench())
        self.assertEqual(self.s._render_startup_status,"tray_no_host")
        self.assertEqual(self.f.elapsed,0)
        self.check.assert_not_called()

    def test_busy_user_cannot_be_restarted(self):
        self.s.followup_controller.is_running.return_value=True
        self.assertFalse(self.s._wait_startup_workbench())
        self.assertEqual(self.s._render_startup_status,"busy")
        self.check.assert_not_called()
        self.show.assert_not_called()

    def test_login_appears_during_tray_delay(self):
        self.s.boss.detect_state.side_effect=lambda **_: (self.tray if self.f.elapsed<.6 else
            self.login if self.f.elapsed<15 else self.ready)
        self.assertTrue(self.s._wait_startup_workbench())
        self.assertIsNone(self.started)
        self.assertEqual(self.calls,[(self.instance,False,0)])

    def test_qr_is_not_restarted_after_login(self):
        self.flags="missing"
        self.s.boss.detect_state.side_effect=lambda **_: self.login if self.f.elapsed<11 else self.ready
        self.assertTrue(self.s._wait_startup_workbench())
        self.check.assert_not_called()

    def test_restart_timeout_and_cancellation(self):
        self.flags="missing"
        s=self.s
        s.boss.detect_state.side_effect=lambda **_: self.tray
        seen=[]
        def tick(sec):
            snapshot=s._restart_wait_status()
            if snapshot and snapshot["timed_out"] and not seen:
                seen.append(self.f.elapsed)
                self.assertTrue(snapshot["can_open"])
                self.assertTrue(s._rpc_restart_wait_action(dict(wait_id=snapshot["wait_id"],action="cancel"))["ok"])
            self.f.advance(sec)
        s._presence_stop.wait.side_effect=tick
        result=s._rpc_system_self_check({"startup":False,"check_updates":False})
        self.assertTrue(result["cancelled"])
        self.assertEqual(len(seen),1)
        self.assertGreaterEqual(seen[0],10)
        self.assertLess(seen[0],10.51)
        self.assertIsNone(s._restart_wait_status())
        self.assertFalse(s._render_restarting.is_set())

    def test_retry_does_not_postpone_timeout_and_manual_can_recover(self):
        s=self.s
        self.flags="missing"
        choices=[]
        def state(**kw):
            if self.started is None:return self.tray
            if self.f.elapsed<11.5:return dict(state="not_running")
            return self.login if self.f.elapsed<21 else self.ready
        s.boss.detect_state.side_effect=state
        def tick(sec):
            view=s._restart_wait_status()
            if view and view["timed_out"] and not choices:
                choices.append((view["wait_id"],self.f.elapsed))
                self.assertTrue(s._rpc_restart_wait_action(dict(wait_id=view["wait_id"],action="open"))["ok"])
            if view and choices and view["wait_id"]!=choices[0][0]:
                self.assertFalse(view["timed_out"])
                self.assertFalse(view["can_open"])
            if self.f.elapsed>=12:self.assertIsNone(view)
            self.f.advance(sec)
        s._presence_stop.wait.side_effect=tick
        self.assertTrue(s._wait_startup_workbench())
        self.assertEqual(len(choices),1)
        self.assertLess(choices[0][1],10.51)
        self.assertEqual(sum(c.args[0]=="event.boss_render_relaunch" for c in s.emit_event.call_args_list),3)
        self.assertEqual(len(self.calls),1)

    def test_workbench_ready_before_timeout_dismisses_modal(self):
        self.flags="missing"
        self.s.boss.detect_state.side_effect=lambda **_: self.tray if self.f.elapsed<9 else self.ready
        self.assertTrue(self.s._wait_startup_workbench())
        self.assertIsNone(self.s._restart_wait_status())
        self.assertEqual(len(self.calls),1)

    def test_live_protection_and_manual_pause_override_tray_recovery(self):
        from unittest.mock import patch
        for code in ("human_verification_required", "login_expired", "boss_app_error"):
            with self.subTest(code=code), patch.object(self.s.anomaly_monitor, "active_alert_dict",
                                  return_value={"code":code, "severity":"critical", "requires_manual_resume":True}):
                self.s._render_startup_pending=True
                self.assertFalse(self.s._wait_startup_workbench())
                self.assertEqual(self.s._render_startup_status,"busy")
                self.check.assert_not_called()
                self.show.assert_not_called()

    def test_active_hosting_stops_before_reading_the_tray(self):
        self.s.has_active_loop.return_value=True
        self.assertFalse(self.s._wait_startup_workbench())
        self.assertFalse(self.s.boss.detect_state.called)
        self.show.assert_not_called()
        self.check.assert_not_called()

    def test_newly_arrived_tasks_stop_stuck_tray_recovery(self):
        self.s.followup_controller.is_running.side_effect=lambda:self.f.elapsed>=1.5
        self.assertFalse(self.s._wait_startup_workbench())
        self.assertEqual(self.s._render_startup_status,"busy")
        self.assertIsNone(self.started)
        self.assertLess(self.f.elapsed,3)

    def test_stale_window_lost_can_recover_only_when_idle(self):
        self.s.anomaly_monitor.active_alert_dict=Mock(return_value={
            "code":"window_lost", "severity":"error", "requires_manual_resume":True})
        self.assertFalse(self.s._can_restart_for_rendering())
        self.assertTrue(self.s._wait_startup_workbench())
        self.assertFalse(self.s._can_restart_for_rendering())
        self.assertFalse(self.s._render_restarting.is_set())
        self.assertEqual(self.calls,[(self.instance,False,0),(self.instance,True,3)])

    def test_read_only_self_check_never_forces_exit(self):
        s=self.s
        s.boss.self_check.side_effect=RuntimeError("base_check")
        with self.assertRaisesRegex(RuntimeError,"base_check"):
            s._rpc_system_self_check(dict(startup=False,fetch_jobs=False,allow_job_navigation=False,check_updates=False))
        self.check.assert_not_called()
        self.show.assert_not_called()
        self.assertIsNone(self.started)

    def test_missing_after_manual_open_returns_a_recoverable_failure(self):
        self.flags="missing"
        s=self.s
        s.boss.detect_state.side_effect=lambda **_: self.tray
        opened=[]
        def tick(sec):
            view=s._restart_wait_status()
            if view and view["timed_out"] and not opened:
                opened.append(self.f.elapsed)
                self.assertTrue(s._rpc_restart_wait_action(dict(wait_id=view["wait_id"],action="open"))["ok"])
            self.f.advance(sec)
        s._presence_stop.wait.side_effect=tick
        result=s._rpc_system_self_check({"startup":True,"check_updates":False})
        self.assertEqual(result["items"][0]["action"],"wake_boss")
        self.assertGreaterEqual(self.f.elapsed-opened[0],10)
        self.assertLess(self.f.elapsed-opened[0],11.1)
        self.assertEqual(len(self.calls),1)
        self.assertIsNone(s._restart_wait_status())
