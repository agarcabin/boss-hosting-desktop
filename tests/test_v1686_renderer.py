"""Read-only renderer checks and synthetic greeting-loop regressions."""
import unittest
from unittest.mock import Mock, patch

import boss_startup
import electron_greeting_loop as gl
from adapters import boss_electron as be
from hosting_sidecar.server import SidecarServer


class ParkedProbeTests(unittest.TestCase):
    def setUp(self):
        self.win = be.WindowInfo(22, 41, "Chrome_WidgetWin_1", "", True, 1300, 940)
        self.adapter = be.BossElectronAdapter()
        self.adapter.bound_window = self.win
        self.docs = [be.DocumentInfo((1,), "https://www.zhipin.com/web/client/recommend", 22)]
        self.adapter.discover_documents = Mock(return_value=self.docs)
        self.birth = self.enterContext(patch.object(be, "_process_birth", return_value=7))
        self.inspect = self.enterContext(patch.object(boss_startup, "_inspect",
                                          return_value=("ready", (41, 7, None))))
        api = self.enterContext(patch.object(be.ctypes, "WinDLL", create=True)).return_value
        self.api = api
        def owner(hwnd, ptr):
            ptr._obj.value = 41
        api.GetWindowThreadProcessId.side_effect = owner
        api.IsWindowVisible.return_value = True
        api.IsIconic.return_value = api.IsHungAppWindow.return_value = False

    def probe(self):
        return self.adapter.parked_workbench_status(self.win)

    def test_command_line_cached_but_document_always_live(self):
        self.assertEqual(self.probe(), "ready")
        self.adapter.bound_documents = self.docs
        self.adapter.discover_documents.return_value = []
        self.assertEqual(self.probe(), "workbench_unreadable")
        self.assertEqual(self.adapter.discover_documents.call_count, 2)
        self.inspect.assert_called_once()

    def test_login_and_offscreen_are_not_workbench(self):
        self.docs[0].is_offscreen = True
        self.assertEqual(self.probe(), "workbench_unreadable")
        self.docs.append(be.DocumentInfo((2,), "https://www.zhipin.com/web/user/login", 22))
        self.assertEqual(self.probe(), "workbench_unreadable")

    def test_pid_reuse_invalidates_launch_flags(self):
        self.assertEqual(self.probe(), "ready")
        self.birth.return_value = 8
        self.inspect.return_value = "missing", (41, 8, None)
        self.assertEqual(self.probe(), "missing")
        self.assertEqual(self.inspect.call_count, 2)

    def test_process_mismatch_or_unverified_launch(self):
        self.inspect.return_value = "ready", (42, 7, None)
        self.assertEqual(self.probe(), "unknown")
        self.inspect.return_value = "unknown", None
        self.assertEqual(self.probe(), "unknown")
        self.adapter.discover_documents.assert_not_called()

    def test_hung_or_minimized_does_not_trust_flags(self):
        self.api.IsHungAppWindow.return_value = True
        self.assertEqual(self.probe(), "window_unavailable")
        self.api.IsHungAppWindow.return_value = False
        self.api.IsIconic.return_value = True
        self.assertEqual(self.probe(), "window_unavailable")
        self.adapter.discover_documents.assert_not_called()

    def test_changed_during_read(self):
        self.birth.side_effect = [7, 8]
        self.assertEqual(self.probe(), "window_changed")


class CoveredGreetingTests(unittest.TestCase):
    def setUp(self):
        import test_electron_greeting_loop as fixtures
        case = fixtures.ElectronGreetingLoopTests()
        case.setUp()
        self.addCleanup(case.tearDown)
        class Host(fixtures._MockBossHarness):
            parked = True
            status = "ready"
            probes = 0

            def renderer_parked(self, hwnd):
                return self.parked

            def parked_workbench_status(self, win):
                self.probes += 1
                if self.probes > 50:
                    raise gl._LoopHalt("too_many_probes")
                return self.status

        self.host = Host([fixtures._CandidateFixture("test", ["电子测试 3年"],
                          "三年电子测试和产线检验经验，熟练使用万用表与示波器执行检验标准。")])
        self.host.backend = self.host
        self.progress = []
        self.loop = case._build_loop(fixtures._write_job_md(case.tmp_dir), self.host,
                                     target=1, progress_out=self.progress)
        self.loop._smart_fallback = Mock(return_value=False)

    def test_covered_primary_allows_batch_and_candidate_without_move(self):
        result = self.loop.run()
        self.assertEqual((result.sent, self.host.greet_clicks), (1, 1))
        self.assertGreaterEqual(self.host.probes, 2)
        self.loop._smart_fallback.assert_not_called()
        self.assertNotIn("waiting_renderer", [p["stage"] for p in self.progress])

    def test_no_flags_stops_waiting_without_consuming_card(self):
        self.host.status = "missing"
        result = self.loop.run()
        self.assertEqual((result.state, result.pause_reason), ("paused", "renderer_unavailable"))
        self.assertEqual((result.viewed, self.host.open_clicks, self.host.greet_clicks), (0, 0, 0))
        self.loop._smart_fallback.assert_called_once()
        self.assertEqual([p["stage"] for p in self.progress].count("waiting_renderer"), 1)
        self.assertFalse(self.loop._waiting_renderer)

    def test_recovery_reloads_cards_once(self):
        self.host.status = "workbench_unreadable"
        def recover(win):
            self.host.status = "ready"
            return True
        self.loop._smart_fallback.side_effect = recover
        self.assertEqual(self.loop.run().sent, 1)
        self.assertEqual(self.host.greet_clicks, 1)
        self.assertIn("resumed", [p["stage"] for p in self.progress])

    def test_probe_error_does_not_log_exception_content(self):
        self.loop._emit_log = Mock()
        with patch.object(type(self.host), "parked_workbench_status", side_effect=OSError("private")):
            self.loop._interruptible_sleep = Mock()
            self.loop._emit_progress = Mock()
            self.assertTrue(self.loop._wait_parked_renderer(None))
        self.assertNotIn("private", str(self.loop._emit_log.call_args))
        self.assertIn("probe_error_OSError", str(self.loop._emit_log.call_args))

    def test_normal_window_skips_probe(self):
        self.host.parked = False
        self.assertFalse(self.loop._wait_parked_renderer(None))
        self.assertEqual(self.host.probes, 0)

    def test_wait_message_reaches_status_bar(self):
        s = SidecarServer.__new__(SidecarServer)
        self.assertEqual(s._format_loop_step("waiting_renderer", "核验中", "running", None,
                                             sent=0, target=1), "核验中")
        self.assertIn("露出", s._phase_label("paused", "renderer_unavailable"))
