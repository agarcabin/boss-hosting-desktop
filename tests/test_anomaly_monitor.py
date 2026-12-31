"""Offline unit tests for engine/anomaly_monitor.py (zero real BOSS UIA actions)."""
from __future__ import annotations

import argparse
import contextlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

from adapters import boss_electron as be  # noqa: E402
import anomaly_monitor as am  # noqa: E402
import ledger  # noqa: E402
import workflow_runner  # noqa: E402

TEMPLATE = (ENGINE / "templates" / "HR-JOB-TEMPLATE.md").read_text(encoding="utf-8")


class _StubCollector:
    def __init__(self, snapshot: am.BossSignalSnapshot | None = None) -> None:
        self.snapshot = snapshot or am.BossSignalSnapshot()
        self.calls = 0

    def collect(self, *, check_screenshot: bool = False, check_selectors: bool = False) -> am.BossSignalSnapshot:
        self.calls += 1
        return self.snapshot


class _NoActionElement:
    """Mock UIA node that fails the test immediately if any click/invoke action is attempted."""

    def __init__(self, *, control_type: int, name: str = "", children: list["_NoActionElement"] | None = None):
        self.CurrentControlType = control_type
        self.CurrentName = name
        self.CurrentClassName = ""
        self.CurrentAutomationId = ""
        self.CurrentIsOffscreen = False
        self.raw_children = list(children or [])

    def GetCurrentPattern(self, pattern_id: int):
        class _ForbiddenPattern:
            def DoDefaultAction(self):
                raise AssertionError("IRON RULE VIOLATION: DoDefaultAction must never be called on anomaly!")

            def Invoke(self):
                raise AssertionError("IRON RULE VIOLATION: Invoke must never be called on anomaly!")

        if pattern_id in (be.PAT_LEGACY, be.PAT_INVOKE):
            return _ForbiddenPattern()
        return None


class _FakeBossBackendForMonitor:
    def __init__(self) -> None:
        self.processes = [be.ProcessInfo(pid=900, exe="boss-zhipin.exe")]
        self.windows = [
            be.WindowInfo(
                hwnd=0x3102A,
                pid=900,
                class_name="Chrome_WidgetWin_0",
                title="BOSS直聘",
                is_visible=True,
                width=2358,
                height=1491,
                is_on_primary_monitor=False,
                monitor_device=r"\\.\DISPLAY2",
            )
        ]
        self.docs_by_hwnd: dict[int, list[be.DocumentInfo]] = {}

    def list_boss_processes(self):
        return list(self.processes)

    def list_top_windows(self, pids):
        return [w for w in self.windows if w.pid in pids]

    def list_render_child_hwnds(self, hwnd):
        return []

    def find_documents_for_hwnd(self, hwnd):
        return list(self.docs_by_hwnd.get(hwnd, []))

    def launch_exe(self, exe_path):
        raise AssertionError("monitor must not launch exe")

    def capture_print_window_bgra(self, hwnd, flags=be.PW_RENDERFULLCONTENT):
        return b"", 0, 0


class LoginEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.backend = _FakeBossBackendForMonitor()
        self.backend.list_display_monitors = lambda: []
        self.win = self.backend.windows[0] = replace(self.backend.windows[0], width=1280, height=720)
        self.business = be.DocumentInfo((1,), "https://www.zhipin.com/web/client/recommend", self.win.hwnd)
        self.login = be.DocumentInfo((2,), "file:///fixture/index.html#/login", self.win.hwnd)
        self.docs = self.backend.docs_by_hwnd[self.win.hwnd] = [self.business]
        self.boss = be.BossElectronAdapter(backend=self.backend)
        self.alerts, self.freezes = [], []
        self.monitor = am.AnomalyMonitor(
            boss_adapter=self.boss, is_hosting_active=lambda: True, on_alert=self.alerts.append,
            on_freeze=lambda alert, run_id: self.freezes.append(alert),
        )

    def test_720p_all_offscreen_is_not_logout_and_cannot_authorize_actions(self):
        self.docs[:] = [replace(d, is_offscreen=True) for d in (self.business, self.login)]
        state = self.boss.detect_state(ax_timeout_s=0)
        self.assertEqual(state["state"], "login_page")  # existing action gate remains closed
        self.assertEqual(state["visible_document_state"], "unknown")
        poll = self.monitor.inspect_once(_background=True)
        self.assertFalse(poll.screen_clear)
        self.assertIsNone(poll.alert)
        self.assertEqual(poll.review_code, "workbench_unconfirmed")
        gate = self.monitor.inspect_once()
        self.assertTrue(gate.anomaly_detected)
        self.assertFalse(gate.screen_clear)
        self.assertEqual(gate.alert.code, am.AnomalyCode.WORKBENCH_UNCONFIRMED)
        self.assertFalse(gate.alert.send_toast or gate.alert.play_sound)
        self.assertFalse(self.monitor.check_before_resume()["can_resume"])
        self.assertFalse(self.monitor.clear_if_resolved()["resolved"])
        self.assertIsNone(self.monitor.active_alert)
        self.assertEqual((self.alerts, self.freezes), ([], []))
        self.docs[:] = [self.business]
        self.assertTrue(self.monitor.inspect_once().screen_clear)

    def test_legacy_or_loading_state_without_route_cannot_invent_a_login_signal(self):
        for state in ("login_page", "loading", "unknown"):
            snapshot = am.BossSignalSnapshot(boss_state=state, document_urls=[self.login.url],
                                             login_document_urls=[])
            self.assertIsNone(am.detect_anomaly_from_snapshot(snapshot))
            monitor = am.AnomalyMonitor(collector=_StubCollector(snapshot))
            self.assertEqual(monitor.check_before_resume()["review_code"], "workbench_unconfirmed")
            self.assertIsNone(monitor.active_alert)

    def test_window_replaced_during_popup_scan_blocks_without_expiry(self):
        windows = iter([[self.win], [replace(self.win, hwnd=self.win.hwnd + 1)]])
        self.backend.list_top_windows = lambda pids: next(windows)
        result = self.monitor.inspect_once()
        self.assertEqual(result.alert.code, am.AnomalyCode.WORKBENCH_UNCONFIRMED)
        self.assertFalse(result.screen_clear)
        self.assertEqual((self.alerts, self.freezes), ([], []))

    def test_visible_login_freezes_and_unknown_does_not_clear_latch(self):
        self.docs[:] = [self.login]
        result = self.monitor.inspect_once()
        self.assertEqual(result.alert.code, am.AnomalyCode.LOGIN_EXPIRED)
        self.assertEqual(result.alert.source, "webview_url")
        self.assertEqual((len(self.alerts), len(self.freezes)), (1, 1))
        self.docs[:] = [replace(self.business, url="about:blank")]
        self.assertFalse(self.monitor.clear_if_resolved()["resolved"])
        self.assertIs(self.monitor.active_alert, result.alert)
        self.docs[:] = [self.business]
        self.assertTrue(self.monitor.check_before_resume()["can_resume"])

    def test_unknown_with_explicit_logout_or_verification_still_freezes(self):
        for text, code in (("账号已下线", am.AnomalyCode.LOGIN_EXPIRED),
                           ("拖动滑块", am.AnomalyCode.HUMAN_VERIFICATION_REQUIRED)):
            snapshot = am.BossSignalSnapshot(boss_state="unknown", webview_texts=[text])
            monitor = am.AnomalyMonitor(collector=_StubCollector(snapshot),
                                        on_freeze=lambda alert, run_id: self.freezes.append(alert))
            self.assertEqual(monitor.inspect_once(_background=True).alert.code, code)
            self.assertEqual(monitor.active_alert.code, code)
        self.assertEqual(len(self.freezes), 2)


