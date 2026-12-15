"""Comprehensive offline tests for 0.0.1-beta.3 P0 root-cause fixes:
1. Windows WinRT OCR PowerShell 5.1 host selection (`winrt_command` + UTF-8 output).
2. Coworker date parsing across real BOSS formats (`今天`/`昨天`/`前天`/`YYYY-MM-DD`/`MM-DD`/`MM月DD日`).
3. Cloud wordbook compiler stripping toggle artifacts (`deduct_keywords: ["开"]`) & full 6-section mapping.
4. End-to-end cloud wordbook -> rule scoring -> DeepSeek AI overall review (newline quote norm) ->
   distinguishable `dry_run_eligible` / `skipped` / `review` outcomes + `run.greeting_records` RPC.
5. Beta updater default `check_beta_updates=True` & empty-asset `no_installable_asset` guard.
6. `switch_display(target="primary")` never returning `no_secondary_display` on single-monitor setups.
7. Idle `WINDOW_LOST` toast suppression & Sidecar parent-PID watchdog anti-orphan guard.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
for p in (str(ENGINE), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from adapters import boss_electron as be  # noqa: E402
import anomaly_monitor as am  # noqa: E402
import config_provider as cfg_mod  # noqa: E402
import coworker_progress  # noqa: E402
import electron_greeting_loop as egl  # noqa: E402
from hosting_sidecar import server as sidecar_server  # noqa: E402
import hr_job  # noqa: E402
import llm_client  # noqa: E402
import overall_review  # noqa: E402
import platform_client  # noqa: E402
import powershell_host  # noqa: E402
import secrets_dpapi  # noqa: E402
import updater  # noqa: E402


class _FakeOverlayBtn:
    def __init__(self, name: str):
        self.CurrentName = name


class _FakeBossForE2E:
    """Offline mock BOSS adapter emitting 3 distinct candidates (eligible, vetoed, AI-reviewed)."""

    def __init__(self, cards_data: list[tuple[list[str], str, list[str]]]):
        self._cards_data = cards_data
        self._open_idx: int | None = None
        self.bound_window = type(
            "Win",
            (),
            {"hwnd": 0x1001, "is_on_primary_monitor": True, "monitor_device": "DISPLAY1", "monitor_work": (0, 0, 1920, 1040)},
        )()
        self.bound_layers = None
        self._clicked_greet = False

    def detect_state(self, **_kwargs):
        return {
            "state": "workbench_ready",
            "active_module": "recommend",
            "window": {"hwnd": 0x1001, "is_visible": True, "is_iconic": False},
            "documents": [{"url": "https://www.zhipin.com/web/chat/recommend"}],
        }

    def ensure_recommend_page(self, **_kwargs):
        return {"ok": True, "navigated": False, "active_module": "recommend", "header_found": True, "cards_count": len(self._cards_data)}

    def ensure_recommend_job(self, **_kwargs):
        return {"ok": True, "switched": False}

    def extract_recommend_cards(self):
        cards = []
        for idx, (card_texts, _ocr, _cw) in enumerate(self._cards_data):
            cards.append(
                be.RecommendCard(
                    row_index=idx,
                    card_index=idx,
                    element=f"card_{idx}",
                    action_button=_FakeOverlayBtn("打招呼"),
                    action_name="打招呼",
                    greeted=False,
                    is_offscreen=False,
                    bounds={"left": 100, "top": 100 + idx * 120, "right": 900, "bottom": 200 + idx * 120},
                    texts=[*card_texts, f"合成样本工厂{idx}"],
                    open_target=f"open_{idx}",
                )
            )
        return cards

    def dispatch_action(self, target):
        if isinstance(target, str) and target.startswith("open_"):
            self._open_idx = int(target.split("_", 1)[1])
            return {"ok": True}
        if target == "close_btn":
            self._open_idx = None
            return {"ok": True}
        if isinstance(target, _FakeOverlayBtn) and target.CurrentName == "打招呼":
            self._clicked_greet = True
            target.CurrentName = "继续沟通"
            return {"ok": True}
        return {"ok": True}

    def extract_resume_overlay(self):
        if self._open_idx is None:
            return None
        _card_texts, _ocr, cw_texts = self._cards_data[self._open_idx]
        return be.ResumeOverlay(
            dialog_element="dlg",
            dialog_automation_id="boss-dynamic-dialog-1",
            dialog_bounds={"left": 200, "top": 80, "right": 1100, "bottom": 900, "width": 900, "height": 820},
            resume_canvas_bounds={"left": 220, "top": 120, "right": 880, "bottom": 860, "width": 660, "height": 740},
            candidate_name=_card_texts[0],
            resume_anchor_id=f"fixture-resume-{self._open_idx}",
            body_anchors=[f"合成样本工厂{self._open_idx}"],
            greeting_button=_FakeOverlayBtn("打招呼"),
            greeting_button_name="打招呼",
            greeted=False,
            close_button="close_btn",
            coworker_tab="cw_tab" if cw_texts else None,
            coworker_texts=list(cw_texts),
            sidebar_texts=list(cw_texts),
        )

    def capture_region_frame(self, bounds, flags=2):
        # Non-flat 16x16 BGRA frame
        w, h = 16, 16
        buf = bytearray()
        for y in range(h):
            for x in range(w):
                buf.extend([(x * 16) % 256, (y * 16) % 256, ((x + y) * 8) % 256, 255])
        return {"ok": True, "bgra": bytes(buf), "width": w, "height": h}

    def scroll_recommend_list(self, **_kwargs):
        return {"ok": False}

    def scroll_into_view(self, _element):
        return False

    def is_on_secondary_display(self):
        return False

    def list_display_monitors(self):
        return [{"index": 0, "is_primary": True, "device": "DISPLAY1", "rect": [0, 0, 1920, 1080], "work_rect": [0, 0, 1920, 1040]}]

    def switch_display(self, *, target=None, hwnd=None):
        if target == "secondary":
            return {"ok": False, "code": "no_secondary_display", "message": "仅1块主屏"}
        return {"ok": True, "display_target": "primary", "display": "主屏", "on_secondary_display": False}


class TestBeta3Fixes(unittest.TestCase):
    def test_winrt_command_prefers_windows_powershell_51_and_ocr_script_sets_utf8(self):
        script = ENGINE / "windows_ocr.ps1"
        cmd = powershell_host.winrt_command(script, "-ImagePath", "dummy.png", "-Language", "zh-Hans-CN")
        if os.name == "nt":
            self.assertTrue(
                cmd[0].lower().endswith("powershell.exe"),
                f"WinRT OCR must use Windows PowerShell 5.1 (powershell.exe), got: {cmd[0]}",
            )
            self.assertNotIn("pwsh.exe", cmd[0].lower())
        text = script.read_text(encoding="utf-8")
        self.assertIn("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8", text)
        # Windows WinRT zh-Hans OCR inserts spaces between every CJK char; normalize must collapse them
        normalized = egl.normalize_winrt_ocr_text("电 子 厂 装 配 工 质 检 3 年 CNC 产 线 经 验")
        self.assertIn("电子厂装配工质检", normalized)
        self.assertIn("3年", normalized)
        self.assertIn("CNC", normalized)
        self.assertIn("产线经验", normalized)

    def test_coworker_date_parser_handles_real_boss_formats_without_spurious_review(self):
        now_utc = datetime(2026, 12, 11, 10, 40, 0, tzinfo=timezone.utc)  # 18:40 CST
        for recent_text in [
            "同事A 昨天 15:20 向Ta发起沟通",
            "同事B 今天 09:10 发起沟通",
            "同事C 2026-12-09 沟通过",
            "同事D 12-08 14:30 发起沟通",
            "同事E 12月10日 沟通过",
            "同事F 前天 发起沟通",
        ]:
            ov = be.ResumeOverlay(
                dialog_element="dlg",
                dialog_automation_id="boss-dynamic-dialog-1",
                dialog_bounds={"left": 0, "top": 0, "right": 800, "bottom": 600},
                resume_canvas_bounds={"left": 0, "top": 0, "right": 600, "bottom": 500},
                greeting_button=_FakeOverlayBtn("打招呼"),
                greeting_button_name="打招呼",
                coworker_texts=[recent_text],
                sidebar_texts=[recent_text],
            )
            obs = egl.parse_coworker_observation_from_overlay(ov, now_utc=now_utc)
            ev = coworker_progress.evaluate(obs, at=now_utc, threshold_days=7)
            self.assertTrue(ev["skip"], f"Recent coworker text should skip, not review: {recent_text} -> {ev}")

        # Older than 7 days -> may_continue=True!
        old_ov = be.ResumeOverlay(
            dialog_element="dlg",
            dialog_automation_id="boss-dynamic-dialog-1",
            dialog_bounds={"left": 0, "top": 0, "right": 800, "bottom": 600},
            resume_canvas_bounds={"left": 0, "top": 0, "right": 600, "bottom": 500},
            greeting_button=_FakeOverlayBtn("打招呼"),
            greeting_button_name="打招呼",
            coworker_texts=["同事Z 2026-11-20 向Ta发起沟通"],
            sidebar_texts=["同事Z 2026-11-20 向Ta发起沟通"],
        )
        old_obs = egl.parse_coworker_observation_from_overlay(old_ov, now_utc=now_utc)
        old_ev = coworker_progress.evaluate(old_obs, at=now_utc, threshold_days=7)
        self.assertTrue(old_ev["may_continue"], f"Old coworker contact should continue: {old_ev}")
        self.assertFalse(old_ev["skip"])

    def test_cloud_wordbook_compiler_strips_toggle_artifacts_and_preserves_ab_groups(self):
        # Exact pattern seen on live job_223 where deduct_keywords=["开"] & location_preferences=["开"]
        poisoned_cfg = {
            "meta": {
                "job_title": "装配+检验复合岗位",
                "location_preferences": ["开"],
                "communication_rate_min": 50,
            },
            "card_screening": {
                "include_keywords": ["（无）"],
                "veto_keywords": ["实习", "关"],
            },
            "resume_screening": {
                "include_keywords": [],
                "veto_keywords": ["频繁跳槽"],
                "ab_groups": {"A1": ["装配", "产线"], "B1": ["检验", "质检"], "B2": ["电子厂"]},
                "deduct_keywords": ["开", "保安"],
                "pass_score": 60,
            },
            "runtime_rules": {
                "resume_view_seconds_min": 8,
                "rest_seconds": 35,
                "coworker_days": 7,
                "three_sentence_enabled": False,
            },
            "ai_review": {
                "enabled": True,
                "persona_prompt": "优先稳定踏实、有电子厂装配或质检经验者",
            },
        }
        compiled = platform_client.PlatformClient._compile_hr_compatible_markdown(
            "",
            config_json=poisoned_cfg,
            job_title="装配+检验复合岗位",
        )
        parsed = hr_job.parse(compiled)
        self.assertNotIn("开", parsed["resume"]["negative"])
        self.assertIn("保安", parsed["resume"]["negative"])
        self.assertIn("频繁跳槽", parsed["resume"]["negative"])
        self.assertEqual(parsed["list"]["negative"], ["实习"])
        self.assertEqual(parsed["resume"]["terms"], [["A1"], ["B1", "B2"]])
        self.assertFalse(parsed["preferred_location_filter_enabled"])
        self.assertEqual(parsed["communication_boss_minimum"], 50.0)
        self.assertIn("电子厂装配", parsed["overall_review_rules"])

    def test_overall_review_quote_validation_tolerates_ocr_line_wraps(self):
        req = {
            "request_id": "req-123",
            "full_resume": "2023-2026 某精密制造厂\n装配工 负责电子\n组件检验与产线操作",
        }
        ans = {
            "request_id": "req-123",
            "suitable": True,
            "reason": "具备明确装配与检验经验",
            "pros": "3年产线装配及检验经历",
            "cons": "曾短暂做过保安",
            "quotes": ["装配工 负责电子组件检验与产线操作"],
        }
        validated = overall_review.validate(ans, req)
        self.assertTrue(validated["suitable"])

    def test_e2e_cloud_wordbook_dry_run_produces_distinguishable_decisions_and_ledger_records(self):
        cfg_json = {
            "meta": {"job_title": "装配测试岗位", "location_preferences": ["开"]},
            "card_screening": {"include_keywords": [], "veto_keywords": ["外卖"]},
            "resume_screening": {
                "ab_groups": {"A1": ["装配", "检验"]},
                "deduct_keywords": ["开", "厨师"],
            },
            "runtime_rules": {"resume_view_seconds_min": 0, "rest_seconds": 0, "coworker_days": 7},
            "ai_review": {"enabled": True, "persona_prompt": "优先电子装配经验"},
        }
        compiled_md = platform_client.PlatformClient._compile_hr_compatible_markdown(
            "", config_json=cfg_json, job_title="装配测试岗位"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / "job_223.md"
            profile.write_text(compiled_md, encoding="utf-8")
            db_path = root / "ledger.sqlite3"

            # 3 candidates:
            # 1) Clean eligible match -> dry_run_eligible (would greet, 0 real clicks!)
            # 2) Card veto keyword ("外卖") -> skipped
            # 3) Positive + deduct ("厨师") -> triggers AI overall review -> AI says suitable -> dry_run_eligible
            cards = [
                (["张先生", "28岁", "电子装配检验"], "5年电子厂装配工、品质检验经验，熟悉开机调试", []),
                (["李先生", "24岁", "外卖骑手"], "外卖配送员", []),
                (["赵先生", "31岁", "装配技工"], "3年产线装配经验，早期曾兼职厨师半年", []),
            ]
            boss = _FakeBossForE2E(cards)

            def _fake_ocr(_bgra, _w, _h):
                idx = boss._open_idx
                return {"ok": True, "text": "\n".join((
                    cards[idx][0][0], "求职期望: 电子装配", "个人优势", cards[idx][1],
                    "工作经历", f"公司: 合成样本工厂{idx}", "职位: 样件检查", "牛人分析器",
                ))}

            def _fake_llm_http(_url, _headers, body, _timeout):
                user_msg = body["messages"][-1]["content"]
                # Extract request_id from fenced payload
                import re
                m = re.search(r'"request_id":\s*"([0-9a-f]+)"', user_msg)
                rid = m.group(1) if m else ""
                payload = {
                    "request_id": rid,
                    "suitable": True,
                    "reason": "近3年均为产线装配，整体高度匹配",
                    "pros": "3年产线装配经验",
                    "cons": "早期短暂做过厨师",
                    "quotes": ["3年产线装配经验"],
                    "confidence": 0.92,
                }
                return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}

            llm = llm_client.LLMClient(
                llm_client.LLMConfig(api_key="test-key", model="deepseek-flash"),
                http_transport=_fake_llm_http,
            )

            from chat_archive import chat_archive_keys
            boss.read_bound_native_account_id = lambda: "fixture-boss"
            record_owner = chat_archive_keys("fixture-owner", "fixture-boss", "")[0]
            loop = egl.ElectronGreetingLoop(
                egl.LoopConfig(
                    profile_path=profile,
                    target=5,
                    greeting_record_owner=lambda account: record_owner,
                    on_candidate_display_name=lambda *_: None,
                    dry_run=True,
                    db_path=db_path,
                    min_view_seconds_override=0.0,
                    rest_seconds_override=0.0,
                    poll_interval_s=0.01,
                    focus_quiet_seconds=0.0,
                ),
                boss_adapter=boss,
                llm=llm,
                ocr_fn=_fake_ocr,
                sleep_fn=lambda _s: None,
            )
            summary = loop.run()
            self.assertFalse(boss._clicked_greet, "dry_run must NEVER click real greet button")
            self.assertEqual(summary.viewed, 3)
            self.assertEqual(summary.review, 0, f"Zero spurious review expected: {summary.candidate_outcomes}")
            self.assertEqual(summary.dry_run_eligible, 2)
            self.assertEqual(summary.list_skipped, 1)
            self.assertEqual(summary.ai_reviews_run, 1)

            # Verify run.greeting_records RPC reads structured assessments with Chinese reasons
            provider = cfg_mod.LocalDesktopConfigProvider(
                configs_root=root / "cfgs",
                settings_file=root / "settings.json",
                secrets_store=secrets_dpapi.SecretsStore(root / "sec.dpapi", in_memory=True),
            )
            srv = sidecar_server.SidecarServer(
                bearer_token="b" * 64,
                provider=provider,
                boss_adapter=boss,
                db_path=db_path,
                reply_db_path=root / "reply.sqlite3",
                platform_client=platform_client.PlatformClient(in_memory=True),
            )
            srv.platform_client.candidate_name_scope = lambda: "fixture-owner"
            recs = srv.dispatch("run.greeting_records", {"decision": "all", "limit": 20})
            self.assertTrue(recs["ok"])
            self.assertEqual(len(recs["items"]), 3)
            self.assertTrue(any("否决词" in r["reason_zh"] for r in recs["items"]))
            self.assertTrue(any("试运行校验通过" in r["reason_zh"] for r in recs["items"]))

    def test_updater_beta_default_and_no_installable_asset_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = cfg_mod.LocalDesktopConfigProvider(
                configs_root=root / "cfgs",
                settings_file=root / "settings.json",
                secrets_store=secrets_dpapi.SecretsStore(root / "sec.dpapi", in_memory=True),
            )
            with patch.object(updater, "load_installed_version_info", return_value={"version": "0.0.1-beta.3", "channel": "beta", "epoch": 2}):
                self.assertTrue(provider.get_settings()["settings"]["check_beta_updates"])
                # Explicit user toggle off is respected
                provider.save_settings({"check_beta_updates": False})
                self.assertFalse(provider.get_settings()["settings"]["check_beta_updates"])

            # Placeholder 0.0.1 with empty download_url / portable_url must NEVER trigger has_update=True
            def _fake_get_json(_url, _headers, _timeout):
                return {
                    "latest_version": "0.0.1",
                    "channel": "stable",
                    "epoch": 2,
                    "download_url": "",
                    "portable_url": "",
                }

            upd = updater.DesktopUpdater(
                platform_base_url_getter=lambda: "https://platform.example.com/platform",
                current_version="0.0.1-beta.3",
                current_channel="beta",
                updates_dir=root / "updates",
                http_get_json=_fake_get_json,
            )
            res = upd.check_for_updates(check_beta_updates=False)
            self.assertTrue(res["ok"])
            self.assertFalse(res["has_update"])
            self.assertEqual(res["reason"], "no_installable_asset")

    def test_switch_display_primary_never_returns_no_secondary_display_on_single_monitor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            class _BuggySingleMonitorBoss(_FakeBossForE2E):
                def switch_display(self, *, target=None, hwnd=None):
                    if target == "primary":
                        # Even if underlying adapter erroneously returns no_secondary_display, server guards it
                        return {"ok": False, "code": "no_secondary_display", "message": "仅1块主屏"}
                    return {"ok": False, "code": "no_secondary_display", "message": "仅1块主屏"}

                def recall_to_primary(self):
                    return {"ok": True, "recalled": True, "display": "主屏"}

            provider = cfg_mod.LocalDesktopConfigProvider(
                configs_root=root / "cfgs",
                settings_file=root / "settings.json",
                secrets_store=secrets_dpapi.SecretsStore(root / "sec.dpapi", in_memory=True),
            )
            srv = sidecar_server.SidecarServer(
                bearer_token="c" * 64,
                provider=provider,
                boss_adapter=_BuggySingleMonitorBoss([]),
                db_path=root / "ledger.sqlite3",
                reply_db_path=root / "reply.sqlite3",
                platform_client=platform_client.PlatformClient(in_memory=True),
            )
            res = srv.dispatch("run.switch_display", {"target": "primary"})
            self.assertTrue(res["ok"])
            self.assertEqual(res["display_target"], "primary")
            self.assertFalse(res["on_secondary_display"])

    def test_idle_window_lost_suppresses_toast_and_parent_watchdog_triggers_on_dead_pid(self):
        emitted: list[dict] = []

        class _ClosedCollector:
            boss_state = "tray_hidden"

            def collect(self, **_kwargs):
                return am.BossSignalSnapshot(boss_state=self.boss_state)

        collector = _ClosedCollector()
        mon_idle = am.AnomalyMonitor(
            collector=collector,
            is_hosting_active=lambda: False,
            on_alert=emitted.append,
        )
        self.assertFalse(mon_idle.inspect_once().anomaly_detected)
        self.assertEqual(emitted, [])

        # Losing a previously available window while idle emits a quiet alert.
        collector.boss_state = "workbench_ready"
        self.assertFalse(mon_idle.inspect_once().anomaly_detected)
        collector.boss_state = "tray_hidden"
        res_idle = mon_idle.inspect_once()
        self.assertTrue(res_idle.anomaly_detected)
        self.assertEqual(len(emitted), 1)
        self.assertFalse(emitted[0]["send_toast"])
        self.assertFalse(emitted[0]["play_sound"])
        self.assertEqual(emitted[0]["severity"], "info")

        # Active running state -> send_toast=True, play_sound=True
        emitted.clear()
        mon_active = am.AnomalyMonitor(
            collector=_ClosedCollector(),
            is_hosting_active=lambda: True,
            on_alert=emitted.append,
        )
        res_active = mon_active.inspect_once()
        self.assertTrue(res_active.anomaly_detected)
        self.assertTrue(emitted[0]["send_toast"])
        self.assertTrue(emitted[0]["play_sound"])

        # Parent watchdog triggers immediately when given an already-dead/non-existent PID
        triggered = threading.Event()
        t = sidecar_server._start_parent_process_watchdog(99999999, triggered.set)
        self.assertIsNotNone(t)
        self.assertTrue(triggered.wait(timeout=3.0), "Parent PID watchdog must fire when parent PID does not exist")


if __name__ == "__main__":
    unittest.main()
