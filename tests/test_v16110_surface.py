"""No desktop interaction. Exercise probe ownership, bounded waits and read-only retry."""
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import subprocess
import unittest

import boss_startup as startup
import startup_uia
import test_planned_boss_restart as fixtures
import workbench_probe as probe
from adapters import boss_electron as be


def control(route="", *, x=0, enabled=True, children=()):
    url = route if route.startswith("https:") else "https://www.zhipin.com" + route
    return NS(GetCachedPropertyValue=lambda _: url, CachedIsEnabled=enabled,
              CachedBoundingRectangle=NS(left=x, top=0, right=x + 80, bottom=60),
              FindAllBuildCache=lambda *_: NS(Length=len(children), GetElement=children.__getitem__))


class NavigationTests(unittest.TestCase):
    def read(self, *documents):
        root = control(children=documents)
        root.CurrentProcessId = 42
        backend = Mock()
        backend._get_uia.return_value.ElementFromHandle.return_value = root
        return probe._surface(be, backend, 42, 40)

    def test_chat_host_jobs_and_data_routes_match_main_adapter(self):
        for route in ("/web/chat/job/list", "/web/chat/job_v2/list", "/web/chat/data-recruit"):
            self.assertEqual(self.read(control(route, children=[control("/web/chat/index")])), "ready")
        self.assertEqual(self.read(control("/web/frame/job_v2/list", children=[
            control("/web/chat/index")])), "unknown")

    def test_without_href_require_two_distinct_aligned_navigation_links(self):
        def label(name, top, x=12, enabled=True):
            item = control(enabled=enabled)
            item.GetCachedPropertyValue = lambda key: name if key == 30005 else ""
            item.CachedBoundingRectangle = NS(left=x, top=top, right=x+48, bottom=top+32)
            return item
        def page(*links):
            doc = control("/web/client/index", children=links)
            doc.CachedBoundingRectangle = NS(left=0, top=0, right=960, bottom=600)
            return doc
        jobs = label("职位管理", 230)
        chat = label("沟通 2", 74)
        self.assertEqual(self.read(page(jobs, chat)), "ready")
        self.assertEqual(self.read(page(jobs, chat, control("/safe/verify"))), "protected")
        for nodes in ((jobs,), (jobs,label("职位", 125)), (jobs, label("消息", 125, enabled=False)),
                      (jobs,label("推荐", 230)), (jobs,label("推荐", 140, x=450)),
                      (jobs,label("推荐", 620)), (jobs,control("https://example.invalid/"))):
            self.assertEqual(self.read(page(*nodes)), "unknown")
        self.assertEqual(self.read(page(jobs), page(chat)), "unknown")

    def test_transient_uia_read_loss_rechecks_without_marking_stale(self):
        backend = Mock()
        backend._get_uia.return_value.ElementFromHandle.return_value.CurrentProcessId = 42
        with patch.object(be, "Win32BossBackend", return_value=backend), \
             patch.object(be, "_process_birth", return_value=55), \
             patch.object(probe, "_window", return_value="visible"), \
             patch.object(probe, "_visible", side_effect=OSError("stale element")):
            self.assertEqual(probe._run(42, 40), "unknown:document_changed")

    def test_external_probe_keeps_only_known_diagnostics(self):
        for data, expected in ((b"unknown:link_missing", "unknown:link_missing"),
                               (b"unknown:other", "unknown"), (b"unknown:disabled extra", "unknown")):
            with patch.object(probe.subprocess, "run", return_value=NS(returncode=0, stdout=data)):
                self.assertEqual(probe.probe(42, 40), expected)

    def test_first_document_and_first_link_can_be_irrelevant(self):
        doc = control("/web/client/index", children=[
            control("https://example.invalid/"), control("/web/client/index", x=200),
            control("/web/client/index", enabled=False), control("/web/client/job/list")])
        self.assertEqual(self.read(control("/web/frame/unknown"), control("/web/client/empty"), doc), "ready")

    def test_late_blocker_overrides_ready(self):
        ready = control("/web/client/index", children=[control("/web/client/job/list")])
        for url in ["/web/user/login", "/web/user/safe/verify", "/geetest", "/security-check"]:
            veto = control(url, enabled=False)
            self.assertEqual(self.read(ready, veto), "protected")
            self.assertEqual(self.read(ready, control("/web/client/job/list", children=[veto])), "protected")

    def test_never_mix_link_and_document_or_trust_an_external_document(self):
        other = control("https://example.invalid/", children=[control("/web/client/index")])
        self.assertEqual(self.read(control("/web/client/index"), other), "unknown")
        disabled = control("/web/client/index", enabled=False, children=[control("/web/client/index")])
        self.assertEqual(self.read(disabled), "unknown")
        self.assertEqual(self.read(control("/web/client/index", children=[
            control("/web/client/index", x=160), control("/web/client/index", enabled=False)])), "unknown")


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.PlannedRestartTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        s = self.s = self.fx.server
        s._tray_metrics = {}
        s._update_self_check_step = Mock()
        s._tray_origin = self.instance = (13, 7, self.fx.path)
        s._tray_wake_at = -2.938
        s._confirmed_workbench = self.key = (13, 2)
        s._workbench_probe = Mock()
        self.inspect = self.enterContext(patch.object(startup, "_inspect"))
        self.identity = self.enterContext(patch.object(startup, "tray_identity", return_value=self.instance))
        self.ensure = self.enterContext(patch.object(startup, "ensure_rendering", return_value="ready"))

    def test_transient_shell_reopens_reader_with_same_identity(self):
        reader = startup_uia.Reader({}, self.s.log, lambda: False)
        self.addCleanup(reader.close)
        reader.identity = (13, 2, 7)
        reader.read = Mock(side_effect=["unknown:window_unverified"] * 9 + ["ready"])
        reader.refresh_surface = Mock(wraps=reader.refresh_surface)
        self.s._pause_check_overlay = Mock()
        self.assertEqual(self.s._confirm_surface(self.key, allow_recovery=True), "ready")
        self.assertEqual(reader.identity, (13, 2, 7))
        reader.refresh_surface.assert_called_once()
        self.ensure.assert_not_called()

    def test_fresh_surface_stops_on_protection(self):
        reader = startup_uia.Reader({}, self.s.log, lambda: False)
        self.addCleanup(reader.close)
        reader.identity = (13, 2, 7)
        reader.read = Mock(side_effect=["stale", "protected"])
        self.s._pause_check_overlay = Mock()
        self.assertEqual(self.s._confirm_surface(self.key, allow_recovery=True), "failed")
        self.assertEqual(self.s._render_startup_status, "surface_protected")
        self.ensure.assert_not_called()

    def test_late_visible_gets_full_review(self):
        self.s._workbench_probe.side_effect = ["unknown:link_missing"] * 3 + ["ready"]
        self.assertEqual(self.s._confirm_surface(self.key, allow_recovery=True), "ready")
        self.assertEqual(self.s._tray_metrics["surface_retries"], 3)
        self.assertEqual(self.s._tray_metrics["surface_recovered"], 1)
        self.assertAlmostEqual(self.fx.elapsed, .9)
        self.ensure.assert_not_called()

    def test_no_misclassification_of_slow_or_changed_surface(self):
        self.s._workbench_probe.return_value = "unknown:link_bounds"
        self.assertEqual(self.s._confirm_surface(self.key, allow_recovery=True), "failed")
        self.assertLessEqual(self.fx.elapsed, 2.401)
        self.assertLessEqual(self.s._tray_metrics["surface_retries"], 8)
        self.assertIn("导航入口", self.s._render_exit_problem()["items"][0]["detail"])
        self.s._workbench_probe.reset_mock()
        self.s._workbench_probe.return_value = "unknown:root_owner"
        self.assertEqual(self.s._confirm_surface(self.key, allow_recovery=True), "failed")
        self.s._workbench_probe.assert_called_once()
        self.ensure.assert_not_called()

    def test_cache_probe_retries_and_vetoes_new_login(self):
        self.s._workbench_probe.side_effect = ["unknown", "ready", "unknown", "protected"]
        self.assertEqual(self.s._cache_surface(dict(pid=13, hwnd=2)), "ready")
        self.assertEqual(self.s._cache_surface(dict(pid=13, hwnd=2)), "protected")
        self.assertEqual(self.s._tray_metrics["surface_retries"], 2)
        self.assertEqual(self.s._tray_metrics["surface_recovered"], 1)
        self.ensure.assert_not_called()

    def test_one_dispatch_and_grace_after_multiple_roots(self):
        reader = startup_uia.Reader({}, self.s.log, lambda: False)
        self.addCleanup(reader.close)
        self.s._on_tray_window_visible = Mock()
        self.s._send_tray_wake = Mock(return_value=True)
        def state(*args):
            if self.fx.elapsed == 0:
                return dict(state="tray_hidden")
            if self.fx.elapsed < 3.4:
                return dict(state="native_pending", reason="multiple_roots")
            return dict(state="native_visible", hwnd=2)
        with patch.object(startup, "tray_visibility", side_effect=state):
            self.assertTrue(self.s._prepare_tray_workbench(dict(window_unavailable_reason="hidden")))
        self.assertTrue(3 < self.fx.elapsed <= 4.5)
        self.s._send_tray_wake.assert_called_once_with(self.instance)
        self.s._on_tray_window_visible.assert_called_once_with(dict(state="native_visible", hwnd=2, pid=13))
        self.assertEqual(reader.identity, (13, 2, 7))
        self.ensure.assert_called_once()

    def test_mismatched_window_owner_is_rejected_before_overlay(self):
        reader = startup_uia.Reader({}, self.s.log, lambda: False)
        self.addCleanup(reader.close)
        self.s._on_tray_window_visible = Mock()
        with patch.object(startup, "tray_visibility", return_value=dict(state="native_visible", hwnd=2, pid=9)):
            self.assertFalse(self.s._prepare_tray_workbench(dict(window_unavailable_reason="hidden")))
        self.s._on_tray_window_visible.assert_not_called()
        self.assertEqual(self.s._render_startup_status, "changed")

    def test_visible_challenge_in_second_document_vetoes_preparation(self):
        ready = fixtures.workbench(13, 2)
        ready["documents"].append(dict(url="https://www.zhipin.com/web/user/safe/verify"))
        self.s.boss.detect_state.return_value = ready
        self.assertFalse(self.s._wait_startup_workbench())
        self.assertEqual(self.s._render_startup_status, "surface_protected")
        self.ensure.assert_not_called()
        self.s._workbench_probe.assert_not_called()

    def test_inspection_timeout_only_retries_the_original_process(self):
        self.ensure.side_effect = startup.RenderProbeTimeout(self.instance)
        self.inspect.return_value = ("ready", self.instance)
        self.assertFalse(self.s._startup_render_check(tray_instance=self.instance))
        self.assertEqual(self.s._render_startup_status, "ready")
        self.ensure.assert_called_once()
        self.inspect.assert_called_once_with(self.s.boss, require_image=True)
        self.assertEqual(self.s._tray_metrics["render_retries"], 1)
        self.assertEqual(self.s._tray_metrics["render_recovered"], 1)

    def test_timeout_does_not_trigger_restart_even_if_flags_missing(self):
        self.ensure.side_effect = startup.RenderProbeTimeout(self.instance)
        self.inspect.side_effect = [("missing", self.instance), startup.RenderProbeTimeout(self.instance)]
        for status in ("render_missing", "render_timeout"):
            self.ensure.reset_mock()
            self.assertFalse(self.s._startup_render_check(tray_instance=self.instance))
            self.assertEqual(self.s._render_startup_status, status)
            self.assertIn("渲染参数超时", self.s._render_exit_problem()["items"][0]["detail"])
            self.ensure.assert_called_once()
        self.assertEqual(self.s._tray_metrics.get("render_recovered", 0), 0)
        self.assertFalse(self.s._pending_render_exit)

    def test_changed_birth_vetoes_read(self):
        self.ensure.side_effect = startup.RenderProbeTimeout(self.instance)
        self.identity.return_value = (13, 99, self.fx.path)
        self.assertFalse(self.s._startup_render_check(tray_instance=self.instance))
        self.assertEqual(self.s._render_startup_status, "changed")
        self.inspect.assert_not_called()


class RenderingTests(unittest.TestCase):
    def test_only_argument_timeout_is_classified_as_render_probe_timeout(self):
        instance = (13, 7, "boss-zhipin.exe")
        with patch.object(startup, "_client_identity", return_value=("present", instance)), \
                patch.object(startup, "_arguments", side_effect=subprocess.TimeoutExpired("synthetic", 5)), \
                self.assertRaises(startup.RenderProbeTimeout) as failure:
            startup._inspect(Mock())
        self.assertEqual(failure.exception.instance, instance)
