"""Comprehensive offline regression & feature tests for 0.0.1-beta.5:
1. Bug 1: Coworker communication >7 days (`2026-08-15 05:20` on `2026-12-11` = 118 days ago)
   strict timestamp parsing priority, sidebar activity/tab noise isolation, and human-readable
   decision reasons (zero `7_days` leakage).
2. Bug 2: Secondary display (Parsec VDD 100% DPI vs primary 175% DPI) small icon close/next
   extraction, live window rect + mixed-DPI region crop normalization, pre-open stale overlay
   cleanup, anti-stuck same-candidate detection (`overlay_stuck_same_candidate`), and `[副屏]`
   + masked candidate alias logging.
3. Bug 3 & Req 4: Native BOSS Electron auto-reply closed loop (unread badge, conversation scan,
   current dialog extraction, zero-focus send, public-track KB query + fallback unanswered report,
   standalone polling, and combined greeting+auto-reply interleaving).
4. Req 5: Dual "Force Start From Current" RPCs (`reply.force_current_dialog` and
   `run.force_start_from_current_resume`) with stale anomaly clearing and ironclad live CAPTCHA
   freeze enforcement.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import time
from typing import Any
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_ROOT = REPO_ROOT / "engine"
for _p in (str(ENGINE_ROOT), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters import boss_electron as be  # noqa: E402
import anomaly_monitor as am  # noqa: E402
import config_provider as cfg_mod  # noqa: E402
import coworker_progress  # noqa: E402
import electron_auto_reply as ear  # noqa: E402
import electron_greeting_loop as egl  # noqa: E402
from hosting_sidecar import protocol  # noqa: E402
from hosting_sidecar import server as sidecar_server  # noqa: E402
import ledger  # noqa: E402
import secrets_dpapi  # noqa: E402


def _make_test_provider(tmp_path: Path) -> cfg_mod.LocalDesktopConfigProvider:
    return cfg_mod.LocalDesktopConfigProvider(
        configs_root=tmp_path,
        settings_file=tmp_path / "settings.json",
        secrets_store=secrets_dpapi.SecretsStore(path=tmp_path / "secrets.dpapi", in_memory=True),
    )


class _MockUiaNode:
    def __init__(
        self,
        control_type: int,
        *,
        name: str = "",
        automation_id: str = "",
        class_name: str = "",
        value: str = "",
        bounds: dict[str, int] | None = None,
        is_offscreen: bool = False,
        legacy_action: str = "",
        children: list["_MockUiaNode"] | None = None,
        on_invoke=None,
    ) -> None:
        self.CurrentControlType = control_type
        self.CurrentName = name
        self.CurrentAutomationId = automation_id
        self.CurrentClassName = class_name
        self._value = value
        self._bounds = bounds or {"x": 0, "y": 0, "width": 0, "height": 0}
        self.CurrentIsOffscreen = is_offscreen
        self._legacy_action = legacy_action
        self._children = list(children or [])
        self._on_invoke = on_invoke

    @property
    def CurrentBoundingRectangle(self):
        b = self._bounds
        return type(
            "Rect",
            (),
            {"left": b["x"], "top": b["y"], "right": b["x"] + b["width"], "bottom": b["y"] + b["height"]},
        )()

    def GetCurrentPattern(self, pattern_id: int):
        node = self
        if pattern_id == 10002:
            class _ValPat:
                @property
                def CurrentValue(self):
                    return node._value

                def SetValue(self, val: str):
                    node._value = str(val)

            return _ValPat()
        if pattern_id == 10000 and self._on_invoke is not None:
            return type("Inv", (), {"Invoke": staticmethod(self._on_invoke)})()
        if pattern_id == 10018 and (self._legacy_action or self._value):
            return type(
                "Leg",
                (),
                {
                    "CurrentDefaultAction": self._legacy_action,
                    "CurrentValue": self._value,
                    "DoDefaultAction": self._on_invoke or (lambda: None),
                    "SetValue": lambda val: setattr(node, "_value", str(val)),
                },
            )()
        return None


class _MockWalker:
    def GetFirstChildElement(self, elem):
        kids = getattr(elem, "_children", [])
        return kids[0] if kids else None

    def GetNextSiblingElement(self, elem):
        return getattr(elem, "_next", None)

    def link(self, root: _MockUiaNode) -> _MockUiaNode:
        for i, child in enumerate(root._children):
            child._next = root._children[i + 1] if i + 1 < len(root._children) else None
            self.link(child)
        return root


def _write_minimal_job_md(dir_path: Path, name: str = "装配检验员.md") -> Path:
    company_dir = dir_path / "示例制造有限公司"
    company_dir.mkdir(parents=True, exist_ok=True)
    md_path = company_dir / name
    md_path.write_text(
        "\n".join(
            [
                "# 装配检验员",
                "## 一、列表卡片",
                "### 1. 初筛词库",
                "### 2. 否决词库",
                "## 二、电子简历",
                "### 1. 初筛词库",
                "- A1：装配",
                "- B1：质检",
                "### 2. 减分词库",
                "### 3. 误判复诊",
                "关",
                "## 三、其他配置",
                "- 单简历查看时间（为期望平均值）：0.1 秒",
                "- 查看十人后休息：0.1 秒",
                "- 同事几天以上可打招呼（填 0 为不判断同事）：7 天",
                "- 三句招呼（关闭为单句）：关",
                "- AI优缺点判断：关",
                "- 减分至合格线后AI整体复盘：关",
                "- 过及格线就进行AI整体复盘：关",
                "- 偏好地点筛选：关",
                "- 求职意愿筛选：关",
                "- 无牛人分析器处理：符合",
                "- 沟通Boss门槛：50%",
                "- 沟通Boss未知处理：符合",
            ]
        ),
        encoding="utf-8",
    )
    return md_path


def _make_nonflat_bgra(w: int = 24, h: int = 24) -> bytes:
    buf = bytearray()
    for y in range(h):
        for x in range(w):
            buf.extend([(x * 13 + 17) % 256, (y * 19 + 29) % 256, ((x + y) * 11) % 256, 255])
    return bytes(buf)


# ==============================================================================
# 1. Bug 1: Coworker >7 Days Parsing (`2026-08-15 05:20`) & Human-Readable Copy
# ==============================================================================


class TestBeta5CoworkerTimestampPriorityAndCopy(unittest.TestCase):
    def setUp(self) -> None:
        # Boss trial date: 2026-12-11 21:05 CST (13:05 UTC)
        self.now_utc = datetime(2026, 12, 11, 13, 5, 0, tzinfo=timezone.utc)

    def test_exact_screenshot_2026_08_15_05_20_is_118_days_ago_and_passes(self):
        """Exact live screenshot evidence: `2026-08-15 05:20` on `2026-12-11` is 118 days ago -> MUST pass!"""
        stamps = coworker_progress.extract_greeting_timestamps(
            "同事甲 向Ta发起沟通 2026-08-15 05:20",
            reference_time=self.now_utc,
        )
        self.assertEqual(len(stamps), 1, f"Must extract single full datetime, never extra today 05:20: {stamps}")
        summary_info = coworker_progress.format_coworker_contact_summary(stamps[0], at=self.now_utc, skipped=False)
        self.assertEqual(summary_info["display_time"], "2026-08-15 05:20")
        self.assertEqual(summary_info["days_ago"], 118)

        # Also test UIA tree where date & time are split sibling nodes + right-sidebar activity noise!
        walker = _MockWalker()
        dialog = _MockUiaNode(
            be.CT_GROUP,
            automation_id="boss-dynamic-dialog-screenshot",
            bounds={"x": 120, "y": 50, "width": 1780, "height": 1400},
            children=[
                _MockUiaNode(
                    be.CT_PANE,
                    children=[
                        _MockUiaNode(be.CT_TEXT, name="李先生", bounds={"x": 180, "y": 72, "width": 120, "height": 32}),
                        _MockUiaNode(be.CT_TEXT, name="刚刚活跃", bounds={"x": 320, "y": 74, "width": 96, "height": 28}),
                        _MockUiaNode(be.CT_IMAGE, automation_id="resume", bounds={"x": 150, "y": 120, "width": 1100, "height": 1220}),
                    ],
                ),
                _MockUiaNode(
                    be.CT_GROUP,
                    bounds={"x": 1300, "y": 50, "width": 580, "height": 1400},
                    children=[
                        _MockUiaNode(be.CT_BUTTON, name="打招呼", bounds={"x": 1330, "y": 230, "width": 500, "height": 72}),
                        _MockUiaNode(be.CT_TEXT, name="今日活跃", bounds={"x": 1330, "y": 340, "width": 120, "height": 28}),
                        _MockUiaNode(be.CT_TEXT, name="3天前活跃", bounds={"x": 1460, "y": 340, "width": 120, "height": 28}),
                        _MockUiaNode(be.CT_TEXT, name="同事沟通进度", bounds={"x": 1330, "y": 480, "width": 156, "height": 30}),
                        _MockUiaNode(be.CT_TEXT, name="我的沟通进度", bounds={"x": 1510, "y": 480, "width": 156, "height": 30}),
                        _MockUiaNode(
                            be.CT_LIST,
                            bounds={"x": 1330, "y": 520, "width": 500, "height": 260},
                            children=[
                                _MockUiaNode(
                                    be.CT_LIST_ITEM,
                                    bounds={"x": 1330, "y": 530, "width": 500, "height": 110},
                                    children=[
                                        _MockUiaNode(be.CT_TEXT, name="王主管 向Ta发起沟通（装配工 6-8K）", bounds={"x": 1360, "y": 535, "width": 440, "height": 28}),
                                        _MockUiaNode(be.CT_TEXT, name="2026-08-15", bounds={"x": 1360, "y": 568, "width": 140, "height": 26}),
                                        _MockUiaNode(be.CT_TEXT, name="05:20", bounds={"x": 1505, "y": 568, "width": 90, "height": 26}),
                                    ],
                                ),
                            ],
                        ),
                    ],
                ),
            ],
        )
        root = walker.link(_MockUiaNode(be.CT_DOCUMENT, children=[dialog]))
        overlay = be.extract_resume_overlay(root, walker=walker)
        self.assertIsNotNone(overlay)
        assert overlay is not None

        obs = egl.parse_coworker_observation_from_overlay(overlay, now_utc=self.now_utc)
        self.assertEqual(obs["state"], "records")
        self.assertEqual(len(obs["records"]), 1)
        self.assertTrue(obs["records"][0]["greeting_at"].startswith("2026-08-15 05:20"))

        ev = coworker_progress.evaluate(obs, at=self.now_utc, threshold_days=7)
        self.assertTrue(ev["may_continue"], f"118-day-old coworker contact must pass, got: {ev}")
        self.assertFalse(ev["skip"])
        self.assertEqual(ev["latest_days_ago"], 118)
        self.assertEqual(ev["reason_zh"], "同事上次沟通于 2026-08-15 05:20（118 天前，超过 7 天放行）")

    def test_all_requested_timestamp_samples_and_human_readable_reasons(self):
        # 1) Recent samples (<= 7 days -> skip, readable date & day delta, ZERO `7_days`)
        recent_expectations = [
            ("2026-12-10 23:50", "2026-12-10 23:50", 1),
            ("2026-12-08 14:20", "2026-12-08 14:20", 3),
            ("昨天 18:30", "2026-12-10 18:30", 1),
            ("05:20", "2026-12-11 05:20", 0),
            ("3天前", "2026-12-08", 3),
            ("刚刚", "2026-12-11", 0),
        ]
        for raw_ts, expected_prefix, expected_days in recent_expectations:
            stamps = coworker_progress.extract_greeting_timestamps(raw_ts, reference_time=self.now_utc)
            self.assertEqual(len(stamps), 1, f"Expected 1 timestamp for {raw_ts!r}, got {stamps}")
            formatted = coworker_progress.format_cn_timestamp(stamps[0])
            self.assertTrue(formatted.startswith(expected_prefix), f"{raw_ts!r} -> {formatted!r} != {expected_prefix!r}")
            obs = {
                "state": "records",
                "first_greeting_at": formatted,
                "evidence": "test",
                "lookup_completed": True,
                "records": [{"greeting_at": formatted}],
                "records_complete": True,
            }
            ev = coworker_progress.evaluate(obs, at=self.now_utc, threshold_days=7)
            self.assertTrue(ev["skip"], f"Expected skip for {raw_ts!r}: {ev}")
            self.assertEqual(ev["matched_days_ago"], expected_days)
            enriched_reason = (
                f"{ev['reason']}|coworker_at={ev['matched_display']}|days_ago={ev['matched_days_ago']}|threshold=7"
            )
            zh = egl.format_decision_reason_zh(enriched_reason, "skipped")
            self.assertNotIn("7_days", zh)
            self.assertIn("7 天内自动跳过", zh)
            if raw_ts == "2026-12-08 14:20":
                self.assertEqual(zh, "同事 2026-12-08 14:20（3 天前）已沟通，7 天内自动跳过")

        # 2) Older-than-7-day samples (> 7 days -> continue, readable pass summary)
        older_expectations = [
            ("2026-08-15 05:20", 118),
            ("2026.08.15", 118),
            ("2026/08/15", 118),
            ("2026年08月15日", 118),
            ("2025-11-01", 405),
        ]
        for raw_ts, expected_days in older_expectations:
            stamps = coworker_progress.extract_greeting_timestamps(raw_ts, reference_time=self.now_utc)
            self.assertEqual(len(stamps), 1, f"Expected 1 timestamp for {raw_ts!r}, got {stamps}")
            formatted = coworker_progress.format_cn_timestamp(stamps[0])
            obs = {
                "state": "records",
                "first_greeting_at": formatted,
                "evidence": "test",
                "lookup_completed": True,
                "records": [{"greeting_at": formatted}],
                "records_complete": True,
            }
            ev = coworker_progress.evaluate(obs, at=self.now_utc, threshold_days=7)
            self.assertTrue(ev["may_continue"], f"Expected continue for {raw_ts!r}: {ev}")
            self.assertFalse(ev["skip"])
            self.assertEqual(ev["latest_days_ago"], expected_days)
            self.assertIn(f"（{expected_days} 天前，超过 7 天放行）", ev["reason_zh"])
            self.assertNotIn("7_days", ev["reason_zh"])

        # 3) Corrupted dangling date prefix before `05:20` must NOT misparse `05:20` as today
        corrupted = coworker_progress.extract_greeting_timestamps("2026-08-?? 05:20", reference_time=self.now_utc)
        self.assertEqual(corrupted, [])


# ==============================================================================
# 2. Bug 2: Secondary Display Mixed-DPI Coordinates & Anti-Stuck Same Candidate
# ==============================================================================


class _MixedDpiWin32Backend:
    def __init__(self) -> None:
        self.live_rect = (2560, 0, 3640, 810)  # 1080x810 at 100% DPI on secondary monitor

    def get_window_rect(self, _hwnd: int) -> tuple[int, int, int, int]:
        return self.live_rect

    def capture_print_window_bgra(self, _hwnd: int, flags: int = 2) -> tuple[bytes, int, int]:
        # Simulate Chromium/DWM returning primary-DPI-scaled (1.75x) buffer: 1890x1418
        w, h = 1890, 1418
        return _make_nonflat_bgra(w, h), w, h


class _FakeSecondaryStuckBoss:
    """Simulates secondary display where clicking card_1 fails to advance overlay away from already-greeted 张先生."""

    def __init__(self) -> None:
        self.bound_window = be.WindowInfo(
            hwnd=0x2002,
            pid=4321,
            title="BOSS直聘",
            class_name="Chrome_WidgetWin_1",
            width=1920,
            height=1080,
            rect=(2560, 0, 4480, 1080),
            is_visible=True,
            is_iconic=False,
            dpi=96,
            monitor_work=(2560, 0, 4480, 1040),
            is_on_primary_monitor=False,
            monitor_device="\\\\.\\DISPLAY2",
        )
        self.overlay_open = False
        self.dismiss_calls = 0

    def current_display_info(self) -> tuple[str, str]:
        return "secondary", "副屏"

    def detect_state(self, **_kwargs):
        return {
            "state": "workbench_ready",
            "active_module": "recommend",
            "window": {"hwnd": 0x2002, "is_visible": True, "is_iconic": False},
            "documents": [{"url": "https://www.zhipin.com/web/frame/recommend"}],
        }

    def ensure_recommend_page(self, **_kwargs):
        return {"ok": True, "navigated": False, "active_module": "recommend", "header_found": True, "cards_count": 2}

    def ensure_recommend_job(self, **_kwargs):
        return {"ok": True, "switched": False}

    def extract_recommend_cards(self):
        return [
            be.RecommendCard(
                row_index=0,
                card_index=0,
                element="card_0",
                action_button=None,
                action_name="打招呼",
                greeted=False,
                is_offscreen=False,
                bounds={"x": 2700, "y": 180, "width": 900, "height": 140},
                texts=["张先生", "3年装配经验"],
                open_target="open_0",
            ),
            be.RecommendCard(
                row_index=1,
                card_index=1,
                element="card_1",
                action_button=None,
                action_name="打招呼",
                greeted=False,
                is_offscreen=False,
                bounds={"x": 2700, "y": 340, "width": 900, "height": 140},
                texts=["李女士", "5年质检经验"],
                open_target="open_1",
            ),
        ]

    def dispatch_action(self, target):
        if target in ("open_0", "open_1"):
            # Simulate overlay stuck on the exact same already-greeted candidate 张先生!
            self.overlay_open = True
        return {"ok": True}

    def dismiss_resume_overlay_fallback(self, _overlay=None):
        self.dismiss_calls += 1
        return {"ok": False}

    def extract_resume_overlay(self):
        if not self.overlay_open:
            return None
        return be.ResumeOverlay(
            dialog_element="dlg",
            dialog_automation_id="boss-dynamic-dialog-sec",
            dialog_bounds={"x": 2680, "y": 60, "width": 1500, "height": 940},
            resume_canvas_bounds={"x": 2700, "y": 110, "width": 980, "height": 840},
            greeting_button="continue_btn",
            greeting_button_name="继续沟通",
            greeted=True,
            close_button="broken_close_btn",
            candidate_name="张先生",
            header_texts=["张先生", "装配工 · 苏州"],
        )

    def scroll_recommend_list(self, **_kwargs):
        return {"ok": False}

    def scroll_into_view(self, _element):
        return False


class TestBeta5SecondaryDisplayDpiAndAntiStuck(unittest.TestCase):
    def test_secondary_monitor_requires_semantic_resume_navigation(self):
        walker = _MockWalker()
        close_node = _MockUiaNode(
            be.CT_GROUP, name="", legacy_action="点击", bounds={"x": 4148, "y": 72, "width": 16, "height": 16}
        )
        next_node = _MockUiaNode(
            be.CT_BUTTON, name="", legacy_action="点击", bounds={"x": 4145, "y": 510, "width": 20, "height": 20}
        )
        dialog = _MockUiaNode(
            be.CT_GROUP,
            automation_id="boss-dynamic-dialog-vdd100",
            bounds={"x": 2680, "y": 60, "width": 1500, "height": 920},
            children=[
                _MockUiaNode(
                    be.CT_PANE,
                    children=[
                        _MockUiaNode(be.CT_TEXT, name="王女士", bounds={"x": 2710, "y": 78, "width": 90, "height": 24}),
                        _MockUiaNode(be.CT_IMAGE, automation_id="resume", bounds={"x": 2700, "y": 115, "width": 980, "height": 820}),
                    ],
                ),
                close_node,
                next_node,
                _MockUiaNode(be.CT_BUTTON, name="打招呼", bounds={"x": 3740, "y": 210, "width": 380, "height": 54}),
            ],
        )
        root = walker.link(_MockUiaNode(be.CT_DOCUMENT, children=[dialog]))
        ov = be.extract_resume_overlay(root, walker=walker)
        self.assertIsNotNone(ov)
        assert ov is not None
        self.assertIsNone(ov.close_button)
        self.assertIsNone(ov.next_button)
        close_node.CurrentControlType = be.CT_BUTTON
        close_node.CurrentName = "关闭"
        next_node.CurrentName = "下一位"
        verified = be.extract_resume_overlay(root, walker=walker)
        self.assertIs(verified.close_button, close_node)
        self.assertIs(verified.next_button, next_node)
        self.assertEqual(ov.candidate_name, "王女士")
        other_ov = be.ResumeOverlay(
            dialog_element="dlg",
            dialog_automation_id="boss-dynamic-dialog-vdd100",
            dialog_bounds={"x": 2680, "y": 60, "width": 1500, "height": 920},
            resume_canvas_bounds={"x": 2700, "y": 115, "width": 980, "height": 820},
            candidate_name="陈先生",
            header_texts=["陈先生"],
        )
        self.assertTrue(ov.identity_signature())
        self.assertNotEqual(ov.identity_signature(), other_ov.identity_signature())

    def test_capture_region_frame_normalizes_mixed_dpi_secondary_coordinates(self):
        backend = _MixedDpiWin32Backend()
        adapter = be.BossElectronAdapter(backend=backend)
        adapter.bound_window = be.WindowInfo(
            hwnd=0x3003,
            pid=999,
            title="BOSS直聘",
            class_name="Chrome_WidgetWin_1",
            width=1890,
            height=1418,
            # Deliberately stale primary-screen rect on bound_window; live `get_window_rect` is on secondary x=2560!
            rect=(100, 100, 1990, 1518),
            is_visible=True,
            is_iconic=False,
            dpi=96,
            is_on_primary_monitor=False,
        )
        res = adapter.capture_region_frame({"x": 2660, "y": 100, "width": 600, "height": 500})
        self.assertTrue(res["ok"], f"Mixed-DPI secondary crop failed: {res}")
        # 600 * 1.75 = 1050, 500 * 1.75 = 875 (live secondary rect 2560..3640 scaled 1.75x into 1890x1418 buffer)
        self.assertEqual(res["width"], 1050)
        self.assertEqual(res["height"], 875)
        self.assertEqual(res["relative_crop"]["x"], 175)
        self.assertEqual(res["relative_crop"]["y"], 175)

    def test_greeting_loop_halts_stuck_same_candidate_on_secondary_and_logs_display(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            md_path = _write_minimal_job_md(tmp_path)
            db_path = tmp_path / "ledger.sqlite3"
            provider = _make_test_provider(tmp_path)
            boss = _FakeSecondaryStuckBoss()
            monitor = am.AnomalyMonitor(boss_adapter=boss, db_path=db_path)

            logs: list[dict[str, Any]] = []
            loop = egl.ElectronGreetingLoop(
                config=egl.LoopConfig(
                    run_id="run_sec_stuck_1",
                    profile_path=md_path,
                    target=5,
                    db_path=db_path,
                    dry_run=True,
                    auto_reply_enabled=False,
                    open_overlay_timeout_s=0.05,
                    close_overlay_timeout_s=0.05,
                    poll_interval_s=0.01,
                ),
                boss_adapter=boss,
                anomaly_monitor=monitor,
                config_provider=provider,
                on_log=logs.append,
                sleep_fn=lambda _s: None,
            )
            summary = loop.run()
            # Must NEVER loop endlessly printing `overlay_already_greeted` across all cards when stuck on 张先生!
            self.assertEqual(summary.stop_reason, "overlay_stuck_same_candidate")
            self.assertLessEqual(summary.skipped, 1)
            joined_logs = "\n".join(str(e.get("message") or "") for e in logs)
            self.assertIn("[副屏]", joined_logs)
            self.assertIn("张先生", joined_logs)
            self.assertNotIn("李先生", joined_logs)
            self.assertEqual(summary.viewed, 1)
            self.assertEqual((summary.review, summary.skipped), (0, 1))

    def test_close_acknowledgment_requires_observed_close_before_proceeding(self):
        from dataclasses import replace
        from types import SimpleNamespace
        from unittest.mock import Mock

        adapter = _FakeSecondaryStuckBoss()
        adapter.overlay_open = True
        original = adapter.extract_resume_overlay()

        for changes_candidate in (False, True):
            with self.subTest(changes_candidate=changes_candidate):
                adapter.overlay_open = True
                current = original

                def inspect():
                    return current if adapter.overlay_open else None

                def invoke(_button):
                    nonlocal current
                    if changes_candidate:
                        current = replace(original, candidate_name="Fixture Next")
                    return {"ok": True}

                def dismiss(_overlay):
                    adapter.overlay_open = False
                    return True

                tick = 0.0

                def sleep(seconds):
                    nonlocal tick
                    tick += seconds

                boss = SimpleNamespace(
                    extract_resume_overlay=inspect,
                    dispatch_action_once=Mock(side_effect=invoke),
                    dismiss_resume_overlay_fallback=Mock(side_effect=dismiss),
                )
                loop = object.__new__(egl.ElectronGreetingLoop)
                loop.boss = boss
                loop.config = SimpleNamespace(close_overlay_timeout_s=0.1, poll_interval_s=0.05)
                loop._pre_action_gate = lambda: None
                loop._monotonic = lambda: tick
                loop._sleep = sleep

                self.assertEqual(loop._close_resume_overlay(original), not changes_candidate)
                boss.dispatch_action_once.assert_called_once_with(original.close_button)
                if changes_candidate:
                    boss.dismiss_resume_overlay_fallback.assert_not_called()
                else:
                    boss.dismiss_resume_overlay_fallback.assert_called_once_with(original)


# ==============================================================================
# 3. Bug 3 & Req 4: Auto-Reply Closed Loop (Standalone + Combined Interleaving)
# ==============================================================================


class _FakeChatAndGreetingBoss:
    """Offline mock BOSS adapter supporting both chat dialog interactions and recommend greeting."""

    def __init__(self) -> None:
        self.active_module = "recommend"
        self.unread_badge = 1
        self.conversations = [
            {
                "conversation_id": "chat-zhang-1",
                "candidate_name": "张明",
                "job_title": "装配检验员",
                "snippet": "请问包吃住吗？",
                "time_text": "21:05",
                "unread_count": 1,
                "is_unread": True,
                "is_selected": False,
                "row_element": "row_0",
            }
        ]
        self.current_dialog = {
            "ok": True,
            "conversation_id": "chat-zhang-1",
            "candidate_name": "张明",
            "candidate_gender": "",
            "job_title": "装配检验员",
            "closed": False,
            "draft": "",
            "messages": [
                {"id": "m1", "role": "recruiter", "text": "您好，这边正在招聘装配检验员", "kind": "text"},
                {"id": "m2", "role": "candidate", "text": "请问包吃住吗？月休几天？", "kind": "text"},
            ],
            "editor_found": True,
            "send_button_found": True,
        }
        self.sent_batches: list[list[str]] = []
        self.ensure_recommend_calls = 0
        self.open_overlay: be.ResumeOverlay | None = None
        self._greet_btn = type("Btn", (), {"CurrentName": "打招呼"})()

    def current_display_info(self) -> tuple[str, str]:
        return "primary", "主屏"

    def detect_state(self, **_kwargs):
        return {
            "state": "workbench_ready",
            "active_module": self.active_module,
            "window": {"hwnd": 0x1001, "is_visible": True, "is_iconic": False},
            "documents": [{"url": f"https://www.zhipin.com/web/frame/{self.active_module}"}],
        }

    def read_unread_chat_badge(self, **_kwargs) -> int:
        return self.unread_badge

    def ensure_chat_page(self, **_kwargs):
        prev = self.active_module
        self.active_module = "chat"
        return {"ok": True, "navigated": prev != "chat", "previous_module": prev, "active_module": "chat"}

    def scan_chat_conversations(self, **_kwargs):
        return list(self.conversations)

    def open_chat_conversation(self, item: dict[str, Any], **_kwargs):
        item["is_selected"] = True
        item["is_unread"] = False
        item["unread_count"] = 0
        self.unread_badge = 0
        return dict(self.current_dialog)

    def read_current_chat_dialog(self, **_kwargs):
        return dict(self.current_dialog)

    def send_chat_reply_segments(self, segments: list[str], **_kwargs):
        self.sent_batches.append(list(segments))
        for idx, seg in enumerate(segments):
            self.current_dialog["messages"].append({"id": f"sent_{idx}", "role": "recruiter", "text": seg, "kind": "text"})
        return {"ok": True, "sent_segments": list(segments)}

    # --- Greeting loop hooks ---
    def ensure_recommend_page(self, **_kwargs):
        prev = self.active_module
        self.active_module = "recommend"
        self.ensure_recommend_calls += 1
        return {"ok": True, "navigated": prev != "recommend", "active_module": "recommend", "header_found": True, "cards_count": 1}

    def ensure_recommend_job(self, **_kwargs):
        return {"ok": True, "switched": False}

    def extract_recommend_cards(self):
        return [
            be.RecommendCard(
                row_index=0,
                card_index=0,
                element="card_0",
                action_button=self._greet_btn,
                action_name=self._greet_btn.CurrentName,
                greeted=(self._greet_btn.CurrentName != "打招呼"),
                is_offscreen=False,
                bounds={"x": 200, "y": 180, "width": 900, "height": 140},
                texts=["赵女士", "3年电子装配质检经验", "合成装配工厂"],
                open_target="open_0",
            )
        ]

    def dispatch_action(self, target):
        if target == "open_0":
            self.open_overlay = be.ResumeOverlay(
                dialog_element="dlg",
                dialog_automation_id="boss-dynamic-dialog-1",
                dialog_bounds={"x": 180, "y": 80, "width": 1200, "height": 860},
                resume_canvas_bounds={"x": 200, "y": 120, "width": 800, "height": 760},
                greeting_button=self._greet_btn,
                greeting_button_name=self._greet_btn.CurrentName,
                greeted=(self._greet_btn.CurrentName != "打招呼"),
                close_button="close_btn",
                candidate_name="赵女士",
                header_texts=["赵女士", "装配工"],
                body_anchors=["合成装配工厂"],
                resume_anchor_id="fixture:card",
            )
            return {"ok": True}
        if target == "close_btn":
            self.open_overlay = None
            return {"ok": True}
        if target is self._greet_btn:
            self._greet_btn.CurrentName = "继续沟通"
            return {"ok": True}
        if target == "next_btn" and self.open_overlay is not None:
            # Advance to 2nd candidate on `下一位`
            self._greet_btn = type("Btn", (), {"CurrentName": "打招呼"})()
            self.open_overlay = be.ResumeOverlay(
                dialog_element="dlg",
                dialog_automation_id="boss-dynamic-dialog-2",
                dialog_bounds={"x": 180, "y": 80, "width": 1200, "height": 860},
                resume_canvas_bounds={"x": 200, "y": 120, "width": 800, "height": 760},
                greeting_button=self._greet_btn,
                greeting_button_name="打招呼",
                greeted=False,
                close_button="close_btn",
                next_button=None,
                candidate_name="孙先生",
                header_texts=["孙先生", "质检员"],
                body_anchors=["合成质检工厂"],
                resume_anchor_id="fixture:next",
            )
            return {"ok": True}
        return {"ok": True}

    def dismiss_resume_overlay_fallback(self, _overlay=None):
        self.open_overlay = None
        return {"ok": True}

    def extract_resume_overlay(self):
        return self.open_overlay

    def capture_region_frame(self, _bounds, flags=2):
        return {"ok": True, "bgra": _make_nonflat_bgra(24, 24), "width": 24, "height": 24}

    def scroll_recommend_list(self, **_kwargs):
        return {"ok": False}

    def scroll_into_view(self, _element):
        return False


class _FakePlatformForReply:
    def __init__(self, *, has_answer: bool = True) -> None:
        self.is_authenticated = True
        self.offline_mode = False
        self.is_guest = False
        self.user = {"username": "demo_recruiter", "role": "recruiter"}
        self.base_url = "http://127.0.0.1:18999/platform"
        self.access_token = ""
        self.has_answer = has_answer
        self.kb_queries: list[dict[str, Any]] = []
        self.unanswered_reports: list[dict[str, Any]] = []
        self.chat_ingests: list[dict[str, Any]] = []
        self.active_mapping = {
            "company_id": 10,
            "company_name": "示例制造有限公司",
            "job_id": 223,
            "job_title": "装配检验员",
            "boss_published_title": "装配检验员",
            "reply_enabled": True,
        }
        self.active_wordbook = None

    def can_use_cloud_rag(self) -> bool:
        return True

    def can_use_cloud_ai(self) -> bool:
        return True

    def daily_mappings_list(self) -> list[dict[str, Any]]:
        return [dict(self.active_mapping)]

    def query_knowledge(self, question: str, **kwargs) -> dict[str, Any]:
        entry = dict(kwargs)
        entry["question"] = question
        self.kb_queries.append(entry)
        if self.has_answer:
            return {
                "ok": True,
                "has_answer": True,
                "reply": "您好，咱们岗位提供免费食宿，月休4天。",
                "replies": ["您好，咱们岗位提供免费食宿，月休4天。"],
                "answer": "您好，咱们岗位提供免费食宿，月休4天。",
                "segments": ["您好，咱们岗位提供免费食宿，月休4天。"],
                "needs_verification": False,
                "sources": [{"track": "job_core", "visibility": "external", "title": "岗位待遇"}],
            }
        return {
            "ok": True,
            "has_answer": False,
            "reply": "",
            "answer": "",
            "needs_verification": True,
            "fallback_reply": "这个问题我帮您跟主管确认一下，核实后第一时间回复您。",
            "sources": [],
        }

    def report_unanswered_question(self, question: str, **kwargs) -> dict[str, Any]:
        entry = dict(kwargs)
        entry["question"] = question
        self.unanswered_reports.append(entry)
        return {"ok": True}

    def ingest_chat(self, candidate_name: str, messages: list[dict[str, Any]], **kwargs) -> dict[str, Any]:
        entry = dict(kwargs)
        entry["candidate_name"] = candidate_name
        entry["messages"] = messages
        self.chat_ingests.append(entry)
        return {"ok": True}

    def submit_error_report(self, _payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "id": 1}


class TestBeta5AutoReplyClosedLoopAndForceControls(unittest.TestCase):
    def test_boss_adapter_chat_uia_unread_dialog_and_send_primitives(self):
        walker = _MockWalker()
        bubbles: list[_MockUiaNode] = [
            _MockUiaNode(be.CT_TEXT, name="请问几点上班？", bounds={"x": 520, "y": 260, "width": 220, "height": 34}),
        ]
        editor_node = _MockUiaNode(
            be.CT_EDIT,
            class_name="boss-chat-editor-input",
            value="",
            bounds={"x": 500, "y": 680, "width": 620, "height": 90},
        )

        msg_list = _MockUiaNode(
            be.CT_LIST,
            class_name="chat-message-list",
            bounds={"x": 490, "y": 130, "width": 680, "height": 520},
            children=bubbles,
        )

        def _on_send():
            txt = editor_node._value
            if txt:
                msg_list._children.append(
                    _MockUiaNode(be.CT_TEXT, name=txt, bounds={"x": 960, "y": 320, "width": 240, "height": 34})
                )
                editor_node._value = ""
                walker.link(doc)

        send_btn = _MockUiaNode(
            be.CT_BUTTON,
            name="发送",
            bounds={"x": 1040, "y": 780, "width": 76, "height": 32},
            on_invoke=_on_send,
        )
        nav_chat = _MockUiaNode(
            be.CT_HYPERLINK,
            name="消息 3",
            value="https://www.zhipin.com/web/client/index",
            bounds={"x": 12, "y": 140, "width": 56, "height": 56},
        )
        conv_row = _MockUiaNode(
            be.CT_LIST_ITEM,
            class_name="geek-item selected",
            bounds={"x": 90, "y": 160, "width": 280, "height": 74},
            children=[
                _MockUiaNode(be.CT_TEXT, name="2", bounds={"x": 102, "y": 166, "width": 18, "height": 18}),
                _MockUiaNode(be.CT_TEXT, name="刘先生", bounds={"x": 150, "y": 168, "width": 90, "height": 24}),
                _MockUiaNode(be.CT_TEXT, name="21:06", bounds={"x": 310, "y": 168, "width": 46, "height": 20}),
                _MockUiaNode(be.CT_TEXT, name="装配检验员", bounds={"x": 150, "y": 194, "width": 120, "height": 20}),
                _MockUiaNode(be.CT_TEXT, name="请问几点上班？", bounds={"x": 150, "y": 214, "width": 180, "height": 20}),
            ],
        )
        chat_area = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 480, "y": 60, "width": 700, "height": 780},
            children=[
                _MockUiaNode(be.CT_TEXT, name="刘先生", bounds={"x": 510, "y": 78, "width": 90, "height": 28}),
                _MockUiaNode(be.CT_TEXT, name="沟通职位：装配检验员", bounds={"x": 620, "y": 80, "width": 200, "height": 24}),
                msg_list,
                editor_node,
                send_btn,
            ],
        )
        doc = walker.link(
            _MockUiaNode(
                be.CT_DOCUMENT,
                value="https://www.zhipin.com/web/client/index",
                bounds={"x": 0, "y": 0, "width": 1280, "height": 860},
                children=[
                    nav_chat,
                    _MockUiaNode(be.CT_LIST, bounds={"x": 80, "y": 120, "width": 320, "height": 700}, children=[conv_row]),
                    chat_area,
                ],
            )
        )

        class _ChatBackend:
            def get_raw_view_walker(self):
                return walker

            def element_from_hwnd(self, _hwnd: int):
                return doc

        adapter = be.BossElectronAdapter(backend=_ChatBackend())
        adapter.bound_window = be.WindowInfo(
            hwnd=0x5001, pid=1, title="BOSS直聘", class_name="Chrome_WidgetWin_1", width=1280, height=860, rect=(0, 0, 1280, 860), is_visible=True, is_iconic=False
        )
        doc_info = be.DocumentInfo(
            element=doc, runtime_id=(1, 1), url="https://www.zhipin.com/web/client/index", source_hwnd=0x5001
        )
        adapter.bound_documents = [doc_info]
        adapter.bound_layers = be.DocumentLayers(
            client_host=doc_info, active_module="chat"
        )
        adapter.discover_documents = lambda timeout_s=0.4: adapter.bound_layers  # type: ignore[assignment]
        adapter.detect_state = lambda ax_timeout_s=0.4: {"state": "workbench_ready", "active_module": "chat"}  # type: ignore[assignment]

        self.assertEqual(adapter.read_unread_chat_badge(refresh_state=False), 3)
        convs = adapter.scan_chat_conversations(recover_unread_tab=False)
        self.assertEqual(len(convs), 1)
        self.assertTrue(convs[0]["is_unread"])
        self.assertEqual(convs[0]["candidate_name"], "刘先生")

        dlg = adapter.read_current_chat_dialog()
        self.assertTrue(dlg["ok"])
        self.assertEqual(dlg["candidate_name"], "刘先生")
        self.assertEqual(dlg["job_title"], "装配检验员")
        self.assertEqual(dlg["messages"][-1]["role"], "candidate")
        self.assertEqual(dlg["messages"][-1]["text"], "请问几点上班？")

        sent = adapter.send_chat_reply_segments(["早八晚五，周末轮休。"], expected_candidate_name="刘先生")
        self.assertTrue(sent["ok"], f"Expected verified zero-focus send, got: {sent}")
        dlg_after = adapter.read_current_chat_dialog()
        self.assertEqual(dlg_after["messages"][-1]["role"], "recruiter")
        self.assertEqual(dlg_after["messages"][-1]["text"], "早八晚五，周末轮休。")

    def test_auto_reply_unread_round_public_kb_dedup_and_fallback_unanswered_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            boss = _FakeChatAndGreetingBoss()
            platform = _FakePlatformForReply(has_answer=True)
            provider = _make_test_provider(tmp_path)
            monitor = am.AnomalyMonitor(boss_adapter=boss, db_path=tmp_path / "ledger.sqlite3")
            logs: list[str] = []

            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=platform,
                config_provider=provider,
                reply_db_path=tmp_path / "reply.sqlite3",
                reply_prefs_root=tmp_path,
                on_log=lambda _lvl, msg: logs.append(msg),
                sleep_fn=lambda _s: None,
            )
            r1 = ctrl.process_unread_round(trigger="test_poll")
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["replied_count"], 1)
            self.assertEqual(len(boss.sent_batches), 1)
            self.assertIn("免费食宿", boss.sent_batches[0][0])
            # Verify public-track lock on PlatformClient.query_knowledge
            self.assertEqual(platform.kb_queries[0]["channel"], "external")
            self.assertFalse(platform.kb_queries[0]["include_internal"])
            self.assertEqual(platform.kb_queries[0]["job_id"], 223)
            self.assertEqual([turn["role"] for turn in platform.kb_queries[0]["conversation"]], ["hr", "candidate"])

            # Second scan on the exact same candidate turn must NOT duplicate-reply
            boss.conversations[0]["is_unread"] = True
            boss.current_dialog["messages"] = [
                {"id": "m1", "role": "recruiter", "text": "您好，这边正在招聘装配检验员", "kind": "text"},
                {"id": "m2", "role": "candidate", "text": "请问包吃住吗？月休几天？", "kind": "text"},
            ]
            r_dup = ctrl.process_unread_round(trigger="test_poll")
            self.assertEqual(r_dup["replied_count"], 0)
            self.assertEqual(r_dup["outcomes"][0]["reason"], "already_replied_turn")

            # New candidate turn where KB has no answer -> sends verification fallback + reports unanswered question!
            platform.has_answer = False
            boss.conversations[0]["is_unread"] = True
            boss.current_dialog["messages"].append(
                {"id": "m3", "role": "candidate", "text": "夜班津贴具体一天多少钱？", "kind": "text"}
            )
            r_fb = ctrl.process_unread_round(trigger="test_poll")
            self.assertEqual(r_fb["replied_count"], 1)
            self.assertTrue(r_fb["outcomes"][0]["needs_verification"])
            self.assertEqual(len(platform.unanswered_reports), 1)
            self.assertIn("夜班津贴", platform.unanswered_reports[0]["question"])
            self.assertGreaterEqual(len(platform.chat_ingests), 2)

    def test_combined_greeting_loop_interleaves_auto_reply_and_returns_to_recommend(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            md_path = _write_minimal_job_md(tmp_path)
            db_path = tmp_path / "ledger.sqlite3"
            provider = _make_test_provider(tmp_path)
            boss = _FakeChatAndGreetingBoss()
            platform = _FakePlatformForReply(has_answer=True)
            monitor = am.AnomalyMonitor(boss_adapter=boss, db_path=db_path)

            reply_ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=platform,
                config_provider=provider,
                reply_db_path=tmp_path / "reply.sqlite3",
                reply_prefs_root=tmp_path,
                sleep_fn=lambda _s: None,
            )
            loop = egl.ElectronGreetingLoop(
                config=egl.LoopConfig(
                    run_id="run_combined_1",
                    profile_path=md_path,
                    target=1,
                    db_path=db_path,
                    dry_run=False,
                    auto_reply_enabled=True,
                    open_overlay_timeout_s=0.05,
                    close_overlay_timeout_s=0.05,
                    receipt_timeout_s=0.05,
                    poll_interval_s=0.01,
                ),
                boss_adapter=boss,
                anomaly_monitor=monitor,
                config_provider=provider,
                ocr_fn=lambda _bgra, _w, _h: {
                    "ok": True, "text": "赵女士\n个人优势\n3年电子装配与质检经验\n工作经历\n公司: 合成装配工厂\n牛人分析器",
                },
                auto_reply_handler=lambda trig: reply_ctrl.process_unread_round(trigger=trig),
                sleep_fn=lambda _s: None,
            )
            summary = loop.run()
            self.assertEqual(summary.sent, 1)
            self.assertEqual(summary.replied, 1, "Unread chat message must be replied during greeting run")
            self.assertEqual(boss.active_module, "recommend", "Must return to recommend page after interleaved reply")
            self.assertGreaterEqual(boss.ensure_recommend_calls, 1)

    def test_dual_force_start_rpcs_clear_stale_anomalies_and_preserve_captcha_redline(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            md_path = _write_minimal_job_md(tmp_path)
            db_path = tmp_path / "ledger.sqlite3"
            provider = _make_test_provider(tmp_path)
            boss = _FakeChatAndGreetingBoss()
            platform = _FakePlatformForReply(has_answer=True)

            server = sidecar_server.SidecarServer(
                bearer_token="c" * 64,
                boss_adapter=boss,
                provider=provider,
                platform_client=platform,
                db_path=db_path,
                reply_db_path=tmp_path / "reply.sqlite3",
                reply_prefs_root=tmp_path,
                auto_start_monitor=False,
                auto_run_loop=True,
            )

            from unittest.mock import Mock
            server.followup_controller.start = Mock(return_value={})
            # --- A. Force reply current dialog clears stale `window_lost` & replies even to "您好" without unread badge ---
            boss.unread_badge = 0
            boss.conversations[0]["is_unread"] = False
            boss.current_dialog["messages"] = [{"id": "g1", "role": "candidate", "text": "您好", "kind": "text"}]
            server.anomaly_monitor._active_alert = am.build_alert(
                am.AnomalyCode.WINDOW_LOST,
                "stale window_lost",
                detected_at="2026-12-11T13:00:00Z",
            )

            preview_res = server._rpc_reply_force_current_dialog({"preview_only": True})
            self.assertTrue(preview_res["ok"], f"Preview force current dialog failed: {preview_res}")
            self.assertTrue(preview_res["preview_only"])
            self.assertIn("window_lost", preview_res["cleared_anomalies"])
            self.assertEqual(len(boss.sent_batches), 0)

            send_res = server._rpc_reply_force_current_dialog({"preview_only": False})
            self.assertTrue(send_res["ok"], f"Send force current dialog failed: {send_res}")
            self.assertEqual(send_res["action"], "replied")
            self.assertEqual(len(boss.sent_batches), 1)

            # Live CAPTCHA must NEVER be bypassed by `reply.force_current_dialog`!
            orig_detect = boss.detect_state
            boss.detect_state = lambda **_kw: {
                "state": "workbench_ready",
                "active_module": "chat",
                "window": {"hwnd": 0x1001, "is_visible": True, "is_iconic": False},
                "documents": [{"url": "https://www.zhipin.com/web/user/safe/verify"}],
                "security_hits": ["请完成滑块验证"],
            }
            frozen_reply = server._rpc_reply_force_current_dialog({"preview_only": False})
            self.assertFalse(frozen_reply["ok"])
            self.assertEqual(frozen_reply["action"], "frozen")
            self.assertIn("human_verification_required", frozen_reply["reason"])

            # Also verify `run.force_start_from_current_resume` refuses to bypass live CAPTCHA!
            with self.assertRaises(protocol.ProtocolError) as ctx:
                server._rpc_run_force_start_from_current_resume(
                    {"profile": str(md_path), "target_count": 2, "auto_reply_enabled": False}
                )
            self.assertEqual(ctx.exception.code, protocol.ANOMALY_ACTIVE)
            self.assertIn("human_verification_required", ctx.exception.message)

            # --- B. Once human completes verification, `run.force_start_from_current_resume` clears stale latch
            #        and starts DIRECTLY from the currently open resume overlay without resetting to top! ---
            boss.detect_state = orig_detect
            server.anomaly_monitor.acknowledge()
            server.anomaly_monitor._active_alert = am.build_alert(
                am.AnomalyCode.WINDOW_LOST,
                "stale window_lost",
                detected_at="2026-12-11T13:01:00Z",
            )
            boss.ensure_recommend_calls = 0
            first_btn = type("Btn", (), {"CurrentName": "打招呼"})()
            boss.open_overlay = be.ResumeOverlay(
                dialog_element="dlg_cur",
                dialog_automation_id="boss-dynamic-dialog-cur",
                dialog_bounds={"x": 180, "y": 80, "width": 1200, "height": 860},
                resume_canvas_bounds={"x": 200, "y": 120, "width": 800, "height": 760},
                greeting_button=first_btn,
                greeting_button_name="打招呼",
                greeted=False,
                close_button="close_btn",
                next_button="next_btn",
                candidate_name="当前周先生",
                header_texts=["当前周先生", "装配工"],
                body_anchors=["合成当前工厂"],
                resume_anchor_id="fixture:current",
            )
            boss._greet_btn = first_btn

            platform.candidate_name_scope = lambda: "fixture-owner"
            boss.read_bound_native_account_id = lambda: "fixture-boss"
            # Inject deterministic fast OCR into loop builder for this offline test
            orig_build = server._build_greeting_loop

            def _fast_loop_builder(loop_cfg: egl.LoopConfig, *, run_id: str):
                self.assertEqual(loop_cfg.start_mode, "force_current_resume")
                loop_cfg.open_overlay_timeout_s = 0.05
                loop_cfg.close_overlay_timeout_s = 0.05
                loop_cfg.receipt_timeout_s = 0.05
                loop_cfg.poll_interval_s = 0.01
                return egl.ElectronGreetingLoop(
                    config=loop_cfg,
                    boss_adapter=boss,
                    anomaly_monitor=server.anomaly_monitor,
                    config_provider=provider,
                    ocr_fn=lambda _bgra, _w, _h: {
                        "ok": True,
                        "text": f"{boss.open_overlay.candidate_name}\n个人优势\n3年装配与质检经验\n工作经历\n公司: {boss.open_overlay.body_anchors[0]}\n牛人分析器",
                    },
                    on_progress=lambda payload: server._on_loop_progress(run_id, payload),
                    on_health_alert=lambda alert: server._on_loop_health_alert(run_id, alert),
                    on_log=lambda entry: server._on_loop_log(run_id, entry),
                    sleep_fn=lambda _s: None,
                )

            server._build_greeting_loop = _fast_loop_builder  # type: ignore[assignment]
            try:
                started = server._rpc_run_force_start_from_current_resume(
                    {"profile": str(md_path), "target_count": 2, "auto_reply_enabled": False}
                )
                self.assertEqual(started["start_mode"], "force_current_resume")
                self.assertIn("window_lost", started["cleared_anomalies"])
                # Wait briefly for background thread to finish greeting current overlay + `下一位`
                deadline = time.time() + 5.0
                while server.has_active_loop() and time.time() < deadline:
                    time.sleep(0.05)
                self.assertFalse(server.has_active_loop())
            finally:
                server._build_greeting_loop = orig_build  # type: ignore[assignment]
                server.shutdown()

            # `ensure_recommend_page` must NOT have been called because both candidates were greeted straight from
            # the open resume overlay (`当前周先生` -> `下一位` `孙先生`) without resetting back to recommend top!
            self.assertEqual(boss.ensure_recommend_calls, 0)
            recs = server._rpc_run_greeting_records({"scope": "all", "decision": "sent"})
            self.assertEqual(recs["counts"]["sent"], 2)
            aliases = [it["candidate_alias"] for it in recs["items"]]
            self.assertTrue(any("孙" in a for a in aliases), f"Expected 2nd overlay candidate in sent records: {aliases}")


if __name__ == "__main__":
    unittest.main()
