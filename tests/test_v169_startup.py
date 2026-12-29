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
        server._lock = threading.RLock()
        server._boss_ui_lock = threading.Lock()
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
        self.adapter.backend.list_boss_processes.side_effect = [[self.process], [self.process], []]
        self.assertEqual(self.check(), "launched")
        self.close.assert_called_once_with(23, 112)
        self.launch.assert_called_once_with(self.exe)
        self.adapter.backend.launch_exe.assert_not_called()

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

    def test_unknown_or_multiple_windows_do_not_restart(self):
        self.adapter.find_recoverable_boss_windows.return_value = [self.win, self.win]
        self.assertEqual(self.check(), "unknown")
        self.adapter.backend.list_boss_processes.return_value = []
        self.assertEqual(self.check(), "absent")
        self.close.assert_not_called()

    def test_refused_quit_never_launches_a_second_copy(self):
        self.close.return_value = False
        with patch("boss_startup.time.monotonic", side_effect=[0, 3]):
            self.assertEqual(self.check(), "exit_pending")
        self.launch.assert_not_called()

    def test_guard_blocks_running_paused_anomaly_and_setting_off(self):
        s = SidecarServer.__new__(SidecarServer)
        s._smart_background_enabled = Mock(return_value=True)
        s._desktop_connections = {object()}
        s._exit_cleaned_up = False
        s._presence_stop = s._terminating = threading.Event()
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
        self.assertFalse(s._can_restart_for_rendering())
