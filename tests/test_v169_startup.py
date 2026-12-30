"""Cold-start regressions, no real BOSS window or network access."""
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from hosting_sidecar.server import SidecarServer


def workbench(hwnd, width=1200, offscreen=False):
    return {
        "state": "workbench_ready", "active_module": "chat",
        "window": {"pid": 17, "hwnd": hwnd, "rect": [0, 0, width, 800]},
        "documents": [{"is_offscreen": False}, {"is_offscreen": offscreen}],
        "document_layers": {"layer1_client_host": {"is_offscreen": offscreen}},
    }


class StartupTests(unittest.TestCase):
    def setUp(self):
        server = self.server = SidecarServer.__new__(SidecarServer)
        server.log = Mock()
        server._monthly_cancel = threading.Event()
        server._lock = threading.RLock()
        server._boss_ui_lock = threading.Lock()
        server._hosting_transition = threading.RLock()
        server.boss = Mock()
        server.emit_event = Mock()
        server._update_self_check_step = Mock()
        server.has_active_loop = Mock(return_value=False)
        server._presence_stop = Mock()
        server._presence_stop.is_set.return_value = False
        self.elapsed = 0.0

        def advance(seconds):
            self.assertFalse(server._boss_ui_lock.locked())
            self.elapsed += seconds

        server._presence_stop.wait.side_effect = advance
        clock = patch("hosting_sidecar.server.time.monotonic", side_effect=lambda: self.elapsed)
        clock.start()
        self.addCleanup(clock.stop)

    def test_startup_timeout_finishes_rpc_without_touching_window_or_retrying(self):
        s = self.server
        s._render_startup_pending = True
        s._render_startup_status = ""
        s._render_restarting = threading.Event()
        s._self_check_in_progress = 0
        s._check_overlay_active = False
        s._smart_background_enabled = lambda: True
        s._can_restart_for_rendering = lambda: True
        s._taskbar = Mock()
        s._resolve_boss_window_rect = Mock(return_value=None)
        s._self_check_timing_stats = s._fetch_jobs_timing_stats = lambda: {"sample_count": 0}
        s.log = Mock()
        s.boss.detect_state.return_value = workbench(1)
        s._update_self_check_step = SidecarServer._update_self_check_step.__get__(s)
        def blocked(*args, force=False):
            self.assertTrue(force)
            args[-1]((17, 222, 1, Path("boss-zhipin.exe")))
            return "exit_pending"
        with patch("boss_startup.ensure_rendering", side_effect=blocked) as close, \
                patch("adapters.boss_electron._process_birth", return_value=222):
            for startup in (True, False, True):
                result = s._rpc_system_self_check(dict(startup=startup, check_updates=False))
                self.assertFalse(result["ok"])
                self.assertNotIn("action", result["items"][0])
                self.assertEqual(s._self_check_in_progress, 0)
                self.assertFalse(s._self_check_state["running"])
                self.assertFalse(s._render_restarting.is_set())
            close.assert_called_once()
        s.boss.detect_state.assert_called_once()
        s.boss.self_check.assert_not_called()
        s.boss.wake_from_tray.assert_not_called()

    def test_forced_exit_pending_stops_workbench_poll_without_double_restart(self):
        s = self.server
        s._render_startup_pending = True
        s._render_startup_status = ""
        s._render_restarting = threading.Event()
        s._smart_background_enabled = lambda: True
        s._can_restart_for_rendering = lambda: True
        s._taskbar = Mock()
        s.log = Mock()
        s.boss.detect_state.return_value = workbench(1)
        def blocked(*args, force=False):
            self.assertTrue(force)
            args[-1]((17, 222, 1, Path("boss-zhipin.exe")))
            return "exit_pending"
        with patch("boss_startup.ensure_rendering", side_effect=blocked):
            self.assertFalse(s._wait_startup_workbench())
        self.assertEqual(s.boss.detect_state.call_count, 1)
        self.assertFalse(s._render_restarting.is_set())
        s._taskbar.release.assert_called_once()
        result = s._render_exit_problem()
        self.assertFalse(result["ok"])
        self.assertNotIn("action", result["items"][0])
        self.assertNotIn("published_jobs", result)
        self.assertFalse(s._recover_render_exit("stale"))

    def test_recovery_needs_matching_confirmation_and_is_consumed(self):
        s = self.server
        s._render_restarting = threading.Event()
        s._hosting_transition = threading.RLock()
        s._pending_render_exit = ((12, 45, 67, Path("boss-zhipin.exe")), "once")
        s._can_restart_for_rendering = Mock(return_value=False)
        s.log = Mock()
        with patch("boss_startup.recover_rendering", return_value="exit_denied") as recover:
            self.assertFalse(s._recover_render_exit("other"))
            self.assertFalse(s._recover_render_exit("once"))
            recover.assert_not_called()
            s._can_restart_for_rendering.return_value = True
            self.assertFalse(s._recover_render_exit("once"))
            self.assertFalse(s._recover_render_exit("once"))
            recover.assert_called_once()
            self.assertNotIn("action", s._render_exit_problem()["items"][0])
        self.assertFalse(s._render_restarting.is_set())

    def test_pending_exit_prevents_health_probing_frozen_window(self):
        from types import SimpleNamespace
        s = self.server
        s._pending_render_exit = (object(), "")
        s.boss.backend.list_boss_processes.return_value = [SimpleNamespace(exe="boss-zhipin.exe")]
        s._started_at = 0
        s._active_run_id = None
        s.anomaly_monitor = s.error_reporter = Mock()
        s._health_alerts = []
        self.assertTrue(s._rpc_system_health({})["boss_running"])
        s.boss.detect_state.assert_not_called()

    def test_restart_before_workbench_ready_and_verify_once(self):
        s = self.server
        s._render_startup_pending = True
        s._render_startup_status = ""
        s._render_restarting = threading.Event()
        s._smart_background_enabled = lambda: True
        s._can_restart_for_rendering = lambda: True
        s.log = Mock()
        s.boss.detect_state.side_effect = [workbench(1), {"state": "not_running"},
                                             workbench(2), workbench(2)]
        with patch("boss_startup.ensure_rendering", return_value="launched") as start, \
                patch("boss_startup._inspect", return_value=("ready", None)) as verify:
            self.assertTrue(s._wait_startup_workbench())
            start.assert_called_once()
            verify.assert_called_once()
        self.assertFalse(s._render_restarting.is_set())
        self.assertEqual(s._render_startup_status, "restarted")
        s.emit_event.assert_called_once_with("event.boss_workbench_ready", {"pid": 17, "hwnd": 2})

    def prepare_relaunch(self):
        s = self.server
        s._render_startup_status = "launched"
        s._render_restarting = threading.Event()
        s._render_restarting.set()
        s._pending_render_exit = None
        s._hosting_transition = threading.RLock()
        s._can_restart_for_rendering = Mock(return_value=True)
        s.boss.backend.list_boss_processes.return_value = []
        s.log = Mock()
        s._request_render_launch(Path("boss-zhipin.exe"))
        return s

    def test_daemon_only_after_restart_retries_with_flags_once_then_gives_open_action(self):
        s = self.prepare_relaunch()
        s.boss.detect_state.return_value = dict(state="tray_hidden", main_process_count=0, daemon_process_count=1)
        self.assertFalse(s._wait_startup_workbench())
        self.assertEqual(self.elapsed, 10)
        self.assertEqual(s.emit_event.call_args_list, [
            call("event.boss_render_relaunch", {"path": "boss-zhipin.exe"}),
            call("event.boss_render_relaunch", {"path": "boss-zhipin.exe"})])
        self.assertEqual(s._render_exit_problem()["items"][0]["action"], "wake_boss")
        s.boss.wake_from_tray.assert_not_called()

    def test_quick_exit_and_unverified_retry(self):
        s = self.prepare_relaunch()
        s.boss.detect_state.side_effect = [
            dict(state="tray_hidden", main_process_count=1),
            *([dict(state="not_running")] * 13), workbench(2), workbench(2)]
        with patch("boss_startup._inspect", return_value=("missing", None)):
            self.assertTrue(s._wait_startup_workbench())
        self.assertEqual(s._render_startup_status, "unverified")
        self.assertEqual(s.emit_event.call_count, 3)
        self.assertFalse(s._render_restarting.is_set())

    def test_hidden_process_times_out_without_launching_again(self):
        s = self.prepare_relaunch()
        s.boss.detect_state.return_value = dict(state="tray_hidden", main_process_count=7,
                                                window_unavailable_reason="hidden")
        self.assertFalse(s._wait_startup_workbench())
        self.assertEqual(self.elapsed, 10)
        self.assertEqual(s._render_startup_status, "window_missing")
        s.emit_event.assert_called_once()
        s.boss.wake_from_tray.assert_not_called()
        self.assertEqual(s._render_exit_problem()["items"][0]["action"], "wake_boss")

    def test_late_window_uses_existing_process(self):
        s = self.prepare_relaunch()
        s.boss.detect_state.side_effect = [
            *([dict(state="tray_hidden", main_process_count=7, window_unavailable_reason="minimized")] * 16),
            workbench(3), workbench(3)]
        with patch("boss_startup._inspect", return_value=("ready", None)):
            self.assertTrue(s._wait_startup_workbench())
        self.assertEqual(s._render_startup_status, "restarted")
        self.assertEqual(s.emit_event.call_count, 2)
        s.boss.wake_from_tray.assert_not_called()

    def test_render_retry_fails_closed_on_survivor_query_error_and_hosting(self):
        from types import SimpleNamespace
        s = self.prepare_relaunch()
        s.boss.backend.list_boss_processes.return_value = [SimpleNamespace(exe="boss-zhipin.exe", pid=12)]
        with patch("boss_install.same_session", return_value=True):
            self.assertFalse(s._retry_render_launch())
        s.boss.backend.list_boss_processes.side_effect = OSError()
        self.assertFalse(s._retry_render_launch())
        s._can_restart_for_rendering.return_value = False
        s.boss.backend.list_boss_processes.side_effect = None
        s.boss.backend.list_boss_processes.return_value = []
        self.assertFalse(s._retry_render_launch())
        s.emit_event.assert_called_once()

    def test_waits_for_visible_workbench_and_stable_bounds(self):
        s = self.server
        s.boss.detect_state.side_effect = [
            {"state": "not_running"}, {"state": "login_page"},
            OSError("login window destroyed"), workbench(25, offscreen=True),
            workbench(26), workbench(27), workbench(27, 1920), workbench(27, 1920),
        ]
        self.assertTrue(s._wait_startup_workbench())
        self.assertEqual(s.boss.detect_state.call_count, 8)
        self.assertEqual(s.emit_event.call_args_list, [
            call("event.boss_workbench_ready", {"pid": 17, "hwnd": 26}),
            call("event.boss_workbench_ready", {"pid": 17, "hwnd": 27}),
        ])

    def test_electron_adapter_rebinds_and_waits_past_empty_shell(self):
        from tests.test_boss_electron_adapter import _FakeBackend, _FakeClock, be

        s = self.server
        backend, clock = _FakeBackend(), _FakeClock()
        backend.processes = [be.ProcessInfo(pid=100, exe="boss-zhipin.exe")]
        backend.windows = [
            be.WindowInfo(hwnd=1, pid=100, class_name="Chrome_WidgetWin_0", title="BOSS直聘",
                          is_visible=True, width=627, height=921),
            be.WindowInfo(hwnd=2, pid=100, class_name="Chrome_WidgetWin_0", title="BOSS直聘",
                          is_visible=False, width=1600, height=900),
        ]
        backend.docs_by_hwnd[1] = [be.DocumentInfo(runtime_id=(1,), source_hwnd=1,
                                                   url="file:///boss/index.html#/login")]
        backend.docs_by_hwnd[2] = [be.DocumentInfo(runtime_id=(2,), source_hwnd=2,
                                                   url="file:///boss/index.html#/main/webview")]
        s.boss = be.BossElectronAdapter(backend=backend, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)

        def advance(seconds):
            self.elapsed += seconds
            if self.elapsed >= 1:
                backend.windows[0].is_visible = False
                backend.windows[1].is_visible = True
            if self.elapsed >= 4 and len(backend.docs_by_hwnd[2]) == 1:
                backend.docs_by_hwnd[2].append(be.DocumentInfo(
                    runtime_id=(3,), source_hwnd=2, url="https://www.zhipin.com/web/chat/recommend",
                ))

        s._presence_stop.wait.side_effect = advance
        self.assertTrue(s._wait_startup_workbench())
        self.assertEqual(self.elapsed, 5)
        s.emit_event.assert_called_once_with("event.boss_workbench_ready", {"pid": 100, "hwnd": 2})

    def test_login_timeout_leaves_qr_uncovered(self):
        s = self.server
        s.boss.detect_state.return_value = {"state": "login_page"}
        self.assertFalse(s._wait_startup_workbench())
        self.assertEqual(self.elapsed, 60)
        s.emit_event.assert_not_called()
        s.boss.wake_from_tray.assert_not_called()

    def test_missing_client_grace_and_active_run_abort(self):
        s = self.server
        s.boss.detect_state.return_value = {"state": "not_running"}
        self.assertFalse(s._wait_startup_workbench())
        self.assertEqual(self.elapsed, 4)
        s.has_active_loop.return_value = True
        s.boss.detect_state.reset_mock()
        self.assertFalse(s._wait_startup_workbench())
        s.boss.detect_state.assert_not_called()

    def test_minimized_window_stays_minimized(self):
        s = self.server
        s.boss.detect_state.return_value = {"state": "tray_hidden", "window_unavailable_reason": "minimized"}
        self.assertFalse(s._wait_startup_workbench())
        s.boss.wake_from_tray.assert_not_called()

    def test_job_eta_ignores_stale_history_and_tracks_slow_machines(self):
        stats = self.server._compute_fetch_jobs_timing_stats
        recent = [30000, 40000, 50000, 60000, 70000]
        estimate = stats(recent)["recommended_duration_ms"]
        self.assertEqual(estimate, 56667)
        self.assertEqual(stats([1000] * 12 + recent)["recommended_duration_ms"], estimate)
        self.assertLess(stats(recent[::-1])["recommended_duration_ms"], estimate)
        self.assertEqual(stats([30000] * 4 + [240000])["recommended_duration_ms"], 38000)

    def test_full_timings_replace_fetch_fallback_and_limit_outliers(self):
        s = self.server
        with tempfile.TemporaryDirectory() as tmp:
            s._self_check_timings_path = Path(tmp) / "checks.json"
            s._fetch_jobs_durations_ms = [900, 23891, 26625, 30687]
            s._self_check_durations_ms = []
            self.assertEqual(s._self_check_timing_stats()["recommended_duration_ms"], 33200)
            for ms in [500, 30000, 30000, 30000, 30000, 240000]:
                s._record_self_check_timing(ms)
            s._fetch_jobs_durations_ms = [2000]
            stats = s._self_check_timing_stats()
            self.assertEqual(stats["source"], "recent_self_checks")
            self.assertEqual(stats["sample_count"], 5)
            self.assertEqual(stats["recommended_duration_ms"], 38000)
            self.assertEqual(s._load_timings(s._self_check_timings_path), [30000] * 4 + [240000])


