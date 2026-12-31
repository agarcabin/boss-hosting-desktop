"""0.3.1-beta.20 regression tests:
1) greeting_receipt_pending root cause fix (dispatch exception + receipt verification + card fallback + i18n)
2) boss_window_lost_check_enabled toggle end-to-end (default True, skips window_lost when False,
   retains CAPTCHA/login_expired/rate_limited/boss_app_error, clears active window_lost alert on disable)
3) Full-repo version alignment for 0.3.1-beta.20 / app.manifest 0.3.1.20.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
for p in (str(ENGINE_DIR), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from adapters import boss_electron as be  # noqa: E402
import anomaly_monitor as am  # noqa: E402
import config_provider as cp  # noqa: E402
import electron_greeting_loop as egl  # noqa: E402
from hosting_sidecar import server as sidecar_server  # noqa: E402
import updater as updater_mod  # noqa: E402


class _FakePattern:
    def __init__(self, *, default_action: str = "按", on_action=None):
        self.CurrentDefaultAction = default_action
        self._on_action = on_action

    def DoDefaultAction(self):
        if self._on_action:
            return self._on_action()

    def Invoke(self):
        if self._on_action:
            return self._on_action()


class _FakeNode:
    def __init__(
        self,
        *,
        name: str = "",
        control_type: int = be.CT_BUTTON,
        automation_id: str = "",
        class_name: str = "",
        bounds: tuple[int, int, int, int] = (800, 100, 120, 36),
        default_action: str = "按",
        on_legacy=None,
        on_invoke=None,
        children=None,
        offscreen: bool = False,
    ):
        self.CurrentName = name
        self.CurrentControlType = control_type
        self.CurrentAutomationId = automation_id
        self.CurrentClassName = class_name
        self.CurrentIsOffscreen = offscreen
        x, y, w, h = bounds
        self.CurrentBoundingRectangle = SimpleNamespace(left=x, top=y, right=x + w, bottom=y + h)
        self._legacy = _FakePattern(default_action=default_action, on_action=on_legacy)
        self._invoke = _FakePattern(default_action=default_action, on_action=on_invoke)
        self.children = list(children or [])

    def GetCurrentPattern(self, pat_id: int):
        if pat_id == be.PAT_LEGACY:
            return self._legacy
        if pat_id == be.PAT_INVOKE:
            return self._invoke
        return None


class _FakeWalker:
    def GetFirstChildElement(self, node):
        ch = getattr(node, "children", [])
        return ch[0] if ch else None

    def GetLastChildElement(self, node):
        ch = getattr(node, "children", [])
        return ch[-1] if ch else None

    def GetNextSiblingElement(self, node):
        return None


class TestBeta20GreetingReceiptFix(unittest.TestCase):
    def test_extract_resume_overlay_prefers_clickable_button_over_ancestor_wrapper_and_supports_yigoutong(self):
        ancestor_btn = _FakeNode(
            name="打招呼",
            bounds=(100, 50, 900, 700),
            default_action="点击祖先实体",
        )
        real_btn = _FakeNode(
            name="打招呼",
            bounds=(880, 120, 110, 36),
            default_action="按",
        )
        dialog = _FakeNode(
            name="",
            control_type=be.CT_GROUP,
            automation_id="boss-dynamic-dialog-123",
            bounds=(50, 20, 1000, 760),
            children=[ancestor_btn, real_btn],
        )
        # Provide sibling traversal on fake walker
        class _TreeWalker:
            def __init__(self, parent_map):
                self._parent_map = parent_map

            def GetFirstChildElement(self, node):
                ch = getattr(node, "children", [])
                return ch[0] if ch else None

            def GetLastChildElement(self, node):
                ch = getattr(node, "children", [])
                return ch[-1] if ch else None

            def GetNextSiblingElement(self, node):
                p = self._parent_map.get(id(node))
                if p is None:
                    return None
                idx = p.children.index(node)
                return p.children[idx + 1] if idx + 1 < len(p.children) else None

        rec_doc = _FakeNode(control_type=be.CT_DOCUMENT, bounds=(0, 0, 1200, 800), children=[dialog])
        pmap = {id(dialog): rec_doc, id(ancestor_btn): dialog, id(real_btn): dialog}
        ov = be.extract_resume_overlay(rec_doc, walker=_TreeWalker(pmap))
        self.assertIsNotNone(ov)
        assert ov is not None
        self.assertIs(ov.greeting_button, real_btn)
        self.assertEqual(ov.greeting_button_name, "打招呼")
        self.assertFalse(ov.greeted)

        # Flip to 已沟通 -> recognized as greeted=True
        real_btn.CurrentName = "已沟通"
        ov2 = be.extract_resume_overlay(rec_doc, walker=_TreeWalker(pmap))
        self.assertIsNotNone(ov2)
        assert ov2 is not None
        self.assertEqual(ov2.greeting_button_name, "已沟通")
        self.assertTrue(ov2.greeted)

    def test_prepare_greeting_dispatch_prefers_invoke_when_legacy_is_ancestor_only(self):
        calls: list[str] = []
        btn = _FakeNode(
            name="打招呼",
            default_action="点击祖先实体",
            on_legacy=lambda: calls.append("legacy"),
            on_invoke=lambda: calls.append("invoke"),
        )
        fn = egl.ElectronGreetingLoop._prepare_greeting_dispatch(btn)
        self.assertIsNotNone(fn)
        assert fn is not None
        self.assertEqual(getattr(fn, "dispatch_route", ""), "invoke_pattern")
        fn()
        self.assertEqual(calls, ["invoke"])

    def test_dispatch_exception_still_verifies_receipt_and_confirms_sent_without_double_click(self):
        """Regression for 02:33:59 incident: Chromium UIA COMError after click already succeeded
        must verify the receipt and resolve 'sent' instead of blindly halting with greeting_receipt_pending."""
        calls: list[str] = []
        btn = _FakeNode(name="打招呼", default_action="按")

        def _click_and_throw():
            calls.append("click")
            # Simulate DOM mutating to 继续沟通 mid-COM call and COM returning an error
            btn.CurrentName = "继续沟通"
            raise RuntimeError("COMError(-2147220991, UIA_E_ELEMENTNOTAVAILABLE)")

        btn._legacy._on_action = _click_and_throw

        ov = be.ResumeOverlay(
            dialog_element=object(),
            dialog_automation_id="boss-dynamic-dialog-abc",
            dialog_bounds={"x": 0, "y": 0, "width": 1000, "height": 760},
            native_geek_id="geek-demo-001",
            native_account_id="acc-001",
            greeting_button=btn,
            greeting_button_name="打招呼",
            greeted=False,
        )
        flipped_ov = be.ResumeOverlay(
            dialog_element=object(),
            dialog_automation_id="boss-dynamic-dialog-abc",
            dialog_bounds={"x": 0, "y": 0, "width": 1000, "height": 760},
            native_geek_id="geek-demo-001",
            native_account_id="acc-001",
            greeting_button=btn,
            greeting_button_name="继续沟通",
            greeted=True,
        )

        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.config = SimpleNamespace(receipt_timeout_s=0.5, poll_interval_s=0.05, quota_store=object())
        loop.boss = Mock()
        loop.boss.detect_state = Mock()
        loop.boss.extract_resume_overlay = Mock(return_value=flipped_ov)
        loop._pre_action_gate = Mock()
        loop._monotonic = Mock(side_effect=[0.0, 0.05, 0.1])
        loop._sleep = Mock()
        logs: list[tuple[str, str]] = []
        loop._emit_log = lambda level, msg, **kw: logs.append((level, msg))

        dispatch = egl.ElectronGreetingLoop._prepare_greeting_dispatch(btn)
        assert dispatch is not None
        dispatch_err = None
        try:
            dispatch()
        except Exception as exc:
            dispatch_err = type(exc).__name__
        self.assertEqual(dispatch_err, "RuntimeError")
        status, reason = loop._verify_greeting_receipt(
            ov,
            dispatch_route=getattr(dispatch, "dispatch_route", ""),
            dispatch_error=dispatch_err,
        )
        self.assertEqual(status, "sent")
        self.assertIn("继续沟通", reason)
        self.assertEqual(len(calls), 1)
        self.assertTrue(any("greeting_receipt_confirmed_after_dispatch_error" in m for _, m in logs))

    def test_slow_receipt_rechecks_incomplete_identity_without_dispatch(self):
        from dataclasses import replace
        original = be.ResumeOverlay(dialog_element=object(), dialog_automation_id="dialog",
            dialog_bounds={}, native_account_id="a", native_geek_id="g")
        partial = replace(original, native_geek_id="")
        sent = replace(original, greeted=True, greeting_button_name="继续沟通")
        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.config = SimpleNamespace(receipt_timeout_s=18, poll_interval_s=.1, quota_store=object())
        loop.boss = Mock()
        loop.boss.extract_resume_overlay.side_effect = [partial, sent]
        loop._monotonic = Mock(side_effect=[0, 6.75, 13.5, 14])
        loop._pre_action_gate = loop._sleep = loop._emit_log = Mock()
        self.assertEqual(loop._verify_greeting_receipt(original)[0], "sent")
        loop.boss.dispatch_action.assert_not_called()
        loop._monotonic = lambda: 0
        loop.boss.extract_resume_overlay.side_effect = [replace(sent, native_geek_id="other")]
        self.assertEqual(loop._verify_greeting_receipt(original)[0], "unknown")

    def test_exit_event_only_for_real_exit_in_current_session(self):
        from unittest.mock import patch
        import threading
        srv = SimpleNamespace(boss=Mock(), _presence_stop=Mock(), _exit_with_boss=True,
                              _render_restarting=threading.Event(), emit_event=Mock(return_value=1))
        srv._presence_stop.wait.side_effect = [False] * 6 + [True]
        proc = SimpleNamespace(exe="boss-zhipin.exe", pid=42)
        daemon = SimpleNamespace(exe="daemon.exe", pid=41)
        srv.boss.backend.list_boss_processes.side_effect = [
            [], [proc], OSError(), [daemon], [], []
        ]
        with patch("boss_install.same_session", return_value=True), patch(
            "boss_install.wait_for_processes", return_value=True
        ), patch.object(sidecar_server.time, "monotonic", side_effect=[0, 2, 3, 7, 7.1, 7.21]):
            sidecar_server.SidecarServer._watch_boss_exit(srv)
        srv.emit_event.assert_called_once_with("event.boss_process_exited", {})

    def test_render_restart_does_not_exit_host(self):
        import threading
        from unittest.mock import patch
        restarting = threading.Event()
        srv = SimpleNamespace(boss=Mock(), _presence_stop=Mock(), _exit_with_boss=True,
                              _render_restarting=restarting, emit_event=Mock(return_value=1))
        proc = SimpleNamespace(exe="boss-zhipin.exe", pid=42)
        states = iter([False, True, True, False, False])
        def wait(delay):
            flag = next(states, None)
            if flag is None:
                return True
            (restarting.set if flag else restarting.clear)()
            return False
        srv._presence_stop.wait.side_effect = wait
        srv.boss.backend.list_boss_processes.side_effect = [[proc], [], []]
        with patch("boss_install.same_session", return_value=True), patch(
                "boss_install.wait_for_processes", return_value=True), patch.object(
                    sidecar_server.time, "monotonic", side_effect=[0, 1, 2, 3, 4]):
            sidecar_server.SidecarServer._watch_boss_exit(srv)
        srv.emit_event.assert_not_called()

    def test_slow_overlay_rechecks_before_background_close(self):
        from dataclasses import replace
        ov = be.ResumeOverlay(dialog_element=object(), dialog_automation_id="dialog",
            dialog_bounds={"width": 500}, native_account_id="a", native_geek_id="g", close_button=object())
        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.config = SimpleNamespace(close_overlay_timeout_s=15, poll_interval_s=.2)
        loop._pre_action_gate_recent = Mock()
        loop.boss = Mock(spec=be.BossElectronAdapter)
        loop.boss.dispatch_action_once.return_value = {"ok": True}
        loop.boss.extract_resume_overlay.side_effect = [ov, ov, None]
        loop._monotonic = Mock(side_effect=[0, 1, 7, 9])
        self.assertTrue(loop._close_resume_overlay(ov))
        loop.boss.dismiss_resume_overlay_fallback.assert_called_once_with(ov, prefer_render=True)
        loop.boss.extract_resume_overlay.side_effect = [replace(ov, native_geek_id="other")]
        loop._monotonic = lambda: 0
        self.assertFalse(loop._close_resume_overlay(ov))
        loop.boss.dispatch_action_once.assert_called_once()

    def test_discover_custom_path(self):
        from boss_install import executable_at, EXE
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "custom directory"
            folder.mkdir()
            uninstall = f'"{folder / "Uninstall boss-zhipin.exe"}" /allusers'
            self.assertIsNone(executable_at(uninstall))
            (folder / EXE).touch()
            self.assertEqual(executable_at(uninstall), folder / EXE)
            self.assertEqual(executable_at(f'"{folder / EXE}",0'), folder / EXE)

    def test_relaunch_or_unknown_session_cancels_pending_exit(self):
        from boss_install import ExitWatch
        watch = ExitWatch()
        for now, running in [(0, True), (1, False), (1.12, True), (2, False),
                             (2.18, None), (2.4, False), (2.59, False)]:
            self.assertFalse(watch.poll(running, True, now))
        self.assertTrue(watch.poll(False, True, 2.61))
        self.assertFalse(watch.poll(False, False, 3))
        self.assertFalse(watch.poll(False, True, 4))

    def test_boss_exit_grace(self):
        from boss_install import ExitWatch
        w = ExitWatch()
        for now, running in [(0, False), (10, True), (11, False), (15, True),
                             (17, False), (22, None), (26, False)]:
            self.assertFalse(w.poll(running, True, now))
        self.assertTrue(w.poll(False, True, 32))
        self.assertFalse(w.poll(False, False, 33))
        self.assertFalse(w.poll(False, True, 40))

    def test_verify_greeting_receipt_confirms_via_unique_card_when_overlay_auto_closes(self):
        ov = be.ResumeOverlay(
            dialog_element=object(),
            dialog_automation_id="boss-dynamic-dialog-xyz",
            dialog_bounds={"x": 0, "y": 0, "width": 1000, "height": 760},
            native_geek_id="geek-card-99",
            native_account_id="acc-001",
            greeting_button=_FakeNode(name="打招呼"),
            greeting_button_name="打招呼",
            greeted=False,
        )
        expected_card = be.RecommendCard(
            row_index=0,
            card_index=0,
            element=object(),
            action_button=None,
            action_name="打招呼",
            greeted=False,
            is_offscreen=False,
            bounds={"x": 0, "y": 0, "width": 800, "height": 120},
            texts=["测试候选人", "30岁", "本科"],
            native_geek_id="geek-card-99",
        )
        flipped_card = be.RecommendCard(
            row_index=0,
            card_index=0,
            element=object(),
            action_button=None,
            action_name="继续沟通",
            greeted=True,
            is_offscreen=False,
            bounds={"x": 0, "y": 0, "width": 800, "height": 120},
            texts=["测试候选人", "30岁", "本科"],
            native_geek_id="geek-card-99",
        )
        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.config = SimpleNamespace(receipt_timeout_s=0.5, poll_interval_s=0.05, quota_store=object())
        loop.boss = Mock()
        loop.boss.detect_state = Mock()
        loop.boss.extract_resume_overlay = Mock(return_value=None)
        loop.boss.extract_recommend_cards = Mock(return_value=[flipped_card])
        loop._pre_action_gate = Mock()
        loop._monotonic = Mock(side_effect=[0.0, 0.05, 0.1])
        loop._sleep = Mock()
        loop._emit_log = Mock()

        status, reason = loop._verify_greeting_receipt(ov, expected_card=expected_card)
        self.assertEqual(status, "sent")
        self.assertEqual(reason, "card_button_flipped_to:继续沟通")

    def test_greeting_receipt_pending_humanized_to_chinese(self):
        for code in (
            "greeting_receipt_pending",
            "greeting_receipt_unconfirmed",
            "greeting_receipt_identity_unconfirmed",
        ):
            zh = egl.format_decision_reason_zh(code, status="unknown")
            self.assertIn("打招呼", zh)
            self.assertNotIn(code, zh)
        phase_zh = sidecar_server.SidecarServer._phase_label("paused", "greeting_receipt_pending")
        self.assertIn("打招呼", phase_zh)
        self.assertNotIn("greeting_receipt_pending", phase_zh)


class TestBeta20BossWindowLostCheckToggle(unittest.TestCase):
    def test_config_provider_defaults_true_and_persists_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.json"
            # Legacy settings.json missing boss_window_lost_check_enabled -> defaults True
            settings_path.write_text(json.dumps({"version": 1, "input_avoidance_enabled": True}), encoding="utf-8")
            prov = cp.LocalDesktopConfigProvider(configs_root=Path(tmp), settings_file=settings_path)
            st = prov.get_settings()["settings"]
            self.assertIs(st["boss_window_lost_check_enabled"], True)

            # Persist False and reload
            prov.save_settings(settings_patch={"boss_window_lost_check_enabled": False})
            prov2 = cp.LocalDesktopConfigProvider(configs_root=Path(tmp), settings_file=settings_path)
            st2 = prov2.get_settings()["settings"]
            self.assertIs(st2["boss_window_lost_check_enabled"], False)

    def test_anomaly_monitor_skips_window_lost_when_disabled_but_enforces_captcha_login_ratelimit(self):
        enabled = [True]

        class _SeqCollector:
            def __init__(self, snap: am.BossSignalSnapshot):
                self.snap = snap

            def collect(self, *, check_screenshot: bool = False, check_selectors: bool = False):
                return self.snap

        # 1) Enabled (True): tray_hidden / not_running triggers WINDOW_LOST
        collector = _SeqCollector(am.BossSignalSnapshot(boss_state="tray_hidden"))
        cleared_events: list[dict] = []
        mon = am.AnomalyMonitor(
            collector=collector,
            is_hosting_active=lambda: True,
            is_window_lost_check_enabled=lambda: enabled[0],
            on_clear=lambda payload: cleared_events.append(payload),
        )
        res_on = mon.inspect_once(preflight=True)
        self.assertTrue(res_on.anomaly_detected)
        self.assertIsNotNone(res_on.alert)
        assert res_on.alert is not None
        self.assertEqual(res_on.alert.code, am.AnomalyCode.WINDOW_LOST)

        # 2) Toggle off: clear_window_lost_alert clears active WINDOW_LOST immediately
        enabled[0] = False
        self.assertTrue(mon.clear_window_lost_alert())
        self.assertIsNone(mon.active_alert)
        self.assertEqual(len(cleared_events), 1)
        self.assertEqual(cleared_events[0]["cleared_code"], "window_lost")

        # 3) Disabled (False): tray_hidden and not_running produce ZERO alerts
        for state in ("tray_hidden", "not_running"):
            collector.snap = am.BossSignalSnapshot(boss_state=state)
            res_off = mon.inspect_once(preflight=True)
            self.assertFalse(res_off.anomaly_detected)
            self.assertIsNone(mon.active_alert)

        # 4) Safety red line: CAPTCHA, LOGIN_EXPIRED, RATE_LIMITED, BOSS_APP_ERROR MUST still trigger!
        safety_cases = [
            (
                am.BossSignalSnapshot(boss_state="workbench_ready", webview_texts=["请完成安全验证"]),
                am.AnomalyCode.HUMAN_VERIFICATION_REQUIRED,
            ),
            (
                am.BossSignalSnapshot(boss_state="login_page", document_urls=["https://www.zhipin.com/#/login"]),
                am.AnomalyCode.LOGIN_EXPIRED,
            ),
            (
                am.BossSignalSnapshot(boss_state="workbench_ready", platform_notice_texts=["今日打招呼次数已达上限"]),
                am.AnomalyCode.RATE_LIMITED,
            ),
            (
                am.BossSignalSnapshot(
                    boss_state="not_running",
                    boss_app_error={"matched_signal": "javascript_error", "title": "Error"},
                ),
                am.AnomalyCode.BOSS_APP_ERROR,
            ),
        ]
        for snap, expected_code in safety_cases:
            mon2 = am.AnomalyMonitor(
                collector=_SeqCollector(snap),
                is_hosting_active=lambda: True,
                is_window_lost_check_enabled=lambda: False,
            )
            res = mon2.inspect_once(preflight=True)
            self.assertTrue(res.anomaly_detected, f"Expected {expected_code} to remain active when window_lost disabled")
            assert res.alert is not None
            self.assertEqual(res.alert.code, expected_code)
            # clear_window_lost_alert MUST NEVER clear non-window_lost safety alerts
            self.assertFalse(mon2.clear_window_lost_alert())
            self.assertIsNotNone(mon2.active_alert)

    def test_sidecar_config_save_toggles_window_lost_and_clears_existing_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            prov = cp.LocalDesktopConfigProvider(
                configs_root=tmp_path,
                settings_file=tmp_path / "settings.json",
            )
            collector_snap = [am.BossSignalSnapshot(boss_state="not_running")]

            class _Col:
                def collect(self, *, check_screenshot: bool = False, check_selectors: bool = False):
                    return collector_snap[0]

            srv = sidecar_server.SidecarServer(
                bearer_token="a" * 64,
                provider=prov,
                db_path=tmp_path / "ledger.sqlite3",
                auto_run_loop=False,
                anomaly_monitor=am.AnomalyMonitor(collector=_Col(), is_hosting_active=lambda: True),
            )
            # Default config reports boss_window_lost_check_enabled=True
            cfg0 = srv._rpc_config_get({})
            self.assertIs(cfg0["behavior"]["boss_window_lost_check_enabled"], True)

            self.assertIs(cfg0["behavior"]["exit_with_boss"], True)
            saved = srv._rpc_config_save({"behavior": {"exit_with_boss": False}})
            self.assertIs(saved["behavior"]["exit_with_boss"], False)
            self.assertIs(srv._exit_with_boss, False)
            reloaded = cp.LocalDesktopConfigProvider(configs_root=tmp_path, settings_file=tmp_path / "settings.json")
            self.assertIs(reloaded.get_settings()["settings"]["exit_with_boss"], False)
            # Trigger window_lost alert while enabled
            res1 = srv.anomaly_monitor.inspect_once(preflight=True)
            self.assertTrue(res1.anomaly_detected)
            self.assertEqual(srv.anomaly_monitor.active_alert.code, am.AnomalyCode.WINDOW_LOST)

            # Save config with boss_window_lost_check_enabled=False -> immediately clears window_lost
            cfg1 = srv._rpc_config_save({"behavior": {"boss_window_lost_check_enabled": False}})
            self.assertIs(cfg1["behavior"]["boss_window_lost_check_enabled"], False)
            self.assertIsNone(srv.anomaly_monitor.active_alert)

            # Further inspections while not_running stay clear
            res2 = srv.anomaly_monitor.inspect_once(preflight=True)
            self.assertFalse(res2.anomaly_detected)
            self.assertIsNone(srv.anomaly_monitor.active_alert)


class TestBeta20VersionAlignment(unittest.TestCase):
    def test_beta_version_alignment(self):
        expected = "1.6.116"
        expected_manifest = "1.6.116.0"

        ver_json = json.loads((REPO_ROOT / "engine" / "version.json").read_text(encoding="utf-8"))
        self.assertEqual(ver_json["version"], expected)
        self.assertEqual(ver_json["channel"], "stable")
        self.assertEqual(updater_mod.APP_VERSION, expected)

        pkg = json.loads((REPO_ROOT / "apps" / "desktop" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["version"], expected)

        tauri_conf = json.loads(
            (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
        )
        self.assertEqual(tauri_conf["version"], expected)

        cargo_toml = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8")
        self.assertIn(f'version = "{expected}"', cargo_toml)

        manifest = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "app.manifest").read_text(encoding="utf-8")
        self.assertIn(f'version="{expected_manifest}"', manifest)


if __name__ == "__main__":
    unittest.main()
