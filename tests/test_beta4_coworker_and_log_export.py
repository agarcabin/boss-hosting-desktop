"""Comprehensive offline tests for 0.0.1-beta.4:
1. Coworker communication UIA sibling-node extraction & timestamp parsing
   (eliminating spurious coworker_time_unreadable while preserving fail-closed guards).
2. Partial cloud wordbook (job_223-style) end-to-end greeting loop decision flow.
3. Strictly sanitized log copy (`logs.copy_text`) & UTF-8 `.log` export (`logs.export`).
4. Greeting records scope filter (`recent` vs `all`).
5. Unified emerald-green white-cloud icon asset contract (ICO 7-res + PNGs + SVG).
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_ROOT = REPO_ROOT / "engine"
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from adapters import boss_electron as be  # noqa: E402
import coworker_progress  # noqa: E402
import electron_greeting_loop as egl  # noqa: E402
import error_reporter  # noqa: E402
from hosting_sidecar.server import SidecarServer  # noqa: E402


class _MockUiaNode:
    def __init__(
        self,
        control_type: int,
        *,
        name: str = "",
        automation_id: str = "",
        value: str = "",
        bounds: dict[str, int] | None = None,
        is_offscreen: bool = False,
        legacy_action: str = "",
        children: list["_MockUiaNode"] | None = None,
        vertically_scrollable: bool | None = None,
        vertical_view_size: float = 100.0,
    ) -> None:
        self.CurrentControlType = control_type
        self.CurrentName = name
        self.CurrentAutomationId = automation_id
        self._value = value
        self._bounds = bounds or {"x": 0, "y": 0, "width": 0, "height": 0}
        self.CurrentIsOffscreen = is_offscreen
        self._legacy_action = legacy_action
        self._children = list(children or [])
        self._vertically_scrollable = vertically_scrollable
        self._vertical_view_size = vertical_view_size

    @property
    def CurrentBoundingRectangle(self):
        b = self._bounds
        return type("Rect", (), {"left": b["x"], "top": b["y"], "right": b["x"] + b["width"], "bottom": b["y"] + b["height"]})()

    def GetCurrentPattern(self, pattern_id: int):
        if pattern_id == 10002 and self._value:
            return type("Val", (), {"CurrentValue": self._value})()
        if pattern_id == 10018 and self._legacy_action:
            return type("Leg", (), {"CurrentDefaultAction": self._legacy_action})()
        if pattern_id == 10004 and self._vertically_scrollable is not None:
            return type(
                "Scroll",
                (),
                {
                    "CurrentVerticallyScrollable": self._vertically_scrollable,
                    "CurrentVerticalViewSize": self._vertical_view_size,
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


def _build_live_style_overlay_dialog(
    *,
    coworker_items: list[list[tuple[str, bool]]] | None = None,
    include_coworker_tab: bool = True,
    extra_sidebar_texts: list[tuple[str, int]] | None = None,
    scrollable: bool | None = None,
    vertical_view_size: float = 100.0,
) -> tuple[_MockUiaNode, _MockWalker]:
    """Build a mock UIA tree mirroring the exact live BOSS Electron overlay structure."""
    walker = _MockWalker()
    right_children: list[_MockUiaNode] = [
        _MockUiaNode(be.CT_TEXT, name="收藏", bounds={"x": 1368, "y": 169, "width": 49, "height": 28}),
        _MockUiaNode(be.CT_TEXT, name="转发", bounds={"x": 1499, "y": 169, "width": 49, "height": 28}),
        _MockUiaNode(be.CT_BUTTON, name="打招呼", bounds={"x": 1326, "y": 236, "width": 525, "height": 75}),
    ]
    if include_coworker_tab:
        right_children.extend(
            [
                _MockUiaNode(be.CT_TEXT, name="协作进度", bounds={"x": 1337, "y": 406, "width": 90, "height": 26}),
                _MockUiaNode(
                    be.CT_TEXT,
                    name="查看你和同事的沟通进度记录",
                    bounds={"x": 1451, "y": 405, "width": 387, "height": 29},
                ),
                _MockUiaNode(be.CT_TEXT, name="同事沟通进度", bounds={"x": 1326, "y": 490, "width": 156, "height": 29}),
                _MockUiaNode(be.CT_TEXT, name="我的沟通进度", bounds={"x": 1517, "y": 490, "width": 156, "height": 29}),
            ]
        )

    if coworker_items is not None:
        list_items: list[_MockUiaNode] = []
        y_cursor = 553
        for item_lines in coworker_items:
            sub_nodes = []
            sub_y = y_cursor
            for txt, offscreen in item_lines:
                sub_nodes.append(
                    _MockUiaNode(
                        be.CT_TEXT,
                        name=txt,
                        bounds={"x": 1415, "y": sub_y, "width": 436, "height": 28},
                        is_offscreen=offscreen,
                    )
                )
                sub_y += 32
            list_items.append(
                _MockUiaNode(
                    be.CT_LIST_ITEM,
                    bounds={"x": 1326, "y": y_cursor, "width": 525, "height": 120},
                    is_offscreen=all(off for _, off in item_lines),
                    children=sub_nodes,
                )
            )
            y_cursor += 135
        right_children.append(
            _MockUiaNode(
                be.CT_LIST,
                bounds={"x": 1326, "y": 524, "width": 525, "height": 299},
                vertically_scrollable=scrollable,
                vertical_view_size=vertical_view_size,
                children=list_items,
            )
        )

    for txt, y_pos in extra_sidebar_texts or []:
        right_children.append(
            _MockUiaNode(be.CT_TEXT, name=txt, bounds={"x": 1350, "y": y_pos, "width": 400, "height": 28})
        )

    resume_img = _MockUiaNode(
        be.CT_IMAGE,
        automation_id="resume",
        bounds={"x": 150, "y": 80, "width": 1100, "height": 1300},
    )
    dialog = _MockUiaNode(
        be.CT_GROUP,
        automation_id="boss-dynamic-dialog-beta4",
        bounds={"x": 123, "y": 56, "width": 1791, "height": 1460},
        children=[
            _MockUiaNode(be.CT_PANE, children=[resume_img]),
            _MockUiaNode(
                be.CT_GROUP,
                bounds={"x": 1300, "y": 56, "width": 600, "height": 1460},
                children=right_children,
            ),
        ],
    )
    root = _MockUiaNode(be.CT_DOCUMENT, children=[dialog])
    walker.link(root)
    return root, walker


class TestBeta4CoworkerExtractionAndParser(unittest.TestCase):
    def setUp(self) -> None:
        self.now_utc = datetime(2026, 12, 11, 12, 15, 0, tzinfo=timezone.utc)  # 20:15 CST

    def test_live_boss_sibling_list_item_nodes_recent_skips_instead_of_unreadable(self):
        """Exact live bug repro: description ('向Ta发起沟通') and timestamp ('2026-12-10 10:58') are separate Text nodes."""
        root, walker = _build_live_style_overlay_dialog(
            coworker_items=[
                [("同事甲 向Ta发起沟通（装配工 5-8K）", False), ("2026-12-10 10:58", False)],
                [("同事乙 向Ta发起沟通（检验员 6-9K）", False), ("2026-12-10 10:24", False)],
            ]
        )
        overlay = be.extract_resume_overlay(root, walker=walker)
        self.assertIsNotNone(overlay)
        assert overlay is not None
        self.assertEqual(len(overlay.coworker_records_raw), 2)
        self.assertIn("2026-12-10 10:58", overlay.coworker_texts)
        self.assertIn("2026-12-10 10:24", overlay.coworker_texts)

        obs = egl.parse_coworker_observation_from_overlay(overlay, now_utc=self.now_utc)
        self.assertEqual(obs["state"], "records")
        self.assertTrue(obs["records_complete"])
        self.assertEqual(len(obs["records"]), 2)

        ev = coworker_progress.evaluate(obs, at=self.now_utc, threshold_days=7)
        self.assertTrue(ev["skip"], f"Expected skip for 1-day-old coworker contact, got: {ev}")
        self.assertEqual(ev["action"], "skip")
        self.assertNotEqual(ev["reason"], "coworker_time_unreadable")

    def test_live_boss_sibling_list_item_nodes_older_than_7_days_continues(self):
        root, walker = _build_live_style_overlay_dialog(
            coworker_items=[
                [("同事丙 向Ta发起沟通（装配检验 5-8K）", False), ("2026-11-28 09:15", False)],
                [("同事丁 向Ta发起沟通（质检 6-8K）", False), ("2026-10-15 16:40", False)],
            ]
        )
        overlay = be.extract_resume_overlay(root, walker=walker)
        assert overlay is not None
        obs = egl.parse_coworker_observation_from_overlay(overlay, now_utc=self.now_utc)
        ev = coworker_progress.evaluate(obs, at=self.now_utc, threshold_days=7)
        self.assertTrue(ev["may_continue"], f"Old sibling coworker contacts should continue: {ev}")
        self.assertFalse(ev["skip"])

    def test_no_coworker_tab_and_empty_hints_continue_without_false_unreadable(self):
        # 1. No coworker tab rendered at all (even if sidebar has analyzer text containing '沟通')
        root_none, walker_none = _build_live_style_overlay_dialog(
            coworker_items=None,
            include_coworker_tab=False,
            extra_sidebar_texts=[
                ("牛人分析器：沟通Boss超过72%的同类牛人", 360),
                ("近30天未沟通过该候选人", 390),
            ],
        )
        ov_none = be.extract_resume_overlay(root_none, walker=walker_none)
        assert ov_none is not None
        obs_none = egl.parse_coworker_observation_from_overlay(ov_none, now_utc=self.now_utc)
        ev_none = coworker_progress.evaluate(obs_none, at=self.now_utc, threshold_days=7)
        self.assertTrue(ev_none["may_continue"], f"No coworker tab should continue: {ev_none}")
        self.assertFalse(ev_none["skip"])

        # 2. Explicit empty hints (including OCR spaced text)
        for empty_txt in ("暂无同事沟通记录", "暂无记录", "还没有同事沟通过", "暂 无 同 事 沟 通 记 录"):
            root_e, walker_e = _build_live_style_overlay_dialog(
                coworker_items=None,
                include_coworker_tab=True,
                extra_sidebar_texts=[(empty_txt, 560)],
            )
            ov_e = be.extract_resume_overlay(root_e, walker=walker_e)
            assert ov_e is not None
            obs_e = egl.parse_coworker_observation_from_overlay(ov_e, now_utc=self.now_utc)
            ev_e = coworker_progress.evaluate(obs_e, at=self.now_utc, threshold_days=7)
            self.assertTrue(ev_e["may_continue"], f"Empty hint {empty_txt!r} should continue: {ev_e}")
            self.assertEqual(obs_e["state"], "empty")

    def test_all_boss_and_winrt_ocr_time_formats(self):
        recent_cases = [
            "刚刚",
            "5分钟前",
            "1 5 分 钟 前",
            "3小时前",
            "今天 09:15",
            "昨天 18:30",
            "昨 天 1 4 : 2 0",
            "前天",
            "3天前",
            "3 天 前",
            "1周前",
            "2026-12-10 10:58",
            "2 0 2 6 - 1 2 - 1 0 1 0 : 5 8",
            "2026.12.09",
            "2026/12/08 11:20",
            "2026年12月07日",
            "12-09 14:00",
            "12月10日",
            "1 2 月 1 0 日",
            "刚 刚",
        ]
        for ts_text in recent_cases:
            stamps = coworker_progress.extract_greeting_timestamps(ts_text, reference_time=self.now_utc)
            self.assertTrue(stamps, f"Failed to parse recent timestamp: {ts_text!r}")
            obs = {
                "state": "records",
                "first_greeting_at": coworker_progress.format_cn_timestamp(stamps[0]),
                "evidence": "test",
                "lookup_completed": True,
                "records": [{"greeting_at": coworker_progress.format_cn_timestamp(stamps[0])}],
                "records_complete": True,
            }
            ev = coworker_progress.evaluate(obs, at=self.now_utc, threshold_days=7)
            self.assertTrue(ev["skip"], f"Expected recent skip for {ts_text!r} -> {stamps} -> {ev}")

        old_cases = [
            "10天前",
            "2周前",
            "1个月前",
            "2 个 月 前",
            "2026-11-20 10:58",
            "2 0 2 6 - 1 1 - 1 5",
            "2026.11.15",
            "2026/11/10",
            "2026年11月05日",
            "11-15",
            "11月15日",
        ]
        for ts_text in old_cases:
            stamps = coworker_progress.extract_greeting_timestamps(ts_text, reference_time=self.now_utc)
            self.assertTrue(stamps, f"Failed to parse old timestamp: {ts_text!r}")
            obs = {
                "state": "records",
                "first_greeting_at": coworker_progress.format_cn_timestamp(stamps[0]),
                "evidence": "test",
                "lookup_completed": True,
                "records": [{"greeting_at": coworker_progress.format_cn_timestamp(stamps[0])}],
                "records_complete": True,
            }
            ev = coworker_progress.evaluate(obs, at=self.now_utc, threshold_days=7)
            self.assertTrue(ev["may_continue"], f"Expected old continue for {ts_text!r} -> {stamps} -> {ev}")
            self.assertFalse(ev["skip"])

    def test_salary_and_experience_ranges_are_not_misread_as_dates(self):
        for non_date in ("装配工 5-8K", "薪资 10-12万", "3-5年经验", "牛人分析器 沟通Boss超过85%的同类牛人"):
            stamps = coworker_progress.extract_greeting_timestamps(non_date, reference_time=self.now_utc)
            self.assertEqual(stamps, [], f"Non-date text should yield no timestamps: {non_date!r}")

    def test_genuinely_unreadable_record_still_fails_closed_to_review(self):
        root, walker = _build_live_style_overlay_dialog(
            coworker_items=[[("同事甲 向Ta发起沟通（装配工）", False), ("时间加载失败", False)]]
        )
        ov = be.extract_resume_overlay(root, walker=walker)
        assert ov is not None
        obs = egl.parse_coworker_observation_from_overlay(ov, now_utc=self.now_utc)
        ev = coworker_progress.evaluate(obs, at=self.now_utc, threshold_days=7)
        self.assertFalse(ev["may_continue"])
        self.assertFalse(ev["skip"])
        self.assertEqual(ev["reason"], "coworker_time_unreadable")

    def test_flat_legacy_coworker_texts_pair_adjacent_nodes(self):
        ov = be.ResumeOverlay(
            dialog_element="dlg",
            dialog_automation_id="boss-dynamic-dialog-flat",
            dialog_bounds={"x": 0, "y": 0, "width": 1200, "height": 900},
            resume_canvas_bounds={"x": 0, "y": 0, "width": 800, "height": 800},
            greeting_button=object(),
            greeting_button_name="打招呼",
            coworker_tab=object(),
            coworker_tab_name="同事沟通进度",
            coworker_texts=["同事沟通进度", "我的沟通进度", "同事甲 向Ta发起沟通（装配工 5-8K）", "2026-11-20 10:58"],
            sidebar_texts=["同事沟通进度", "我的沟通进度", "同事甲 向Ta发起沟通（装配工 5-8K）", "2026-11-20 10:58"],
        )
        obs = egl.parse_coworker_observation_from_overlay(ov, now_utc=self.now_utc)
        ev = coworker_progress.evaluate(obs, at=self.now_utc, threshold_days=7)
        self.assertTrue(ev["may_continue"], f"Adjacent flat sibling nodes should pair cleanly: {ev}")
        self.assertTrue(obs["records_complete"])

    def test_partial_cloud_wordbook_job223_flows_cleanly_after_coworker_pass(self):
        """When cloud wordbook has empty keyword lists (like job_223), rule scoring proceeds without stalling."""
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "job_223.md"
            md_path.write_text(
                "\n".join(
                    [
                        "# 装配+检验复合岗位",
                        "## 一、列表卡片",
                        "### 1. 初筛词库",
                        "### 2. 否决词库",
                        "## 二、电子简历",
                        "### 1. 初筛词库",
                        "### 2. 减分词库",
                        "### 3. 误判复诊",
                        "关",
                        "## 三、其他配置",
                        "- 单简历查看时间（为期望平均值）：8 秒",
                        "- 查看十人后休息：35 秒",
                        "- 同事几天以上可打招呼（填 0 为不判断同事）：7 天",
                        "- 三句招呼（关闭为单句）：关",
                        "- AI优缺点判断：关",
                        "- 减分至合格线后AI整体复盘：开",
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
            import hr_job

            rules = hr_job.snapshot(md_path)
            # Candidate without analyzer -> eligible (would_greet)
            r1 = hr_job.assessment(
                rules,
                {"keyword_text": "3年电子厂装配与质检经验", "read_complete": True, "card": {"readable_text": "候选人"}},
            )
            self.assertTrue(r1["eligible"])
            self.assertEqual(r1["trigger"], "hr_job")

            # Candidate with communication_boss 30% < 50% -> cleanly skipped
            r2 = hr_job.assessment(
                rules,
                {
                    "keyword_text": "BOSS牛人分析器 沟通Boss超过30%的同类牛人 3年装配经验",
                    "read_complete": True,
                    "card": {"readable_text": "候选人"},
                },
            )
            self.assertFalse(r2["eligible"])
            self.assertEqual(r2["trigger"], "communication_boss_mismatch")


class TestBeta4LogCopyExportAndGreetingScope(unittest.TestCase):
    def test_sidecar_logs_copy_text_and_export_strictly_redacted(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            server = SidecarServer(bearer_token="a" * 64, auto_start_monitor=False)
            fake_sk = "sk-" + "beta4testsecretkey123456"
            fake_rag = "rag_" + "beta4ragkey1234567890"
            fake_phone = "138" + "00138000"
            fake_email = "candidate@" + "example.com"
            server.log(
                "info",
                "greeting",
                f"Authorization: Bearer tok_secret_987654 api_key={fake_sk} rag={fake_rag} phone={fake_phone} email={fake_email} ip=198.51.100.42",
            )
            server.log("warning", "updater", "password=MySuperSecret999 check completed")

            copied = server._rpc_logs_copy_text({"limit": 100})
            self.assertTrue(copied["ok"])
            self.assertTrue(copied["sanitized"])
            self.assertGreaterEqual(copied["count"], 2)
            txt = copied["text"]
            self.assertIn("[greeting]", txt)
            self.assertIn("[updater] [WARNING]", txt)
            for leaked in ("tok_secret_987654", fake_sk, fake_rag, fake_phone, fake_email, "198.51.100.42", "MySuperSecret999"):
                self.assertNotIn(leaked, txt, f"Secret/PII leaked in logs.copy_text: {leaked}")

            out_file = tmp_path / "boss-hosting-log-test.log"
            exported = server._rpc_logs_export({"output_path": str(out_file), "limit": 100})
            self.assertTrue(exported["ok"])
            self.assertTrue(exported["sanitized"])
            self.assertEqual(Path(exported["output_path"]), out_file.resolve())
            self.assertTrue(out_file.is_file())
            content = out_file.read_text(encoding="utf-8")
            self.assertIn("Boss Hosting Desktop 运行日志", content)
            self.assertIn("[greeting]", content)
            for leaked in ("tok_secret_987654", fake_sk, fake_rag, fake_phone, fake_email, "198.51.100.42", "MySuperSecret999"):
                self.assertNotIn(leaked, content, f"Secret/PII leaked in logs.export: {leaked}")

    def test_greeting_records_scope_recent_vs_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ledger.sqlite3"
            server = SidecarServer(bearer_token="b" * 64, auto_start_monitor=False, db_path=db_path)
            from chat_archive import chat_archive_keys
            server.platform_client.candidate_name_scope = lambda: "fixture-owner"
            server._observe_native_record_account = lambda: "fixture-boss"
            account_key = chat_archive_keys("fixture-owner", "", "")[0]
            now_cn = datetime.now(timezone(timedelta(hours=8)))
            today_iso = now_cn.astimezone(timezone.utc).isoformat()
            old_iso = (now_cn - timedelta(days=3)).astimezone(timezone.utc).isoformat()

            with contextlib.closing(server._open_ledger()) as db:
                db.execute(
                    "INSERT INTO run_audit(run_id, at, event, detail) VALUES (?, ?, ?, ?)",
                    ("run_old", old_iso, "candidate_review", "coworker_time_unreadable"),
                )
                db.execute(
                    "INSERT INTO run_audit(run_id, at, event, detail) VALUES (?, ?, ?, ?)",
                    ("run_today", today_iso, "candidate_sent", "hr_job_eligible"),
                )
                db.commit()

            # Imported audit rows alone have no verified desktop run.
            self.assertEqual(server._rpc_run_greeting_records({"scope": "recent"})["items"], [])
            with contextlib.closing(server._open_ledger()) as db:
                for run_id, started in (("run_old", old_iso), ("run_today", today_iso), ("empty_run", today_iso)):
                    db.execute(
                        """INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, min_score, max_views, admission_build_id)
                           VALUES (?, ?, '', 1, '', '', 0, 1, (SELECT build_id FROM installation_admission WHERE id=1))""",
                        (run_id, started),
                    )
                db.execute(
                    "INSERT INTO run_audit(run_id, at, event, detail) VALUES (?, ?, ?, ?)",
                    ("run_today", old_iso, "candidate_review", "before_midnight"),
                )
                db.execute(
                    "INSERT INTO greeting_record_owners SELECT run_id, 'audit:' || id, ? FROM run_audit",
                    (account_key,),
                )
                db.execute("INSERT INTO greeting_record_owners VALUES ('empty_run', '', ?)", (account_key,))
                db.commit()

            self.assertEqual(server._rpc_run_greeting_records({"scope": "recent"})["items"], [])
            server._active_run_id = "run_today"
            recent = server._rpc_run_greeting_records({"scope": "recent", "decision": "all", "limit": 1})
            self.assertEqual(len(recent["items"]), 1)
            self.assertEqual(recent["items"][0]["run_id"], "run_today")
            self.assertEqual(recent["counts"]["all"], 2)
            self.assertEqual(recent["counts"]["sent"], 1)
            today = server._rpc_run_greeting_records({"scope": "today"})
            self.assertEqual(today["counts"]["all"], 1)
            all_res = server._rpc_run_greeting_records({"scope": "all", "offset": 1, "limit": 1})
            self.assertEqual(len(all_res["items"]), 1)
            self.assertEqual(all_res["counts"]["all"], 3)
            self.assertEqual(all_res["total_history"], 3)

    def test_recent_names_require_same_account_and_unambiguous_resume(self):
        from types import SimpleNamespace
        from hashlib import sha256
        from candidate_names import CandidateNames
        from secrets_dpapi import InMemoryMockCipher
        with tempfile.TemporaryDirectory() as tmp:
            server = SidecarServer(
                bearer_token="b" * 64, auto_start_monitor=False,
                db_path=Path(tmp) / "ledger.sqlite3",
            )
            names = CandidateNames(Path(tmp) / "names.sqlite3", InMemoryMockCipher())
            server.platform_client = SimpleNamespace(candidate_names=names, candidate_name_scope=lambda: "synthetic-account")
            from chat_archive import chat_archive_keys
            server._observe_native_record_account = lambda: "boss-a"
            digest = sha256(b"run-a\x00synthetic-candidate").hexdigest()
            item = f"run-a:{digest[:12]}"
            with contextlib.closing(server._open_ledger()) as db:
                db.execute("""CREATE TABLE assessments(run_id, candidate_hash, candidate_name, updated_at,
                    electronic_score, overall_score, decision, pros, cons, electronic_evidence)""")
                db.execute("INSERT INTO assessments VALUES ('run-a', ?, '', '', 1, 1, 'sent', '', '', '')", (digest,))
                db.execute("INSERT INTO greeting_record_owners VALUES ('run-a', ?, ?)",
                           (digest, chat_archive_keys("synthetic-account", "", "")[0]))
            server._observe_greeting_name("synthetic-account", "run-b", "synthetic-candidate", "合成甲", "boss-a", "geek-fixture-1")
            self.assertEqual(server._rpc_run_recent_outcome_names({"ids": [item]}), {})
            server._observe_greeting_name("synthetic-account", "run-a", "synthetic-candidate", "", "boss-a", "geek-fixture-1")
            self.assertEqual(server._rpc_run_recent_outcome_names({"ids": [item]}), {item: "合成甲"})
            server.platform_client.candidate_name_scope = lambda: "other-account"
            self.assertEqual(server._rpc_run_recent_outcome_names({"ids": [item]}), {})
            server.platform_client.candidate_name_scope = lambda: "synthetic-account"
            # Switching BOSS native account does not hide platform-owned greeting names.
            server._observe_native_record_account = lambda: "boss-b"
            self.assertEqual(server._rpc_run_recent_outcome_names({"ids": [item]}), {item: "合成甲"})

    def test_unified_emerald_cloud_icon_assets_contract(self):
        icons_dir = REPO_ROOT / "apps" / "desktop" / "src-tauri" / "icons"
        ico_path = icons_dir / "icon.ico"
        self.assertTrue(ico_path.is_file())
        raw = ico_path.read_bytes()
        reserved, kind, count = struct.unpack_from("<HHH", raw, 0)
        self.assertEqual((reserved, kind), (0, 1))
        self.assertGreaterEqual(count, 7)
        dims = set()
        for i in range(count):
            bw, bh = struct.unpack_from("<BB", raw, 6 + i * 16)
            dims.add((256 if bw == 0 else bw, 256 if bh == 0 else bh))
        for expected_dim in ((16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)):
            self.assertIn(expected_dim, dims, f"Missing {expected_dim} frame in icon.ico")

        for png_name in ("32x32.png", "128x128.png", "128x128@2x.png", "icon.png"):
            p = icons_dir / png_name
            self.assertTrue(p.is_file(), f"Missing icon asset {png_name}")
            self.assertTrue(p.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

        svg_path = REPO_ROOT / "apps" / "desktop" / "public" / "brand-cloud.svg"
        self.assertTrue(svg_path.is_file())
        svg_text = svg_path.read_text(encoding="utf-8")
        self.assertIn("#54BCB7", svg_text)
        self.assertIn("#FFFFFF", svg_text)


if __name__ == "__main__":
    unittest.main()
