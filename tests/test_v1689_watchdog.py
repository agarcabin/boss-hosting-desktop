"""Confirmed restart must not race the BOSS crash watchdog."""
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import boss_startup as startup
from adapters import boss_electron as be


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        exe = Path(tmp.name) / be.BOSS_MAIN_EXE
        path = exe.parent / "resources" / "cell" / "daemon" / be.BOSS_DAEMON_EXE
        self.target = (42, 101, 9, exe)
        self.pair = (84, 111, path)
        self.adapter = Mock()
        self.daemon = SimpleNamespace(exe=path.name, path=str(path), pid=84, ppid=999)
        self.scan = self.adapter.backend.list_boss_processes
        self.scan.return_value = [self.daemon]
        self.stop = threading.Event()
        self.launch = Mock(return_value=True)
        self.allowed = Mock(return_value=True)
        self.same = self.stub("boss_install.same_session", return_value=True)
        self.birth = self.stub("adapters.boss_electron._process_birth",
                               side_effect=lambda pid: {42: 101, 84: 111}[pid])
        self.argv = self.stub("boss_startup._arguments", return_value=[str(path), "42", str(exe)])
        self.force = self.stub("boss_startup._force_one", return_value=True)

    def stub(self, name, **kwargs):
        p = patch(name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def recover(self):
        return startup.recover_rendering(self.adapter, self.target, self.allowed, self.stop, self.launch)

    def test_pair_by_command_not_parent_and_wait_before_launch(self):
        self.scan.side_effect = [[self.daemon], [], []]
        self.assertEqual(self.recover(), "launched")
        self.argv.assert_called_once_with(84, daemon=True)
        self.assertEqual(self.force.call_args.kwargs["daemon"], self.pair)
        self.launch.assert_called_once_with(self.target[3])

    def test_wrong_owner_path_pid_and_incomplete_command_fail_closed(self):
        valid = self.argv.return_value
        for index in range(3):
            with self.subTest(index=index):
                self.argv.return_value = valid.copy()
                self.argv.return_value[index] = "other"
                self.assertEqual(self.recover(), "daemon_unverified")
        self.argv.return_value = []
        self.assertEqual(self.recover(), "daemon_unverified")
        self.force.assert_not_called()

    def test_duplicate_or_unknown_image_is_not_killed(self):
        self.scan.return_value = [self.daemon, self.daemon]
        self.assertEqual(self.recover(), "daemon_unverified")
        self.daemon.path = ""
        self.assertEqual(self.recover(), "daemon_unverified")
        self.force.assert_not_called()

    def test_sibling_install_and_other_session_are_never_selected(self):
        self.same.return_value = False
        self.assertIsNone(startup._paired_daemon(self.adapter, self.target))
        self.same.return_value = True
        self.daemon.path = str(Path(self.daemon.path).parent.parent / be.BOSS_DAEMON_EXE)
        self.assertIsNone(startup._paired_daemon(self.adapter, self.target))
        self.argv.assert_not_called()

    def test_reused_watchdog_pid_or_older_watchdog_is_rejected(self):
        for births in ([101, 111, 112], [101, 99]):
            self.birth.side_effect = births
            self.assertEqual(self.recover(), "daemon_unverified")
        self.force.assert_not_called()

    def test_timeout_leaves_client_running(self):
        self.argv.side_effect = subprocess.TimeoutExpired("query", 5)
        self.assertEqual(self.recover(), "daemon_unverified")
        self.force.assert_not_called()

    def test_changed_client_or_cancelled_during_query(self):
        self.birth.side_effect = [101, 111, 111, 102, 101, 111, 111, 101]
        self.assertEqual(self.recover(), "changed")
        self.allowed.side_effect = [True, False]
        self.assertEqual(self.recover(), "busy")
        self.force.assert_not_called()

    def test_denied_does_not_launch(self):
        self.force.return_value = False
        self.assertEqual(self.recover(), "exit_denied")
        self.launch.assert_not_called()

    def test_no_watchdog_keeps_client_only_recovery(self):
        self.scan.return_value = []
        self.assertEqual(self.recover(), "launched")
        self.assertIsNone(self.force.call_args.kwargs["daemon"])

    def test_normal_restart_does_not_force_any_process(self):
        with patch.object(startup, "_inspect", return_value=("ready", None)):
            self.assertEqual(startup.ensure_rendering(self.adapter, self.allowed, Mock(),
                                                       self.stop, self.launch), "ready")
        self.force.assert_not_called()
        self.argv.assert_not_called()
