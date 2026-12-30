"""Comprehensive offline unit tests for engine/electron_greeting_loop.py.

Covers (100% mocked, zero real BOSS clicks, zero network calls, zero PII):
1. List prefilter pass / miss / veto skip + already greeted (继续沟通) skip.
2. Open electronic resume + PrintWindow(PW_RENDERFULLCONTENT=2) black/flat frame interception.
3. OCR + job rule scoring (pass directly & fail skip).
4. Negative-deduction triggers DeepSeek LLMClient.from_config_provider overall review
   (suitable=True -> greet, suitable=False -> skip, malformed JSON / timeout -> fail-closed review,
   HTTP 401/402/403 circuit breaker -> fail-closed review + freeze + alert).
5. overall_review_on_pass=True triggers DeepSeek review even on passing scores.
6. Coworker communication days check (within threshold skip, unreadable fail-closed review,
   0 days disabled).
7. Real-time AnomalyMonitor human-verification detection -> immediate freeze, ledger pause_reason,
   event.health_alert callback, ZERO subsequent UI actions.
8. focus_guard polite yield while IME composition window is visible.
9. Greeting platform receipt verification (button flips to 继续沟通 -> sent; stays 打招呼 -> unknown).
10. Minimum view wait + rest after 5 consecutive greetings + reaching target=10 auto-stops cleanly.
11. Hard destructive-control block & dry-run mode safety.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

from adapters import boss_electron as be  # noqa: E402
import anomaly_monitor as anomaly_mod  # noqa: E402
import electron_greeting_loop as egl  # noqa: E402
import ledger  # noqa: E402
import llm_client  # noqa: E402


def _make_rich_bgra(width: int = 120, height: int = 90) -> bytes:
    buf = bytearray(width * height * 4)
    for y in range(height):
        for x in range(width):
            off = (y * width + x) * 4
            buf[off] = (x * 7 + y * 3) % 256
            buf[off + 1] = (x * 5 + y * 11) % 256
            buf[off + 2] = (x * 13 + y * 2) % 256
            buf[off + 3] = 255
    return bytes(buf)


def _make_solid_bgra(value: int, width: int = 120, height: int = 90) -> bytes:
    return bytes([value, value, value, 255] * (width * height))


def _write_job_md(
    directory: Path,
    *,
    position: str = "测试工",
    list_pos: str = "测试、质检、电子、检验",
    list_veto: str = "实习、兼职、销售",
    resume_pos: str = "A：测试、质检、检验、电子\nB：万用表、示波器、产线、检验标准",
    resume_neg: str = "保安、厨师、纯文职",
    min_view_s: int = 10,
    rest_s: int = 20,
    coworker_days: int = 7,
    overall_review: str = "开",
    overall_review_on_pass: str = "关",
    location_filter: str = "关",
) -> Path:
    md = f"""# {position}

## 一、列表卡片

### 1. 初筛词库
{list_pos}

### 2. 否决词库
{list_veto}

## 二、电子简历

### 1. 初筛词库
{resume_pos}

### 2. 减分词库
{resume_neg}

### 3. 误判复诊
关

