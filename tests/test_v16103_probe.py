"""Synthetic tray-window probe cases. Never invoke a real desktop action."""
from types import SimpleNamespace as NS
import subprocess
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import workbench_probe as probe
from adapters import boss_electron as be


def control(url, x=0, y=0):
    return NS(GetCachedPropertyValue=lambda prop: url, CachedIsEnabled=True,
              CachedBoundingRectangle=NS(left=x, top=y, right=x+180, bottom=y+100))


class SurfaceTests(unittest.TestCase):
    def setUp(self):
        self.backend = Mock()
        self.backend.renderer_parked.return_value = False
        self.uia = self.backend._get_uia.return_value
        self.root = self.uia.ElementFromHandle.return_value
        self.root.CurrentProcessId = 123
        self.main = control("file:///shell#/main/webview")
        self.chat = control("https://www.zhipin.com/web/client/chat")
        self.jobs = control("https://www.zhipin.com/web/client/job/list")

    def read(self, *controls):
        count = 2 if controls[0] is self.main else 1
        docs = [c for c in controls[:count] if c]
        links = [c for c in controls[count:] if c]
        with patch.object(probe, "_visible", side_effect=[docs, links]) as query:
            observed = probe._surface(be, self.backend, 123, 456)
        self.uia.ElementFromHandle.assert_called_with(456)
        return observed, query

    def test_navigation_requires_visible_enabled_business_link(self):
        status, query = self.read(self.main, self.chat, self.jobs)
        self.assertEqual(status, "ready")
        self.assertEqual(query.call_args_list[-1].args, (self.uia, self.chat, be.CT_HYPERLINK))
        self.assertEqual(self.read(self.chat, None)[0], "unknown")
        self.assertEqual(self.read(self.main, None)[0], "unknown")
        self.assertEqual(self.read(self.chat, control("https://example.invalid/"))[0], "unknown")
        self.assertEqual(self.read(self.chat, control("https://www.zhipin.com/web/client/chat", x=250))[0], "unknown")

    def test_wrong_root_owner_is_not_accessed(self):
        self.root.CurrentProcessId = 456
        status, query = self.read(self.main)
        self.assertEqual(status, "unknown")
        query.assert_not_called()

    def test_login_and_challenge_are_protected(self):
        for route in ("file:///shell#/login", "https://www.zhipin.com/safe/verify",
                      "https://www.zhipin.com/web/user/login", "https://www.zhipin.com/captcha"):
            self.assertEqual(self.read(control(route))[0], "protected")
            self.assertEqual(self.read(self.main, control(route))[0], "protected")

    def test_empty_native_shell_requires_positive_evidence(self):
        def nodes(*kinds):
            self.root.FindAllBuildCache.return_value = NS(
                Length=len(kinds), GetElement=lambda i: NS(CachedControlType=kinds[i]))
        nodes()
        self.assertEqual(self.read(None)[0], "unknown")
        nodes(50037, 50033, 50000)
        self.assertEqual(self.read(None)[0], "unknown")
        nodes(50037, 50033)
        self.assertEqual(self.read(None)[0], "empty_shell")
        nodes()
        self.backend.renderer_parked.return_value = True
        self.assertEqual(self.read(None)[0], "parked")

    @patch("workbench_probe.time.sleep")
    def test_recovery_and_changed_observations_veto_stale(self, _):
        for negative in ("hung", "parked", "empty_shell"):
            for next_state in ("ready", "unknown", "protected", negative):
                result = probe._confirm(Mock(side_effect=[negative, next_state]))
                self.assertEqual(result, "stale" if next_state == negative else next_state)
        self.assertEqual(probe._confirm(Mock(side_effect=["parked", "hung"])), "unknown")
        self.assertEqual(probe._confirm(Mock(side_effect=["unknown"])), "unknown")

    def test_disabled_window_does_not_receive_probe_message(self):
        api = Mock()
        api.GetWindowThreadProcessId.side_effect = lambda h, p: setattr(p._obj, "value", 123)
        api.IsWindowVisible.return_value = True
        api.IsIconic.return_value = False
        api.IsWindowEnabled.return_value = False
        self.assertEqual(probe._window(api, 123, 456), "protected")
        self.assertEqual(probe._window(api, 444, 456), "unknown")
        api.SendMessageTimeoutW.assert_not_called()
        api.IsWindowEnabled.return_value = True
        api.SendMessageTimeoutW.return_value = False
        api.IsHungAppWindow.return_value = False
        self.assertEqual(probe._window(api, 123, 456), "unknown")
        api.IsHungAppWindow.return_value = True
        self.assertEqual(probe._window(api, 123, 456), "hung")

    @unittest.skipUnless(sys.platform == "win32", "Windows child-process mode")
    def test_subprocess_timeout_error_or_untrusted_output_is_inconclusive(self):
        for value in (subprocess.TimeoutExpired("worker", 1), OSError(),
                      NS(returncode=1, stdout=b"stale"), NS(returncode=0, stdout=b"ready\nextra")):
            with patch.object(probe.subprocess, "run", side_effect=[value]) as child:
                self.assertEqual(probe.probe(123, 456), "unknown")
                self.assertEqual(child.call_args.kwargs["timeout"], 1.3)
        with patch.object(probe.subprocess, "run", return_value=NS(returncode=0, stdout=b"ready\r\n")):
            self.assertEqual(probe.probe(123, 456), "ready")

    def test_invalid_identity_never_spawns(self):
        with patch.object(probe.subprocess, "run") as child:
            for args in ((None, 123), (123, 0), (123, -1), (123, "456"), (True, 456)):
                self.assertEqual(probe.probe(*args), "unknown")
            child.assert_not_called()
