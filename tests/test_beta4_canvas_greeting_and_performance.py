"""Regression tests for 0.3.1-beta.4: canvas greeting pipeline, slow scroll reacquire, and real BOSS performance."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
for p in (str(ENGINE_DIR), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from adapters import boss_electron as be
import electron_greeting_loop as egl
from hosting_sidecar.server import SidecarServer
import resume_acquisition as ra
import resume_parser as rp
from test_beta3_overlay_nav_and_platform_records import _make_nested_canvas_dialog
from test_boss_electron_adapter import _FakeBackend, _MockRawViewWalker, _MockUiaNode


def _write_test_job_md(tmp_dir: Path) -> Path:
    md = tmp_dir / "sample_job.md"
    md.write_text(
        "\n".join([
            "# 合成装配普工",
            "",
            "## 一、列表卡片",
            "### 1. 初筛词库",
            "普工、操作工、装配",
            "### 2. 否决词库",
            "厨师、经理",
            "",
            "## 二、电子简历",
            "### 1. 初筛词库",
            "普工、操作工、装配、质检",
            "### 2. 减分词库",
            "服务员、厨师",
            "### 3. 误判复诊",
            "关",
            "",
            "## 三、其他配置",
            "单简历查看时间（为期望平均值）：0 秒",
            "查看十人后休息：0 秒",
            "同事几天以上可打招呼：4 天",
            "三句招呼（关闭为单句）：关",
            "AI优缺点判断：关",
            "减分至合格线后AI整体复盘：关",
            "过及格线就进行AI整体复盘：关",
            "偏好地点筛选：关",
        ]),
        encoding="utf-8",
    )
    return md


class Beta4CanvasGreetingRegressionTests(unittest.TestCase):
    def test_canvas_only_evaluate_open_overlay_produces_greet_and_closes_on_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = _write_test_job_md(root)
            walker = _MockRawViewWalker()
            rec_doc, _, close_group, _ = _make_nested_canvas_dialog()
            adapter = be.BossElectronAdapter(backend=_FakeBackend())
            ov = adapter.extract_resume_overlay(rec_doc, walker=walker)
            assert ov is not None

            card = be.RecommendCard(
                0, 0, object(), object(), "打招呼", False, False, {"x": 100, "y": 200, "width": 800, "height": 220},
                ["样例甲", "最近活跃", "35岁", "大专", "操作工", "合成样本工厂"],
            )

            # Real canvas OCR: left TOC label at top, real BOSS privacy footer at bottom
            ocr_good = "\n".join([
                "期望职位",
                "工作经历",
                "牛人分析器",
                "样例甲",
                "刚刚活跃",
                "35岁 | 8年 | 大专 | 离职-随时到岗",
                "熟悉产线装配和操作工岗位，做过品质质检。",
                "工作经历",
                "合成样本工厂 2020.03-2025.06",
                "装配操作工",
                "教育经历",
                "资格证书",
                "为妥善保护牛人在 BOSS 直聘平台提交、发布、展示的简历（包括但不限于在线简历、附件简历）",
            ])

            closed_calls = []

            def fake_extract():
                return None if closed_calls else ov

            boss = Mock(spec=[
                "detect_state", "extract_resume_overlay", "capture_region_frame",
                "is_on_secondary_display", "read_resume_accessibility", "resume_scroll_pattern",
                "dispatch_action", "dispatch_action_once", "read_bound_native_account_id",
            ])
            boss.extract_resume_overlay.side_effect = fake_extract
            boss.capture_region_frame.return_value = {"ok": True, "bgra": b"\x20" * 64, "width": 4, "height": 4}
            boss.is_on_secondary_display.return_value = False
            boss.read_resume_accessibility.return_value = []
            boss.resume_scroll_pattern.return_value = None
            boss.read_bound_native_account_id.return_value = ""
            boss.dispatch_action_once.side_effect = lambda target: closed_calls.append(target) or {"ok": True}
            boss.dispatch_action.side_effect = lambda target: closed_calls.append(target) or {"ok": True}

            cfg = egl.LoopConfig(
                profile_path=profile,
                target=5,
                dry_run=True,
                db_path=root / "ledger.sqlite3",
                min_view_seconds_override=0.0,
                poll_interval_s=0.01,
            )
            loop = egl.ElectronGreetingLoop(
                cfg,
                boss_adapter=boss,
                ocr_fn=lambda *_: {"ok": True, "text": ocr_good},
                sleep_fn=lambda _: None,
            )
            loop._pre_action_gate = lambda **_: None
            loop._ensure_run_record()
            summary = egl.LoopSummary(
                run_id=loop.run_id, position=loop.position, state="running",
                stop_reason="", target=cfg.target, dry_run=True,
            )
            outcome = loop._evaluate_open_overlay(
                ov,
                card=card,
                candidate_id=egl.candidate_fingerprint(card),
                summary=summary,
                opened_at=loop._monotonic(),
                stage_timings=[],
                card_text="\n".join(card.texts),
                close_when_done=True,
            )
            self.assertEqual(outcome, "dry_run_eligible")
            self.assertEqual(summary.review, 0)
            self.assertEqual(summary.dry_run_eligible, 1)
            self.assertIn(close_group, closed_calls)

            # Mismatched OCR fails closed to review AND still closes the overlay
            closed_calls.clear()
            loop._ocr_fn = lambda *_: {"ok": True, "text": ocr_good.replace("样例甲", "样例乙").replace("35岁", "52岁")}
            outcome_bad = loop._evaluate_open_overlay(
                ov,
                card=card,
                candidate_id="card-mismatch",
                summary=summary,
                opened_at=loop._monotonic(),
                stage_timings=[],
                card_text="\n".join(card.texts),
                close_when_done=True,
            )
            self.assertEqual(outcome_bad, "skipped")
            self.assertEqual((summary.skipped, summary.review), (1, 0))
            self.assertIn(close_group, closed_calls)

    def test_canvas_resume_parser_handles_leading_toc_and_interleaved_sections(self):
        lines = [
            "期望职位",
            "工作经历",
            "牛人分析器",
            "样例丙",
            "刚刚活跃",
            "41岁 | 10年以上 | 大专 | 离职-随时到岗",
            "工作经历",
            "合成样本工厂 2019.01-2025.05",
            "数控操作工",
            "教育经历",
            "资格证书",
            "为妥善保护牛人在 BOSS 直聘平台提交、发布、展示的简历（包括但不限于在线简历、附件简历）",
        ]
        body, footer = ra.body_lines("\n".join(lines))
        self.assertTrue(footer)
        profile = rp.parse_resume_profile(ocr_text="\n".join(body), captured_at=datetime.now(timezone.utc))
        self.assertEqual(profile["candidate_name"], "样例丙")
        self.assertEqual(profile["age"], 41)
        self.assertEqual(profile["education"], "大专")
        self.assertEqual(len(profile["work_experiences"]), 1)

        # Canvas-only accepts clipped footer when substantive header + work_experiences are extracted
        no_footer = "\n".join(lines[:-1])
        ev_canvas = ra.inspect_text(no_footer, "ocr", covered=False, candidate_name="样例丙", canvas_only=True)
        self.assertEqual(ev_canvas.status, "complete")
        # Non-canvas keeps strict coverage requirement
        ev_strict = ra.inspect_text(no_footer, "ocr", covered=False, candidate_name="样例丙", canvas_only=False)
        self.assertEqual(ev_strict.status, "partial")

    def test_slow_reacquire_after_scroll_and_volatile_dedup_and_chinese_reasons(self):
        # 1) Volatile badges do not mutate candidate_fingerprint or _card_visit_key
        card_a = be.RecommendCard(
            0, 0, None, None, "打招呼", False, False, {},
            ["样例丁", "刚刚活跃", "30岁", "高中", "合成精密工厂", "操作工"],
        )
        card_b = be.RecommendCard(
            0, 0, None, None, "打招呼", False, False, {},
            ["样例丁", "最近活跃", "新牛人", "30岁", "高中", "合成精密工厂", "操作工"],
        )
        self.assertEqual(egl.candidate_fingerprint(card_a), egl.candidate_fingerprint(card_b))
        self.assertEqual(egl._card_visit_key(card_a), egl._card_visit_key(card_b))
        # Leading volatile badge is never mistaken for candidate name
        card_vol = be.RecommendCard(
            0, 0, None, None, "打招呼", False, False, {},
            ["最近活跃", "样例丁", "30岁", "高中"],
        )
        self.assertEqual(egl._extract_card_primary_name(card_vol), "样例丁")

        # 2) Slow card scan (>0.6s) still gets a post-scroll recheck pass before timing out
        tick = [0.0]
        off_card = be.RecommendCard(
            0, 0, object(), object(), "打招呼", False, True, {"x": 0, "y": 0, "width": 0, "height": 0},
            ["样例戊", "32岁", "合成精密工厂"], scroll_item_supported=True, open_target=object(),
        )
        vis_card = be.RecommendCard(
            0, 0, object(), object(), "打招呼", False, False, {"x": 100, "y": 200, "width": 800, "height": 220},
            ["样例戊", "32岁", "合成精密工厂"], scroll_item_supported=True, open_target=object(),
        )
        scrolled = [False]
        walker = _MockRawViewWalker()
        rec_doc, _, _, _ = _make_nested_canvas_dialog()
        ov = be.BossElectronAdapter(backend=_FakeBackend()).extract_resume_overlay(rec_doc, walker=walker)

        def slow_extract_cards():
            tick[0] += 1.5  # Exceeds old 0.6s deadline on the very first call!
            return [vis_card] if scrolled[0] else [off_card]

        boss = Mock()
        boss.extract_resume_overlay.side_effect = [None, None, None, None, ov, ov]
        boss.extract_recommend_cards.side_effect = slow_extract_cards
        boss.scroll_into_view.side_effect = lambda _el: scrolled.__setitem__(0, True) or {"ok": True}
        boss.resolve_card_open_target.side_effect = lambda c: c.open_target
        boss._resolve_walker.return_value = None
        boss.read_bound_native_account_id.return_value = ""
        boss.dispatch_action_once.side_effect = be.BossElectronError(
            "uia3_action_dispatch_failed:legacy=(-2147220992, None, None)"
        )
        boss.click_resume_open_target_background.return_value = True

        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.boss = boss
        loop.config = SimpleNamespace(poll_interval_s=0.1, open_overlay_timeout_s=2.0, close_overlay_timeout_s=1.0)
        loop._last_processed_overlay_sig = ""
        loop._last_processed_overlay = None
        loop._last_open_failure_reason = ""
        loop._pre_action_gate = lambda **_: None
        loop._monotonic = lambda: tick[0]
        loop._sleep = lambda dt: tick.__setitem__(0, tick[0] + dt)
        loop._interruptible_sleep = lambda dt: tick.__setitem__(0, tick[0] + dt)
        loop._wait_for_overlay_ready = lambda **_: ov

        orig_assert = be.assert_safe_card_open_target
        be.assert_safe_card_open_target = lambda *a, **kw: None
        try:
            opened = loop._open_resume_overlay(off_card)
        finally:
            be.assert_safe_card_open_target = orig_assert
        self.assertIs(opened, ov)
        boss.scroll_into_view.assert_called_once()
        boss.click_resume_open_target_background.assert_called_once()

        # 3) All new review reason codes format to clear Chinese
        for code in (
            "resume_identity_unconfirmed",
            "resume_card_reacquire_unverified",
            "resume_coverage_or_fields_insufficient",
            "resume_ocr_card_mismatch",
            "foreground_input_deferred",
        ):
            zh = egl.format_decision_reason_zh(code, "review")
            self.assertNotEqual(zh, code)
            self.assertRegex(zh, r"[\u4e00-\u9fa5]")


class Beta4PerformanceAndWorkbenchSessionTests(unittest.TestCase):
    def test_workbench_ready_without_account_control_keeps_stable_session_across_nav(self):
        docs_holder = [[
            be.DocumentInfo((42, 1, 4, -76), "file:///app.asar/index.html#/main/webview", 3, element=_MockUiaNode(be.CT_DOCUMENT)),
            be.DocumentInfo((42, 1, 4, -142), "https://www.zhipin.com/web/client/recommend", 3, element=_MockUiaNode(be.CT_DOCUMENT)),
        ]]
        adapter = be.BossElectronAdapter(backend=SimpleNamespace(list_boss_processes=lambda: [SimpleNamespace(pid=4)]))
        adapter.find_main_windows = Mock(return_value=[SimpleNamespace(pid=4, hwnd=3)])
        adapter.discover_documents = lambda *a, **kw: docs_holder[0]
        adapter._resolve_walker = lambda: _MockRawViewWalker()

        gen1 = adapter.read_operation_session()
        self.assertIsNotNone(gen1)
        # Switch tab to 数据 (client_host runtime_id changes, shell runtime_id stays constant!)
        docs_holder[0] = [
            be.DocumentInfo((42, 1, 4, -76), "file:///app.asar/index.html#/main/webview", 3, element=_MockUiaNode(be.CT_DOCUMENT)),
            be.DocumentInfo((42, 1, 4, -999), "https://www.zhipin.com/web/client/data-recruit", 3, element=_MockUiaNode(be.CT_DOCUMENT)),
        ]
        gen2 = adapter.read_operation_session()
        self.assertEqual(gen1, gen2)

        # Login page still invalidates operation session
        docs_holder[0] = [be.DocumentInfo((42, 1, 4, -77), "file:///app.asar/index.html#/login", 3)]
        self.assertIsNone(adapter.read_operation_session())

    def test_split_monthly_table_trailing_empty_header_and_legacy_snapshot(self):
        walker = _MockRawViewWalker()
        headers = [
            "日期", "我看过", "看过我", "我沟通", "我打招呼", "牛人新招呼",
            "获得简历联系方式", "交换电话", "交换微信", "获取简历", "接受面试", "",
        ]
        header_row = _MockUiaNode(be.CT_GROUP, children=[_MockUiaNode(be.CT_TEXT, name=h) for h in headers])
        table_head = _MockUiaNode(50036, children=[header_row])

        row16 = _MockUiaNode(
            be.CT_GROUP,
            is_offscreen=True,
            children=[_MockUiaNode(be.CT_TEXT, name=v) for v in ["12.16", "1", "71", "0", "0", "9", "0", "0", "0", "0", "0"]],
        )
        row17 = _MockUiaNode(
            be.CT_GROUP,
            is_offscreen=True,
            children=[_MockUiaNode(be.CT_TEXT, name=v) for v in ["12.17", "3", "59", "0", "0", "8", "1", "2", "3", "0", "1"]],
        )
        table_body = _MockUiaNode(50036, children=[row16, row17])
        doc = _MockUiaNode(be.CT_DOCUMENT, children=[table_head, table_body])

        tbl, parsed_headers, parsed_rows = be._monthly_visible_table(doc, walker)
        self.assertIs(tbl, table_body)
        # The unsplit layout marks only the lower rows offscreen.
        combined = _MockUiaNode(50036, children=[header_row, row16, row17])
        single = _MockUiaNode(be.CT_DOCUMENT, children=[combined])
        self.assertEqual(be._monthly_visible_table(single, walker)[1:], (parsed_headers, parsed_rows))
        self.assertEqual(len(parsed_headers), 11)
        self.assertEqual(len(parsed_rows), 2)

        rows = be.parse_monthly_performance_rows(parsed_headers, parsed_rows, month="2026-12", today="2026-12-18")
        self.assertEqual([r["stat_date"] for r in rows], ["2026-12-16", "2026-12-17"])
        self.assertEqual(rows[1]["viewed_me"], 59)
        # 获取简历 is independent of 获得简历联系方式, including genuine zero.
        self.assertEqual(rows[1]["resumes_received"], 0)
        changed = [*parsed_rows[1]]
        changed[9] = "4"
        self.assertEqual(be.parse_monthly_performance_rows(
            parsed_headers, [changed], month="2026-12", today="2026-12-18")[0]["resumes_received"], 4)
        self.assertEqual(be.parse_monthly_performance_rows(
            parsed_headers[:9], [changed[:9]], month="2026-12", today="2026-12-18"), [])
        self.assertEqual(rows[1]["exchanged_phone"], 2)
        self.assertEqual(rows[1]["exchanged_wechat"], 3)
        self.assertEqual(rows[1]["interview_accepted"], 1)

        snap = SidecarServer._monthly_legacy_snapshot({"scopes": [{"items": rows}]}, "2026-12-17")
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["records"][0]["exchanged_contact"], 5)
        self.assertEqual(snap["records"][0]["interview_accepted"], 1)
        self.assertEqual(snap["records"][0]["viewed_me"], 59)

    def test_job_v2_url_chrome_filter_and_platform_user_account_label_fallback(self):
        self.assertRegex("https://www.zhipin.com/web/frame/job_v2/list?jobversion=12029", be.BOSS_JOB_LIST_URL_RE)
        self.assertIsNone(be.parse_boss_published_job_card(["未读", "全部职位", "\ue603", "开放中"]))

        srv = SidecarServer.__new__(SidecarServer)
        srv.platform_client = SimpleNamespace(user={"id": 42, "display_name": "合成招聘专员", "username": "recruiter42"})
        self.assertEqual(srv._effective_boss_account_label(""), "合成招聘专员")
        self.assertEqual(srv._effective_boss_account_label("当前BOSS账号"), "合成招聘专员")
        self.assertEqual(srv._effective_boss_account_label("真实BOSS号"), "真实BOSS号")

        # Verify boss.sync_yesterday_performance defaults backfill_monthly=True
        captured = {}
        srv._sync_yesterday_performance = lambda **kw: captured.update(kw) or {"ok": True}
        srv._rpc_boss_sync_yesterday_performance({})
        self.assertTrue(captured["backfill_monthly"])


if __name__ == "__main__":
    unittest.main()
