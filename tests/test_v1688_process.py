"""Read-only flag checks across the BOSS login/workbench lifetime."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import boss_startup as startup
from adapters import boss_electron as be
from hosting_sidecar.server import SidecarServer


class ProcessRenderingTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(root) / be.BOSS_MAIN_EXE
        self.path.touch()
        self.client = be.ProcessInfo(11, be.BOSS_MAIN_EXE, str(self.path), 1)
        self.child = be.ProcessInfo(12, be.BOSS_MAIN_EXE, str(self.path), 11)
        self.backend = Mock()
        self.backend.list_boss_processes.return_value = [self.child, self.client]
        self.adapter = be.BossElectronAdapter(backend=self.backend)
        self.adapter.find_recoverable_boss_windows = Mock(side_effect=AssertionError("unexpected enumeration"))
        self.login = be.WindowInfo(42, 11, "Chrome_WidgetWin_0", "", False, 627, 921)
        self.work = be.WindowInfo(43, 11, "Chrome_WidgetWin_0", "", False, 2358, 1491)
        self.birth = self.enterContext(patch.object(be, "_process_birth", return_value=71))
        self.session = self.enterContext(patch("boss_install.same_session", return_value=True))
        self.args = self.enterContext(patch.object(startup, "_arguments",
                                      return_value=[str(self.path), *startup.RENDER_ARGS]))
        self.close = self.enterContext(patch.object(startup, "_close_one"))
        self.s = SidecarServer.__new__(SidecarServer)
        self.s.boss = self.adapter
        self.s.log = Mock()

    def test_unbound_tray_client_needs_no_hwnd(self):
        self.assertEqual(self.s._check_render_launch(None, "self_check"), "ready")
        self.args.assert_called_once_with(11)
        self.adapter.find_recoverable_boss_windows.assert_not_called()

    def test_login_and_workbench_share_one_flag_lookup(self):
        self.adapter.bound_window = self.login
        self.assertEqual(self.s._check_render_launch(self.login.to_dict(), "self_check"), "ready")
        self.adapter.bound_window = self.work
        self.assertEqual(self.s._check_render_launch(self.login.to_dict(), "self_check"), "ready")
        self.assertEqual(self.s._check_render_launch(self.work.to_dict(), "self_check"), "ready")
        self.args.assert_called_once_with(11)
        self.adapter.find_recoverable_boss_windows.assert_not_called()

    def test_ready_never_calls_restart_or_window_selection(self):
        self.assertEqual(startup.ensure_rendering(self.adapter, lambda: True, Mock(),
                                                 threading.Event(), Mock()), "ready")
        self.close.assert_not_called()
        self.adapter.find_recoverable_boss_windows.assert_not_called()

    def test_missing_flags_multiple_windows_cannot_authorize_exit(self):
        self.args.return_value = [str(self.path)]
        self.adapter.find_recoverable_boss_windows = Mock(return_value=[self.login, self.work])
        launch, remember = Mock(), Mock()
        self.assertEqual(startup.ensure_rendering(self.adapter, lambda: True, Mock(),
                                                 threading.Event(), launch, remember), "missing")
        self.close.assert_not_called()
        launch.assert_not_called()
        remember.assert_not_called()

    def test_missing_flags_window_changed_before_exit(self):
        self.args.return_value = [str(self.path)]
        self.adapter.find_recoverable_boss_windows = Mock(side_effect=[[self.login], [self.work]])
        self.assertEqual(startup.ensure_rendering(self.adapter, lambda: True, Mock(),
                                                 threading.Event(), Mock()), "changed")
        self.close.assert_not_called()

    def test_two_roots_without_bound_pid_are_ambiguous(self):
        self.backend.list_boss_processes.return_value.append(be.ProcessInfo(18, be.BOSS_MAIN_EXE, str(self.path), 2))
        self.assertEqual(startup._inspect(self.adapter), ("unknown", None))
        self.args.assert_not_called()
        self.assertEqual(self.adapter.render_launch_status(self.work), "ready")
        self.args.assert_called_once_with(11)

    def test_known_renderer_child_cannot_stand_in_for_main(self):
        self.args.return_value.append("--type=renderer")
        self.assertEqual(startup._inspect(self.adapter, pid=12), ("unknown", None))

    def test_other_session_or_unrelated_pid_is_not_queried(self):
        self.session.return_value = False
        for pid in (11, 999, None):
            self.assertEqual(startup._inspect(self.adapter, pid=pid), ("unknown", None))
        self.args.assert_not_called()

    def test_pid_recycled_during_probe(self):
        self.birth.side_effect = [71, 72]
        self.assertEqual(startup._inspect(self.adapter), ("unknown", None))

    def test_pid_reuse_across_window_swap_forces_recheck(self):
        self.assertEqual(self.adapter.render_launch_status(self.login), "ready")
        self.birth.return_value = 81
        self.args.return_value = [str(self.path)]
        self.assertEqual(self.adapter.render_launch_status(self.work), "missing")
        self.assertEqual(self.args.call_count, 2)