class RenderStartupTests(unittest.TestCase):
    def setUp(self):
        import boss_startup
        from types import SimpleNamespace
        self.bs = boss_startup
        self.adapter = Mock()
        self.stop = threading.Event()
        self.launch = Mock(return_value=1)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.exe = Path(temp.name) / "boss-zhipin.exe"
        self.exe.touch()
        self.process = SimpleNamespace(pid=23, exe=self.exe.name, path=str(self.exe))
        self.win = SimpleNamespace(pid=23, hwnd=99)
        self.adapter.backend.list_boss_processes.return_value = [self.process]
        self.adapter.find_recoverable_boss_windows.return_value = [self.win]
        for name, attr, value in [
                ("boss_startup._arguments", "args", [str(self.exe)]),
                ("adapters.boss_electron._process_birth", "birth", 112),
                ("boss_startup._close_one", "close", True),
                ("boss_install.same_session", "same", True)]:
            p = patch(name, return_value=value)
            setattr(self, attr, p.start())
            self.addCleanup(p.stop)

    def check(self, allow=True):
        return self.bs.ensure_rendering(self.adapter, lambda: allow, Mock(), self.stop, self.launch)

    def test_partial_args_restart_and_wait_for_old_process(self):
        self.args.return_value += list(self.bs.RENDER_ARGS[:2])
        self.adapter.backend.list_boss_processes.side_effect = [[self.process], [self.process], [self.process], [], []]
        self.assertEqual(self.check(), "launched")
        self.close.assert_called_once_with(23, 112)
        self.launch.assert_called_once_with(self.exe)
        self.adapter.backend.launch_exe.assert_not_called()

    def test_wait_survives_child_exit_race_and_requires_two_clean_scans(self):
        scan = self.adapter.backend.list_boss_processes
        scan.side_effect = [[self.process], [], [self.process], [], []]
        self.same.side_effect = [OSError("child disappeared"), True]
        with patch.object(self.stop, "wait"):
            result = self.bs._wait_for_exit(self.adapter, self.stop, self.exe, self.launch, 5)
        self.assertEqual(result, "launched")
        self.assertEqual(scan.call_count, 5)
        self.launch.assert_called_once_with(self.exe)

    def test_persistent_scan_error_does_not_allow_restart(self):
        self.adapter.backend.list_boss_processes.side_effect = OSError()
        with patch("boss_startup.time.monotonic", side_effect=[0, 6]):
            result = self.bs._wait_for_exit(self.adapter, self.stop, self.exe, self.launch, 5)
        self.assertEqual(result, "exit_pending")
        self.launch.assert_not_called()

    def test_self_check_forces_only_verified_missing_flags_once(self):
        scan = self.adapter.backend.list_boss_processes
        scan.side_effect = [[self.process]] * 4 + [[], []]
        remember = Mock()
        with patch.object(self.bs, "_force_one", return_value=True) as force, patch.object(self.stop, "wait"):
            result = self.bs.ensure_rendering(self.adapter, lambda: True, Mock(), self.stop,
                                              self.launch, remember, force=True)
        self.assertEqual(result, "launched")
        self.close.assert_not_called()
        target = (23, 112, 99, self.exe)
        remember.assert_called_once_with(target)
        self.assertEqual(force.call_args.args, (target,))
        self.assertEqual(force.call_count, 1)
        self.launch.assert_called_once_with(self.exe)

    def test_force_skips_ready_and_refuses_uncertain_targets(self):
        with patch.object(self.bs, "_force_one") as force:
            def check():
                return self.bs.ensure_rendering(self.adapter, lambda: True, Mock(), self.stop,
                                                self.launch, force=True)
            self.args.return_value = [str(self.exe), *self.bs.RENDER_ARGS]
            self.assertEqual(check(), "ready")
            self.args.return_value = [str(self.exe)]
            self.adapter.find_recoverable_boss_windows.return_value = [self.win, self.win]
            self.assertEqual(check(), "missing")
            self.adapter.find_recoverable_boss_windows.return_value = [self.win]
            with patch.object(self.bs, "_paired_daemon", side_effect=OSError()):
                self.assertEqual(check(), "daemon_unverified")
            force.assert_not_called()
            self.launch.assert_not_called()

    def test_already_enabled_does_not_restart(self):
        self.args.return_value += ["--disable-features=A,CalculateNativeWinOcclusion,B", *self.bs.RENDER_ARGS[1:]]
        self.assertEqual(self.check(), "ready")
        self.close.assert_not_called()
        self.launch.assert_not_called()

    def test_busy_pid_changed_and_child_are_not_closed(self):
        self.assertEqual(self.check(False), "busy")
        self.args.return_value.append("--type=renderer")
        self.assertEqual(self.check(), "unknown")
        self.args.return_value.pop()
        self.birth.side_effect = [23, 23, 24]
        self.assertEqual(self.check(), "changed")
        self.close.assert_not_called()
        self.launch.assert_not_called()

    def test_missing_flags_multiple_windows_do_not_restart(self):
        self.adapter.find_recoverable_boss_windows.return_value = [self.win, self.win]
        self.assertEqual(self.check(), "missing")
        self.adapter.backend.list_boss_processes.return_value = []
        self.assertEqual(self.check(), "absent")
        self.close.assert_not_called()

    def test_refused_quit_never_launches_a_second_copy(self):
        self.close.return_value = False
        with patch("boss_startup.time.monotonic", side_effect=[0, 3]):
            self.assertEqual(self.check(), "exit_pending")
        self.launch.assert_not_called()

    def test_confirmed_restart_refuses_changed_process_and_relaunch_over_survivor(self):
        target = (23, 112, 99, self.exe)
        def recover():
            return self.bs.recover_rendering(self.adapter, target, lambda: True, self.stop, self.launch)
        with patch.object(self.bs, "_force_one") as force:
            self.birth.return_value = 113
            self.assertEqual(recover(), "changed")
            force.assert_not_called()
            self.birth.return_value = 112
            force.return_value = False
            self.assertEqual(recover(), "exit_denied")
            force.return_value = True
            with patch("boss_startup.time.monotonic", side_effect=[0, 6]):
                self.assertEqual(recover(), "exit_pending")
            self.launch.assert_not_called()
            self.adapter.backend.list_boss_processes.return_value = []
            self.assertEqual(recover(), "launched")
            self.launch.assert_called_once_with(self.exe)

    def test_guard_blocks_running_paused_anomaly_regardless_of_display_mode(self):
        s = SidecarServer.__new__(SidecarServer)
        s._smart_background_enabled = Mock(return_value=True)
        s._desktop_connections = {object()}
        s._exit_cleaned_up = False
        s._presence_stop = s._terminating = threading.Event()
        s._render_restarting = threading.Event()
        s._active_run_id = None
        s._reply_only_hosting_active = False
        s.auto_reply_controller = Mock()
        s.followup_controller = Mock()
        guards = [Mock(return_value=False) for _ in range(4)]
        (s.has_active_loop, s.auto_reply_controller.is_standalone_active_or_stopping,
         s.followup_controller.is_running, s._has_blocking_anomaly_for_schedule) = guards
        self.assertTrue(s._can_restart_for_rendering())
        for flag in guards:
            flag.return_value = True
            self.assertFalse(s._can_restart_for_rendering())
            flag.return_value = False
        s._active_run_id = "paused"
        self.assertFalse(s._can_restart_for_rendering())
        s._active_run_id = None
        s._smart_background_enabled.return_value = False
        self.assertTrue(s._can_restart_for_rendering())
