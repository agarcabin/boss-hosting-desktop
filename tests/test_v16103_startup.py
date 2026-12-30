"""Simulate the desktop host, process identity and UIA observations. Never touch the real client."""
import unittest
from unittest.mock import Mock, patch

import boss_startup
import test_planned_boss_restart as fixtures


class SurfaceTests(unittest.TestCase):
    def setUp(self):
        f = self.f = fixtures.PlannedRestartTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        s = self.s = f.server
        self.identity = (13, 7, f.path)
        self.ready, self.replacement = fixtures.workbench(13, 2), fixtures.workbench(77, 6)
        self.tray = dict(state="tray_hidden", main_process_count=6, window_unavailable_reason="hidden")
        self.enterContext(patch.object(boss_startup, "tray_identity", return_value=self.identity))
        self.enterContext(patch.object(boss_startup, "_inspect", return_value=("ready", self.identity)))
        self.show = self.enterContext(patch.object(boss_startup, "wake_tray_window", return_value=True))
        self.ensure = self.enterContext(patch.object(boss_startup, "ensure_rendering", side_effect=self.render))
        self.restarts = 0
        s._workbench_probe = Mock(return_value="ready")
        s._update_self_check_step = Mock()
        s.boss.detect_state.side_effect = lambda **_: self.replacement if self.restarts else (
            self.tray if self.f.elapsed < .4 else self.ready)

    def render(self, adapter, allowed, inform, stop, relaunch, remember, *, force,
               tray_instance=None, tray_stuck=False, stale_window=None):
        self.assertTrue(force)
        self.assertTrue(allowed())
        if not tray_stuck:
            return "ready"
        self.assertEqual(stale_window, (13, 2))
        self.assertEqual(tray_instance, self.identity)
        self.assertGreaterEqual(self.f.elapsed, 3)
        self.restarts += 1
        remember((13, 7, 2, self.f.path))
        return "launched" if relaunch(self.f.path) else "launch_failed"

    def native_calls(self):
        return [c.args[1] for c in self.s.emit_event.call_args_list if c.args[0] == "event.boss_tray_wake"]

    def test_uses_native_entry_once_and_checks_surface(self):
        self.assertTrue(self.s._wait_startup_workbench())
        self.show.assert_not_called()
        self.assertEqual(self.native_calls(), [dict(path=str(self.f.path), pid=13, birth=7)])
        self.assertEqual(self.restarts, 0)
        self.s._workbench_probe.assert_called_once_with(13, 2)
        self.assertEqual(self.s._confirmed_workbench, (13, 2))

    def test_stale_tray_restarts_once_and_checks_replacement(self):
        self.s._workbench_probe.side_effect = lambda pid, hwnd: "ready" if pid == 77 else "stale"
        self.assertTrue(self.s._wait_startup_workbench())
        self.assertEqual(self.restarts, 1)
        self.assertEqual(len(self.native_calls()), 1)
        self.assertEqual(self.s._confirmed_workbench, (77, 6))
        self.assertEqual(self.s._tray_metrics["restart_reason"], "stale")

    def test_second_stale_never_loops(self):
        self.s._workbench_probe.return_value = "stale"
        self.assertFalse(self.s._wait_startup_workbench())
        self.assertEqual(self.restarts, 1)
        self.assertEqual(self.s._render_startup_status, "surface_unverified")

    def test_transient_surface_recovers_without_restart(self):
        self.s._workbench_probe.side_effect = ["stale", "ready"]
        self.assertTrue(self.s._wait_startup_workbench())
        self.assertEqual(self.restarts, 0)

    def test_unknown_cannot_pass_or_restart(self):
        self.s._workbench_probe.return_value = "unknown"
        self.assertFalse(self.s._wait_startup_workbench())
        self.assertEqual(self.restarts, 0)
        self.assertLess(self.f.elapsed, 5)

    def test_foreground_without_tray_provenance_may_wake_but_not_exit(self):
        self.s.boss.detect_state.side_effect = lambda **_: self.ready
        self.s._workbench_probe.return_value = "stale"
        self.assertFalse(self.s._wait_startup_workbench())
        self.assertEqual(len(self.native_calls()), 1)
        self.assertEqual(self.restarts, 0)

    def test_security_blocker_is_terminal(self):
        self.s._workbench_probe.return_value = "protected"
        self.assertFalse(self.s._wait_startup_workbench())
        self.assertEqual(self.s._render_startup_status, "surface_protected")
        self.assertEqual(self.restarts, 0)

    def test_window_change_invalidates_cached_read(self):
        self.assertTrue(self.s._wait_startup_workbench())
        self.assertEqual(self.s._cache_surface(dict(pid=77, hwnd=2)), "unknown")
        self.assertEqual(self.s._cache_surface(dict(pid=13, hwnd=7)), "unknown")
        self.s._workbench_probe.assert_called_once()

    def test_cache_hit_must_have_a_second_fresh_surface(self):
        self.assertTrue(self.s._wait_startup_workbench())
        self.s._workbench_probe.return_value = "stale"
        self.assertEqual(self.s._cache_surface(self.ready["window"]), "stale")
        self.assertEqual(self.s._workbench_probe.call_count, 2)
        self.assertEqual(self.restarts, 0)

    def test_unknown_cache_read_retries_once(self):
        self.assertTrue(self.s._wait_startup_workbench())
        self.s._workbench_probe.side_effect = ["unknown", "ready"]
        self.assertEqual(self.s._cache_surface(self.ready["window"]), "ready")
        self.assertEqual(self.s._workbench_probe.call_count, 3)

    def test_no_business_document_fails_instead_of_waiting_login_timeout(self):
        self.ready["document_layers"] = {}
        self.assertFalse(self.s._wait_startup_workbench())
        self.assertLess(self.f.elapsed, 7)
        self.assertEqual(self.restarts, 0)

    def test_minimized_uses_normal_restore(self):
        self.tray["window_unavailable_reason"] = "minimized"
        self.assertTrue(self.s._wait_startup_workbench())
        self.show.assert_called_once()
        self.assertEqual(self.native_calls(), [])

    def test_tray_event_only_goes_to_authenticated_desktop(self):
        s = self.s
        desktop, generic = Mock(), Mock()
        s._connections = {desktop, generic}
        s._desktop_connections = {desktop}
        from hosting_sidecar.server import SidecarServer
        delivered = SidecarServer.emit_event(s, "event.boss_tray_wake", {"pid":13, "birth":7, "path":str(self.f.path)})
        self.assertEqual(delivered, 1)
        desktop.write_line.assert_called_once()
        generic.write_line.assert_not_called()
