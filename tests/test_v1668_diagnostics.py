"""Deterministic 1.6.68 regressions. No live window, credentials or service."""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock
import threading
import hr_job
from adapters import boss_electron as be
from hosting_sidecar.server import SidecarServer
from platform_client import PlatformClient, PlatformClientError, PlatformTelemetryReporter
import test_electron_greeting_loop as fixture
import test_v1667_resume_close as close


class Catalog(TestCase):
    def test_scoped_selection(self):
        client = PlatformClient(in_memory=True)
        items = [{"status": "active", "jobs": [
                    {"job_id": 1, "status": "active"}, {"job_id": 2, "status": "paused"},
                    {"job_id": 3, "status": "filled"}, {"job_id": 4, "status": "deleted"}]},
                 {"status": "inactive", "jobs": [{"job_id": 5, "status": "paused"}]},
                 {"status": "active", "jobs": [{"job_id": 6, "status": "paused"}]}]
        client._request_json = Mock(side_effect=[{"items": items}, {"items": []}])
        result = SidecarServer._rpc_platform_selector_catalog(NS(platform_client=client), {"include_paused": True})
        self.assertEqual(client._request_json.call_args_list[0].kwargs["query"], {"active_only": "false"})
        self.assertEqual([[j["job_id"] for j in c["jobs"]] for c in result["items"]], [[1, 2], [6]])
        self.assertEqual(result["job_count"], 3)
        self.assertEqual(len(items[0]["jobs"]), 4)

    def test_selected_job_never_inherits_another_jobs_wordbook(self):
        client = PlatformClient.__new__(PlatformClient)
        client._lock = threading.RLock()
        client._active_mapping = {"job_id": 1, "wordbook_id": 17}
        client._request_json = Mock(return_value={"items": []})
        with self.assertRaises(PlatformClientError) as failed:
            client.fetch_effective_wordbook_markdown(job_id=2)
        self.assertEqual(failed.exception.code, "wordbook_not_found")
        self.assertNotIn("/wordbooks/17", [c.args[1] for c in client._request_json.call_args_list])
        client._request_json = Mock(return_value={"job_id": 3, "id": 29})
        with self.assertRaises(PlatformClientError) as failed:
            client.fetch_effective_wordbook_markdown(job_id=2, wordbook_id=29)
        self.assertEqual(failed.exception.code, "wordbook_job_mismatch")

    def test_limit_roundtrip_with_region(self):
        for lo, hi in [(None, 45), (34, None), (35, 35), (None, None)]:
            cfg = dict(age_min=lo, age_max=hi, expected_salary_min=lo and lo*100,
                       expected_salary_max=hi and hi*100,
                       region=dict(city="测试市", district="", area="", only_local=True))
            text = PlatformClient._compile_hr_compatible_markdown("", title="测试岗位", config_json={"list_filters":cfg})
            actual = hr_job.parse(text)["list_filters"]
            self.assertEqual({k: actual[k] for k in cfg}, cfg)


class ColdFrame(TestCase):
    setUp = fixture.ElectronGreetingLoopTests.setUp
    tearDown = fixture.ElectronGreetingLoopTests.tearDown
    _build_loop = fixture.ElectronGreetingLoopTests._build_loop

    def test_bad_frame_repaint_only_once(self):
        for reason in ("blank_or_flat_frame:low_entropy", "crop_outside_window_bounds"):
            with self.subTest(reason=reason):
                candidate = fixture._CandidateFixture("fixture", ["电子测试 3年"],
                        "三年电子测试和产线检验经验，熟练使用万用表与示波器执行检验标准。")
                boss = fixture._MockBossHarness([candidate])
                capture = boss.capture_region_frame
                calls = []
                def frame(*args, **kw):
                    calls.append(args)
                    if len(calls) == 1:
                        return {"ok":False, "reason":reason}
                    return capture(*args, **kw)
                boss.capture_region_frame = frame
                loop = self._build_loop(fixture._write_job_md(self.tmp_dir), boss, target=1)
                summary = loop.run()
                self.assertEqual((len(calls), summary.sent, boss.greet_clicks), (2,1,1))

    def test_slow_fallback_still_uses_guarded_mask_once(self):
        case = close.ResumeCloseTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        def slow(*args, **kw):
            case.now += 8
            return True
        case.a.dismiss_resume_overlay_fallback = slow
        case.a.dismiss_resume_backdrop = Mock(return_value=True)
        self.assertTrue(case.loop._close_resume_overlay(case.ov))
        self.assertEqual(case.a.dismiss_resume_backdrop.call_count, 1)
        case.backend.send_escape_key_to_renderer.assert_not_called()


class Scan(TestCase):
    def test_batched_signals_read_once_and_expire(self):
        calls = []
        class Element:
            @property
            def CachedName(self):
                calls.append(1)
                return "fixture"
        class Backend:
            snapshot_raw_tree = Mock(side_effect=AssertionError())
            def snapshot_signal_tree(self, root):
                return Element()
        boss = NS(backend=Backend())
        original = object()
        for _ in range(2):
            with be.uia_observation(boss, signals_only=True) as read:
                node = read.bind(original)
                with be.uia_observation(boss, reuse_current=True) as again:
                    self.assertIs(read, again)
                    self.assertIs(again.bind(original), node)
                    for _ in range(6):
                        self.assertEqual(be._element_name(node), "fixture")
        self.assertEqual(len(calls), 2)

    def test_lean_request_keeps_alert_fields(self):
        uia = Mock()
        request = uia.CreateCacheRequest.return_value
        root = Mock()
        be.Win32BossBackend.snapshot_signal_tree(NS(_get_uia=lambda:uia), root)
        self.assertEqual({c.args[0] for c in request.AddProperty.call_args_list},
                         {30003, 30005, 30011, 30012, 30022, 30101})
        self.assertEqual(request.TreeScope, 7)

    def test_read_only_does_not_renew_gate(self):
        boss = fixture._MockBossHarness([])
        case = fixture.ElectronGreetingLoopTests()
        case.setUp()
        self.addCleanup(case.tearDown)
        loop = case._build_loop(fixture._write_job_md(case.tmp_dir), boss)
        loop._ledger_control_state = lambda: "running"
        loop._update_duration = Mock()
        loop._last_clean_gate_mono = -50
        loop.anomaly_monitor.inspect_once = Mock(return_value=NS(anomaly_detected=False))
        loop._pre_read_gate()
        loop._pre_read_gate()
        loop.anomaly_monitor.inspect_once.assert_not_called()
        self.assertEqual(loop._last_clean_gate_mono, -50)
        loop._pre_action_gate_recent()
        loop.anomaly_monitor.inspect_once.assert_called_once()
        loop._pause_event.set()
        with self.assertRaises(fixture.egl._LoopHalt):
            loop._pre_read_gate()


class Connection(TestCase):
    def test_retry_after_network_error_with_no_new_events(self):
        done = threading.Event()
        client = Mock(active_mapping={})
        calls = []
        def flush(**kw):
            calls.append(1)
            if len(calls) == 1:
                raise PlatformClientError("offline", code="network_error")
            done.set()
        client.flush_run_telemetry = flush
        reporter = PlatformTelemetryReporter(client)
        try:
            reporter._flush_requested.set()
            self.assertTrue(done.wait(4))
            self.assertEqual(len(calls), 2)
            client._queue_run_telemetry.assert_not_called()
        finally:
            reporter.close()
