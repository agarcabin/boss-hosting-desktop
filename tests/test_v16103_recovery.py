"""Recovery of a visible but parked BOSS renderer. No native process actions."""
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import boss_startup as startup
from adapters import boss_electron as be


class StaleWindowTests(unittest.TestCase):
    def setUp(self):
        self.exe = Path(self.enterContext(tempfile.TemporaryDirectory())) / be.BOSS_MAIN_EXE
        self.exe.touch()
        self.daemon = self.exe.parent / "resources" / "cell" / "daemon" / be.BOSS_DAEMON_EXE
        self.roots = [be.ProcessInfo(10, be.BOSS_MAIN_EXE, str(self.exe), 1),
                      be.ProcessInfo(11, be.BOSS_MAIN_EXE, str(self.exe), 10),
                      be.ProcessInfo(20, be.BOSS_DAEMON_EXE, str(self.daemon), 3)]
        self.births = {10: 50, 11: 51, 20: 60}
        self.enterContext(patch.object(be, "_process_birth", side_effect=self.births.get))
        self.enterContext(patch("boss_install.same_session", return_value=True))
        self.argv = [str(self.exe), *startup.RENDER_ARGS]
        self.daemon_argv = [str(self.daemon), "10", str(self.exe)]
        self.enterContext(patch.object(startup, "_arguments", side_effect=lambda pid, daemon=False:
                                       self.daemon_argv if daemon else self.argv))
        self.client = be.WindowInfo(67, 10, "Chrome_WidgetWin_1", "BOSS直聘", True, 1400, 900)
        self.popup = be.WindowInfo(68, 10, "Dialog", "安全验证", True, 150, 100)
        self.document = be.DocumentInfo((1,), "https://www.zhipin.com/web/client/index", 67)
        self.adapter = Mock()
        self.adapter.backend.list_boss_processes.side_effect = lambda **kw: list(self.roots)
        self.adapter.backend.list_top_windows.return_value = [self.client]
        self.adapter.find_recoverable_boss_windows.return_value = [self.client]
        self.adapter.discover_documents.return_value = [self.document]
        self.stop = threading.Event()
        self.enterContext(patch.object(self.stop, "wait"))
        self.allowed = Mock(return_value=True)
        self.inform, self.remember, self.relaunch = Mock(), Mock(), Mock(return_value=True)
        self.probe = Mock(return_value="stale")
        self.enterContext(patch.dict(sys.modules, {"workbench_probe": SimpleNamespace(probe=self.probe)}))
        self.terminated = []
        self.force = self.enterContext(patch.object(startup, "_force_one", side_effect=self.force_checked))
        self.enterContext(patch.object(startup, "_close_one", side_effect=AssertionError))
        self.instance = startup.tray_identity(self.adapter)
        self.target = (10, 50, 67, self.exe)

    def force_checked(self, target, *, daemon, allowed):
        if not allowed():
            return False
        self.terminated.append((target, daemon))
        self.roots.clear()
        return True

    def check(self, **overrides):
        options = dict(force=True, tray_stuck=True, tray_instance=self.instance, stale_window=(10, 67))
        return startup.ensure_rendering(self.adapter, self.allowed, self.inform, self.stop, self.relaunch,
                                        self.remember, **{**options, **overrides})

    def assert_preserved(self):
        self.assertEqual(self.terminated, [])
        self.relaunch.assert_not_called()

    def test_restarts_only_bound_parked_instance_with_confirmed_render_flags(self):
        self.assertEqual(self.check(), "launched")
        self.probe.assert_called_once_with(10, 67)
        self.remember.assert_called_once_with(self.target)
        self.assertEqual(self.terminated, [(self.target, (20, 60, self.daemon))])
        self.relaunch.assert_called_once_with(self.exe)

    def test_untrusted_or_incomplete_context_never_enables_visible_exit(self):
        for override in [dict(force=False), dict(tray_instance=None), dict(tray_stuck=False),
                         dict(stale_window=(10, 72)), dict(stale_window=None), dict(stale_window=(11, 67))]:
            self.assertEqual(self.check(**override), "changed")
        self.assertEqual(startup.recover_rendering(self.adapter, self.target, self.allowed, self.stop,
                                                   self.relaunch, stale_window=(10, 67)), "changed")
        self.remember.assert_not_called()
        self.force.assert_not_called()
        self.assert_preserved()

    def test_login_challenge_or_absent_documents_veto(self):
        for url in ("https://www.zhipin.com/web/user/login", "file:///app.html#/login",
                    "https://www.zhipin.com/web/user/safe/verify", "https://www.zhipin.com/captcha"):
            guard = be.DocumentInfo((2,), url, 67, is_offscreen=True)
            self.adapter.discover_documents.return_value = [self.document, guard]
            self.assertEqual(self.check(), "changed")
        self.adapter.discover_documents.return_value = []
        self.assertEqual(self.check(), "changed")
        self.adapter.discover_documents.side_effect = OSError("unstable")
        self.assertEqual(self.check(), "changed")
        self.force.assert_not_called()
        self.assert_preserved()

    def test_bare_shell_or_unrelated_web_document_is_not_a_signed_in_workbench(self):
        shell = be.DocumentInfo((3,), "file:///app.html#/workbench", 67)
        web = be.DocumentInfo((4,), "https://www.zhipin.com/help", 67)
        self.document.is_offscreen = True
        for docs in ([shell], [shell, web], [shell, self.document]):
            self.adapter.discover_documents.return_value = docs
            self.assertEqual(self.check(), "changed")
        self.force.assert_not_called()
        self.assert_preserved()

    def test_late_auth_change_with_same_handle_vetoes_pinned_exit(self):
        def challenge(*args):
            self.document.name = "安全验证"
            return "stale"
        self.probe.side_effect = challenge
        self.assertEqual(self.check(), "changed")
        self.probe.assert_called_once()
        self.assert_preserved()

    def test_probe_must_confirm_stall_even_after_handles_are_pinned(self):
        for status in ("unknown", "ready", "protected"):
            self.probe.return_value = status
            self.assertEqual(self.check(), "changed")
        self.probe.side_effect = TimeoutError
        self.assertEqual(self.check(), "changed")
        self.assert_preserved()

    def test_new_popup_or_replacement_window_veto(self):
        self.adapter.backend.list_top_windows.side_effect = [[self.client], [self.client], [self.client, self.popup]]
        self.assertEqual(self.check(), "changed")
        self.adapter.find_recoverable_boss_windows.return_value = [self.popup]
        self.assertEqual(self.check(), "changed")
        self.assert_preserved()

    def test_replaced_process_ambiguous_session_or_renderer_command_line(self):
        self.births[10] += 1
        self.assertEqual(self.check(), "changed")
        self.births[10] -= 1
        self.argv.append("--type=renderer")
        self.assertEqual(self.check(), "changed")
        self.argv.pop()
        self.roots.append(be.ProcessInfo(30, be.BOSS_MAIN_EXE, str(self.exe), 2))
        self.assertEqual(self.check(), "changed")
        self.force.assert_not_called()
        self.assert_preserved()

    def test_bad_daemon_owner_or_new_task_never_terminates(self):
        self.daemon_argv[1] = "11"
        self.assertEqual(self.check(), "daemon_unverified")
        self.daemon_argv[1] = "10"
        self.allowed.return_value = False
        self.assertEqual(self.check(), "busy")
        self.allowed.return_value = True
        def on_probe(*args):
            self.stop.set()
            return "stale"
        self.probe.side_effect = on_probe
        self.assertEqual(self.check(), "changed")
        self.assert_preserved()