class AnomalyMonitorTests(unittest.TestCase):
    def test_hidden_login_document_does_not_expire_visible_workbench(self):
        backend = _FakeBossBackendForMonitor()
        hwnd = backend.windows[0].hwnd
        workbench = be.DocumentInfo(
            runtime_id=(1,), url="https://www.zhipin.com/web/client/recommend", source_hwnd=hwnd,
        )
        login = be.DocumentInfo(
            runtime_id=(2,), url="https://www.zhipin.com/web/user/passport",
            source_hwnd=hwnd, is_offscreen=True,
        )
        docs = backend.docs_by_hwnd[hwnd] = [workbench]
        boss = be.BossElectronAdapter(backend=backend)
        collector = am.BossElectronSignalCollector(boss)
        monitor = am.AnomalyMonitor(collector=collector, is_hosting_active=lambda: False)

        self.assertFalse(monitor.inspect_once().anomaly_detected)
        docs.append(login)
        self.assertEqual(collector.collect().boss_state, "workbench_ready")
        self.assertFalse(monitor.inspect_once().anomaly_detected)

        popup = replace(backend.windows[0], hwnd=hwnd + 1, title="Fixture popup")
        backend.windows.append(popup)
        backend.docs_by_hwnd[popup.hwnd] = [replace(login, source_hwnd=popup.hwnd, is_offscreen=False)]
        self.assertFalse(monitor.inspect_once().anomaly_detected)

        login.is_offscreen = False
        self.assertEqual(monitor.inspect_once().alert.code, am.AnomalyCode.LOGIN_EXPIRED)

    def test_web_login_route_never_counts_as_first_workbench(self):
        def snapshot(*urls):
            docs = [be.DocumentInfo(runtime_id=(i,), url=url, source_hwnd=1) for i, url in enumerate(urls)]
            return am.BossSignalSnapshot(
                boss_state=be.BossElectronAdapter.classify_documents(docs),
                document_urls=list(urls),
            )

        shell = "file:///fixture/index.html#/main/webview"
        login = snapshot("https://www.zhipin.com/web/user/passport?fixture=1")
        self.assertEqual(login.boss_state, "login_page")
        self.assertEqual(snapshot(shell, *login.document_urls).boss_state, "login_page")
        collector = _StubCollector(login)
        alerts = []
        monitor = am.AnomalyMonitor(collector=collector, is_hosting_active=lambda: False, on_alert=alerts.append)
        for _ in range(2):
            self.assertFalse(monitor.inspect_once().anomaly_detected)
        collector.snapshot = snapshot("https://www.zhipin.com/")
        self.assertFalse(monitor.inspect_once().anomaly_detected)
        collector.snapshot = login
        self.assertFalse(monitor.inspect_once().anomaly_detected)
        collector.snapshot = snapshot(shell, "https://www.zhipin.com/web/client/recommend")
        self.assertFalse(monitor.inspect_once().anomaly_detected)
        collector.snapshot = login
        self.assertEqual(monitor.inspect_once().alert.code, am.AnomalyCode.LOGIN_EXPIRED)
        self.assertTrue(monitor.inspect_once().deduplicated)
        self.assertEqual(len(alerts), 1)

        collector.snapshot = snapshot(
            shell, *login.document_urls, "https://www.zhipin.com/web/user/safe/verify",
        )
        first_login = am.AnomalyMonitor(collector=collector, is_hosting_active=lambda: False)
        self.assertEqual(first_login.inspect_once().alert.code, am.AnomalyCode.HUMAN_VERIFICATION_REQUIRED)

    def test_first_login_is_quiet_and_later_logout_is_immediate(self):
        login = am.BossSignalSnapshot(
            boss_state="login_page",
            document_urls=["file:///<path>/index.html#/login"],
            webview_texts=["扫码登录", "发送验证码"],
        )
        alerts = []
        collector = _StubCollector()
        monitor = am.AnomalyMonitor(
            collector=collector,
            is_hosting_active=lambda: False,
            on_alert=alerts.append,
        )
        for snapshot in (
            am.BossSignalSnapshot(boss_state="not_running"),
            login,
            am.BossSignalSnapshot(boss_state="workbench_ready"),
        ):
            collector.snapshot = snapshot
            self.assertFalse(monitor.inspect_once().anomaly_detected)
        self.assertEqual(alerts, [])
        collector.snapshot = login
        self.assertEqual(monitor.inspect_once().alert.code, am.AnomalyCode.LOGIN_EXPIRED)
        self.assertEqual(len(alerts), 1)

    def test_verification_on_first_login_freezes_immediately_and_latches(self):
        alerts = []
        freezes = []
        collector = _StubCollector(
            am.BossSignalSnapshot(boss_state="login_page", webview_texts=["拖动滑块"]),
        )
        hosting = False
        monitor = am.AnomalyMonitor(
            collector=collector,
            is_hosting_active=lambda: hosting,
            on_alert=alerts.append,
            on_freeze=lambda alert, run_id: freezes.append(alert),
        )
        alert = monitor.inspect_once().alert
        self.assertEqual(alert.code, am.AnomalyCode.HUMAN_VERIFICATION_REQUIRED)
        hosting = True
        collector.snapshot = am.BossSignalSnapshot(boss_state="not_running")
        self.assertIs(monitor.inspect_once().alert, alert)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(len(freezes), 1)

    def test_first_observation_can_still_detect_explicit_logout_or_block_preflight(self):
        logout = am.BossSignalSnapshot(boss_state="login_page", webview_texts=["账号已下线"])
        monitor = am.AnomalyMonitor(
            collector=_StubCollector(logout), is_hosting_active=lambda: False,
        )
        self.assertEqual(monitor.inspect_once().alert.code, am.AnomalyCode.LOGIN_EXPIRED)
        monitor = am.AnomalyMonitor(
            collector=_StubCollector(am.BossSignalSnapshot(boss_state="login_page")),
            is_hosting_active=lambda: False,
        )
        self.assertFalse(monitor.check_before_resume()["can_resume"])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db_path = self.root / "ledger.sqlite3"
        self.profile = self.root / "仓管.md"
        self.profile.write_text(
            TEMPLATE.replace("{{岗位名称}}", "仓管").replace("### 1. 初筛词库\n", "### 1. 初筛词库\n\n仓管\n", 1),
            encoding="utf-8",
        )

    def _create_running_run(self) -> str:
        with contextlib.closing(ledger.connect(self.db_path)) as db:
            out = io.StringIO()
            prev = ledger.PROFILE_ROOT
            ledger.PROFILE_ROOT = self.root
            try:
                with contextlib.redirect_stdout(out):
                    ledger.start(
                        db,
                        argparse.Namespace(
                            profile=self.profile,
                            target=20,
                            max_views=50,
                            short_view_wait=True,
                            min_score=70,
                        ),
                    )
            finally:
                ledger.PROFILE_ROOT = prev
        return ledger.json.loads(out.getvalue())["run_id"]

    def test_detects_all_six_anomaly_codes_and_avoids_login_sms_false_positive(self):
        # 1. Human verification via webview text keywords
        for keyword in ("请完成人机验证", "向右拖动滑块完成拼图", "安全验证", "图形验证", "行为验证"):
            snap = am.BossSignalSnapshot(
                boss_state="workbench_ready",
                webview_texts=["推荐牛人", keyword],
                boss_on_secondary_display=True,
            )
            alert = am.detect_anomaly_from_snapshot(snap)
            self.assertIsNotNone(alert, keyword)
            self.assertEqual(alert.code, am.AnomalyCode.HUMAN_VERIFICATION_REQUIRED)
            self.assertEqual(alert.severity, "critical")
            self.assertTrue(alert.requires_manual_resume)
            self.assertTrue(alert.play_sound)
            self.assertTrue(alert.send_toast)
            self.assertTrue(alert.boss_on_secondary_display)

        # 1b. Human verification via same-PID popup window
        popup_snap = am.BossSignalSnapshot(
            boss_state="workbench_ready",
            popup_windows=[{"title": "安全验证", "is_visible": True, "texts": ["请拖动滑块验证"]}],
        )
        popup_alert = am.detect_anomaly_from_snapshot(popup_snap)
        self.assertEqual(popup_alert.code, am.AnomalyCode.HUMAN_VERIFICATION_REQUIRED)
        self.assertEqual(popup_alert.source, "popup_window")

        # 2. Login expired (#/login with normal SMS "发送验证码" must NOT false-positive as CAPTCHA)
        login_snap = am.BossSignalSnapshot(
            boss_state="login_page",
            document_urls=["file:///<path>/app.asar/index.html#/login"],
            webview_texts=["登录/注册", "发送验证码", "扫码登录"],
        )
        login_alert = am.detect_anomaly_from_snapshot(login_snap)
        self.assertEqual(login_alert.code, am.AnomalyCode.LOGIN_EXPIRED)

        # 3. Rate limited
        rate_snap = am.BossSignalSnapshot(
            boss_state="workbench_ready",
            platform_notice_texts=["提示", "今日打招呼上限已满，操作频繁请明日再试"],
        )
        rate_alert = am.detect_anomaly_from_snapshot(rate_snap)
        self.assertEqual(rate_alert.code, am.AnomalyCode.RATE_LIMITED)

        # 4. Window lost
        lost_snap = am.BossSignalSnapshot(boss_state="not_running")
        lost_alert = am.detect_anomaly_from_snapshot(lost_snap)
        self.assertEqual(lost_alert.code, am.AnomalyCode.WINDOW_LOST)

        # 5. Capture black frame
        black_snap = am.BossSignalSnapshot(
            boss_state="workbench_ready",
            screenshot_result={"ok": False, "reason": "blank_or_flat_frame:nonzero_pixel_ratio=0.000000<0.01"},
        )
        black_alert = am.detect_anomaly_from_snapshot(black_snap)
        self.assertEqual(black_alert.code, am.AnomalyCode.CAPTURE_BLACK_FRAME)

        # 6. Selector mismatch
        mismatch_snap = am.BossSignalSnapshot(
            boss_state="workbench_ready",
            selector_check_ok=False,
            selector_mismatch_detail="recommend-list missing after BOSS update",
        )
        mismatch_alert = am.detect_anomaly_from_snapshot(mismatch_snap)
        self.assertEqual(mismatch_alert.code, am.AnomalyCode.SELECTOR_MISMATCH)

    def test_human_verification_freezes_ledger_zero_uia_actions_and_deduplicates(self):
        run_id = self._create_running_run()
        backend = _FakeBossBackendForMonitor()
        # Add a same-PID verification popup and webview containing forbidden-action elements
        captcha_node = _NoActionElement(
            control_type=be.CT_GROUP,
            children=[
                _NoActionElement(control_type=be.CT_TEXT, name="请完成安全验证，向右滑动完成拼图"),
                _NoActionElement(control_type=be.CT_BUTTON, name="滑块验证"),
            ],
        )
        backend.docs_by_hwnd[0x3102A] = [
            be.DocumentInfo(
                runtime_id=(1, 1),
                url="file:///C:/APP/BOSS/resources/app.asar/index.html#/main/webview",
                source_hwnd=0x3102A,
            ),
            be.DocumentInfo(
                runtime_id=(1, 2),
                url="https://www.zhipin.com/web/client/recommend",
                source_hwnd=0x3102A,
                element=captcha_node,
            ),
        ]
        adapter = be.BossElectronAdapter(backend=backend)
        alerts_received: list[dict] = []
        freezes_received: list[tuple[dict, str | None]] = []

        base_time = datetime(2026, 12, 10, 9, 45, 0, tzinfo=timezone.utc)
        tick = [0]

        def fake_clock():
            tick[0] += 1
            return base_time + timedelta(seconds=tick[0])

        monitor = am.AnomalyMonitor(
            boss_adapter=adapter,
            db_path=self.db_path,
            get_active_run_id=lambda: run_id,
            on_alert=alerts_received.append,
            on_freeze=lambda alert, rid: freezes_received.append((alert, rid)),
            clock_fn=fake_clock,
        )

        # First detection: freezes ledger immediately, emits structured alert once, zero UIA clicks
        r1 = monitor.inspect_once()
        self.assertTrue(r1.anomaly_detected)
        self.assertTrue(r1.emitted)
        self.assertFalse(r1.deduplicated)
        self.assertTrue(r1.frozen)
        self.assertEqual(len(alerts_received), 1)
        self.assertEqual(len(freezes_received), 1)

        # Verify exact event.health_alert schema
        payload = alerts_received[0]
        for key in (
            "severity",
            "code",
            "title",
            "detail",
            "requires_manual_resume",
            "play_sound",
            "send_toast",
            "boss_on_secondary_display",
            "detected_at",
        ):
            self.assertIn(key, payload)
        self.assertEqual(payload["severity"], "critical")
        self.assertEqual(payload["code"], "human_verification_required")
        self.assertEqual(payload["title"], "检测到人机验证，已自动暂停托管")
        self.assertTrue(payload["requires_manual_resume"])
        self.assertTrue(payload["play_sound"])
        self.assertTrue(payload["send_toast"])
        self.assertTrue(payload["boss_on_secondary_display"])

        # Verify ledger was atomically frozen with pause_reason and generation bump
        with contextlib.closing(ledger.connect(self.db_path)) as db:
            self.assertEqual(ledger.control_state(db, run_id), "paused")
            self.assertEqual(ledger.pause_reason(db, run_id), "human_verification_required")
            self.assertGreaterEqual(ledger.run_row(db, run_id)["generation"], 1)
            audit_rows = db.execute(
                "SELECT event, detail FROM run_audit WHERE run_id=? AND event='anomaly_freeze'",
                (run_id,),
            ).fetchall()
            self.assertEqual(len(audit_rows), 1)
            self.assertEqual(audit_rows[0]["detail"], "human_verification_required")

        # Repeated polls while unresolved: deduplicated, NO alert spam!
        for _ in range(5):
            rn = monitor.inspect_once()
            self.assertTrue(rn.anomaly_detected)
            self.assertFalse(rn.emitted)
            self.assertTrue(rn.deduplicated)
        self.assertEqual(len(alerts_received), 1)

    def test_runner_checkpoint_blocks_all_uia_actions_on_human_verification(self):
        run_id = self._create_running_run()
        collector = _StubCollector(
            am.BossSignalSnapshot(
                boss_state="workbench_ready",
                webview_texts=["请完成人机验证"],
            )
        )
        monitor = am.AnomalyMonitor(
            collector=collector,
            db_path=self.db_path,
            get_active_run_id=lambda: run_id,
        )

        class _ForbiddenWorkflowAdapter:
            def select(self, *args, **kwargs):
                raise AssertionError("Runner must NOT call select() when human verification is active!")

            def close(self):
                raise AssertionError("Runner must NOT call close() when human verification is active!")

        with contextlib.closing(ledger.connect(self.db_path)) as db:
            runner = workflow_runner.Runner(
                db,
                run_id,
                _ForbiddenWorkflowAdapter(),
                self.root,
                anomaly_monitor=monitor,
            )
            status = runner.step()
            self.assertEqual(status["state"], "paused")
            self.assertEqual(status["health_alert"]["code"], "human_verification_required")
            self.assertEqual(ledger.control_state(db, run_id), "paused")
            self.assertEqual(ledger.pause_reason(db, run_id), "human_verification_required")

    def test_resume_gate_rejects_while_captcha_present_and_allows_after_clear(self):
        run_id = self._create_running_run()
        collector = _StubCollector(
            am.BossSignalSnapshot(
                boss_state="workbench_ready",
                webview_texts=["滑块验证：请向右拖动滑块"],
                boss_on_secondary_display=True,
            )
        )
        emitted: list[dict] = []
        monitor = am.AnomalyMonitor(
            collector=collector,
            db_path=self.db_path,
            get_active_run_id=lambda: run_id,
            on_alert=emitted.append,
        )

        # Trigger initial freeze + alert
        monitor.inspect_once()
        self.assertEqual(len(emitted), 1)

        # Acknowledge stops urgent nag but does NOT clear active_alert
        ack = monitor.acknowledge()
        self.assertTrue(ack["acknowledged"])
        self.assertTrue(monitor.active_alert_dict()["acknowledged"])

        # Blind resume attempt while CAPTCHA is still on screen -> REJECTED + reminder pushed
        gate_blocked = monitor.check_before_resume(run_id=run_id)
        self.assertFalse(gate_blocked["can_resume"])
        self.assertEqual(gate_blocked["reason"], "anomaly_still_active")
        self.assertEqual(gate_blocked["alert"]["code"], "human_verification_required")
        self.assertTrue(gate_blocked["alert"]["reminder"])
        self.assertEqual(len(emitted), 2)

        # User completes verification manually -> screen clears
        collector.snapshot = am.BossSignalSnapshot(
            boss_state="workbench_ready",
            document_urls=["https://www.zhipin.com/web/client/recommend"],
            webview_texts=["推荐牛人", "打招呼"],
            boss_on_secondary_display=False,
        )

        # Passive poll sees screen clear, but active_alert stays latched until explicit resume/self_check
        passive = monitor.inspect_once()
        self.assertFalse(passive.anomaly_detected)
        self.assertTrue(passive.screen_clear)
        self.assertIsNotNone(monitor.active_alert)

        # Resume gate confirms verification is gone -> clears alert and allows resume
        gate_ok = monitor.check_before_resume(run_id=run_id)
        self.assertTrue(gate_ok["can_resume"])
        self.assertTrue(gate_ok["cleared"])
        self.assertEqual(gate_ok["cleared_code"], "human_verification_required")
        self.assertIsNone(monitor.active_alert)

    def test_rate_notice_freezes_only_the_running_ledger_generation(self):
        run_id = self._create_running_run()
        emitted = []
        monitor = am.AnomalyMonitor(
            collector=_StubCollector(am.BossSignalSnapshot(platform_notice_texts=["今日打招呼次数已达上限"])),
            db_path=self.db_path,
            get_active_run_id=lambda: run_id,
            on_alert=emitted.append,
        )
        self.assertTrue(monitor.inspect_once().frozen)
        monitor.inspect_once()
        with contextlib.closing(ledger.connect(self.db_path)) as db:
            self.assertEqual(ledger.control_state(db, run_id), "paused")
            self.assertEqual(ledger.pause_reason(db, run_id), "rate_limited")
            freezes = db.execute(
                "SELECT COUNT(*) FROM run_audit WHERE run_id=? AND event='anomaly_freeze'", (run_id,),
            ).fetchone()[0]
        self.assertEqual(freezes, 1)
        self.assertEqual(len(emitted), 1)

    def test_timed_out_stop_does_not_restart_a_second_listener_or_publish_an_old_result(self):
        entered, release = threading.Event(), threading.Event()
        rate = am.BossSignalSnapshot(platform_notice_texts=["操作过于频繁，请稍后再试"])
        emitted = []

        class BlockedCollector:
            def collect(self, **_kwargs):
                entered.set()
                release.wait(timeout=2)
                return rate

        monitor = am.AnomalyMonitor(collector=BlockedCollector(), on_alert=emitted.append)
        monitor.start()
        try:
            self.assertTrue(entered.wait(timeout=2))
            worker = monitor._thread
            monitor.stop(timeout_s=0.01)
            monitor.start()
            self.assertIs(monitor._thread, worker)
        finally:
            release.set()
            monitor.stop()
        self.assertEqual(emitted, [])
        self.assertIsNone(monitor.active_alert)
        self.assertFalse(monitor.status()["running"])

    def test_background_monitor_thread_detects_and_stops_cleanly(self):
        run_id = self._create_running_run()
        event = threading.Event()
        emitted: list[dict] = []

        def on_alert(alert: dict):
            emitted.append(alert)
            event.set()

        collector = _StubCollector(
            am.BossSignalSnapshot(
                boss_state="workbench_ready",
                popup_windows=[{"title": "行为验证", "is_visible": True, "texts": ["请完成拼图验证"]}],
            )
        )
        monitor = am.AnomalyMonitor(
            collector=collector,
            interval_seconds=0.05,
            db_path=self.db_path,
            get_active_run_id=lambda: run_id,
            on_alert=on_alert,
        )
        monitor.start()
        try:
            self.assertTrue(event.wait(timeout=2.0), "background monitor did not detect anomaly in time")
            time.sleep(0.15)  # allow multiple poll intervals to verify deduplication
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0]["code"], "human_verification_required")
            self.assertGreaterEqual(collector.calls, 2)
        finally:
            monitor.stop()
        self.assertFalse(monitor.status()["running"])


if __name__ == "__main__":
    unittest.main()
