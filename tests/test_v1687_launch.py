"""Process launch invariants. No client, candidate or platform requests."""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import boss_startup
from hosting_sidecar.server import SidecarServer


class RenderLaunchTests(unittest.TestCase):
    def test_backend_always_launches_with_render_args(self):
        with tempfile.TemporaryDirectory() as root:
            exe = Path(root) / "boss-zhipin.exe"
            exe.touch()
            for setting in (None, Mock(return_value=False), Mock(return_value=True),
                            Mock(side_effect=OSError("unavailable"))):
                backend = be.Win32BossBackend()
                if setting is not None:
                    backend.smart_background_enabled = setting
                with patch.object(be.subprocess, "Popen") as spawn:
                    backend.launch_exe(exe)
                    self.assertEqual(spawn.call_args.args[0], [str(exe), *boss_startup.RENDER_ARGS])
                    self.assertEqual(spawn.call_args.kwargs["cwd"], str(exe.parent))
                    if setting is not None:
                        setting.assert_not_called()

    def test_every_switch_required(self):
        switches = boss_startup.RENDER_ARGS
        self.assertTrue(boss_startup.has_render_args(switches))
        for missing in switches:
            self.assertFalse(boss_startup.has_render_args([s for s in switches if s != missing]))

    def setUp(self):
        s = self.server = SidecarServer.__new__(SidecarServer)
        s.boss = Mock(bound_window=SimpleNamespace(hwnd=12, pid=17))
        s._boss_ui_lock = threading.RLock()
        s.log = Mock()
        s.emit_event = Mock()
        self.window = {"hwnd": 12, "pid": 17}

    def test_reuse_reports_actual_missing_flags(self):
        s = self.server
        s.boss.wake_from_tray.return_value = dict(state="workbench_ready", window=self.window,
                                                 launched=False, reused_existing=True)
        s.boss.render_launch_status.return_value = "missing"
        result = s._rpc_system_wake_boss({})
        self.assertEqual(result["render_check"], "missing")
        self.assertIn("完全退出", result["message"])
        s.boss.backend.launch_exe.assert_not_called()

    def test_self_check_rejects_old_window_and_does_not_leak_errors(self):
        s = self.server
        s.boss.render_launch_status.return_value = "ready"
        self.assertEqual(s._check_render_launch(dict(self.window, pid=11), "self_check"), "unknown")
        s.boss.render_launch_status.assert_not_called()
        self.assertEqual(s._check_render_launch(self.window, "self_check"), "ready")
        s.boss.render_launch_status.side_effect = OSError("private")
        self.assertEqual(s._check_render_launch(self.window, "self_check"), "unknown")
        self.assertNotIn("private", str(s.log.call_args))

    def test_ambiguous_probe_is_not_cached(self):
        adapter = be.BossElectronAdapter()
        win = self.server.boss.bound_window
        with patch.object(be, "_process_birth", return_value=9), patch.object(
                boss_startup, "_inspect", side_effect=[("unknown", None), ("ready", (17, 9, None))]) as inspect:
            self.assertEqual(adapter.render_launch_status(win), "unknown")
            self.assertEqual(adapter.render_launch_status(win), "ready")
            self.assertEqual(adapter.render_launch_status(win), "ready")
            self.assertEqual(inspect.call_count, 2)