## 三、其他配置
- 单简历查看时间不低于：{min_view_s} 秒
- 连续招呼五次后额外休息：{rest_s} 秒
- 同事几天以上可打招呼（填 0 为不判断同事）：{coworker_days} 天
- 三句招呼（关闭为单句）：关
- AI优缺点判断：关
- 减分至合格线后AI整体复盘：{overall_review}
- 过及格线就进行AI整体复盘：{overall_review_on_pass}
- 偏好地点筛选：{location_filter}
"""
    path = directory / f"{position}.md"
    path.write_text(md, encoding="utf-8")
    return path


class _FakeClock:
    def __init__(self, start_dt: datetime | None = None) -> None:
        self.mono = 0.0
        self.sleeps: list[float] = []
        self.dt = start_dt or datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)

    def monotonic(self) -> float:
        return self.mono

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.mono += seconds
        self.dt += timedelta(seconds=seconds)

    def now(self) -> datetime:
        return self.dt


class _ActionableNode:
    def __init__(
        self,
        control_type: int,
        *,
        name: str = "",
        automation_id: str = "",
        bounds: dict[str, int] | None = None,
        legacy_action: str = "点击",
        on_action: Any = None,
        scroll_item: bool = True,
    ) -> None:
        self.CurrentControlType = control_type
        self.CurrentName = name
        self.CurrentClassName = ""
        self.CurrentAutomationId = automation_id
        self.CurrentBoundingRectangle = bounds or {"x": 0, "y": 0, "width": 100, "height": 50}
        self.CurrentIsOffscreen = False
        self._legacy_action = legacy_action
        self._on_action = on_action
        self._scroll_item = scroll_item
        self.action_count = 0
        self.scroll_count = 0
        self.raw_children: list[Any] = []

    def GetCurrentPattern(self, pattern_id: int):
        node = self
        if pattern_id == be.PAT_LEGACY:
            class _Legacy:
                CurrentDefaultAction = node._legacy_action

                def DoDefaultAction(self):
                    node.action_count += 1
                    if callable(node._on_action):
                        node._on_action(node)

            return _Legacy()
        if pattern_id == be.PAT_SCROLL_ITEM and self._scroll_item:
            class _ScrollItem:
                def ScrollIntoView(self):
                    node.scroll_count += 1

            return _ScrollItem()
        return None


@dataclass
class _CandidateFixture:
    label: str
    card_texts: list[str]
    ocr_text: str
    card_greeted: bool = False
    flip_receipt_on_greet: bool = True
    coworker_tab: bool = False
    coworker_texts: list[str] = None  # type: ignore[assignment]
    frame_bgra: bytes | None = None

    def __post_init__(self) -> None:
        if self.coworker_texts is None:
            self.coworker_texts = []


class _MockBossHarness:
    """In-memory mock of BossElectronAdapter + AnomalyMonitor SignalCollector."""

    def __init__(self, candidates: list[_CandidateFixture]) -> None:
        self.candidates = list(candidates)
        self.bound_window = be.WindowInfo(
            hwnd=0x3102A,
            pid=113264,
            class_name="Chrome_WidgetWin_0",
            title="BOSS直聘",
            is_visible=True,
            width=120,
            height=90,
            rect=(0, 0, 120, 90),
            is_on_primary_monitor=True,
        )
        self.active_overlay: be.ResumeOverlay | None = None
        self.active_candidate: _CandidateFixture | None = None
        self.events_log: list[str] = []
        self.anomaly_snapshot = anomaly_mod.BossSignalSnapshot(
            boss_state="workbench_ready",
            main_window=self.bound_window.to_dict(),
            document_urls=["https://www.zhipin.com/web/client/recommend"],
        )
        self.on_inspect_hook: Any = None
        self.inspect_calls = 0
        self.greet_clicks = 0
        self.open_clicks = 0
        self.close_clicks = 0
        self.default_rich_bgra = _make_rich_bgra(120, 90)
        self._cards = self._build_cards()

    def _build_cards(self) -> list[be.RecommendCard]:
        cards: list[be.RecommendCard] = []
        for idx, cand in enumerate(self.candidates):
            def _make_open(c: _CandidateFixture):
                def _open(_node):
                    self.open_clicks += 1
                    self.events_log.append(f"open:{c.label}")
                    self.active_candidate = c
                    self.active_overlay = self._build_overlay(c)
                return _open

            card_el = _ActionableNode(
                be.CT_GROUP,
                bounds={"x": 10, "y": 10 + idx * 60, "width": 100, "height": 50},
                on_action=_make_open(cand),
            )
            btn_name = "继续沟通" if cand.card_greeted else "打招呼"
            btn_el = _ActionableNode(be.CT_BUTTON, name=btn_name, legacy_action="按")
            cards.append(
                be.RecommendCard(
                    row_index=idx // 2,
                    card_index=idx % 2,
                    element=card_el,
                    action_button=btn_el,
                    action_name=btn_name,
                    greeted=cand.card_greeted,
                    is_offscreen=False,
                    bounds={"x": 10, "y": 10 + idx * 60, "width": 100, "height": 50},
                    texts=["样例甲", *cand.card_texts, f"合成工厂{cand.label}"],
                    scroll_item_supported=True,
                )
            )
        return cards

    def _build_overlay(self, cand: _CandidateFixture) -> be.ResumeOverlay:
        def _on_greet(btn_node):
            self.greet_clicks += 1
            self.events_log.append(f"greet:{cand.label}")
            if cand.flip_receipt_on_greet:
                btn_node.CurrentName = "继续沟通"
                if self.active_overlay is not None:
                    self.active_overlay.greeting_button_name = "继续沟通"
                    self.active_overlay.greeted = True

        def _on_close(_node):
            self.close_clicks += 1
            self.events_log.append(f"close:{cand.label}")
            self.active_overlay = None
            self.active_candidate = None

        greet_btn = _ActionableNode(
            be.CT_BUTTON,
            name="继续沟通" if cand.card_greeted else "打招呼",
            legacy_action="按",
            on_action=_on_greet,
        )
        close_btn = _ActionableNode(
            be.CT_GROUP,
            bounds={"x": 110, "y": 5, "width": 10, "height": 10},
            legacy_action="点击",
            on_action=_on_close,
        )
        canvas = _ActionableNode(
            be.CT_IMAGE,
            automation_id="resume",
            bounds={"x": 10, "y": 10, "width": 80, "height": 70},
        )
        coworker_tab = _ActionableNode(be.CT_TEXT, name="同事沟通进度") if cand.coworker_tab else None
        return be.ResumeOverlay(
            dialog_element=_ActionableNode(be.CT_GROUP, automation_id="boss-dynamic-dialog-mock"),
            dialog_automation_id="boss-dynamic-dialog-mock",
            dialog_bounds={"x": 0, "y": 0, "width": 120, "height": 90},
            resume_doc_element=_ActionableNode(be.CT_DOCUMENT),
            resume_doc_url="https://www.zhipin.com/web/frame/c-resume/",
            resume_doc_bounds={"x": 10, "y": 10, "width": 80, "height": 70},
            resume_canvas_element=canvas,
            resume_canvas_bounds={"x": 10, "y": 10, "width": 80, "height": 70},
            greeting_button=greet_btn,
            greeting_button_name=greet_btn.CurrentName,
            greeted=cand.card_greeted,
            close_button=close_btn,
            coworker_tab=coworker_tab,
            coworker_tab_name="同事沟通进度" if coworker_tab else "",
            candidate_name="样例甲",
            body_anchors=[f"合成工厂{cand.label}"],
            resume_anchor_id=f"fixture:{cand.label}",
            coworker_texts=list(cand.coworker_texts),
            sidebar_texts=list(cand.coworker_texts),
        )

    # BossElectronAdapter compatible interface
    def detect_state(self, *, ax_timeout_s: float = 0.2) -> dict[str, Any]:
        return {
            "state": self.anomaly_snapshot.boss_state,
            "window": self.bound_window.to_dict(),
            "documents": [],
            "active_module": "recommend",
        }

    def extract_recommend_cards(self) -> list[be.RecommendCard]:
        return list(self._cards)

    def extract_resume_overlay(self) -> be.ResumeOverlay | None:
        return self.active_overlay

    def dispatch_action(self, element: Any) -> dict[str, Any]:
        return be.dispatch_uia3_action(element)

    def scroll_into_view(self, element: Any) -> dict[str, Any]:
        self.events_log.append("scroll")
        return be.scroll_element_into_view(element)

    def is_on_secondary_display(self) -> bool:
        return False

    def capture_region_frame(
        self,
        bounds: dict[str, int],
        hwnd: int | None = None,
        *,
        flags: int = be.PW_RENDERFULLCONTENT,
        center_roi_fraction: float = 0.8,
    ) -> dict[str, Any]:
        assert flags == be.PW_RENDERFULLCONTENT
        bgra = (
            self.active_candidate.frame_bgra
            if self.active_candidate is not None and self.active_candidate.frame_bgra is not None
            else self.default_rich_bgra
        )
        w, h = 120, 90
        cropped, cw, ch = be.crop_bgra(
            bgra, w, h, x=bounds["x"], y=bounds["y"], crop_width=bounds["width"], crop_height=bounds["height"]
        )
        stats = be.compute_luma_stats_from_bgra(cropped, cw, ch, center_roi_fraction=center_roi_fraction)
        health = be.assess_frame_health(stats)
        if not health.ok:
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": health.reason,
                "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
                "flags": int(flags),
                "stats": stats,
                "bgra": None,
            }
        return {
            "ok": True,
            "fallback_decision": None,
            "reason": "ok",
            "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
            "flags": int(flags),
            "stats": stats,
            "width": cw,
            "height": ch,
            "bgra": cropped,
        }

    # SignalCollector compatible interface
    def collect(self, *, check_screenshot: bool = False, check_selectors: bool = False) -> anomaly_mod.BossSignalSnapshot:
        self.inspect_calls += 1
        if callable(self.on_inspect_hook):
            self.on_inspect_hook(self.inspect_calls, self)
        return self.anomaly_snapshot

    def ocr_fn(self, _bgra: bytes, _w: int, _h: int) -> dict[str, Any]:
        assert self.active_candidate is not None
        text = self.active_candidate.ocr_text
        if text:
            text = f"样例甲\n个人优势\n{text}\n工作经历\n公司: 合成工厂{self.active_candidate.label}\n牛人分析器"
        return {"ok": True, "text": text}


class _PinnedHarness(_MockBossHarness):
    """Real modal probe and live-control checks against an in-memory RawView."""
    probe_resume_dialog = be.BossElectronAdapter.probe_resume_dialog
    probe_greeting_receipt = be.BossElectronAdapter.probe_greeting_receipt
    resume_surface_bounds = be.BossElectronAdapter.resume_surface_bounds
    _resume_physical_bounds = be.BossElectronAdapter._resume_physical_bounds
    resume_control_current = be.BossElectronAdapter.resume_control_current
    _resolve_walker = be.BossElectronAdapter._resolve_walker
    full_reads = 0

    @property
    def bound_layers(self):
        root = _ActionableNode(be.CT_DOCUMENT)
        if self.active_overlay is not None:
            root.raw_children = [self.active_overlay.dialog_element]
        return be.DocumentLayers(recommend_frame=root)

    def read_bound_native_account_id(self):
        return "fixture-account"

    def _build_overlay(self, cand):
        ov = super()._build_overlay(cand)
        ov.dialog_element.GetRuntimeId = lambda: (9, 1)
        ov.resume_canvas_element.GetRuntimeId = lambda: (9, 2)
        ov.native_account_id = self.read_bound_native_account_id()
        ov.greeting_button_bounds = dict(ov.greeting_button.CurrentBoundingRectangle)
        self.backend = self
        return ov

    def find_dialog_greeting_buttons(self, dialog):
        return [self.active_overlay.greeting_button]

    def extract_resume_overlay(self, *, dialog=None):
        self.full_reads += 1
        ov = self.active_overlay
        if ov is None:
            return None
        assert dialog is None or dialog is ov.dialog_element
        return replace(ov, resume_anchor_id=be._resume_anchor(ov.resume_canvas_element, ov.resume_doc_element))


class _FakeConfigProvider:
    def __init__(self, api_key: str = "test-placeholder-key") -> None:
        self.api_key = api_key

    def get_settings(self) -> dict[str, Any]:
        return {
            "settings": {
                "llm_base_url": "https://api.deepseek.com/v1",
                "llm_model": "deepseek-chat",
                "llm_timeout_seconds": 10.0,
                "llm_confidence_threshold": 0.65,
            }
        }

    def get_runtime_secrets(self) -> dict[str, str]:
        return {"llm_api_key": self.api_key}


class ElectronGreetingLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.db_path = self.tmp_dir / "ledger.sqlite3"
        self.clock = _FakeClock()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _build_loop(
        self,
        profile_path: Path,
        harness: _MockBossHarness,
        *,
        target: int = 10,
        dry_run: bool = False,
        llm: llm_client.LLMClient | None = None,
        provider: Any = None,
        alerts_out: list[dict[str, Any]] | None = None,
        progress_out: list[dict[str, Any]] | None = None,
        composition_visible_fn: Any = None,
        strict_coworker_require_tab: bool = False,
    ) -> egl.ElectronGreetingLoop:
        alerts = alerts_out if alerts_out is not None else []
        progress = progress_out if progress_out is not None else []
        loop_ref: dict[str, egl.ElectronGreetingLoop] = {}
        monitor = anomaly_mod.AnomalyMonitor(
            collector=harness,
            db_path=self.db_path,
            get_active_run_id=lambda: loop_ref["loop"].run_id if "loop" in loop_ref else None,
            on_alert=alerts.append,
            clock_fn=self.clock.now,
        )
        cfg = egl.LoopConfig(
            profile_path=profile_path,
            target=target,
            dry_run=dry_run,
            db_path=self.db_path,
            strict_coworker_require_tab=strict_coworker_require_tab,
        )
        loop = egl.ElectronGreetingLoop(
            cfg,
            boss_adapter=harness,  # type: ignore[arg-type]
            anomaly_monitor=monitor,
            config_provider=provider or _FakeConfigProvider(),  # type: ignore[arg-type]
            llm=llm,
            ocr_fn=harness.ocr_fn,
            on_progress=progress.append,
            on_health_alert=alerts.append,
            composition_visible_fn=composition_visible_fn or (lambda: False),
            foreground_window_fn=lambda: 0x3102A,
            sleep_fn=self.clock.sleep,
            monotonic_fn=self.clock.monotonic,
            clock_fn=self.clock.now,
        )
        loop_ref["loop"] = loop
        return loop

    def test_reacquired_contacted_card_skips_open_and_review(self):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        candidate = _CandidateFixture("recheck", ["电子测试 3年"], "电子测试与产线检验经验。")
        harness = _MockBossHarness([candidate])
        loop = self._build_loop(profile, harness, dry_run=True)
        original = harness._cards[0]
        contacted = replace(original, greeted=True, action_name="继续沟通")
        harness.extract_recommend_cards = lambda: [contacted]
        harness.dispatch_action_once = Mock()
        loop._pre_action_gate = Mock()
        loop._capture_and_ocr_resume = Mock()
        loop._score_and_ai_review = Mock()
        loop._ensure_run_record()
        summary = egl.LoopSummary(loop.run_id, loop.position, "running", "", 1, True)
        self.assertEqual(loop._process_single_card(original, egl.candidate_fingerprint(original), summary), "skipped")
        self.assertEqual((summary.already_greeted_skipped, summary.electronic_opened), (1, 0))
        harness.dispatch_action_once.assert_not_called()
        loop._capture_and_ocr_resume.assert_not_called()
        loop._score_and_ai_review.assert_not_called()

    def test_checked_resume_expires_and_rechecks_before_read(self):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        candidate = _CandidateFixture("handoff", ["电子测试 3年"], "电子测试与产线检验经验。")
        harness = _MockBossHarness([candidate])
        loop = self._build_loop(profile, harness, dry_run=True)
        overlay = harness._build_overlay(candidate)
        loop._pre_action_gate = Mock()
        harness.read_resume_accessibility = Mock(return_value=[])
        loop._refresh_resume_identity = Mock(return_value=None)
        checked_at = self.clock.monotonic()
        self.clock.sleep(0.5)
        result = loop._capture_and_ocr_resume(overlay, checked_at=checked_at)
        self.assertEqual(result.stage, "identity")
        harness.read_resume_accessibility.assert_not_called()
        loop._refresh_resume_identity.assert_called_once()
        # A fresh handoff still rejects an identity change during the text read.
        result = loop._capture_and_ocr_resume(overlay, checked_at=self.clock.monotonic())
        self.assertEqual(result.reason, "resume_identity_changed_after_uia")
        harness.read_resume_accessibility.assert_called_once()
        self.assertEqual(loop._refresh_resume_identity.call_count, 2)

    def test_single_match_and_stale_review_rejected(self):
        from types import SimpleNamespace
        profile = _write_job_md(self.tmp_dir, overall_review="开", overall_review_on_pass="开")
        loop = self._build_loop(profile, _MockBossHarness([]), dry_run=True)
        text = "六年电子测试经验，熟悉产线检验标准，精通万用表和示波器测试。"
        summary = egl.LoopSummary(loop.run_id, loop.position, "running", "", 1, True)
        for mode in ("passing", "deduction", "reload", "edit"):
            resume = text + ("曾兼职保安。" if mode == "deduction" else "")
            expected = egl.overall_review.request(loop.rules, dict(keyword_text=resume, read_complete=True))
            self.assertIsNotNone(expected)
            requests = []
            def respond(kind, request):
                requests.append(request)
                if mode == "reload":
                    loop.rules = dict(loop.rules)
                if mode == "edit":
                    loop.rules["hr_job_config"]["position"] = "新岗位"
                return SimpleNamespace(ok=True, degraded=False, data=dict(
                    request_id=request["request_id"], suitable=True, reason="匹配", pros="经验", cons="待核实", quotes=[text]))
            with patch.object(loop, "_get_llm_client", return_value=SimpleNamespace(resolve_handoff=respond)), \
                    patch.object(egl.hr_job, "match", wraps=egl.hr_job.match) as match:
                decision, reason, detail = loop._score_and_ai_review(card_text="", ocr_text=resume, summary=summary)
            self.assertEqual(requests, [expected])
            self.assertEqual(match.call_count, 1)
            self.assertEqual(decision, "review" if mode in ("reload", "edit") else "greet", reason)
            self.assertNotIn("full_resume", detail)
            if mode in ("reload", "edit"):
                self.assertIn("stale_response", reason)

    def test_native_text_read_skips_ocr_and_reports_verified_resume_text(self):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        candidate = _CandidateFixture("uianative", ["电子测试 3年"], "电子测试与产线检验经验。")
        harness = _MockBossHarness([candidate])
        uia_text = "\n".join((
            "样例甲", "个人优势", candidate.ocr_text,
            "工作经历", f"公司: 合成工厂{candidate.label}", "牛人分析器",
        ))
        harness.read_resume_accessibility = Mock(return_value=[("uia_text", uia_text, True)])
        harness.ocr_fn = Mock(wraps=harness.ocr_fn)
        loop = self._build_loop(profile, harness, dry_run=True)
        reporter = Mock()
        loop._platform_reporter = reporter
        summary = loop.run()
        self.assertEqual((summary.dry_run_eligible, harness.open_clicks), (1, 1))
        harness.ocr_fn.assert_not_called()
        reporter.report_candidate.assert_called_once()
        record = reporter.report_candidate.call_args.args[0]
        self.assertIn("电子测试与产线检验经验", record["ocr_text"])
        self.assertIn(f"合成工厂{candidate.label}", record["ocr_text"])
        self.assertNotIn("capture_frame", reporter.report_candidate.call_args.kwargs)

    def test_focus_timeout_pauses_before_any_action_and_normal_focus_recovers(self):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        blocked_harness = _MockBossHarness([
            _CandidateFixture("blocked", ["电子测试 3年"], "电子测试与产线检验经验。"),
        ])
        blocked = self._build_loop(profile, blocked_harness, composition_visible_fn=lambda: True)
        blocked.config.focus_timeout_seconds = 0.3
        paused = blocked.run()
        self.assertEqual((paused.state, paused.stop_reason), ("paused", "focus_guard_timeout"))
        self.assertEqual((blocked_harness.open_clicks, blocked_harness.greet_clicks), (0, 0))

        clear_harness = _MockBossHarness([
            _CandidateFixture("clear", ["电子测试 3年"], "电子测试与产线检验经验。"),
        ])
        clear = self._build_loop(profile, clear_harness, dry_run=True)
        resumed = clear.run()
        self.assertEqual(resumed.dry_run_eligible, 1)
        self.assertEqual(clear_harness.open_clicks, 1)

    def test_long_list_rotates_before_scroll_without_revisiting_cards(self):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        harness = _MockBossHarness([
            _CandidateFixture(f"test-{i}", [f"电子测试 {i+1}年"], f"电子测试经验编号{i}，熟练使用万用表与示波器。") for i in range(60)
        ])
        cards = harness._cards[:]
        harness._cards = cards[:15]

        counts = []
        def rotate(_):
            counts.append(harness.open_clicks)
            start = min(harness.open_clicks, 45)
            harness._cards = cards[start:start+15]
            return True
        harness.refresh_recommend_tab = Mock(side_effect=rotate)
        harness.scroll_into_view = Mock(return_value={"ok": True})
        loop = self._build_loop(profile, harness, dry_run=True)
        loop.config.max_views = 100
        result = loop.run()
        self.assertEqual(result.stop_reason, "cards_exhausted")
        self.assertEqual(result.dry_run_eligible, 60)
        self.assertEqual(counts, [15, 30, 45, 60])
        self.assertEqual(harness.scroll_into_view.call_count, loop.config.max_scroll_rounds_without_new_cards)
        self.assertEqual((harness.open_clicks, harness.close_clicks, harness.greet_clicks), (60, 60, 0))

    def test_tail_refresh_keeps_seen_candidates_and_stops_after_unchanged_batch(self):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        harness = _MockBossHarness([
            _CandidateFixture("first", ["装配 3年"], "装配"),
            _CandidateFixture("next", ["检验 2年"], "检验"),
        ])
        cards = harness._cards[:]
        harness._cards = cards[:1]
        harness.scroll_into_view = Mock(return_value={"ok":True})
        def refresh(_):
            harness._cards = cards[:]
            return True
        harness.refresh_recommend_tab = Mock(side_effect=refresh)
        loop = self._build_loop(profile, harness, dry_run=True)
        loop._process_single_card = Mock(return_value="skipped")
        result = loop.run()
        self.assertEqual(result.stop_reason, "cards_exhausted")
        self.assertEqual([c.args[0] for c in loop._process_single_card.call_args_list], cards)
        self.assertEqual(harness.refresh_recommend_tab.call_count, 2)
        self.assertEqual(harness.scroll_into_view.call_count, 3 * loop.config.max_scroll_rounds_without_new_cards)

    def test_viewed_card_is_skipped_before_dispatch_and_acquisition(self):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        harness = _MockBossHarness([
            _CandidateFixture("viewed", ["电子测试 3年"], "电子测试与产线检验经验。"),
        ])
        card = harness._cards[0]
        fingerprint = egl.candidate_fingerprint(card)
        card.already_viewed = True
        card.texts.append("已查看")
        self.assertEqual(egl.candidate_fingerprint(card), fingerprint)
        loop = self._build_loop(profile, harness, dry_run=True)
        loop._capture_and_ocr_resume = Mock()
        result = loop.run()
        self.assertEqual((result.viewed, result.electronic_opened, harness.open_clicks), (0, 0, 0))
        loop._capture_and_ocr_resume.assert_not_called()
        with contextlib.closing(ledger.connect(self.db_path)) as db:
            self.assertEqual(sum(egl.resume_acquisition.attempt_counts(db).values()), 0)

    def test_open_retry_keeps_distinct_attempts_in_one_group(self):
        self._assert_open_retry_identity(change_identity=False)

    def test_open_retry_changed_identity_stops_before_read_or_score(self):
        self._assert_open_retry_identity(change_identity=True)

    def test_open_failure_stops_after_two_dispatches_and_records_both(self):
        self._assert_open_retry_identity(change_identity=False, fail_twice=True)

    def test_card_that_turns_viewed_before_retry_has_no_second_attempt(self):
        self._assert_open_retry_identity(change_identity=False, viewed_after_failure=True)

    def _assert_open_retry_identity(
        self, *, change_identity: bool, fail_twice: bool = False, viewed_after_failure: bool = False
    ):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        candidate = _CandidateFixture("retry", ["电子测试 3年"], "电子测试与产线检验经验。")
        harness = _MockBossHarness([candidate])
        actions = []

        def dispatch_once(target):
            if harness.active_overlay is not None and target is harness.active_overlay.close_button:
                return harness.dispatch_action(target)
            actions.append(target)
            if len(actions) == 1 or fail_twice:
                if viewed_after_failure:
                    harness._cards[0].already_viewed = True
                    harness._cards[0].texts.append("已查看")
                else:
                    harness._cards[0].texts.append("刚刚活跃")
                raise be.BossElectronError("uia3_action_dispatch_failed:legacy")
            result = harness.dispatch_action(target)
            if change_identity:
                harness.active_overlay.body_anchors = ["合成换人工厂"]
            return result

        harness.dispatch_action_once = dispatch_once

        def coordinate_open(_card, target):
            if fail_twice:
                actions.append(target)
                return True  # A posted click that never opens an overlay.
            return bool(dispatch_once(target))

        harness.click_resume_open_target = coordinate_open
        loop = self._build_loop(profile, harness, dry_run=True)
        loop.config.auto_reply_enabled = False
        loop.config.open_overlay_timeout_s = 0.25
        loop._capture_and_ocr_resume = Mock(wraps=loop._capture_and_ocr_resume)
        loop._score_and_ai_review = Mock(wraps=loop._score_and_ai_review)
        loop._report_candidate_to_platform = Mock()
        result = loop.run()
        self.assertEqual(len(actions), 1 if viewed_after_failure else 2)
        self.assertEqual(harness.greet_clicks, 0)
        with contextlib.closing(ledger.connect(self.db_path)) as db:
            attempts = list(db.execute(
                "SELECT attempt_id, retry_group_id, status, error_stage FROM resume_attempts ORDER BY rowid"
            ))
        self.assertEqual(len(attempts), len(actions))
        self.assertEqual(tuple(attempts[0])[2:], ("failed", "open"))
        if viewed_after_failure:
            self.assertEqual((result.viewed, result.review, result.electronic_opened), (0, 0, 0))
            loop._capture_and_ocr_resume.assert_not_called()
            return
        self.assertNotEqual(attempts[0][0], attempts[1][0])
        self.assertEqual(attempts[0][1], attempts[1][1])
        if fail_twice:
            self.assertEqual(tuple(attempts[1])[2:], ("failed", "open"))
            self.assertEqual((result.skipped, result.review), (1, 0))
            loop._capture_and_ocr_resume.assert_not_called()
        elif change_identity:
            self.assertEqual(tuple(attempts[1])[2:], ("unknown", "identity"))
            self.assertEqual((result.review, result.skipped, result.dry_run_eligible), (0, 1, 0))
            loop._capture_and_ocr_resume.assert_not_called()
            loop._score_and_ai_review.assert_not_called()
            loop._report_candidate_to_platform.assert_not_called()
        else:
            self.assertEqual(tuple(attempts[1])[2:], ("complete", None))
            self.assertEqual(result.dry_run_eligible, 1)
            loop._capture_and_ocr_resume.assert_called_once()

    def test_linked_reply_switch_failure_restores_recommend_unless_manually_stopped(self):
        for stop in (False, True):
            with self.subTest(stop=stop):
                harness = _MockBossHarness([])
                loop = self._build_loop(_write_job_md(self.tmp_dir), harness)
                loop.config.auto_reply_enabled = True
                loop._recommend_job_synced = True
                active_module = "recommend"
                original_detect = harness.detect_state
                harness.detect_state = lambda **kwargs: dict(original_detect(**kwargs), active_module=active_module)

                def restore(state, **_kwargs):
                    nonlocal active_module
                    self.assertEqual(state["active_module"], "chat")
                    active_module = "recommend"
                    return True

                loop._ensure_recommend_ready = Mock(side_effect=restore)
                loop._reply_accepts_cancel = True

                def failed_reply(_trigger, *, cancel_check_fn):
                    nonlocal active_module
                    self.assertIsNone(cancel_check_fn())
                    active_module = "chat"
                    if stop:
                        loop.request_stop()
                        self.assertEqual(cancel_check_fn(), "greeting_loop_stopped")
                    return {"navigated_chat": True, "reason": "conversation_switch_timeout"}

                loop._auto_reply_handler = Mock(side_effect=failed_reply)
                summary = egl.LoopSummary(loop.run_id, "", "running", "", 1, False)
                if stop:
                    with self.assertRaises(egl._LoopHalt):
                        loop._maybe_interleave_auto_reply(summary, trigger="test", force_scan=True)
                    loop._ensure_recommend_ready.assert_not_called()
                    self.assertEqual(active_module, "chat")
                else:
                    self.assertTrue(loop._maybe_interleave_auto_reply(summary, trigger="test", force_scan=True))
                    loop._ensure_recommend_ready.assert_called_once()
                    self.assertTrue(loop._ensure_recommend_ready.call_args.kwargs["force_job_sync"])
                    self.assertFalse(loop._recommend_job_synced)
                    self.assertEqual(active_module, "recommend")
                loop._auto_reply_handler.assert_called_once()
                self.assertEqual((summary.replied, harness.greet_clicks), (0, 0))

    def _loop_with_job_badge(self, badge):
        harness = _MockBossHarness([])
        loop = self._build_loop(_write_job_md(self.tmp_dir), harness)
        loop.config.auto_reply_enabled = True
        harness.read_unread_chat_badge = Mock(return_value=badge)
        harness.detect_state = Mock(return_value={"active_module": "recommend"})
        loop._auto_reply_handler = Mock(return_value={
            "ok": True, "retained_job_badge": badge,
            "outcomes": [{"ok": True, "action": "skipped", "reason": "reply_disabled"}],
        })
        return loop, egl.LoopSummary(loop.run_id, "", "running", "", 5, False)

    def test_disabled_job_badge_stays_ignored_until_new_unread(self):
        loop, summary = self._loop_with_job_badge(2)
        scan = loop._maybe_interleave_auto_reply
        scan(summary, trigger="after_candidate")
        for trigger in ("after_candidate", "batch_boundary", "rest_interval"):
            self.clock.sleep(3600)
            scan(summary, trigger=trigger)
        self.assertIsNone(loop._pending_reply_badge("unread_badge"))  # Keep current resume open.
        loop.boss.read_unread_chat_badge.return_value = 1
        scan(summary, trigger="after_candidate")
        self.assertEqual(loop._auto_reply_handler.call_count, 1)
        loop.boss.read_unread_chat_badge.return_value = 2
        scan(summary, trigger="batch_boundary")
        self.assertEqual(loop._auto_reply_handler.call_count, 2)
        loop.boss.read_unread_chat_badge.return_value = 0
        scan(summary, trigger="after_candidate")
        loop.boss.read_unread_chat_badge.return_value = 2
        scan(summary, trigger="batch_boundary")
        self.assertEqual(loop._auto_reply_handler.call_count, 3)

    def test_retained_badge_does_not_block_recovery_resume_or_reconfiguration(self):
        loop, summary = self._loop_with_job_badge(1)
        loop._platform_client = Mock()
        loop._platform_client.daily_mappings_list.return_value = []
        loop._platform_client.reply_session_stamp.return_value = ("demo", 1)
        scan = lambda **kwargs: loop._maybe_interleave_auto_reply(summary, trigger="batch_boundary", **kwargs)
        scan()
        scan()
        self.assertEqual(loop._auto_reply_handler.call_count, 1)
        scan(force_scan=True)
        loop._auto_reply_due = lambda: True
        scan()
        loop._auto_reply_due = lambda: False
        self.assertEqual(loop._auto_reply_handler.call_count, 3)
        loop.request_pause()
        loop.request_resume()
        scan()
        loop._platform_client.daily_mappings_list.return_value = [{"auto_reply": True, "job_id": 12}]
        scan()
        loop._platform_client.reply_session_stamp.return_value = ("other", 2)
        scan()
        scan()
        self.assertEqual(loop._auto_reply_handler.call_count, 6)

    def test_disabled_and_enabled_unreads_share_one_round_then_new_badge_wakes(self):
        loop, summary = self._loop_with_job_badge(2)
        loop._auto_reply_handler.return_value.update(replied_count=1, retained_job_badge=1)
        scan = loop._maybe_interleave_auto_reply
        scan(summary, trigger="after_candidate")
        loop.boss.read_unread_chat_badge.return_value = 1
        scan(summary, trigger="batch_boundary")
        self.clock.sleep(240)
        scan(summary, trigger="after_candidate")
        self.assertEqual((summary.replied, loop._auto_reply_handler.call_count), (1, 1))
        loop.boss.read_unread_chat_badge.return_value = 2
        scan(summary, trigger="batch_boundary")
        self.assertEqual((summary.replied, loop._auto_reply_handler.call_count), (2, 2))

    def test_unmapped_badge_backs_off_but_new_badge_interrupts(self):
        harness = _MockBossHarness([])
        loop = self._build_loop(_write_job_md(self.tmp_dir), harness)
        loop.config.auto_reply_enabled = True
        harness.read_unread_chat_badge = Mock(return_value=1)
        harness.detect_state = Mock(return_value={"active_module":"recommend"})
        loop._auto_reply_handler = Mock(return_value={"outcomes":[{"reason":"job_not_mapped"}]})
        summary = egl.LoopSummary(loop.run_id, "", "running", "", 1, False)
        loop._maybe_interleave_auto_reply(summary, trigger="after_candidate")
        self.clock.sleep(65)
        loop._maybe_interleave_auto_reply(summary, trigger="after_candidate")
        self.assertEqual(loop._auto_reply_handler.call_count,1)
        harness.read_unread_chat_badge.return_value = 2
        loop._maybe_interleave_auto_reply(summary, trigger="after_candidate")
        self.assertEqual(loop._auto_reply_handler.call_count,2)
        self.clock.sleep(181)
        loop._maybe_interleave_auto_reply(summary, trigger="after_candidate")
        self.assertEqual(loop._auto_reply_handler.call_count,3)

    def test_reply_requires_unread_badge_or_explicit_scan(self):
        harness = _MockBossHarness([])
        loop = self._build_loop(_write_job_md(self.tmp_dir), harness)
        loop.config.auto_reply_enabled = True
        self.assertEqual(loop.config.reply_backstop_seconds, 0.0)
        harness.read_unread_chat_badge = Mock(return_value=0)
        active_module = "recommend"
        detect = harness.detect_state
        harness.detect_state = lambda **kwargs: dict(detect(**kwargs), active_module=active_module)

        def scan(_trigger):
            nonlocal active_module
            active_module = "chat"
            self.clock.sleep(25)
            return {"navigated_chat": True}

        def restore(*_args, **_kwargs):
            nonlocal active_module
            self.clock.sleep(20)
            active_module = "recommend"

        loop._auto_reply_handler = Mock(side_effect=scan)
        loop._ensure_recommend_ready = Mock(side_effect=restore)
        summary = egl.LoopSummary(loop.run_id, "", "running", "", 1, False)
        for _ in range(3):
            self.clock.sleep(45)
            self.assertFalse(loop._maybe_interleave_auto_reply(summary, trigger="after_candidate"))
        loop._auto_reply_handler.assert_not_called()

        loop.config.reply_backstop_seconds = 40
        self.assertFalse(loop._maybe_interleave_auto_reply(summary, trigger="after_candidate"))
        self.assertFalse(loop._maybe_interleave_auto_reply(summary, trigger="batch_boundary"))
        self.clock.sleep(40)
        self.assertFalse(loop._maybe_interleave_auto_reply(summary, trigger="batch_boundary"))
        loop._auto_reply_handler.assert_not_called()
        harness.read_unread_chat_badge.return_value = 1
        fixture = _CandidateFixture("overlay", ["fixture"], "")
        with patch.object(harness, "extract_resume_overlay", return_value=harness._build_overlay(fixture)):
            self.assertFalse(loop._maybe_interleave_auto_reply(summary, trigger="batch_boundary"))
        loop._auto_reply_handler.assert_not_called()
        self.assertTrue(loop._maybe_interleave_auto_reply(summary, trigger="batch_boundary"))
        harness.read_unread_chat_badge.return_value = 0
        self.assertTrue(loop._maybe_interleave_auto_reply(summary, trigger="batch_boundary", force_scan=True))
        self.assertEqual(loop._auto_reply_handler.call_count, 2)

    def test_overlay_first_seen_at_deadline_gets_confirmation_poll(self):
        candidate = _CandidateFixture("late", ["电子测试"], "")
        harness = _MockBossHarness([candidate])
        loop = self._build_loop(_write_job_md(self.tmp_dir), harness)
        self.assertEqual(loop.config.open_overlay_timeout_s, 12.0)
        loop.config.open_overlay_timeout_s = 0.5
        overlay = harness._build_overlay(candidate)
        observed_at = []

        def extract_overlay():
            if self.clock.monotonic() >= 0.5:
                observed_at.append(self.clock.monotonic())
                return overlay
            return None

        harness.extract_resume_overlay = extract_overlay
        self.assertIs(loop._wait_for_overlay_ready(expected_card=harness._cards[0]), overlay)
        self.assertEqual(observed_at, [0.5, 0.75])

    def test_overlay_confirmation_grace_yields_to_pause(self):
        candidate = _CandidateFixture("late", ["电子测试"], "")
        harness = _MockBossHarness([candidate])
        loop = self._build_loop(_write_job_md(self.tmp_dir), harness)
        loop.config.open_overlay_timeout_s = 0.25

        def extract_overlay():
            if self.clock.monotonic() < 0.25:
                return None
            loop.request_pause()
            return harness._build_overlay(candidate)

        harness.extract_resume_overlay = extract_overlay
        with self.assertRaises(egl._LoopHalt) as result:
            loop._wait_for_overlay_ready(expected_card=harness._cards[0])
        self.assertEqual(result.exception.reason, "manual_pause")
        self.assertEqual(self.clock.monotonic(), 0.25)

    def test_retry_reuses_matching_late_overlay_and_closes_nonmatching_overlay(self):
        for matches in (True, False):
            with self.subTest(matches=matches):
                self.clock = _FakeClock()
                candidate = _CandidateFixture("target", ["电子测试 3年"], "电子测试与产线检验经验。")
                other = _CandidateFixture("other", ["电子测试 3年"], "")
                harness = _MockBossHarness([candidate])
                loop = self._build_loop(_write_job_md(self.tmp_dir, min_view_s=0), harness, dry_run=True)
                loop.config.max_views = 1
                loop.config.open_overlay_timeout_s = 0.25
                harness.click_resume_open_target = Mock(side_effect=lambda _card, target: harness.dispatch_action(target))

                def dispatch_once(target):
                    if harness.active_overlay is not None and target is harness.active_overlay.close_button:
                        return harness.dispatch_action(target)
                    return {"ok": True}

                harness.dispatch_action_once = Mock(side_effect=dispatch_once)
                wait = loop._wait_for_overlay_ready

                def publish_after_timeout(**kwargs):
                    result = wait(**kwargs)
                    if result is None:
                        shown = candidate if matches else other
                        harness.active_candidate = shown
                        harness.active_overlay = harness._build_overlay(shown)
                        harness._cards[0].already_viewed = matches
                    return result

                loop._wait_for_overlay_ready = publish_after_timeout
                summary = loop.run()
                self.assertEqual((summary.dry_run_eligible, summary.review), (1, 0))
                self.assertIsNone(harness.active_overlay)
                if matches:
                    harness.click_resume_open_target.assert_not_called()
                    self.assertEqual(harness.events_log, ["close:target"])
                else:
                    harness.click_resume_open_target.assert_called_once()
                    self.assertEqual(harness.events_log, ["close:other", "open:target", "close:target"])

    def test_list_prefilter_veto_and_already_greeted_skips_without_opening_resume(self):
        profile = _write_job_md(self.tmp_dir)
        harness = _MockBossHarness(
            [
                _CandidateFixture("already", ["测试工程师 3年"], "", card_greeted=True),
                _CandidateFixture("miss", ["厨师 5年 餐饮"], ""),
                _CandidateFixture("veto", ["测试 实习生 1年"], ""),
                _CandidateFixture(
                    "good",
                    ["电子测试 3年"],
                    "三年电子测试和产线检验经验，熟练使用万用表与示波器执行检验标准。",
                ),
            ]
        )
        loop = self._build_loop(profile, harness, target=5)
        summary = loop.run()

        self.assertEqual(summary.sent, 1)
        self.assertEqual(summary.electronic_opened, 1)
        self.assertEqual(summary.already_greeted_skipped, 1)
        self.assertEqual(summary.list_skipped, 2)
        self.assertEqual(harness.open_clicks, 1)
        self.assertEqual(harness.greet_clicks, 1)
        self.assertEqual(harness.close_clicks, 1)

    def test_black_frame_capture_intercepts_fail_closed_and_freezes_ledger(self):
        profile = _write_job_md(self.tmp_dir)
        harness = _MockBossHarness(
            [
                _CandidateFixture(
                    "black_cand",
                    ["电子测试 4年"],
                    "应当永远不会被OCR读取",
                    frame_bgra=_make_solid_bgra(0, 120, 90),
                ),
                _CandidateFixture(
                    "second_cand",
                    ["电子测试 5年"],
                    "三年电子测试，熟练使用万用表。",
                ),
            ]
        )
        alerts: list[dict[str, Any]] = []
        loop = self._build_loop(profile, harness, target=5, alerts_out=alerts)
        summary = loop.run()

        self.assertEqual(summary.state, "paused")
        self.assertEqual(summary.stop_reason, "anomaly:capture_black_frame")
        self.assertEqual(summary.review, 0)
        self.assertEqual(summary.skipped, 1)
        self.assertEqual(summary.sent, 0)
        self.assertEqual(harness.open_clicks, 1)  # Never proceeded to second candidate
        self.assertEqual(harness.greet_clicks, 0)
        self.assertTrue(any(a.get("code") == "capture_black_frame" for a in alerts))
        with contextlib.closing(ledger.connect(self.db_path)) as db:
            self.assertEqual(ledger.control_state(db, summary.run_id), "paused")
            self.assertEqual(ledger.pause_reason(db, summary.run_id), "capture_black_frame")

    def test_negative_deduction_triggers_deepseek_overall_review_pass_reject_and_fail_closed(self):
        profile = _write_job_md(self.tmp_dir, overall_review="开", overall_review_on_pass="关")
        # Positive A+B hits (70分) minus 1 negative hit ("保安", -10分) => 60分 < 70分 => triggers AI overall_review!
        resume_pass = "五年电子测试经验，熟练使用万用表与示波器。曾兼任过厂区保安巡查协助。"
        resume_reject = "一年电子测试经验，用过万用表。近三年全职从事保安工作。"
        resume_bad_json = "四年电子测试经验，熟悉万用表和产线检验。曾短暂协助保安门禁。"

        responses: list[Any] = [
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "suitable": True,
                                    "reason": "主业为电子测试且熟练万用表",
                                    "pros": "5年电子测试经验",
                                    "cons": "有短暂协助记录",
                                    "quotes": ["五年电子测试经验，熟练使用万用表与示波器。"],
                                    "confidence": 0.91,
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "suitable": False,
                                    "reason": "近三年主业已脱离测试岗位",
                                    "pros": "了解万用表",
                                    "cons": "近三年从事保安",
                                    "quotes": ["近三年全职从事保安工作。"],
                                    "confidence": 0.88,
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
            # Two malformed outputs for candidate 3 (initial + 1 format retry) -> fail-closed review
            {"choices": [{"message": {"content": "NOT_JSON_AT_ALL"}}]},
            {"choices": [{"message": {"content": "{broken"}}]},
        ]
        call_idx = {"i": 0}

        def _fake_transport(_url, _headers, _body, _timeout):
            idx = call_idx["i"]
            call_idx["i"] += 1
            return responses[idx]

        provider = _FakeConfigProvider(api_key="test-deepseek-key")
        client = llm_client.LLMClient.from_config_provider(provider, http_transport=_fake_transport)
        harness = _MockBossHarness(
            [
                _CandidateFixture("c_pass", ["电子测试 5年"], resume_pass),
                _CandidateFixture("c_reject", ["电子测试 1年"], resume_reject),
                _CandidateFixture("c_failclosed", ["电子测试 4年"], resume_bad_json),
            ]
        )
        loop = self._build_loop(profile, harness, target=5, llm=client, provider=provider)
        summary = loop.run()

        self.assertEqual(summary.ai_reviews_run, 3)
        self.assertEqual(summary.sent, 1)
        self.assertEqual(summary.skipped, 2)
        self.assertEqual(summary.review, 0)
        self.assertEqual(harness.greet_clicks, 1)
        statuses = [item["status"] for item in summary.candidate_outcomes]
        self.assertEqual(statuses, ["sent", "skipped", "skipped"])

    def test_llm_auth_circuit_breaker_halts_and_records_skip(self):
        profile = _write_job_md(self.tmp_dir, overall_review="开", overall_review_on_pass="关")
        resume_deduct = "五年电子测试经验，熟练使用万用表与示波器。曾协助保安值班。"

        def _auth_fail_transport(_url, _headers, _body, _timeout):
            raise llm_client.LLMHttpError(401, "invalid api key")

        alerts: list[dict[str, Any]] = []
        provider = _FakeConfigProvider(api_key="bad-key-placeholder")
        client = llm_client.LLMClient.from_config_provider(
            provider,
            http_transport=_auth_fail_transport,
            on_health_alert=alerts.append,
        )
        client.config.circuit_breaker_threshold = 1
        harness = _MockBossHarness(
            [
                _CandidateFixture("c1", ["电子测试 5年"], resume_deduct),
                _CandidateFixture("c2", ["电子测试 6年"], resume_deduct),
            ]
        )
        loop = self._build_loop(profile, harness, target=5, llm=client, provider=provider, alerts_out=alerts)
        summary = loop.run()

        self.assertEqual(summary.state, "paused")
        self.assertEqual(summary.stop_reason, "anomaly:llm_auth_circuit_open")
        self.assertEqual(summary.review, 0)
        self.assertEqual(summary.skipped, 1)
        self.assertEqual(summary.sent, 0)
        self.assertEqual(harness.open_clicks, 1)
        self.assertTrue(any(a.get("code") == "llm_auth_circuit_open" for a in alerts))

    def test_overall_review_on_pass_triggers_llm_even_above_threshold(self):
        profile = _write_job_md(self.tmp_dir, overall_review="关", overall_review_on_pass="开")
        resume_clean = "六年电子测试经验，熟悉产线检验标准，精通万用表和示波器测试。"

        def _transport(_url, _headers, _body, _timeout):
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "suitable": True,
                                    "reason": "高度匹配岗位要求",
                                    "pros": "6年电子测试",
                                    "cons": "无明显短板",
                                    "quotes": ["六年电子测试经验，熟悉产线检验标准，精通万用表和示波器测试。"],
                                    "confidence": 0.95,
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }

        client = llm_client.LLMClient.from_config_provider(_FakeConfigProvider(), http_transport=_transport)
        harness = _MockBossHarness([_CandidateFixture("c_clean", ["电子测试 6年"], resume_clean)])
        loop = self._build_loop(profile, harness, target=5, llm=client)
        summary = loop.run()

        self.assertEqual(summary.ai_reviews_run, 1)
        self.assertEqual(summary.sent, 1)

    def test_human_verification_anomaly_freezes_immediately_with_zero_subsequent_actions(self):
        profile = _write_job_md(self.tmp_dir)
        harness = _MockBossHarness(
            [
                _CandidateFixture(
                    "c1",
                    ["电子测试 4年"],
                    "四年电子测试经验，熟练使用万用表与示波器。",
                ),
                _CandidateFixture(
                    "c2",
                    ["电子测试 5年"],
                    "五年电子测试经验，熟练使用万用表与示波器。",
                ),
            ]
        )
        # Inject human verification captcha signal on the very first inspection!
        harness.anomaly_snapshot = anomaly_mod.BossSignalSnapshot(
            boss_state="workbench_ready",
            main_window=harness.bound_window.to_dict(),
            webview_texts=["安全验证", "请向右滑动完成拼图验证"],
        )
        alerts: list[dict[str, Any]] = []
        loop = self._build_loop(profile, harness, target=10, alerts_out=alerts)
        summary = loop.run()

        self.assertEqual(summary.state, "paused")
        self.assertEqual(summary.stop_reason, "anomaly:human_verification_required")
        self.assertEqual(summary.pause_reason, "human_verification_required")
        self.assertEqual(harness.open_clicks, 0)
        self.assertEqual(harness.greet_clicks, 0)
        self.assertEqual(harness.close_clicks, 0)
        self.assertEqual(harness.events_log, [])
        self.assertTrue(any(a.get("code") == "human_verification_required" for a in alerts))
        with contextlib.closing(ledger.connect(self.db_path)) as db:
            self.assertEqual(ledger.control_state(db, summary.run_id), "paused")
            self.assertEqual(ledger.pause_reason(db, summary.run_id), "human_verification_required")

    def test_coworker_within_threshold_skips_and_unreadable_skips_without_greeting(self):
        profile = _write_job_md(self.tmp_dir, coworker_days=7)
        # Clock is 2026-12-10 12:00 UTC -> 2026-12-08 is 2 days ago (<= 7 days -> skip)
        harness = _MockBossHarness(
            [
                _CandidateFixture(
                    "recent_coworker",
                    ["电子测试 4年"],
                    "四年电子测试经验，熟练使用万用表与示波器。",
                    coworker_tab=True,
                    coworker_texts=["2026-12-08 10:00 同事向Ta发起沟通"],
                ),
                _CandidateFixture(
                    "unreadable_coworker",
                    ["电子测试 5年"],
                    "五年电子测试经验，熟练使用万用表与示波器。",
                    coworker_tab=True,
                    coworker_texts=[],  # Tab present but unreadable -> NEVER fabricate empty -> review!
                ),
                _CandidateFixture(
                    "old_coworker",
                    ["电子测试 6年"],
                    "六年电子测试经验，熟练使用万用表与示波器。",
                    coworker_tab=True,
                    coworker_texts=["2026-11-01 09:00 同事向Ta发起沟通"],
                ),
            ]
        )
        loop = self._build_loop(profile, harness, target=5)
        summary = loop.run()

        self.assertEqual(summary.coworker_skipped, 1)
        self.assertEqual(summary.review, 0)
        self.assertEqual(summary.sent, 1)
        self.assertEqual(
            [o["status"] for o in summary.candidate_outcomes],
            ["skipped", "skipped", "sent"],
        )

    def test_greeting_receipt_verification_and_focus_guard_yield(self):
        profile = _write_job_md(self.tmp_dir)
        harness = _MockBossHarness(
            [
                _CandidateFixture(
                    "unconfirmed",
                    ["电子测试 3年"],
                    "三年电子测试经验，熟悉万用表和示波器。",
                    flip_receipt_on_greet=False,  # Button never flips to 继续沟通 -> unknown!
                ),
                _CandidateFixture(
                    "confirmed",
                    ["电子测试 4年"],
                    "四年电子测试经验，熟悉万用表和示波器。",
                    flip_receipt_on_greet=True,  # Flips to 继续沟通 -> sent!
                ),
            ]
        )
        # Simulate Chinese IME composition visible for first 2 checks, then clears
        ime_polls = {"n": 0}

        def _ime_visible() -> bool:
            ime_polls["n"] += 1
            return ime_polls["n"] <= 2

        loop = self._build_loop(profile, harness, target=5, composition_visible_fn=_ime_visible)
        from operation_counts import OperationCounts
        counts = OperationCounts(self.tmp_dir / "operations.db", lambda: ("sample-person", 1), lambda: 1)
        loop.config.operation_counts = counts
        summary = loop.run()
        self.assertEqual(counts.current()["greeted"], 1)

        self.assertEqual(summary.unknown, 1)
        self.assertEqual(summary.sent, 1)
        self.assertGreaterEqual(ime_polls["n"], 3)
        self.assertTrue(any(abs(s - 0.1) < 1e-6 for s in self.clock.sleeps))

    def test_target_10_auto_stops_with_min_view_wait_and_rest_after_5_greetings(self):
        profile = _write_job_md(self.tmp_dir, min_view_s=10, rest_s=25)
        # 12 eligible candidates, target=10 -> must stop strictly after 10 sent,
        # taking 1 rest of 25s after the 5th greeting (and NOT resting after the 10th since target reached!)
        candidates = [
            _CandidateFixture(
                f"cand_{i}",
                [f"电子测试工程师 第{i}号 5年经验"],
                f"候选人{i}号拥有五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。",
            )
            for i in range(1, 13)
        ]
        harness = _MockBossHarness(candidates)
        progress_events: list[dict[str, Any]] = []
        loop = self._build_loop(profile, harness, target=10, progress_out=progress_events)
        summary = loop.run()

        self.assertEqual(summary.state, "completed")
        self.assertEqual(summary.stop_reason, "target_reached")
        self.assertEqual(summary.sent, 10)
        self.assertEqual(summary.viewed, 10)
        self.assertEqual(harness.greet_clicks, 10)
        self.assertEqual(harness.open_clicks, 10)
        self.assertEqual(harness.close_clicks, 10)
        # Verify minimum view waits (10 * 10s = 100s) + 1 rest after 5th greeting (25s) >= 125s
        self.assertGreaterEqual(self.clock.mono, 125.0)
        rest_stages = [e for e in progress_events if e.get("stage") == "resting"]
        self.assertEqual(len(rest_stages), 1)
        with contextlib.closing(ledger.connect(self.db_path)) as db:
            sent_rows = db.execute(
                "SELECT COUNT(*) FROM candidates WHERE run_id=? AND status='sent'",
                (summary.run_id,),
            ).fetchone()[0]
            self.assertEqual(sent_rows, 10)

    def _quota_loop(self, profile, harness, store, jobs, **kwargs):
        loop = self._build_loop(profile, harness, **kwargs)
        loop.config.quota_store = store
        loop.config.quota_account = "account-a"
        loop.config.quota_jobs = tuple((key, profile, {"boss_published_title": key}) for key in jobs)
        loop.boss_job_title = jobs[0]
        loop.config.boss_job_title = jobs[0]
        harness.read_current_recommend_job_title = lambda: loop.boss_job_title
        build_overlay = harness._build_overlay

        def identified_overlay(candidate):
            overlay = build_overlay(candidate)
            overlay.resume_anchor_id = candidate.label
            return overlay

        harness._build_overlay = identified_overlay
        return loop

    def _pinned_loop(self, *, dry=False, flip=True):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        harness = _PinnedHarness([_CandidateFixture(
            "sample", ["电子测试 3年"], "六年电子测试经验，熟悉产线检验标准，精通万用表和示波器测试。",
            flip_receipt_on_greet=flip,
        )])
        if dry:
            loop = self._build_loop(profile, harness, dry_run=True, target=1)
        else:
            store = egl.GreetingQuotas(self.tmp_dir / "pinned.sqlite3")
            store.set_target("account-a", "job-a", 1)
            loop = self._quota_loop(profile, harness, store, ["job-a"], target=1)
        return loop, harness

    def test_pinned_modal_partial_first_sample_retries_once(self):
        loop, harness = self._pinned_loop(dry=True)
        original = harness.extract_resume_overlay
        def partial(**kwargs):
            ov = original(**kwargs)
            if harness.full_reads == 1:
                return replace(ov, resume_canvas_bounds={}, resume_doc_bounds={})
            return ov
        harness.extract_resume_overlay = partial
        result = loop.run()
        self.assertEqual(result.dry_run_eligible, 1)
        self.assertEqual((harness.full_reads, harness.open_clicks), (2, 1))

    def test_pinned_missing_button_after_authorization_retries_without_double_click(self):
        loop, harness = self._pinned_loop()
        original = harness.extract_resume_overlay
        def partial(**kwargs):
            ov = original(**kwargs)
            if harness.full_reads == 2:
                return replace(ov, greeting_button=None, greeting_button_name="")
            return ov
        harness.extract_resume_overlay = partial
        result = loop.run()
        self.assertEqual((harness.full_reads, harness.greet_clicks), (3, 1), result)
        self.assertEqual(result.candidate_outcomes[-1]["status"], "sent")

    def test_pinned_screen_reads_once(self):
        loop, harness = self._pinned_loop(dry=True)
        result = loop.run()
        self.assertEqual(result.dry_run_eligible, 1, result)
        self.assertEqual((harness.open_clicks, harness.full_reads, harness.close_clicks), (1, 1, 1))
        self.assertEqual(harness.greet_clicks, 0)

    def test_pinned_quota_send_reads_twice(self):
        loop, harness = self._pinned_loop()
        with patch.object(loop, "_refresh_resume_identity", wraps=loop._refresh_resume_identity) as refresh:
            result = loop.run()
        self.assertEqual((harness.open_clicks, harness.greet_clicks, harness.close_clicks), (1, 1, 1), result)
        self.assertEqual((harness.full_reads, refresh.call_count), (2, 1))
        self.assertEqual(result.candidate_outcomes[-1]["status"], "sent")

    def test_pinned_capture_retries_only_once(self):
        loop, harness = self._pinned_loop()
        loop._ocr_fn = Mock(return_value={"ok": True, "text": ""})
        loop.run()
        self.assertEqual((loop._ocr_fn.call_count, harness.full_reads, harness.greet_clicks), (2, 1, 0))

    def test_pinned_retry_can_finish_without_reopening(self):
        loop, harness = self._pinned_loop()
        def read(*args):
            return harness.ocr_fn(*args) if loop._ocr_fn.call_count > 1 else {"ok": True, "text": ""}
        loop._ocr_fn = Mock(side_effect=read)
        result = loop.run()
        self.assertEqual((loop._ocr_fn.call_count, harness.open_clicks, harness.greet_clicks), (2, 1, 1), result)
        self.assertEqual(len(result.candidate_outcomes), 1)
        self.assertEqual(harness.full_reads, 2)

    def test_moved_canvas_requires_same_text_and_stable_live_controls(self):
        loop, harness = self._pinned_loop()
        build = harness._build_overlay
        harness._build_overlay = lambda c: replace(build(c), candidate_name="", body_anchors=[])
        loop._ocr_fn = Mock(wraps=harness.ocr_fn)
        authorize = loop.config.quota_store.authorize_dispatch

        def move(*args):
            blocked = authorize(*args)
            harness.bound_window = replace(harness.bound_window, rect=(1, 0, 121, 90), is_on_primary_monitor=False)
            ov = harness.active_overlay
            bounds = dict(ov.resume_canvas_bounds, x=11)
            ov.resume_canvas_element.CurrentBoundingRectangle = bounds
            harness.active_overlay = replace(ov, resume_canvas_bounds=bounds)
            return blocked

        loop.config.quota_store.authorize_dispatch = move
        result = loop.run()
        self.assertEqual((result.sent, harness.greet_clicks, loop._ocr_fn.call_count), (1, 1, 2), result)
        self.assertEqual(harness.full_reads, 4)

    def test_unverified_after_move_releases_reservation_and_greets_next(self):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        harness = _PinnedHarness([
            _CandidateFixture(label, ["电子测试 3年"], "六年电子测试经验，熟悉产线检验标准，精通万用表和示波器测试。")
            for label in ("first", "next")
        ])
        store = egl.GreetingQuotas(self.tmp_dir / "move.sqlite3")
        store.set_target("account-a", "job-a", 1)
        loop = self._quota_loop(profile, harness, store, ["job-a"], target=1)
        build = harness._build_overlay
        def canvas(candidate):
            ov = build(candidate)
            ov.resume_canvas_element.GetRuntimeId = lambda: (9, 2 if candidate.label == "first" else 3)
            return replace(ov, candidate_name="", body_anchors=[])

        harness._build_overlay = canvas
        authorize = store.authorize_dispatch

        def move(*args):
            blocked = authorize(*args)
            if harness.active_candidate.label == "first":
                harness.bound_window = replace(harness.bound_window, is_on_primary_monitor=False)
                harness.active_candidate = replace(harness.active_candidate, ocr_text="另一份电子测试简历，熟悉产线")
            return blocked

        store.authorize_dispatch = move
        result = loop.run()
        self.assertEqual((result.skipped, result.sent, harness.open_clicks), (1, 1, 2), result)
        self.assertEqual([s for s in harness.events_log if s.startswith("greet:")], ["greet:next"])
        with store.transaction() as db:
            self.assertEqual(db.execute("SELECT status FROM receipts ORDER BY rowid").fetchall(),
                             [("not-sent",), ("sent",)])

    def test_internal_pause_persisted_before_hud_event_and_resumable(self):
        loop, harness = self._pinned_loop()
        loop.config.wait_on_pause = True
        original = loop._process_single_card
        snapshot = []

        def pause(*args):
            loop._process_single_card = original
            raise egl._LoopHalt("fixture_pause")

        def on_progress(event):
            if event["stage"] != "paused":
                return
            run_id = event["run_id"]
            with contextlib.closing(ledger.connect(self.db_path)) as db:
                for _ in range(2):
                    snapshot.append((ledger.control_state(db, run_id), ledger.pause_reason(db, run_id)))

        def resume(summary):
            self.assertEqual(summary.pause_reason, "fixture_pause")
            # The interrupted card stays seen. Provide a genuinely new recommendation on resume.
            harness.candidates = [replace(harness.candidates[0], label="after-pause", card_texts=["电子测试 6年"])]
            harness._cards = harness._build_cards()
            with contextlib.closing(ledger.connect(self.db_path)) as db:
                with patch("project_vault.selectable", return_value=True):
                    ledger.control(db, egl.argparse.Namespace(run=summary.run_id, action="resume"), emit=False)
            loop.request_resume()
            return egl.ElectronGreetingLoop._wait_while_paused(loop, summary)

        loop._process_single_card = pause
        loop._on_progress = on_progress
        loop._wait_while_paused = resume
        result = loop.run()
        self.assertEqual(snapshot, [("paused", "fixture_pause")] * 2)
        self.assertEqual(result.state, "completed")
        self.assertEqual(loop._ledger_control_state(), "running")

    def test_movement_between_validation_and_dispatch_skips_without_click(self):
        loop, harness = self._pinned_loop()
        original = loop._prepare_greeting_dispatch

        def move(button):
            dispatch = original(button)
            harness.bound_window = replace(harness.bound_window, is_on_primary_monitor=False)
            return dispatch

        loop._prepare_greeting_dispatch = move
        result = loop.run()
        self.assertEqual((result.state, result.skipped, harness.greet_clicks), ("paused", 1, 0))
        self.assertEqual(result.stop_reason, "recommendations_exhausted")
        self.assertEqual(result.candidate_outcomes[0]["reason"], "resume_identity_unconfirmed_before_greet")

    def test_missing_overlay_after_authorization_is_skipped(self):
        loop, harness = self._pinned_loop()
        authorize = loop.config.quota_store.authorize_dispatch

        def disappear(*args):
            blocked = authorize(*args)
            harness.active_overlay = None
            return blocked

        loop.config.quota_store.authorize_dispatch = disappear
        original = harness.extract_resume_overlay
        harness.extract_resume_overlay = lambda **kw: original(**kw) if harness.active_overlay else None
        result = loop.run()
        self.assertEqual((result.state, result.skipped, harness.greet_clicks), ("paused", 1, 0))
        self.assertEqual(result.stop_reason, "recommendations_exhausted")
        self.assertEqual(result.candidate_outcomes[0]["reason"], "resume_identity_unconfirmed_before_greet")

    def test_pinned_changed_candidate_at_authorization_never_sent(self):
        loop, harness = self._pinned_loop()
        original = loop.config.quota_store.authorize_dispatch
        def switch(*args):
            blocked = original(*args)
            harness.active_overlay = replace(harness.active_overlay, candidate_name="样例乙")
            harness.active_overlay.resume_canvas_element.GetRuntimeId = lambda: (10, 1)
            return blocked
        loop.config.quota_store.authorize_dispatch = switch
        result = loop.run()
        self.assertEqual(result.state, "paused")
        self.assertEqual(result.stop_reason, "recommendations_exhausted")
        self.assertEqual(result.candidate_outcomes[0]["reason"], "resume_identity_unconfirmed_before_greet")
        self.assertEqual(harness.greet_clicks, 0)

    def test_pinned_unknown_receipt_no_resend_or_full_polling(self):
        loop, harness = self._pinned_loop(flip=False)
        result = loop.run()
        self.assertEqual(harness.greet_clicks, 1, result)
        self.assertEqual(harness.full_reads, 4)  # early and terminal hint checks only
        self.assertEqual(result.candidate_outcomes[-1]["status"], "unknown")

    def test_pinned_replaced_button_confirmed_within_three_light_reads(self):
        loop, harness = self._pinned_loop(flip=False)
        loop.config.min_view_seconds_override = 20
        loop._on_log = Mock()
        calls = []
        def lookup(dialog):
            calls.append((self.clock.monotonic(), harness.inspect_calls))
            if len(calls) == 3:
                return [_ActionableNode(be.CT_BUTTON, name="继续沟通")]
            return [harness.active_overlay.greeting_button]
        harness.find_dialog_greeting_buttons = lookup
        result = loop.run()
        self.assertEqual(result.sent, 1)
        self.assertEqual((harness.full_reads, harness.greet_clicks), (2, 1))
        self.assertEqual(len(calls), 3)
        self.assertGreaterEqual(calls[0][0], 20)
        self.assertAlmostEqual(calls[-1][0] - calls[0][0], 0.4)
        self.assertEqual(calls[0][1], calls[-1][1])
        self.assertGreater(harness.inspect_calls, calls[-1][1])  # fresh scan before close
        messages = [c.args[0]["message"] for c in loop._on_log.call_args_list]
        self.assertTrue(any("补足查看时间" in msg and "确认回执 0.40s" in msg for msg in messages))

    def test_pinned_late_receipt_after_replacement_is_still_confirmed(self):
        loop, harness = self._pinned_loop(flip=False)
        old = _ActionableNode(be.CT_BUTTON, name="打招呼")
        new = _ActionableNode(be.CT_BUTTON, name="继续沟通")
        harness.find_dialog_greeting_buttons = Mock(side_effect=[[old]] * 4 + [[new]])
        result = loop.run()
        self.assertEqual((result.sent, harness.greet_clicks, harness.full_reads), (1, 1, 3))

    def test_pinned_receipt_provider_failure_recovers_without_another_click(self):
        loop, harness = self._pinned_loop()
        harness.find_dialog_greeting_buttons = Mock(side_effect=RuntimeError("provider changed"))
        result = loop.run()
        self.assertEqual((result.sent, harness.greet_clicks, harness.full_reads), (1, 1, 3))

    def test_pinned_receipt_ignores_ambiguous_unrelated_and_switched_buttons(self):
        loop, harness = self._pinned_loop(flip=False)
        old = _ActionableNode(be.CT_BUTTON, name="打招呼")
        new = _ActionableNode(be.CT_BUTTON, name="继续沟通")
        other = _ActionableNode(be.CT_BUTTON, name="继续沟通",
                                bounds={"x": 300, "y": 400, "width": 80, "height": 80})
        ov = harness._build_overlay(harness.candidates[0])
        harness.active_overlay = ov
        pinned = harness.extract_resume_overlay()
        harness.find_dialog_greeting_buttons = Mock(side_effect=[[old, new], [other], [new], [new]])
        self.assertEqual(harness.probe_greeting_receipt(pinned), "")
        self.assertEqual(harness.probe_greeting_receipt(pinned), "")
        harness.read_bound_native_account_id = lambda: "switched"
        self.assertEqual(harness.probe_greeting_receipt(pinned), "")
        harness.read_bound_native_account_id = lambda: "fixture-account"
        ov.resume_canvas_element.GetRuntimeId = lambda: (19, 1)
        self.assertEqual(harness.probe_greeting_receipt(pinned), "")

    def test_pinned_invalid_surface_stops_before_ocr(self):
        loop, harness = self._pinned_loop()
        capture = harness.capture_region_frame
        def invalidate(*args, **kwargs):
            result = capture(*args, **kwargs)
            harness.active_overlay.resume_canvas_element.CurrentIsOffscreen = True
            return result
        harness.capture_region_frame = invalidate
        loop._ocr_fn = Mock()
        loop.run()
        loop._ocr_fn.assert_not_called()
        self.assertEqual(harness.greet_clicks, 0)

    def test_missing_target_skips_only_after_two_consistent_lists(self):
        profile = _write_job_md(self.tmp_dir)
        store = egl.GreetingQuotas(self.tmp_dir / "quota.sqlite3")
        for title in ("短期临时工年底结清", "望春操作普工"):
            store.set_target("account-a", title, 5)
        harness = _MockBossHarness([])
        calls = []
        def switch(title, **kwargs):
            calls.append(title)
            if title == "望春操作普工":
                return {"ok": True, "already_selected": True}
            return {"ok": False, "reason": "target_job_not_in_dropdown",
                    "popup_complete": True, "options_count": 2, "option_labels": ["装配普工", "望春操作普工"]}
        harness.select_recommend_job = switch
        loop = self._quota_loop(profile, harness, store, ["短期临时工年底结清", "望春操作普工"])
        observed = []
        harness.extract_recommend_cards = lambda: observed.append(loop.boss_job_title) or []
        result = loop.run()
        self.assertEqual(result.stop_reason, "recommendations_exhausted")
        self.assertEqual(result.state, "paused")
        self.assertNotIn("短期临时工年底结清", observed)
        self.assertIn("望春操作普工", observed)
        self.assertEqual(calls.count("短期临时工年底结清"), 3)
        self.assertEqual(store.snapshot("account-a", "短期临时工年底结清")["remaining"], 5)

    def test_empty_or_changing_dropdown_pauses_without_scanning(self):
        profile = _write_job_md(self.tmp_dir)
        store = egl.GreetingQuotas(self.tmp_dir / "quota.sqlite3")
        store.set_target("account-a", "目标岗位", 1)
        for responses in (([], [], []), (["甲岗位"], ["甲岗位"], ["乙岗位"]), (["甲岗位"],) * 3):
            harness = _MockBossHarness([])
            seq = iter(responses)
            def switch(*args, **kwargs):
                labels = next(seq)
                return {"ok": False, "reason": "target_job_not_in_dropdown",
                        "options_count": len(labels), "option_labels": labels}
            harness.select_recommend_job = switch
            harness.extract_recommend_cards = lambda: self.fail("must not scan the old job")
            loop = self._quota_loop(profile, harness, store, ["目标岗位"])
            result = loop.run()
            self.assertEqual(result.stop_reason, "recommend_job_mapping_mismatch")

    def test_new_five_after_three_waits_for_next_batch(self):
        store = egl.GreetingQuotas(self.tmp_dir / "quota.sqlite3")
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        def make(n, prefix):
            return _MockBossHarness([_CandidateFixture(f"{prefix}-{i}", [f"电子测试 {prefix}{i} 5年经验"],
                "五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。") for i in range(n)])
        store.set_target("account-a", "job-a", 3)
        first = self._quota_loop(profile, make(3, "first"), store, ["job-a"], target=3).run()
        self.assertEqual(first.sent, 3)
        store.set_target("account-a", "job-a", first.sent + 5)
        boss = make(5, "second")
        loop = self._quota_loop(profile, boss, store, ["job-a"], target=5)
        cards = boss.extract_recommend_cards()
        gaps = []
        def scan():
            if boss.greet_clicks < 3:
                return cards[:3]
            if len(gaps) < 2:
                gaps.append(1)
                return []
            return cards[3:]
        loop._scan_greeting_cards = scan
        result = loop.run()
        self.assertEqual((result.sent, result.stop_reason), (5, "job_quotas_finished"))
        self.assertEqual(len(gaps), 2)
        self.assertEqual(store.snapshot("account-a", "job-a")["completed"], 8)

    def test_exhaustion_after_three_does_not_complete_five(self):
        store = egl.GreetingQuotas(self.tmp_dir / "quota.sqlite3")
        store.set_target("account-a", "job-a", 5)
        for i in range(3):
            token, _ = store.reserve("account-a", "job-a", str(i))
            store.resolve("account-a", token, "sent")
        loop = self._quota_loop(_write_job_md(self.tmp_dir), _MockBossHarness([]), store, ["job-a"], target=5)
        result = loop.run()
        self.assertEqual((result.state, result.stop_reason), ("paused", "recommendations_exhausted"))
        self.assertEqual(store.snapshot("account-a", "job-a")["remaining"], 2)

    def test_daily_quota_rotates_and_rechecks_zero_before_dispatch(self):
        profile = _write_job_md(self.tmp_dir)
        store = egl.GreetingQuotas(self.tmp_dir / "quota.sqlite3")
        for job in ("job-a", "job-b"):
            store.set_target("account-a", job, 2)
        harness = _MockBossHarness([
            _CandidateFixture(
                f"fixture-{i}",
                [f"电子测试工程师 第{i}号 5年经验"],
                "五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。",
            )
            for i in range(1, 6)
        ])
        loop = self._quota_loop(profile, harness, store, ["job-a", "job-b"])
        cards = harness.extract_recommend_cards()
        harness.extract_recommend_cards = lambda: cards[:2] if loop.boss_job_title == "job-a" else cards[2:]
        observed = []
        original = loop._on_progress

        def progress(payload):
            if payload.get("detail") == "sent":
                observed.append(loop.boss_job_title)
                if loop.boss_job_title == "job-a":
                    store.set_target("account-a", "job-a", 0)
            original(payload)

        loop._on_progress = progress
        result = loop.run()
        self.assertEqual(observed, ["job-a", "job-b", "job-b"], result.to_dict())
        self.assertEqual(result.stop_reason, "job_quotas_finished")
        self.assertEqual(store.snapshot("account-a", "job-a")["completed"], 1)
        self.assertEqual(store.snapshot("account-a", "job-b")["completed"], 2)

    def test_native_identity_switch_after_quota_authorization_cancels_dispatch(self):
        for field, replacement in (
            ("native_geek_id", "replacement-id"),
            ("native_account_id", "replacement-id"),
            ("native_identity_conflict", True),
        ):
            with self.subTest(field=field):
                profile = _write_job_md(self.tmp_dir, min_view_s=0)
                store = egl.GreetingQuotas(self.tmp_dir / f"quota-{field}.sqlite3")
                store.set_target("account-a", "job-a", 1)
                harness = _MockBossHarness([
                    _CandidateFixture("quota-identity", ["电子测试 3年"], "电子测试与产线检验经验。"),
                ])
                loop = self._quota_loop(profile, harness, store, ["job-a"])
                build_overlay = harness._build_overlay

                def identified_overlay(candidate):
                    overlay = build_overlay(candidate)
                    overlay.native_geek_id = "fixture-geek"
                    overlay.native_account_id = "fixture-native-account"
                    return overlay

                harness._build_overlay = identified_overlay
                authorize = store.authorize_dispatch

                def switch_after_authorization(account, token):
                    result = authorize(account, token)
                    harness.active_overlay = replace(harness.active_overlay, **{field: replacement})
                    return result

                store.authorize_dispatch = switch_after_authorization
                result = loop.run()
                self.assertEqual(result.state, "paused")
                self.assertEqual(result.stop_reason, "recommendations_exhausted")
                self.assertEqual(result.candidate_outcomes[0]["reason"], "resume_identity_unconfirmed_before_greet")
                self.assertEqual((harness.greet_clicks, harness.close_clicks), (0, 0))
                snapshot = store.snapshot("account-a", "job-a")
                self.assertEqual((snapshot["pending"], snapshot["completed"]), (None, 0))
                with store.transaction() as db:
                    self.assertEqual(db.execute("SELECT status FROM receipts").fetchall(), [("not-sent",)])
                self.assertEqual(result.review, 0)
                self.assertEqual(result.skipped, 1)
                self.assertEqual(result.candidate_outcomes[0]["status"], "skipped")
                with contextlib.closing(egl.ledger.connect(self.db_path)) as db:
                    statuses = db.execute("SELECT status FROM candidates WHERE run_id=?", (result.run_id,))
                    self.assertEqual([row[0] for row in statuses], ["skipped"])

    def test_rotation_reloads_a_job_raised_from_zero_during_the_run(self):
        profile = _write_job_md(self.tmp_dir)
        store = egl.GreetingQuotas(self.tmp_dir / "quota.sqlite3")
        store.set_target("account-a", "job-a", 2)
        loop = self._quota_loop(profile, _MockBossHarness([]), store, ["job-a", "job-b"])
        loop.config.quota_jobs = (
            loop.config.quota_jobs[0],
            ("job-b", None, {"boss_published_title": "job-b"}),
        )
        loaded = []
        def load(mapping):
            loaded.append(mapping["boss_published_title"])
            return profile
        loop.config.load_quota_profile = load
        loop._choose_quota_job()
        token, _ = store.reserve("account-a", "job-a", "in-flight")
        store.set_target("account-a", "job-a", 0)
        store.set_target("account-a", "job-b", 2)
        self.assertEqual(loaded, [])
        self.assertTrue(store.resolve("account-a", token, "sent"))
        self.assertEqual(store.snapshot("account-a", "job-a")["completed"], 1)
        loop._choose_quota_job()
        self.assertEqual(loop.boss_job_title, "job-b")
        self.assertEqual(loaded, ["job-b"])
        store.set_target("account-a", "job-b", 0)
        with self.assertRaisesRegex(egl._LoopHalt, "job_quotas_finished"):
            loop._choose_quota_job()

    def test_verified_display_name_is_suppressed_if_boss_account_changes(self):
        profile = _write_job_md(self.tmp_dir)
        for account_reads, expected_name in (
            (("account-a", "account-a", "account-a"), "样例甲"),
            (("account-a", "account-b", "account-b"), None),
            (("", "", ""), "样例甲"),
        ):
            with self.subTest(accounts=account_reads):
                harness = _MockBossHarness([
                    _CandidateFixture(
                        "fixture-display", ["电子测试工程师 5年经验"],
                        "五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。",
                    ),
                ])
                accounts = iter(account_reads)
                harness.read_bound_native_account_id = lambda: next(accounts, account_reads[-1])
                loop = self._build_loop(profile, harness, dry_run=True)
                displayed = []
                loop.config.on_candidate_display_name = lambda candidate, name, account, geek_id: displayed.append(name)
                loop.run()
                self.assertEqual([name for name in displayed if name], [expected_name] if expected_name else [])
                self.assertEqual(harness.greet_clicks, 0)

    def test_force_continue_during_candidate_skips_only_current_and_keeps_quota(self):
        profile = _write_job_md(self.tmp_dir)
        store = egl.GreetingQuotas(self.tmp_dir / "quota.sqlite3")
        store.set_target("account-a", "job-a", 1)
        harness = _MockBossHarness([
            _CandidateFixture(f"fixture-{i}", [f"电子测试工程师 第{i}号 5年经验"],
                              "五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。")
            for i in (1, 2)
        ])
        original = harness.ocr_fn
        calls = []
        def skip_first(*args):
            calls.append(harness.active_candidate.label)
            if len(calls) == 1:
                loop.request_skip_current()
                loop.request_skip_current()
            return original(*args)
        harness.ocr_fn = skip_first
        loop = self._quota_loop(profile, harness, store, ["job-a"])
        result = loop.run()
        self.assertEqual(result.state, "completed")
        self.assertEqual(calls, ["fixture-1", "fixture-2"])
        self.assertEqual((harness.greet_clicks, result.sent), (1, 1))
        self.assertEqual(store.snapshot("account-a", "job-a")["held"], 0)

    def test_daily_quota_unknown_skips_one_person_and_continues(self):
        profile = _write_job_md(self.tmp_dir)
        path = self.tmp_dir / "quota.sqlite3"
        store = egl.GreetingQuotas(path)
        for job in ("job-a", "job-b"):
            store.set_target("account-a", job, 2)
        harness = _MockBossHarness([
            _CandidateFixture(
                "fixture-unknown",
                ["电子测试工程师 第1号 5年经验"],
                "五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。",
                flip_receipt_on_greet=False,
            ),
            _CandidateFixture(
                "fixture-next", ["电子测试工程师 第2号 5年经验"],
                "五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。",
            ),
        ])
        first = self._quota_loop(profile, harness, store, ["job-a"]).run()
        self.assertEqual(first.state, "completed")
        self.assertFalse(first.pause_reason)
        self.assertEqual((first.unknown, first.sent), (1, 1))
        self.assertEqual(harness.greet_clicks, 2)
        restarted = egl.GreetingQuotas(path)
        snapshot = restarted.snapshot("account-a", "job-a")
        self.assertEqual((snapshot["completed"], snapshot["held"], snapshot["remaining"]), (1, 1, 0))
        self.assertIsNotNone(snapshot["pending"])
        second_harness = _MockBossHarness([
            _CandidateFixture(
                "fixture-unknown", ["电子测试工程师 第1号 5年经验"],
                "五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。",
            ),
        ])
        loop = self._quota_loop(profile, second_harness, restarted, ["job-b"])
        self.assertEqual(loop.run().stop_reason, "recommendations_exhausted")
        self.assertEqual(second_harness.greet_clicks, 0)

    def test_daily_quota_checks_edit_between_resume_open_and_dispatch(self):
        profile = _write_job_md(self.tmp_dir)
        store = egl.GreetingQuotas(self.tmp_dir / "quota.sqlite3")
        store.set_target("account-a", "job-a", 3)
        harness = _MockBossHarness([
            _CandidateFixture(
                "fixture-1", ["电子测试工程师 5年经验"],
                "五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。",
            ),
        ])

        def inspect(_calls, adapter):
            if adapter.active_overlay and store.snapshot("account-a", "job-a")["target"]:
                store.set_target("account-a", "job-a", 0)

        harness.on_inspect_hook = inspect
        summary = self._quota_loop(profile, harness, store, ["job-a"]).run()
        self.assertEqual(summary.stop_reason, "job_quotas_finished")
        self.assertEqual(harness.open_clicks, 1)
        self.assertEqual(harness.greet_clicks, 0)

    def test_resume_during_revocation_requires_fresh_greeting_receipt(self):
        profile = _write_job_md(self.tmp_dir)
        store = egl.GreetingQuotas(self.tmp_dir / "quota.sqlite3")
        store.set_target("account-a", "job-a", 1)
        harness = _MockBossHarness([
            _CandidateFixture(
                f"fixture-{i}", [f"电子测试工程师 第{i}号 5年经验"],
                "五年电子测试与产线检验经验，熟练操作万用表，执行质量判定。",
            )
            for i in (1, 2)
        ])
        loop = self._quota_loop(profile, harness, store, ["job-a"])
        authorize = store.authorize_dispatch
        resolve = store.resolve
        authorized = []
        revoked = []

        def authorize_then_pause(account, token):
            blocked = authorize(account, token)
            if blocked is None:
                authorized.append(token)
                if len(authorized) == 1:
                    loop.request_pause()
            return blocked

        def resolve_then_resume(account, token, status):
            resolve(account, token, status)
            if status == "not-sent":
                revoked.append(token)
                self.assertEqual(harness.greet_clicks, 0)
                loop.request_resume()

        store.authorize_dispatch = authorize_then_pause
        store.resolve = resolve_then_resume
        result = loop.run()
        self.assertEqual(harness.open_clicks, 2)
        self.assertEqual((harness.greet_clicks, result.sent), (1, 1), result.to_dict())
        self.assertEqual(len(set(authorized)), 2)
        self.assertEqual(revoked, authorized[:1])
        self.assertEqual([event for event in harness.events_log if event.startswith("greet:")], ["greet:fixture-2"])
        with store.transaction() as db:
            receipts = dict(db.execute("SELECT token, status FROM receipts"))
        self.assertEqual(receipts, {authorized[0]: "not-sent", authorized[1]: "sent"})
        self.assertEqual([item["status"] for item in result.candidate_outcomes], ["not-sent", "sent"])
        with contextlib.closing(egl.ledger.connect(self.db_path)) as db:
            statuses = db.execute("SELECT status FROM candidates WHERE run_id=? ORDER BY rowid", (result.run_id,))
            self.assertEqual([row[0] for row in statuses], ["not-sent", "sent"])

    def test_pause_resume_before_reserve_returns_revalidates_target(self):
        for paused_during_reserve in (False, True):
            with self.subTest(paused_during_reserve=paused_during_reserve):
                profile = _write_job_md(self.tmp_dir, min_view_s=0)
                store = egl.GreetingQuotas(self.tmp_dir / f"reserve-{paused_during_reserve}.sqlite3")
                store.set_target("account-a", "job-a", 1)
                harness = _MockBossHarness([
                    _CandidateFixture(f"fixture-{i}", ["电子测试 3年"], "电子测试与产线检验经验。")
                    for i in (1, 2)
                ])
                loop = self._quota_loop(profile, harness, store, ["job-a"])
                reserve = store.reserve
                tokens = []

                def reserve_then_pause(*args, **kwargs):
                    token, blocked = reserve(*args, **kwargs)
                    tokens.append(token)
                    if paused_during_reserve and len(tokens) == 1:
                        self.assertIsNotNone(token)
                        loop.request_pause()
                        loop.request_resume()
                    return token, blocked

                store.reserve = reserve_then_pause
                result = loop.run()
                self.assertEqual((harness.greet_clicks, result.sent), (1, 1), result.to_dict())
                self.assertEqual(harness.open_clicks, 2 if paused_during_reserve else 1)
                self.assertEqual(len(set(tokens)), 2 if paused_during_reserve else 1)
                expected = {tokens[-1]: "sent"}
                if paused_during_reserve:
                    expected[tokens[0]] = "not-sent"
                with store.transaction() as db:
                    self.assertEqual(dict(db.execute("SELECT token, status FROM receipts")), expected)
                target = "fixture-2" if paused_during_reserve else "fixture-1"
                self.assertEqual([event for event in harness.events_log if event.startswith("greet:")], [f"greet:{target}"])

    def test_force_current_pause_after_authorization_revokes_before_exit(self):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        store = egl.GreetingQuotas(self.tmp_dir / "quota.sqlite3")
        store.set_target("account-a", "job-a", 1)
        candidate = _CandidateFixture("fixture-current", ["电子测试 3年"], "电子测试与产线检验经验。")
        harness = _MockBossHarness([candidate])
        loop = self._quota_loop(profile, harness, store, ["job-a"])
        loop.config.start_mode = "force_current_resume"
        harness.active_candidate = candidate
        harness.active_overlay = harness._build_overlay(candidate)
        authorize = store.authorize_dispatch

        def authorize_then_pause(account, token):
            self.assertIsNone(authorize(account, token))
            loop.request_pause()

        store.authorize_dispatch = authorize_then_pause
        result = loop.run()
        self.assertEqual((result.state, result.stop_reason), ("paused", "manual_pause"))
        self.assertEqual(harness.events_log, [])
        self.assertEqual([item["status"] for item in result.candidate_outcomes], ["not-sent"])
        snapshot = store.snapshot("account-a", "job-a")
        self.assertEqual((snapshot["pending"], snapshot["completed"]), (None, 0))
        with store.transaction() as db:
            self.assertEqual(db.execute("SELECT status FROM receipts").fetchall(), [("not-sent",)])

    def test_platform_greeting_limit_stops_rotation_account_wide(self):
        profile = _write_job_md(self.tmp_dir)
        store = egl.GreetingQuotas(self.tmp_dir / "quota.sqlite3")
        for job in ("job-a", "job-b"):
            store.set_target("account-a", job, 2)
        harness = _MockBossHarness([
            _CandidateFixture(
                "fixture-1", ["电子测试工程师 5年经验"],
                "五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。",
            ),
        ])
        loop = self._quota_loop(profile, harness, store, ["job-a", "job-b"])

        def progress(payload):
            if payload.get("detail") == "sent":
                harness.anomaly_snapshot.platform_notice_texts = ["今日打招呼次数已达上限"]

        loop._on_progress = progress
        summary = loop.run()
        self.assertEqual(summary.pause_reason, "rate_limited")
        self.assertEqual(harness.greet_clicks, 1)
        self.assertEqual(store.snapshot("account-a", "job-b")["remaining"], 2)

    def test_daily_quota_zero_stops_before_opening_candidates(self):
        profile = _write_job_md(self.tmp_dir)
        store = egl.GreetingQuotas(self.tmp_dir / "quota.sqlite3")
        harness = _MockBossHarness([])
        summary = self._quota_loop(profile, harness, store, ["job-a", "job-b"]).run()
        self.assertEqual(summary.stop_reason, "job_quotas_finished")
        self.assertEqual(harness.open_clicks, 0)
        self.assertEqual(harness.greet_clicks, 0)

    def test_dry_run_mode_never_clicks_greet_and_png_encoder_valid(self):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        harness = _MockBossHarness(
            [
                _CandidateFixture(
                    "dry1",
                    ["电子测试 4年"],
                    "四年电子测试经验，熟练使用万用表与示波器。",
                )
            ]
        )
        loop = self._build_loop(profile, harness, target=5, dry_run=True)
        summary = loop.run()

        self.assertEqual(summary.sent, 0)
        self.assertEqual(summary.dry_run_eligible, 1)
        self.assertEqual(harness.greet_clicks, 0)
        self.assertEqual(harness.open_clicks, 1)
        self.assertEqual(harness.close_clicks, 1)

        # Verify pure-Python PNG encoder produces valid PNG signature & IHDR
        png = egl.encode_bgra_to_png(_make_rich_bgra(16, 12), 16, 12)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertIn(b"IHDR", png[:20])
        self.assertTrue(png.endswith(b"IEND\xaeB`\x82"))

    def test_open_resume_overlay_targets_inner_clickable_body_and_never_clicks_card_greet_button(self):
        profile = _write_job_md(self.tmp_dir, min_view_s=0)
        cand = _CandidateFixture(
            "nested_card_cand",
            ["电子测试 4年"],
            "四年电子测试经验，熟练使用万用表与示波器执行检验标准。",
        )
        harness = _MockBossHarness([cand])

        # Build realistic BOSS Electron card where outer shell is unresponsive ("点击祖先实体"),
        # inner body Group ("点击") opens the overlay, and right action bar contains Button("打招呼").
        def _on_body_open(_node):
            harness.open_clicks += 1
            harness.events_log.append("open_inner_body")
            harness.active_candidate = cand
            harness.active_overlay = harness._build_overlay(cand)

        def _on_card_greet_must_not_run(_node):
            raise AssertionError("card_greet_button_must_never_be_clicked_to_open_resume")

        body_group = _ActionableNode(
            be.CT_GROUP,
            bounds={"x": 137, "y": 122, "width": 281, "height": 139},
            legacy_action="点击",
            on_action=_on_body_open,
        )
        body_group.raw_children = [
            _ActionableNode(be.CT_IMAGE, legacy_action="点击祖先实体"),
            _ActionableNode(be.CT_TEXT, name="电子测试 4年", legacy_action=""),
        ]
        card_greet_btn = _ActionableNode(
            be.CT_BUTTON,
            name="打招呼",
            legacy_action="按",
            on_action=_on_card_greet_must_not_run,
        )
        greet_wrapper = _ActionableNode(
            be.CT_GROUP,
            bounds={"x": 451, "y": 127, "width": 97, "height": 34},
            legacy_action="点击",
            on_action=_on_card_greet_must_not_run,
        )
        greet_wrapper.raw_children = [card_greet_btn]
        action_bar = _ActionableNode(
            be.CT_GROUP,
            bounds={"x": 371, "y": 127, "width": 177, "height": 34},
            legacy_action="点击祖先实体",
            on_action=_on_card_greet_must_not_run,
        )
        action_bar.raw_children = [
            _ActionableNode(be.CT_GROUP, bounds={"x": 371, "y": 132, "width": 24, "height": 23}, legacy_action="点击"),
            greet_wrapper,
        ]
        outer_shell = _ActionableNode(
            be.CT_GROUP,
            bounds={"x": 110, "y": 102, "width": 466, "height": 181},
            legacy_action="点击祖先实体",
            on_action=None,  # Clicking outer shell does NOT open overlay!
        )
        outer_shell.raw_children = [body_group, action_bar]

        harness._cards = [
            be.RecommendCard(
                row_index=0,
                card_index=0,
                element=outer_shell,
                action_button=card_greet_btn,
                action_name="打招呼",
                greeted=False,
                is_offscreen=False,
                bounds={"x": 110, "y": 102, "width": 466, "height": 181},
                texts=["样例甲", "电子测试 4年", f"合成工厂{cand.label}"],
                scroll_item_supported=True,
                open_target=None,  # Force runtime resolution via resolve_card_open_target
            )
        ]

        loop = self._build_loop(profile, harness, target=5, dry_run=True)
        summary = loop.run()

        self.assertEqual(summary.electronic_opened, 1)
        self.assertEqual(summary.dry_run_eligible, 1)
        self.assertEqual(summary.review, 0)
        self.assertEqual(outer_shell.action_count, 0)
        self.assertEqual(body_group.action_count, 1)
        self.assertEqual(card_greet_btn.action_count, 0)
        self.assertEqual(greet_wrapper.action_count, 0)
        self.assertEqual(action_bar.action_count, 0)
        self.assertEqual(harness.greet_clicks, 0)
        self.assertEqual(harness.close_clicks, 1)


if __name__ == "__main__":
    unittest.main()
