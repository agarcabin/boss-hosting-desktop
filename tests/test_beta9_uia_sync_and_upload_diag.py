"""Targeted unit tests for 0.3.1-beta.9 fixes:
1. COM -2147220992 (UIA_E_ELEMENTNOTAVAILABLE) re-enumeration + safe bounds click fallback in select_recommend_job.
2. Greeting loop never scans/processes candidates on old job when recommend_job_sync fails.
3. recommend_job_mapping_mismatch auto-correction recovery and pause only after multi-round exhaustion.
4. Sanitized PlatformClientError status/detail diagnostics + valid /chats/ingest payload schema.
5. boss_history_cache_flush 403 exponential backoff, WARN noise suppression, and auto-recovery on upgrade/relogin.
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import adapters.boss_electron as be
import anomaly_monitor as am
import config_provider as cfg_mod
import electron_auto_reply as ear
import electron_greeting_loop as egl
import greeting_quotas as gq
import platform_client as pc
from hosting_sidecar.server import SidecarServer


class _FakeEl:
    def __init__(
        self,
        name: str = "",
        ct: int = be.CT_GROUP,
        *,
        aid: str = "",
        cls: str = "",
        bounds: tuple[int, int, int, int] = (200, 120, 420, 152),
        default_action: str = "",
        children: list["_FakeEl"] | None = None,
        on_invoke=None,
        on_legacy=None,
    ) -> None:
        self.CurrentName = name
        self.CurrentControlType = ct
        self.CurrentAutomationId = aid
        self.CurrentClassName = cls
        self.CurrentBoundingRectangle = SimpleNamespace(
            left=bounds[0], top=bounds[1], right=bounds[2], bottom=bounds[3]
        )
        self.CurrentIsOffscreen = False
        self.CurrentIsEnabled = True
        self._default_action = default_action
        self._children = list(children or [])
        self._parent = None
        for ch in self._children:
            ch._parent = self
        self._on_invoke = on_invoke
        self._on_legacy = on_legacy

    def GetCurrentPattern(self, pattern_id: int):
        if pattern_id == be.PAT_LEGACY:
            return SimpleNamespace(
                CurrentDefaultAction=self._default_action,
                CurrentName=self.CurrentName,
                CurrentValue="",
                DoDefaultAction=self._do_legacy,
            )
        if pattern_id == be.PAT_INVOKE:
            return SimpleNamespace(Invoke=self._do_invoke)
        return None

    def _do_legacy(self):
        if self._on_legacy is not None:
            return self._on_legacy()
        if self._on_invoke is not None:
            return self._on_invoke()
        raise RuntimeError("legacy_not_bound")

    def _do_invoke(self):
        if self._on_invoke is not None:
            return self._on_invoke()
        raise RuntimeError("invoke_not_bound")


class _FakeWalker:
    def GetFirstChildElement(self, el):
        kids = getattr(el, "_children", None) or []
        return kids[0] if kids else None

    def GetNextSiblingElement(self, el):
        parent = getattr(el, "_parent", None)
        if parent is None:
            return None
        kids = parent._children
        idx = kids.index(el)
        return kids[idx + 1] if idx + 1 < len(kids) else None

    def GetParentElement(self, el):
        return getattr(el, "_parent", None)


class _StaleComRecommendBackend:
    """Simulates Chromium COM -2147220992 on stale and/or re-enumerated job selector elements."""

    def __init__(self, *, fail_fresh_uia_too: bool = True, fail_round1_completely: bool = False) -> None:
        self.walker = _FakeWalker()
        self.current_job = "示例岗位A _ 示例企业A _ 宁波 7000-8000元/月"
        self.target_job = "示例岗位B _ 示例企业B _ 宁波 8000-9000元/月"
        self.dropdown_open = False
        self.fail_fresh_uia_too = fail_fresh_uia_too
        self.fail_round1_completely = fail_round1_completely
        self.detect_calls = 0
        self.nav_clicks = 0
        self.bounds_clicks = 0
        self.uia_selector_attempts = 0
        self.doc_generation = 0

    def get_raw_view_walker(self):
        return self.walker

    def list_boss_processes(self):
        return [be.ProcessInfo(pid=4321, exe="boss-zhipin.exe")]

    def list_top_windows(self, _pids):
        return [
            be.WindowInfo(
                hwnd=999001,
                pid=4321,
                exe="boss-zhipin.exe",
                class_name="Chrome_WidgetWin_0",
                title="BOSS直聘",
                is_visible=True,
                is_iconic=False,
                is_zoomed=False,
                is_foreground=True,
                width=1600,
                height=900,
                rect=(0, 0, 1600, 900),
                dwm_rect=(0, 0, 1600, 900),
                dpi=96,
                monitor_device=r"\\.\DISPLAY1",
                monitor_work=(0, 0, 1920, 1080),
                is_on_primary_monitor=True,
            )
        ]

    def list_render_child_hwnds(self, _hwnd):
        return []

    def list_display_monitors(self):
        return [{"device": r"\\.\DISPLAY1", "is_primary": True, "rect": (0, 0, 1920, 1080), "work_rect": (0, 0, 1920, 1040)}]

    def _build_rec_doc(self) -> _FakeEl:
        self.doc_generation += 1
        gen = self.doc_generation

        def _selector_uia():
            self.uia_selector_attempts += 1
            if gen <= 1 or self.fail_fresh_uia_too:
                raise RuntimeError("(-2147220992, None, (None, None, None, 0, None))")
            self.dropdown_open = True

        selector = _FakeEl(
            "",
            be.CT_GROUP,
            bounds=(220, 120, 560, 152),
            default_action="点击",
            children=[_FakeEl(self.current_job, be.CT_TEXT, bounds=(230, 124, 540, 148))],
            on_invoke=_selector_uia,
            on_legacy=_selector_uia,
        )
        header = _FakeEl("headerWrap", be.CT_GROUP, aid="headerWrap", children=[selector])
        children = [header]

        if self.dropdown_open:
            def _choose_target():
                self.current_job = self.target_job
                self.dropdown_open = False

            opt_a = _FakeEl(
                self.current_job,
                be.CT_LIST_ITEM,
                bounds=(220, 160, 560, 192),
                default_action="点击",
                children=[_FakeEl(self.current_job, be.CT_TEXT, bounds=(230, 164, 540, 188))],
                on_invoke=lambda: None,
            )
            opt_b = _FakeEl(
                self.target_job,
                be.CT_LIST_ITEM,
                bounds=(220, 196, 560, 228),
                default_action="点击",
                children=[_FakeEl(self.target_job, be.CT_TEXT, bounds=(230, 200, 540, 224))],
                on_invoke=_choose_target,
                on_legacy=_choose_target,
            )
            dropdown_list = _FakeEl(
                "",
                be.CT_LIST,
                bounds=(220, 156, 560, 240),
                children=[opt_a, opt_b],
            )
            children.append(dropdown_list)

        card_name = "新岗候选人" if "示例岗位B" in self.current_job else "旧岗候选人"
        greet_btn = _FakeEl("打招呼", be.CT_BUTTON, bounds=(820, 320, 900, 352), default_action="按")
        card = _FakeEl(
            "",
            be.CT_LIST_ITEM,
            bounds=(100, 280, 920, 380),
            children=[
                _FakeEl(card_name, be.CT_TEXT, bounds=(120, 290, 240, 314)),
                _FakeEl("28岁 5年经验", be.CT_TEXT, bounds=(120, 320, 300, 344)),
                greet_btn,
            ],
        )
        rec_list = _FakeEl("", be.CT_LIST, aid="recommend-list", children=[card])
        children.append(rec_list)
        return _FakeEl("recommend", be.CT_DOCUMENT, children=children)

    def _build_host_doc(self) -> _FakeEl:
        def _nav_click():
            self.nav_clicks += 1
            self.fail_round1_completely = False
            self.fail_fresh_uia_too = False

        nav_rec = _FakeEl(
            "推荐牛人",
            be.CT_HYPERLINK,
            bounds=(16, 140, 96, 176),
            default_action="点击",
            on_invoke=_nav_click,
            on_legacy=_nav_click,
        )
        return _FakeEl("host", be.CT_DOCUMENT, children=[nav_rec])

    def find_documents_for_hwnd(self, hwnd: int):
        self.detect_calls += 1
        return [
            be.DocumentInfo(
                runtime_id=(42, 1),
                url="file:///C:/APP/BOSS/resources/app.asar/index.html#/main/webview",
                source_hwnd=hwnd,
                name="BOSS直聘",
                element=_FakeEl("BOSS直聘", be.CT_DOCUMENT),
            ),
            be.DocumentInfo(
                runtime_id=(42, 2),
                url="https://www.zhipin.com/web/client/recommend",
                source_hwnd=hwnd,
                name="BOSS直聘",
                element=self._build_host_doc(),
            ),
            be.DocumentInfo(
                runtime_id=(42, 3),
                url="https://www.zhipin.com/web/frame/recommend/",
                source_hwnd=hwnd,
                name="推荐牛人",
                element=self._build_rec_doc(),
            ),
        ]

    def click_render_point_for_element(self, hwnd: int, element, point=None, *, ignore_composition: bool = False):
        if self.fail_round1_completely:
            return False
        self.bounds_clicks += 1
        self.dropdown_open = True
        return True


def _write_minimal_profile(root: Path, position: str = "示例岗位B") -> Path:
    template = (ENGINE_DIR / "templates" / "HR-JOB-TEMPLATE.md").read_text(encoding="utf-8")
    md = (
        template.replace("{{岗位名称}}", position)
        .replace("### 1. 初筛词库\n", "### 1. 初筛词库\n\n普工\n")
        .replace("同事几天以上可打招呼（填 0 为不判断同事）：7 天", "同事几天以上可打招呼（填 0 为不判断同事）：0 天")
    )
    p = root / f"{position}.md"
    p.write_text(md, encoding="utf-8")
    return p


class Beta9Task1UiaAndLoopTests(unittest.TestCase):
    def test_com_2147220992_triggers_reenum_and_bounds_click_fallback_to_switch_job(self) -> None:
        backend = _StaleComRecommendBackend(fail_fresh_uia_too=True, fail_round1_completely=False)
        clock = [0.0]

        def fake_monotonic() -> float:
            clock[0] += 0.2
            return clock[0]

        adapter = be.BossElectronAdapter(
            backend=backend,
            sleep_fn=lambda _s: None,
            monotonic_fn=fake_monotonic,
        )
        adapter.detect_state(ax_timeout_s=0.1)
        initial_detects = backend.detect_calls

        res = adapter.select_recommend_job("示例岗位B", wait_cards_timeout_s=2.0, poll_interval_s=0.05)

        self.assertTrue(res["ok"], res)
        self.assertTrue(res["switched"])
        self.assertIn("示例岗位B", res["current_job_title"])
        self.assertGreaterEqual(backend.uia_selector_attempts, 2)  # initial + re-enumerated attempt
        self.assertGreater(backend.detect_calls, initial_detects)  # discarded stale refs & re-bound window/doc
        self.assertEqual(backend.bounds_clicks, 1)  # fell back to verified BoundingRectangle click
        self.assertTrue(str(res.get("open_route", "")).startswith("bounds_fallback:"))

    def test_com_2147220992_refreshes_recommend_page_on_round2_when_round1_fails(self) -> None:
        backend = _StaleComRecommendBackend(fail_fresh_uia_too=True, fail_round1_completely=True)
        clock = [0.0]

        def fake_monotonic() -> float:
            clock[0] += 0.2
            return clock[0]

        adapter = be.BossElectronAdapter(
            backend=backend,
            sleep_fn=lambda _s: None,
            monotonic_fn=fake_monotonic,
        )
        adapter.detect_state(ax_timeout_s=0.1)
        res = adapter.select_recommend_job("示例岗位B", wait_cards_timeout_s=2.0, poll_interval_s=0.05, max_attempts=3)

        self.assertTrue(res["ok"], res)
        self.assertTrue(res["switched"])
        self.assertGreaterEqual(backend.nav_clicks, 1)
        self.assertGreaterEqual(res.get("attempts", 0), 2)

    def test_recommend_job_sync_failure_never_scans_old_job_and_recovers_or_pauses(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            profile = _write_minimal_profile(root, "示例岗位B")
            db_path = root / "ledger.sqlite3"
            logs: list[dict] = []

            class _FlakySyncBoss:
                def __init__(self, succeed_on_call: int | None) -> None:
                    self.succeed_on_call = succeed_on_call
                    self.select_calls = 0
                    self.ensure_calls = 0
                    self.extract_cards_calls = 0
                    self.current_title = "示例岗位A _ 示例企业A"
                    self.bound_layers = SimpleNamespace(
                        active_module="recommend",
                        recommend_frame=SimpleNamespace(element=object()),
                    )

                def detect_state(self, **_kw):
                    return {"state": "workbench_ready", "active_module": "recommend", "documents": []}

                def ensure_recommend_page(self, **_kw):
                    self.ensure_calls += 1
                    return {"ok": True, "state": "workbench_ready", "active_module": "recommend"}

                def select_recommend_job(self, target_title: str, **_kw):
                    self.select_calls += 1
                    if self.succeed_on_call is not None and self.select_calls >= self.succeed_on_call:
                        self.current_title = f"{target_title} _ 示例企业B"
                        return {
                            "ok": True,
                            "switched": True,
                            "already_selected": False,
                            "current_job_title": self.current_title,
                            "cards_count": 0,
                            "reason": "switched",
                        }
                    return {
                        "ok": False,
                        "switched": False,
                        "already_selected": False,
                        "current_job_title": self.current_title,
                        "cards_count": 0,
                        "reason": "job_selector_open_failed:uia3_action_dispatch_failed:legacy=(-2147220992, None)",
                    }

                def read_current_recommend_job_title(self) -> str:
                    return self.current_title

                def extract_recommend_cards(self):
                    self.extract_cards_calls += 1
                    # Assert cards are NEVER extracted while BOSS is still on old job!
                    assert "示例岗位B" in self.current_title, f"Scanned old job: {self.current_title}"
                    return []

                def extract_resume_overlay(self):
                    return None

            # Case 1: Initial sync fails, recovery succeeds on 2nd call -> old job NEVER scanned
            boss_ok = _FlakySyncBoss(succeed_on_call=2)
            cfg_ok = egl.LoopConfig(
                profile_path=profile,
                target=1,
                max_views=2,
                dry_run=True,
                db_path=db_path,
                boss_job_title="示例岗位B",
                wait_on_pause=False,
                poll_interval_s=0.01,
                focus_quiet_seconds=0.0,
                empty_cards_retry_rounds=0,
            )
            loop_ok = egl.ElectronGreetingLoop(
                cfg_ok,
                boss_adapter=boss_ok,
                on_log=logs.append,
                composition_visible_fn=lambda: False,
                foreground_window_fn=lambda: 0,
                sleep_fn=lambda _s: None,
            )
            summary_ok = loop_ok.run()
            self.assertEqual(summary_ok.state, "completed")
            self.assertEqual(summary_ok.stop_reason, "no_recommend_cards")
            self.assertEqual(boss_ok.select_calls, 2)
            self.assertEqual(boss_ok.extract_cards_calls, 1)

            # Case 2: All recovery rounds fail -> old job NEVER scanned, loop safely pauses
            logs.clear()
            boss_fail = _FlakySyncBoss(succeed_on_call=None)
            cfg_fail = egl.LoopConfig(
                profile_path=profile,
                target=1,
                max_views=2,
                dry_run=True,
                db_path=root / "ledger2.sqlite3",
                boss_job_title="示例岗位B",
                wait_on_pause=False,
                poll_interval_s=0.01,
                focus_quiet_seconds=0.0,
                empty_cards_retry_rounds=0,
            )
            loop_fail = egl.ElectronGreetingLoop(
                cfg_fail,
                boss_adapter=boss_fail,
                on_log=logs.append,
                composition_visible_fn=lambda: False,
                foreground_window_fn=lambda: 0,
                sleep_fn=lambda _s: None,
            )
            summary_fail = loop_fail.run()
            self.assertEqual(summary_fail.state, "paused")
            self.assertEqual(summary_fail.pause_reason, "recommend_job_mapping_mismatch")
            self.assertEqual(boss_fail.extract_cards_calls, 0)
            self.assertGreaterEqual(boss_fail.select_calls, 3)  # 1 initial + 2 outer recovery rounds
            self.assertTrue(any("已安全暂停防止串岗打招呼" in str(e.get("message", "")) for e in logs), logs)

    def test_pre_greet_mapping_mismatch_auto_corrects_and_pauses_only_when_exhausted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            profile = _write_minimal_profile(root, "示例岗位B")
            quotas = gq.GreetingQuotas(root / "quotas.sqlite3")
            quotas.set_target("acc-1", "示例岗位B", 10)

            def _make_overlay():
                greet_btn = _FakeEl("打招呼", be.CT_BUTTON, default_action="按")
                close_btn = _FakeEl("关闭", be.CT_BUTTON, default_action="按")
                return be.ResumeOverlay(
                    dialog_element=_FakeEl("dlg", be.CT_GROUP),
                    dialog_automation_id="dlg-1",
                    dialog_bounds={"x": 100, "y": 50, "width": 900, "height": 700},
                    resume_canvas_bounds={"x": 120, "y": 90, "width": 700, "height": 600},
                    greeting_button=greet_btn,
                    greeting_button_name="打招呼",
                    greeted=False,
                    close_button=close_btn,
                    candidate_name="张示例",
                    body_anchors=["示例工厂"],
                    resume_anchor_id="anchor-1",
                )

            class _MismatchBoss:
                def __init__(self, recover: bool) -> None:
                    self.recover = recover
                    self.current_title = "示例岗位A _ 示例企业A"
                    self.select_calls = 0
                    self.closed = 0
                    self.greeted = 0
                    self.overlay = _make_overlay()

                def detect_state(self, **_kw):
                    return {"state": "workbench_ready", "active_module": "recommend", "documents": []}

                def ensure_recommend_page(self, **_kw):
                    return {"ok": True, "state": "workbench_ready", "active_module": "recommend"}

                def read_current_recommend_job_title(self) -> str:
                    return self.current_title

                def select_recommend_job(self, target_title: str, **_kw):
                    self.select_calls += 1
                    if self.recover:
                        self.current_title = f"{target_title} _ 示例企业B"
                        return {
                            "ok": True,
                            "switched": True,
                            "already_selected": False,
                            "current_job_title": self.current_title,
                            "cards_count": 2,
                            "reason": "switched",
                        }
                    return {
                        "ok": False,
                        "switched": False,
                        "already_selected": False,
                        "current_job_title": self.current_title,
                        "cards_count": 0,
                        "reason": "job_selector_open_failed:stale",
                    }

                def extract_resume_overlay(self):
                    return self.overlay

                def capture_region_frame(self, _bounds, flags=2):
                    return {"ok": True, "bgra": bytes([i % 256 for i in range(64 * 64 * 4)]), "width": 64, "height": 64}

                def dispatch_action(self, target):
                    if target is self.overlay.close_button:
                        self.closed += 1
                    elif target is self.overlay.greeting_button:
                        self.greeted += 1
                    return {"ok": True}

            # 1) Auto-correction succeeds -> returns "job_resynced" without pausing or greeting mismatched candidate
            logs_ok: list[dict] = []
            boss_rec = _MismatchBoss(recover=True)
            cfg_rec = egl.LoopConfig(
                profile_path=profile,
                target=5,
                max_views=5,
                dry_run=False,
                db_path=root / "ledger_rec.sqlite3",
                boss_job_title="示例岗位B",
                quota_store=quotas,
                quota_account="acc-1",
                quota_jobs=[("示例岗位B", profile, {"boss_published_title": "示例岗位B"})],
                min_view_seconds_override=0.0,
                poll_interval_s=0.01,
                focus_quiet_seconds=0.0,
            )
            loop_rec = egl.ElectronGreetingLoop(
                cfg_rec,
                boss_adapter=boss_rec,
                on_log=logs_ok.append,
                ocr_fn=lambda _b, _w, _h: {
                    "ok": True,
                    "text": "张示例\n个人优势\n普工 5年经验\n工作经历\n公司: 示例工厂\n牛人分析器",
                },
                composition_visible_fn=lambda: False,
                foreground_window_fn=lambda: 0,
                sleep_fn=lambda _s: None,
            )
            loop_rec._refresh_resume_identity = lambda ov, **_kw: ov  # type: ignore[method-assign]
            loop_rec._check_coworker_contact = lambda _ov: {"contacted": False, "passed": True, "readable": True}  # type: ignore[method-assign]
            summary = egl.LoopSummary(
                run_id="run-mismatch-1",
                position="示例岗位B",
                state="running",
                stop_reason="",
                target=5,
                dry_run=False,
            )
            outcome = loop_rec._evaluate_open_overlay(
                boss_rec.overlay,
                card=None,
                candidate_id="cand-mismatch-1",
                summary=summary,
                opened_at=0.0,
                stage_timings=[],
                card_text="张示例 普工",
                close_when_done=True,
            )
            self.assertEqual(outcome, "job_resynced")
            self.assertEqual(boss_rec.greeted, 0)
            self.assertGreaterEqual(boss_rec.select_calls, 1)
            self.assertTrue(any("切岗自动纠偏成功" in str(e.get("message", "")) for e in logs_ok), logs_ok)

            # 2) Multi-round recovery exhausted -> freezes and raises _LoopHalt("recommend_job_mapping_mismatch", state="paused")
            logs_fail: list[dict] = []
            boss_fail = _MismatchBoss(recover=False)
            cfg_fail = egl.LoopConfig(
                profile_path=profile,
                target=5,
                max_views=5,
                dry_run=False,
                db_path=root / "ledger_fail.sqlite3",
                boss_job_title="示例岗位B",
                quota_store=quotas,
                quota_account="acc-1",
                quota_jobs=[("示例岗位B", profile, {"boss_published_title": "示例岗位B"})],
                min_view_seconds_override=0.0,
                poll_interval_s=0.01,
                focus_quiet_seconds=0.0,
            )
            loop_fail = egl.ElectronGreetingLoop(
                cfg_fail,
                boss_adapter=boss_fail,
                on_log=logs_fail.append,
                ocr_fn=lambda _b, _w, _h: {
                    "ok": True,
                    "text": "张示例\n个人优势\n普工 5年经验\n工作经历\n公司: 示例工厂\n牛人分析器",
                },
                composition_visible_fn=lambda: False,
                foreground_window_fn=lambda: 0,
                sleep_fn=lambda _s: None,
            )
            loop_fail._refresh_resume_identity = lambda ov, **_kw: ov  # type: ignore[method-assign]
            loop_fail._check_coworker_contact = lambda _ov: {"contacted": False, "passed": True, "readable": True}  # type: ignore[method-assign]
            with self.assertRaises(egl._LoopHalt) as ctx:
                loop_fail._evaluate_open_overlay(
                    boss_fail.overlay,
                    card=None,
                    candidate_id="cand-mismatch-2",
                    summary=egl.LoopSummary(
                        run_id="run-mismatch-2",
                        position="示例岗位B",
                        state="running",
                        stop_reason="",
                        target=5,
                        dry_run=False,
                    ),
                    opened_at=0.0,
                    stage_timings=[],
                    card_text="张示例 普工",
                    close_when_done=True,
                )
            self.assertEqual(ctx.exception.reason, "recommend_job_mapping_mismatch")
            self.assertEqual(ctx.exception.state, "paused")
            self.assertEqual(boss_fail.greeted, 0)
            self.assertGreaterEqual(boss_fail.select_calls, 2)
            self.assertTrue(any("多轮重试均失败" in str(e.get("message", "")) for e in logs_fail), logs_fail)


class Beta9Task2UploadDiagAndBackoffTests(unittest.TestCase):
    def test_platform_error_diag_prints_status_and_sanitized_detail_without_leaks(self) -> None:
        # 403 structured detail
        e403 = pc.PlatformClientError(
            "forbidden",
            status_code=403,
            code="organization_assignment_required",
            detail="organization_assignment_required",
        )
        self.assertEqual(
            pc.format_platform_error_diag(e403),
            "status=403 detail=organization_assignment_required",
        )

        # 422 FastAPI validation list detail
        e422 = pc.PlatformClientError(
            "unprocessable",
            status_code=422,
            code="http_422",
            detail=[{"loc": ["body", "messages", 0, "source"], "type": "literal_error", "msg": "Bearer secret_tok_999"}],
        )
        diag422 = pc.format_platform_error_diag(e422)
        self.assertIn("status=422", diag422)
        self.assertIn("body.messages.0.source:literal_error", diag422)
        self.assertNotIn("secret_tok_999", diag422)

        # Sensitive detail with spaces/tokens MUST be rejected and fall back to safe code
        fake_sk_token = "sk" + "-test-secret-token-1234567890"
        e_secret = pc.PlatformClientError(
            f"failed Bearer {fake_sk_token}",
            status_code=502,
            code="cos_upload_failed",
            detail=f"Authorization: Bearer {fake_sk_token}",
        )
        diag_secret = pc.format_platform_error_diag(e_secret)
        self.assertEqual(diag_secret, "status=502 detail=cos_upload_failed")
        self.assertNotIn("test-secret-token", diag_secret)

    def test_full_chat_ingest_payload_uses_valid_platform_enums_and_logs_status_detail(self) -> None:
        dlg = {
            "ok": True,
            "conversation_id": "conv-enum-1",
            "candidate_name": "李示例",
            "job_title": "示例操作普工",
            "messages": [
                {"native_id": "m1", "role": "candidate", "kind": "text", "text": "包吃住吗？"},
                {"native_id": "m2", "role": "recruiter", "kind": "text", "text": "包住有餐补"},
                {"native_id": "m3", "role": "recruiter", "kind": "text", "text": "方便发个简历吗"},
                {"native_id": "m4", "role": "system", "kind": "system", "text": "已发送交换微信请求"},
            ],
        }
        msgs = ear.ElectronAutoReplyController._build_full_ingest_messages(
            dlg,
            conv_id="conv-enum-1",
            automatic_ids=("m2",),
        )
        self.assertEqual(len(msgs), 4)
        valid_sources = {"auto_rag", "manual", "fallback", "greeting"}
        valid_statuses = {"sent", "delivered", "failed", "received"}
        for m in msgs:
            self.assertIn(m["source"], valid_sources, m)
            self.assertIn(m["sent_status"], valid_statuses, m)
        self.assertEqual(msgs[0]["source"], "manual")
        self.assertEqual(msgs[0]["sent_status"], "received")
        self.assertEqual(msgs[1]["source"], "auto_rag")
        self.assertEqual(msgs[1]["sent_status"], "sent")
        self.assertEqual(msgs[2]["source"], "manual")
        self.assertEqual(msgs[2]["sent_status"], "sent")

        # Also verify sync_opened_dialog_history logs status & sanitized detail on PlatformClientError
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            logs: list[tuple[str, str]] = []
            client = pc.PlatformClient("http://127.0.0.1:18080", in_memory=True, retry_queue_path=root / "retry.json")
            client._access_token = "tok-sample"
            client._user = {"id": 1, "role": "recruiter", "is_active": True}

            def _raise_422(*_a, **_kw):
                raise pc.PlatformClientError(
                    "unprocessable",
                    status_code=422,
                    code="http_422",
                    detail=[{"loc": ["body", "messages", 0, "source"], "type": "literal_error"}],
                    retryable=False,
                )

            boss = SimpleNamespace()
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3"),
                platform_client=client,
                config_provider=SimpleNamespace(get_settings=lambda: {}),
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                on_log=lambda level, message: logs.append((level, message)),
                sleep_fn=lambda _s: None,
            )
            with patch.object(client, "_request_json", side_effect=_raise_422):
                res = ctrl.sync_opened_dialog_history(dlg, trigger="unread_open")
            self.assertFalse(res["ok"])
            self.assertTrue(
                any(
                    "全量聊天记录上传异常（trigger=unread_open）" in msg
                    and "status=422" in msg
                    and "detail=body.messages.0.source:literal_error" in msg
                    for _, msg in logs
                ),
                logs,
            )

    def test_resume_asset_upload_error_reports_status_and_sanitized_detail(self) -> None:
        errors: list[str] = []
        client = Mock()
        client.is_authenticated = True
        client.offline_mode = False
        client.active_mapping = {"company_id": 10, "job_id": 20}
        client.candidate_name_scope.return_value = "owner-1"
        client._telemetry_session = None
        client.pending_queue_size = 0
        client.upload_candidates_batch.return_value = {"ok": True, "record_ids": [101]}
        client.upload_resume_asset.side_effect = pc.PlatformClientError(
            "cos error Bearer " + "sk" + "-hidden-token-99999999",
            status_code=502,
            code="cos_put_failed",
            detail="cos_put_failed",
            retryable=True,
        )

        reporter = pc.PlatformTelemetryReporter(
            client,
            candidate_owner="owner-1",
            on_error=errors.append,
        )
        try:
            frame = (b"\x40\x50\x60\xff" * 16, 4, 4)
            reporter._handle_task(
                "candidate",
                {
                    "record": {"candidate_uid": "cand-asset-1", "candidate_name": "王示例"},
                    "capture_frame": frame,
                    "owner": "owner-1",
                },
            )
        finally:
            reporter.close()

        self.assertEqual(len(errors), 1, errors)
        self.assertIn("resume_asset_upload", errors[0])
        self.assertIn("status=502", errors[0])
        self.assertIn("detail=cos_put_failed", errors[0])
        self.assertNotIn("sk-hidden", errors[0])

    def test_boss_history_cache_flush_403_backoff_noise_reduction_and_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            logs: list[tuple[str, str, str]] = []
            server = SidecarServer.__new__(SidecarServer)
            server._boss_history_lock = threading.Lock()
            server.log = lambda level, comp, msg: logs.append((level, comp, msg))

            person = ["owner-1", 1]
            server.platform_client = Mock(
                is_authenticated=True,
                offline_mode=False,
                is_guest=False,
            )
            server.platform_client.operation_person_stamp.side_effect = lambda: tuple(person)
            server.platform_client.status.return_value = {"user": {"display_name": "测试用户"}}

            resp_403 = {
                "ok": False,
                "code": "upload_failed",
                "status_code": 403,
                "detail": "organization_assignment_required",
            }
            resp_ok = {"ok": True, "saved_count": 1}
            server.platform_client.ingest_boss_history.side_effect = [
                resp_403,  # _save_boss_history initial
                resp_403,  # 1st flush -> streak 1, backoff 120s, logs WARN
                resp_403,  # 2nd flush after 120s -> streak 2, backoff 240s, WARN suppressed
                resp_ok,   # 3rd flush after relogin (person revision bumped) -> immediately succeeds!
            ]

            body = {
                "boss_account_label": "测试账号",
                "items": [{
                    "boss_job_title": "示例岗位",
                    "company_name": "示例公司",
                    "city": "宁波",
                    "salary": "7k-8k",
                    "status": "open",
                    "viewed_me_count": 5,
                    "chatted_count": 1,
                    "interested_count": 0,
                }],
            }
            now = [1000.0]

            with patch("hosting_sidecar.server.state_paths.state_dir", return_value=Path(td)):
                server._save_boss_history("open-jobs", body, tuple(person), "")
                logs.clear()

                # 1st periodic flush hits 403 -> logs WARN with backoff_s=120
                r1 = server.flush_boss_history_cache(monotonic_fn=lambda: now[0])
                self.assertEqual(r1["failed"], 1)
                self.assertEqual(r1["backoff_seconds"], 120)
                self.assertFalse(r1["warn_suppressed"])
                self.assertEqual(len([m for lvl, _, m in logs if lvl == "warn"]), 1)
                self.assertIn("backoff_s=120", logs[0][2])

                # 60s later: still within 120s backoff -> skipped silently, NO extra HTTP call, NO WARN spam
                now[0] = 1060.0
                r_skip = server.flush_boss_history_cache(monotonic_fn=lambda: now[0])
                self.assertTrue(r_skip.get("deferred_backoff"))
                self.assertEqual(r_skip["attempted"], 0)
                self.assertEqual(len([m for lvl, _, m in logs if lvl == "warn"]), 1)

                # 125s later: backoff expired, probes again -> still 403 -> backoff doubles to 240s, WARN suppressed
                now[0] = 1125.0
                r2 = server.flush_boss_history_cache(monotonic_fn=lambda: now[0])
                self.assertEqual(r2["failed"], 1)
                self.assertEqual(r2["backoff_seconds"], 240)
                self.assertTrue(r2["warn_suppressed"])
                self.assertEqual(len([m for lvl, _, m in logs if lvl == "warn"]), 1)

                # User re-logs in (revision increments 1 -> 2) -> backoff resets immediately & flushes cleanly!
                now[0] = 1130.0
                person[1] = 2
                r3 = server.flush_boss_history_cache(monotonic_fn=lambda: now[0])
                self.assertEqual(r3["uploaded"], 1)
                self.assertEqual(r3["failed"], 0)
                self.assertEqual(list((Path(td) / "boss_history").glob("*.pending.json")), [])
                self.assertTrue(any(lvl == "info" and "boss_history_cache_flushed" in m for lvl, _, m in logs), logs)


if __name__ == "__main__":
    unittest.main()
