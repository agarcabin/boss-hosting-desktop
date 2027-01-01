"""Regression tests for refactored BOSS job card scraper, Data-page merge,
real-time mapping metrics sync, and yesterday (回查YYYY-MM-DD) 8-KPI performance ingest.
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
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
import config_provider  # noqa: E402
from hosting_sidecar import protocol, server  # noqa: E402
import platform_client as pc  # noqa: E402
import secrets_dpapi  # noqa: E402


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, sec: float) -> None:
        self.now += max(0.0, float(sec))


class _Node:
    def __init__(
        self,
        ct: int,
        *,
        name: str = "",
        value: str = "",
        cls: str = "",
        aid: str = "",
        offscreen: bool = False,
        bounds: dict | None = None,
        legacy_action: str = "",
        children: list[_Node] | None = None,
        on_invoke=None,
    ) -> None:
        self.CurrentControlType = ct
        self.CurrentName = name
        self.CurrentClassName = cls
        self.CurrentAutomationId = aid
        self.CurrentIsOffscreen = offscreen
        self.CurrentBoundingRectangle = bounds
        self._value = value
        self._legacy_action = legacy_action
        self.children = list(children or [])
        self._on_invoke = on_invoke

    def GetCurrentPropertyValue(self, prop_id: int):
        if prop_id == 30045:
            return self._value
        return None

    def GetCurrentPattern(self, pattern_id: int):
        if pattern_id == be.PAT_LEGACY and (self._legacy_action or self._on_invoke is not None):
            cb = self._on_invoke
            action = self._legacy_action or "点击"

            class _Legacy:
                CurrentDefaultAction = action

                def DoDefaultAction(self_inner):
                    if cb is not None:
                        cb()

            return _Legacy()
        return None


class _FakeWalker:
    def GetFirstChildElement(self, el: _Node):
        return el.children[0] if getattr(el, "children", None) else None

    def GetNextSiblingElement(self, el: _Node):
        return None


class _TreeWalker:
    """Walker supporting parent/sibling links across an arbitrary _Node tree."""

    def __init__(self, root: _Node) -> None:
        self._next: dict[int, _Node | None] = {}
        self._parent: dict[int, _Node] = {}
        self._index(root)

    def _index(self, node: _Node) -> None:
        kids = getattr(node, "children", []) or []
        for idx, child in enumerate(kids):
            self._next[id(child)] = kids[idx + 1] if idx + 1 < len(kids) else None
            self._parent[id(child)] = node
            self._index(child)

    def refresh(self, root: _Node) -> None:
        self._next.clear()
        self._parent.clear()
        self._index(root)

    def GetParentElement(self, el: _Node):
        return self._parent.get(id(el))

    def GetFirstChildElement(self, el: _Node):
        kids = getattr(el, "children", []) or []
        return kids[0] if kids else None

    def GetNextSiblingElement(self, el: _Node):
        return self._next.get(id(el))


class _FakeBackend:
    def __init__(self) -> None:
        self.processes: list[be.ProcessInfo] = [be.ProcessInfo(pid=900, exe="boss-zhipin.exe")]
        self.windows: list[be.WindowInfo] = [
            be.WindowInfo(
                hwnd=0x6100,
                pid=900,
                class_name="Chrome_WidgetWin_0",
                title="BOSS直聘",
                is_visible=True,
                width=1920,
                height=1040,
                is_on_primary_monitor=True,
                monitor_device=r"\\.\DISPLAY1",
            )
        ]
        self.docs_by_hwnd: dict[int, list[be.DocumentInfo]] = {}
        self.walker: _TreeWalker | None = None

    def list_boss_processes(self):
        return list(self.processes)

    def list_top_windows(self, pids):
        return [w for w in self.windows if w.pid in pids]

    def list_render_child_hwnds(self, hwnd):
        return []

    def find_documents_for_hwnd(self, hwnd):
        return list(self.docs_by_hwnd.get(hwnd, []))

    def get_raw_view_walker(self):
        return self.walker

    def list_display_monitors(self):
        return [
            {
                "index": 0,
                "is_primary": True,
                "device": r"\\.\DISPLAY1",
                "rect": [0, 0, 2560, 1600],
                "work_rect": [0, 0, 2560, 1516],
                "width": 2560,
                "height": 1600,
            }
        ]

    def launch_exe(self, exe_path):
        pass

    def capture_print_window_bgra(self, hwnd, flags=be.PW_RENDERFULLCONTENT):
        return b"\x00", 1, 1


class _MemoryCipher:
    def protect(self, data: bytes) -> bytes:
        return data

    def unprotect(self, data: bytes) -> bytes:
        return data


class _PlatformStubHandler(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, format, *args):
        return

    def _send_json(self, status: int, body: dict) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        body = self._read_json()

        if path == "/api/v1/auth/login":
            self._send_json(
                200,
                {
                    "access_token": "tok_test_perf_sync_123456",
                    "user": {
                        "id": 7,
                        "username": "recruiter_demo",
                        "display_name": "测试招聘专员",
                        "role": "recruiter",
                        "team_id": "t1",
                        "team_name": "示例一组",
                        "is_active": True,
                    },
                    "ai_profile": {"configured": True, "provider": "deepseek", "model": "deepseek-chat"},
                },
            )
            return

        if path in ("/api/v1/mappings/daily", "/api/v1/mappings"):
            self.state.setdefault("mapping_posts", []).append({"path": path, "body": body})
            rec = {
                "id": len(self.state["mapping_posts"]),
                "mapping_date": body.get("mapping_date") or "2026-12-11",
                **body,
            }
            self._send_json(200, rec)
            return

        if path == "/api/v1/mappings/batch":
            self.state.setdefault("batch_posts", []).append(body)
            items = body.get("items") or []
            self._send_json(200, {"ok": True, "count": len(items), "items": items})
            return

        if path == "/api/v1/performance/daily/ingest":
            if self.state.get("fail_next_ingest_503"):
                self.state["fail_next_ingest_503"] = False
                self._send_json(503, {"code": "service_unavailable", "message": "temporary"})
                return
            self.state.setdefault("perf_ingests", []).append(body)
            self._send_json(
                200,
                {
                    "ok": True,
                    "stat_date": body.get("stat_date"),
                    "upserted": len(body.get("records") or []),
                },
            )
            return

        self._send_json(404, {"code": "not_found"})

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/v1/wordbooks/effective":
            self._send_json(200, {"items": []})
            return
        self._send_json(404, {"code": "not_found"})


class BossJobScraperAndMetricsTests(unittest.TestCase):
    def test_promo_banners_and_subtitle_groups_rejected_real_titles_and_metrics_extracted(self) -> None:
        # Promo banners and chrome must never be parsed as jobs
        self.assertIsNone(
            be.parse_boss_published_job_card(["想要更多优先曝光机会吗？", "去加曝光", "开放中"])
        )
        self.assertIsNone(be.parse_boss_published_job_card(["+ 发布职位", "搜索职位名称", "全部职位类型"]))
        # Standalone Row-2 subtitle Group (company/city/exp/salary without status/metrics/actions) must be rejected
        self.assertIsNone(
            be.parse_boss_published_job_card(["示例汽车部件", "宁波", "经验不限", "学历不限", "7-8K"])
        )

        # Real BOSS job card with Row-1 title + '集'/'竞' badges, Row-2 subtitle, 3 metrics, and status
        card1 = be.parse_boss_published_job_card(
            [
                "年底结清+镇海短期工+白班计...",
                "集",
                "示例智造A · 宁波 · 经验不限 · 学历不限 · 7-8K",
                "41",
                "看过我",
                "13",
                "沟通过",
                "0",
                "感兴趣",
                "开放中",
                "编辑",
            ]
        )
        self.assertIsNotNone(card1)
        assert card1 is not None
        self.assertEqual(card1["title"], "年底结清+镇海短期工+白班计...")
        self.assertTrue(card1["is_collective"])
        self.assertEqual(card1["company"], "示例智造A")
        self.assertEqual(card1["city"], "宁波")
        self.assertEqual(card1["salary"], "7-8K")
        self.assertEqual(card1["viewed_me_count"], 41)
        self.assertEqual(card1["chatted_count"], 13)
        self.assertEqual(card1["interested_count"], 0)
        self.assertTrue(card1["metrics_available"])
        self.assertEqual(card1["status"], "active")
        self.assertEqual(card1["status_label"], "开放中")

        # Title with embedded "/7-8K" and trailing '竞' badge + '待开放' status
        card2 = be.parse_boss_published_job_card(
            [
                "短期工+年底结清/7-8K竞",
                "测试电子B",
                "宁波",
                "经验不限",
                "7-8K",
                "看过我 28",
                "沟通过 9",
                "感兴趣 3",
                "待开放",
            ]
        )
        self.assertIsNotNone(card2)
        assert card2 is not None
        self.assertEqual(card2["title"], "短期工+年底结清/7-8K")
        self.assertTrue(card2["is_competitive"])
        self.assertEqual(card2["viewed_me_count"], 28)
        self.assertEqual(card2["chatted_count"], 9)
        self.assertEqual(card2["interested_count"], 3)
        self.assertEqual(card2["status"], "pending")
        self.assertEqual(card2["status_label"], "待开放")

    def test_document_walker_handles_promo_wrapper_hyperlink_titles_and_subtitle_groups(self) -> None:
        # Simulates the exact real-world BOSS Job Management DOM hierarchy that tripped up the old scraper:
        # Outer wrapper Group contains top promo banner + toolbar + list of job cards;
        # each job card has Row-1 Hyperlink title + nested Row-2 subtitle Group + metrics + status.
        job_card_1 = _Node(
            be.CT_LIST_ITEM,
            children=[
                _Node(
                    be.CT_GROUP,
                    children=[
                        _Node(be.CT_HYPERLINK, name="年底结清+镇海短期工+白班计..."),
                        _Node(be.CT_TEXT, name="集"),
                    ],
                ),
                _Node(
                    be.CT_GROUP,
                    children=[
                        _Node(be.CT_TEXT, name="示例企业A"),
                        _Node(be.CT_TEXT, name="宁波"),
                        _Node(be.CT_TEXT, name="经验不限"),
                        _Node(be.CT_TEXT, name="学历不限"),
                        _Node(be.CT_TEXT, name="7-8K"),
                    ],
                ),
                _Node(
                    be.CT_GROUP,
                    children=[
                        _Node(be.CT_TEXT, name="41"),
                        _Node(be.CT_TEXT, name="看过我"),
                        _Node(be.CT_TEXT, name="13"),
                        _Node(be.CT_TEXT, name="沟通过"),
                        _Node(be.CT_TEXT, name="2"),
                        _Node(be.CT_TEXT, name="感兴趣"),
                    ],
                ),
                _Node(be.CT_TEXT, name="开放中"),
                _Node(be.CT_HYPERLINK, name="编辑"),
            ],
        )
        job_card_2 = _Node(
            be.CT_LIST_ITEM,
            children=[
                _Node(be.CT_HYPERLINK, name="短期工+年底结清/7-8K 竞"),
                _Node(
                    be.CT_GROUP,
                    children=[
                        _Node(be.CT_TEXT, name="示例企业B"),
                        _Node(be.CT_TEXT, name="宁波"),
                        _Node(be.CT_TEXT, name="经验不限"),
                        _Node(be.CT_TEXT, name="7-8K"),
                    ],
                ),
                _Node(be.CT_TEXT, name="15"),
                _Node(be.CT_TEXT, name="看过我"),
                _Node(be.CT_TEXT, name="4"),
                _Node(be.CT_TEXT, name="沟通过"),
                _Node(be.CT_TEXT, name="1"),
                _Node(be.CT_TEXT, name="感兴趣"),
                _Node(be.CT_TEXT, name="待开放"),
            ],
        )
        doc = _Node(
            be.CT_DOCUMENT,
            children=[
                _Node(
                    be.CT_GROUP,
                    children=[
                        _Node(
                            be.CT_GROUP,
                            children=[
                                _Node(be.CT_TEXT, name="想要更多优先曝光机会吗？"),
                                _Node(be.CT_BUTTON, name="去加曝光"),
                            ],
                        ),
                        _Node(
                            be.CT_GROUP,
                            children=[
                                _Node(be.CT_BUTTON, name="+ 发布职位"),
                                _Node(be.CT_EDIT, name="搜索职位名称"),
                                _Node(be.CT_TEXT, name="全部职位类型"),
                            ],
                        ),
                        _Node(be.CT_LIST, children=[job_card_1, job_card_2]),
                    ],
                )
            ],
        )
        walker = _TreeWalker(doc)
        jobs = be.extract_published_jobs_from_document(
            doc,
            walker=walker,
            doc_url="https://www.zhipin.com/web/client/job/list",
        )
        self.assertEqual(
            [j["title"] for j in jobs],
            ["年底结清+镇海短期工+白班计...", "短期工+年底结清/7-8K"],
        )
        # Ensure promo banner and company names were NOT scraped as job titles
        for j in jobs:
            self.assertNotIn("优先曝光", j["title"])
            self.assertNotIn("示例企业", j["title"])
        self.assertEqual(jobs[0]["viewed_me_count"], 41)
        self.assertEqual(jobs[0]["chatted_count"], 13)
        self.assertEqual(jobs[0]["interested_count"], 2)
        self.assertEqual(jobs[0]["status_label"], "开放中")
        self.assertEqual(jobs[1]["status_label"], "待开放")

        # Current BOSS desktop builds expose the same authoritative list through an inner
        # ``/web/frame/job_v2/list`` document. It must use the Job Management card parser too.
        frame_jobs = be.extract_published_jobs_from_document(
            doc,
            walker=walker,
            doc_url="https://www.zhipin.com/web/frame/job_v2/list?jobversion=12029&type=5",
        )
        self.assertEqual([j["title"] for j in frame_jobs], [j["title"] for j in jobs])

        # Merge with Position A (Data page「全部职位」dropdown): upgrades truncated title & adds missing job
        data_dropdown = [
            be.parse_boss_job_dropdown_option(
                "年底结清+镇海短期工+白班计时",
                source="data_recruit_dropdown",
            ),
            be.parse_boss_job_dropdown_option(
                "央企操作普工/五险一金/7-8K",
                source="data_recruit_dropdown",
            ),
        ]
        merged = be.merge_boss_published_jobs(jobs, [x for x in data_dropdown if x])
        self.assertEqual(len(merged), 3)
        self.assertEqual(merged[0]["title"], "年底结清+镇海短期工+白班计时")
        self.assertEqual(merged[0]["viewed_me_count"], 41)
        self.assertEqual(merged[0]["chatted_count"], 13)
        self.assertEqual(merged[1]["title"], "央企操作普工/五险一金/7-8K")
        self.assertEqual(merged[2]["title"], "短期工+年底结清/7-8K")


class YesterdayPerformanceCollectionAndIngestTests(unittest.TestCase):
    def test_parse_boss_performance_metrics_all_8_fields_and_ignores_trends(self) -> None:
        tokens = [
            "数据概览",
            "回查2026-12-10",
            "我看过",
            "128",
            "较前日 +12%",
            "看过我",
            "45",
            "较前日 -3%",
            "我打招呼",
            "62",
            "牛人新招呼",
            "14",
            "我沟通",
            "19",
            "收获简历",
            "6",
            "交换电话微信",
            "4",
            "接受面试",
            "2",
        ]
        parsed = be.parse_boss_performance_metrics(tokens)
        self.assertEqual(parsed["found_count"], 8)
        self.assertEqual(
            parsed["metrics"],
            {
                "viewed_by_me": 128,
                "viewed_me": 45,
                "greeted_by_me": 62,
                "candidate_new_greetings": 14,
                "chatted_by_me": 19,
                "resumes_received": 6,
                "exchanged_contact": 4,
                "interview_accepted": 2,
            },
        )

        # Also verify China yesterday helper
        ref = datetime(2026, 12, 11, 13, 30, tzinfo=timezone(timedelta(hours=8)))
        self.assertEqual(be.yesterday_china_iso(ref), "2026-12-10")
        self.assertEqual(be.format_boss_backcheck_date_label("2026-12-10"), "回查2026-12-10")

    def test_overview_date_and_refresh_gate(self) -> None:
        target = "2026-12-10"
        labels = [aliases[0] for _, aliases in be.PERFORMANCE_METRIC_ALIASES]

        for case, expect in (
            ("today_default", "ok"),
            ("classless_dropdown", "ok"),
            ("expanded_high_dpi", "ok"),
            ("adjacent_same_metrics", "ok"),
            ("adjacent_same_after_loading", "ok"),
            ("changed_without_spinner", "ok"),
            ("guarded_option_fallback", "ok"),
            ("already_selected", "ok"),
            ("ineffective_click", "performance_date_unverified"),
            ("asynchronous_old_metrics", "ok"),
            ("never_refreshed", "performance_refresh_unverified"),
            ("partial", "performance_metrics_incomplete"),
            ("all_zero", "ok"),
            ("midnight", "performance_day_changed"),
        ):
            with self.subTest(case=case):
                clock = _FakeClock()
                backend = _FakeBackend()
                bounds = {"x": 0, "y": 0, "width": 800, "height": 900}
                root = _Node(be.CT_DOCUMENT, bounds=bounds)
                walker = _TreeWalker(root)
                backend.walker = walker
                backend.docs_by_hwnd[0x6100] = [be.DocumentInfo(
                    runtime_id=(4, 1), source_hwnd=0x6100, element=root,
                    url="https://www.zhipin.com/web/client/data-recruit",
                )]
                selected = case == "already_selected"
                menu_open = case == "expanded_high_dpi"
                clicked = 0
                started = clock.now if selected else None
                finished = clock.now if selected else None

                def select() -> None:
                    nonlocal selected, menu_open, clicked, started, finished
                    clicked += 1
                    menu_open = False
                    if case != "ineffective_click":
                        selected = True
                        started = clock.now
                        delay = 1.0 if case == "asynchronous_old_metrics" else 0.25
                        finished = clock.now + delay if case != "never_refreshed" else None
                    rebuild()

                def toggle() -> None:
                    nonlocal menu_open
                    menu_open = not menu_open
                    rebuild()

                if case == "guarded_option_fallback":
                    def click_option(_hwnd, option):
                        self.assertTrue(menu_open)
                        self.assertEqual(option.CurrentName, f"回查{target}")
                        select()
                        return True

                    backend.click_element_point = click_option

                def rebuild() -> None:
                    new_content = finished is not None and clock.now >= finished
                    cleared = case == "adjacent_same_after_loading" and started is not None and not new_content
                    nodes = [
                        _Node(be.CT_BUTTON, cls="ui-dropmenu-label", aid="bossAccountId:sample-account"),
                        _Node(be.CT_TEXT, name=f"数据概览 {target}"
                              if new_content and case not in ("adjacent_same_after_loading", "changed_without_spinner")
                              else "数据概览"),
                        _Node(be.CT_BUTTON, name=f"回查{target}" if selected else "今日数据",
                              bounds={"x": 440, "y": 210, "width": 140, "height": 46}
                              if case == "expanded_high_dpi"
                              else {"x": 24, "y": 38, "width": 140, "height": 26}, on_invoke=toggle),
                        _Node(be.CT_BUTTON, name="全部职位",
                              bounds={"x": 624, "y": 38, "width": 140, "height": 26}),
                        # Exact target text outside the filter must never count as selected.
                        _Node(be.CT_TEXT, name=f"回查{target}"),
                        _Node(be.CT_LIST, children=[_Node(
                            be.CT_BUTTON, name=f"回查{target}",
                            bounds={"x": 24, "y": 38, "width": 140, "height": 26},
                        )]),
                    ]
                    if case == "classless_dropdown":
                        nodes[2] = _Node(
                            be.CT_GROUP,
                            bounds={"x": 158, "y": 218, "width": 140, "height": 32},
                            children=[
                                _Node(be.CT_TEXT, name=f"{target}数据" if selected else "今日数据"),
                                _Node(be.CT_GROUP),
                            ],
                            on_invoke=toggle,
                        )
                        nodes[3] = _Node(
                            be.CT_GROUP,
                            bounds={"x": 620, "y": 25, "width": 160, "height": 32},
                            children=[_Node(be.CT_TEXT, name="全部职位"), _Node(be.CT_GROUP)],
                        )
                    if menu_open:
                        nodes.append(_Node(
                            be.CT_LIST_ITEM,
                            name="" if case == "classless_dropdown" else f"回查{target}",
                            children=[_Node(be.CT_TEXT, name=f"回查{target}")] if case == "classless_dropdown" else [],
                            on_invoke=(lambda: None) if case == "guarded_option_fallback" else select,
                        ))
                    if cleared or (case == "all_zero" and started is not None and not new_content):
                        nodes.append(_Node(be.CT_TEXT, name="加载中"))
                    for index, label in enumerate(labels):
                        if case == "partial" and new_content and index == 2:
                            continue
                        nodes.append(_Node(be.CT_TEXT, name=label))
                        if not cleared and (case != "partial" or not new_content or index != 0):
                            same_metrics = case in ("adjacent_same_metrics", "adjacent_same_after_loading")
                            value = 0 if case == "all_zero" else (7 if new_content or same_metrics else 99)
                            nodes.append(_Node(be.CT_TEXT, name=str(value)))
                    root.children = nodes
                    walker.refresh(root)

                def sleep(seconds: float) -> None:
                    clock.sleep(seconds)
                    rebuild()

                def yesterday() -> str:
                    if case == "midnight":
                        return "2026-12-11" if started is not None and clock.now >= started + 0.25 else target
                    return target

                rebuild()
                adapter = be.BossElectronAdapter(backend=backend, sleep_fn=sleep, monotonic_fn=clock.monotonic)
                with patch.object(be, "yesterday_china_iso", side_effect=yesterday):
                    result = adapter.collect_daily_performance(
                        stat_date=target, collect_per_job=False, allow_navigation=False,
                    )
                self.assertEqual(result["code"], expect, result)
                self.assertEqual(clicked, 0 if case == "already_selected" else 1)
                if expect == "ok":
                    self.assertEqual(result["boss_account_id"], "sample-account")
                    self.assertEqual(result["captured_stat_date"], target)
                    self.assertEqual(set(result["all_jobs_metrics"].values()), {0 if case == "all_zero" else 7})
                elif case != "partial":
                    self.assertEqual(result["records"], [])
                if case == "partial":
                    self.assertEqual(result["captured_stat_date"], target)
                    self.assertEqual(result["records"][0]["collection_status"], "partial")
                    self.assertNotIn("viewed_by_me", result["records"][0])
                    self.assertEqual(result["metric_status"]["viewed_by_me"], "unreadable")
                    self.assertEqual(result["metric_status"]["greeted_by_me"], "missing")
                if case == "ineffective_click":
                    case = "today_default"
                    with patch.object(be, "yesterday_china_iso", return_value=target):
                        retried = adapter.collect_daily_performance(
                            stat_date=target, collect_per_job=False, allow_navigation=False,
                        )
                    self.assertTrue(retried["ok"], retried)
                    self.assertEqual(clicked, 2)

    def test_metric_labels_placeholders_and_explicit_zero(self) -> None:
        parsed = be.parse_boss_performance_metrics(["我看过", "看过我", "0", "我沟通", "—", "接受面试"])
        self.assertEqual(parsed["metrics"], {"viewed_me": 0})
        self.assertEqual(parsed["raw_metrics"], {"viewed_me": "0"})
        self.assertEqual(parsed["metric_status"]["viewed_by_me"], "unreadable")
        self.assertEqual(parsed["metric_status"]["chatted_by_me"], "unreadable")
        self.assertEqual(parsed["metric_status"]["resumes_received"], "missing")

    def test_metric_card_uses_value_above_comparison_instead_of_tree_order(self) -> None:
        def text(name: str, y: int, x: int = 20) -> _Node:
            return _Node(be.CT_TEXT, name=name, bounds={"x": x, "y": y, "width": 32, "height": 20})

        card = _Node(be.CT_GROUP, children=[
            _Node(be.CT_GROUP, children=[text("我看过", 20), text("说明", 20, 70)]),
            text("较昨日", 125),
            text("12", 125, 80),
            text("0", 63),
        ])
        root = _Node(be.CT_DOCUMENT, children=[text("数据概览", 0), card])
        parsed = be.extract_performance_metrics_from_document(root, walker=_TreeWalker(root))
        self.assertEqual(parsed["metrics"], {"viewed_by_me": 0})
        self.assertEqual(parsed["metric_status"]["viewed_by_me"], "observed")

    def test_data_job_option_keeps_title_separate_from_metadata(self) -> None:
        option = _Node(be.CT_LIST_ITEM, children=[
            _Node(be.CT_TEXT, name="装配岗/7-8K"),
            _Node(be.CT_TEXT, name="集"),
            _Node(be.CT_TEXT, name="示例市"),
            _Node(be.CT_TEXT, name="7000元起"),
        ])
        date_option = _Node(be.CT_LIST_ITEM, children=[_Node(be.CT_TEXT, name="2026-12-10数据")])
        root = _Node(be.CT_DOCUMENT, children=[option, date_option])
        rows = be._extract_data_recruit_dropdown_elements(root, walker=_TreeWalker(root))
        self.assertEqual([(job["title"], node) for job, node in rows], [("装配岗/7-8K", option)])
        self.assertTrue(rows[0][0]["is_collective"])
        self.assertEqual(len(be.merge_boss_published_jobs(
            [{"title": "装配岗/7-8K", "city": "示例市", "status": "active"}], [rows[0][0]],
        )), 1)

    @patch("platform_client._china_today_iso", new=lambda: "2026-12-11")
    def test_end_to_end_collect_yesterday_performance_ingest_and_mapping_metrics_sync(self) -> None:
        _PlatformStubHandler.state = {
            "mapping_posts": [],
            "batch_posts": [],
            "perf_ingests": [],
            "fail_next_ingest_503": False,
        }
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _PlatformStubHandler)
        base_url = f"http://127.0.0.1:{httpd.server_address[1]}"
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        clock = _FakeClock()
        backend = _FakeBackend()

        # Dynamic Data-Recruit mock document state
        ui_state = {
            "date_menu_open": False,
            "job_menu_open": False,
            "selected_date": "今日数据",
            "selected_job": "全部职位",
            "restored_recommend": False,
            "job_loading_until": 0.0,
            "closed_job_clicked": False,
        }

        metrics_table = {
            ("回查2026-12-10", "全部职位"): [128, 45, 62, 14, 19, 6, 4, 2],
            ("回查2026-12-10", "短期工+年底结清/7-8K"): [70, 25, 34, 8, 11, 4, 3, 1],
            ("今日数据", "全部职位"): [10, 2, 5, 1, 1, 0, 0, 0],
        }

        data_doc_root = _Node(be.CT_DOCUMENT, bounds={"x": 0, "y": 0, "width": 800, "height": 600})
        walker = _TreeWalker(data_doc_root)
        backend.walker = walker

        def _rebuild_data_doc() -> None:
            nums = metrics_table.get(
                (ui_state["selected_date"], ui_state["selected_job"]),
                [0, 0, 0, 0, 0, 0, 0, 0],
            )
            labels = [
                "我看过",
                "看过我",
                "我打招呼",
                "牛人新招呼",
                "我沟通",
                "收获简历",
                "交换电话微信",
                "接受面试",
            ]
            children: list[_Node] = [
                _Node(be.CT_TEXT, name=(
                    "数据概览 2026-12-10" if ui_state["selected_date"] == "回查2026-12-10" else "数据概览"
                )),
                _Node(
                    be.CT_BUTTON,
                    bounds={"x": 20, "y": 25, "width": 100, "height": 24},
                    name=ui_state["selected_date"],
                    legacy_action="点击",
                    on_invoke=lambda: (
                        ui_state.__setitem__("date_menu_open", not ui_state["date_menu_open"]),
                        _rebuild_data_doc(),
                    ),
                ),
                _Node(
                    be.CT_BUTTON,
                    name=ui_state["selected_job"],
                    bounds={"x": 640, "y": 25, "width": 120, "height": 24},
                    legacy_action="点击",
                    on_invoke=lambda: (
                        ui_state.__setitem__("job_menu_open", not ui_state["job_menu_open"]),
                        _rebuild_data_doc(),
                    ),
                ),
            ]
            if ui_state["date_menu_open"]:
                children.append(
                    _Node(
                        be.CT_LIST_ITEM,
                        name="回查2026-12-10",
                        legacy_action="点击",
                        on_invoke=lambda: (
                            ui_state.__setitem__("selected_date", "回查2026-12-10"),
                            ui_state.__setitem__("date_menu_open", False),
                            _rebuild_data_doc(),
                        ),
                    )
                )
            if ui_state["job_menu_open"]:
                def _select_job(title: str) -> None:
                    ui_state["selected_job"] = title
                    ui_state["job_loading_until"] = clock.now + 0.25
                    ui_state["job_menu_open"] = False
                    _rebuild_data_doc()

                def _fail_job() -> None:
                    raise RuntimeError("transient_dropdown_timeout")

                children.extend(
                    [
                        _Node(
                            be.CT_LIST_ITEM,
                            name="全部职位",
                            legacy_action="点击",
                            on_invoke=lambda: _select_job("全部职位"),
                        ),
                        _Node(
                            be.CT_LIST_ITEM,
                            name="短期工+年底结清/7-8K",
                            legacy_action="点击",
                            on_invoke=lambda: _select_job("短期工+年底结清/7-8K"),
                        ),
                        _Node(
                            be.CT_LIST_ITEM,
                            name="故障岗位测试项",
                            legacy_action="点击",
                            on_invoke=_fail_job,
                        ),
                        _Node(
                            be.CT_LIST_ITEM,
                            name="已停用岗位（关闭）",
                            legacy_action="点击",
                            on_invoke=lambda: ui_state.__setitem__("closed_job_clicked", True),
                        ),
                    ]
                )
            if clock.now < ui_state["job_loading_until"]:
                children.append(_Node(be.CT_TEXT, name="加载中"))
            for lbl, val in zip(labels, nums):
                children.append(_Node(be.CT_TEXT, name=lbl))
                children.append(_Node(be.CT_TEXT, name=str(val)))

            data_doc_root.children = children
            walker.refresh(data_doc_root)

        _rebuild_data_doc()
        original_sleep = clock.sleep

        def sleep_and_rebuild(seconds: float) -> None:
            original_sleep(seconds)
            _rebuild_data_doc()

        clock.sleep = sleep_and_rebuild

        account_control = _Node(be.CT_TEXT, cls="ui-dropmenu-label")
        account_control.GetRuntimeId = lambda: (77, 101)
        account_root = _Node(be.CT_DOCUMENT, children=[account_control])
        account_doc = be.DocumentInfo((77, 100), "file:///fixture/#/main/webview", 0x6100, element=account_root)
        account_walker = _TreeWalker(account_root)

        def _enter_data_page() -> None:
            backend.docs_by_hwnd[0x6100] = [
                account_doc,
                be.DocumentInfo(
                    runtime_id=(77, 1),
                    url="https://www.zhipin.com/web/client/data-recruit",
                    source_hwnd=0x6100,
                    element=data_doc_root,
                )
            ]

        shell_doc = _Node(
            be.CT_DOCUMENT,
            children=[
                _Node(
                    be.CT_HYPERLINK,
                    name="推荐牛人",
                    value="https://www.zhipin.com/web/client/recommend",
                    legacy_action="点击",
                    on_invoke=lambda: ui_state.__setitem__("restored_recommend", True),
                ),
                _Node(
                    be.CT_HYPERLINK,
                    name="数据",
                    value="https://www.zhipin.com/web/client/data-recruit",
                    legacy_action="点击",
                    on_invoke=_enter_data_page,
                ),
            ],
        )
        walker_shell = _TreeWalker(shell_doc)

        # Combine both trees in walker index
        class _MultiWalker:
            def GetFirstChildElement(self, el):
                return (walker.GetFirstChildElement(el) or walker_shell.GetFirstChildElement(el)
                        or account_walker.GetFirstChildElement(el))

            def GetNextSiblingElement(self, el):
                return (walker.GetNextSiblingElement(el) or walker_shell.GetNextSiblingElement(el)
                        or account_walker.GetNextSiblingElement(el))

        backend.walker = _MultiWalker()
        backend.docs_by_hwnd[0x6100] = [
            account_doc,
            be.DocumentInfo(
                runtime_id=(77, 0),
                url="https://www.zhipin.com/web/client/recommend",
                source_hwnd=0x6100,
                element=shell_doc,
            )
        ]

        adapter = be.BossElectronAdapter(
            backend=backend,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configs = root / "configs"
            configs.mkdir(parents=True)
            state_dir = root / "state"
            state_dir.mkdir(parents=True)

            provider = config_provider.LocalDesktopConfigProvider(
                configs_root=configs,
                secrets_store=secrets_dpapi.SecretsStore(
                    state_dir / "secrets.dpapi",
                    cipher=_MemoryCipher(),
                ),
            )
            client = pc.PlatformClient(
                base_url,
                retry_queue_path=state_dir / "retry.json",
                secrets_store=secrets_dpapi.SecretsStore(
                    state_dir / "platform_session.dpapi",
                    cipher=_MemoryCipher(),
                ),
            )
            client.login("recruiter_demo", "secret123456")

            srv = server.SidecarServer(
                bearer_token=protocol.generate_bearer_token(),
                provider=provider,
                boss_adapter=adapter,
                platform_client=client,
                db_path=state_dir / "ledger.db",
                reply_db_path=state_dir / "reply.db",
            )

            # 1) Confirm mapping with real-time job metrics -> verified sent to cloud API
            mapped = srv.dispatch(
                "platform.confirm_mapping",
                {
                    "boss_account_label": "示例招聘号",
                    "boss_published_title": "短期工+年底结清/7-8K",
                    "company_id": 101,
                    "job_id": 201,
                    "reply_enabled": True,
                    "boss_job_status": "开放中",
                    "boss_city": "宁波",
                    "boss_salary": "7-8K",
                    "viewed_me_count": 41,
                    "chatted_count": 13,
                    "interested_count": 2,
                },
            )
            self.assertEqual(mapped["viewed_me_count"], 41)
            self.assertEqual(mapped["chatted_count"], 13)
            self.assertEqual(mapped["interested_count"], 2)
            sent_map_body = _PlatformStubHandler.state["mapping_posts"][-1]["body"]
            self.assertEqual(sent_map_body["boss_job_status"], "开放中")
            self.assertEqual(sent_map_body["boss_city"], "宁波")
            self.assertEqual(sent_map_body["boss_salary"], "7-8K")
            self.assertEqual(sent_map_body["viewed_me_count"], 41)
            self.assertEqual(sent_map_body["chatted_count"], 13)
            self.assertEqual(sent_map_body["interested_count"], 2)

            # 2) Sync yesterday performance via Sidecar RPC -> navigates to 数据, picks 回查2026-12-10,
            #    collects all_jobs + per_job (skipping failing job gracefully), enriches unified IDs,
            #    and POSTs to /api/v1/performance/daily/ingest!
            with patch.object(srv.current_performance, "publish_result", return_value="applied"):
                perf_res = srv.dispatch(
                    "boss.sync_yesterday_performance",
                    {"stat_date": "2026-12-10", "force": True, "collect_per_job": True},
                )
            self.assertTrue(perf_res["ok"], perf_res)
            self.assertTrue(perf_res["synced"])
            self.assertTrue(perf_res["uploaded"])
            self.assertEqual(perf_res["stat_date"], "2026-12-10")
            self.assertEqual(perf_res["records_count"], 2)
            self.assertIn("故障岗位测试项", perf_res["skipped_jobs"])
            self.assertTrue(ui_state["restored_recommend"])
            self.assertFalse(ui_state["closed_job_clicked"])

            ingests = _PlatformStubHandler.state["perf_ingests"]
            self.assertEqual(len(ingests), 1)
            payload = ingests[0]
            self.assertEqual(payload["stat_date"], "2026-12-10")
            self.assertEqual(len(payload["records"]), 2)
            all_rec = payload["records"][0]
            self.assertEqual(all_rec["scope_type"], "all_jobs")
            self.assertEqual(all_rec["viewed_by_me"], 128)
            self.assertEqual(all_rec["viewed_me"], 45)
            self.assertEqual(all_rec["greeted_by_me"], 62)
            self.assertEqual(all_rec["candidate_new_greetings"], 14)
            self.assertEqual(all_rec["chatted_by_me"], 19)
            self.assertEqual(all_rec["resumes_received"], 6)
            self.assertEqual(all_rec["exchanged_contact"], 4)
            self.assertEqual(all_rec["interview_accepted"], 2)

            job_rec = payload["records"][1]
            self.assertEqual(job_rec["scope_type"], "per_job")
            self.assertEqual(job_rec["boss_job_title"], "短期工+年底结清/7-8K")
            self.assertEqual(job_rec["unified_company_id"], 101)
            self.assertEqual(job_rec["unified_job_id"], 201)
            self.assertEqual(job_rec["viewed_by_me"], 70)
            self.assertEqual(job_rec["interview_accepted"], 1)

            # 3) Second non-forced sync on same day hits local cache without re-scraping or re-uploading
            cached_res = srv.dispatch(
                "boss.sync_yesterday_performance",
                {"stat_date": "2026-12-10", "force": False, "backfill_monthly": False},
            )
            self.assertTrue(cached_res["skipped_cached"])
            self.assertEqual(len(_PlatformStubHandler.state["perf_ingests"]), 1)

            changed = {**all_rec, "viewed_by_me": 999}
            duplicate = client.ingest_daily_performance(
                stat_date="2026-12-10",
                boss_account_label=perf_res["boss_account_label"],
                records=[changed],
            )
            self.assertTrue(duplicate["skipped_duplicate"])
            self.assertEqual(len(_PlatformStubHandler.state["perf_ingests"]), 1)
            partial = client.ingest_daily_performance(
                stat_date="2026-12-10", boss_account_label="当前BOSS账号",
                records=[{"scope_type": "all_jobs", "viewed_by_me": 0}],
            )
            self.assertEqual(partial["code"], "performance_metrics_incomplete")
            with patch.object(adapter, "collect_daily_performance", return_value={
                "ok": True, "date_selected": True, "captured_stat_date": "2026-12-11", "records": [all_rec],
            }):
                wrong_date = srv.dispatch("boss.sync_yesterday_performance", {"stat_date": "2026-12-10"})
            self.assertEqual(wrong_date["code"], "performance_date_unverified")
            self.assertEqual(len(_PlatformStubHandler.state["perf_ingests"]), 1)

            # 4) Transient 503 on ingest queues retry and flush_retry_queue replays cleanly
            _PlatformStubHandler.state["fail_next_ingest_503"] = True
            queued_res = client.ingest_daily_performance(
                stat_date="2026-12-09",
                boss_account_label="示例招聘号",
                records=[all_rec],
                enqueue_on_failure=True,
            )
            self.assertFalse(queued_res["ok"])
            self.assertTrue(queued_res["queued"])
            repeated = client.ingest_daily_performance(
                stat_date="2026-12-09", boss_account_label="示例招聘号", records=[changed],
            )
            self.assertEqual(repeated["code"], "performance_retry_pending")
            client._enqueue_retry("performance_daily_ingest", {"stat_date": "2026-12-08", "records": [all_rec]}, "")
            with patch("platform_client._china_today_iso", return_value="2026-12-10"):
                flushed = client.flush_retry_queue()
            self.assertEqual(flushed["dropped"], 1)
            self.assertEqual(flushed["succeeded"], 1)
            self.assertEqual(len(_PlatformStubHandler.state["perf_ingests"]), 2)
            self.assertEqual(_PlatformStubHandler.state["perf_ingests"][-1]["records"][0]["viewed_by_me"], 128)

            stale = srv.dispatch("boss.sync_yesterday_performance", {"stat_date": "2026-12-08"})
            self.assertEqual(stale["code"], "performance_invalid_stat_date")
            _PlatformStubHandler.state["fail_next_ingest_503"] = True
            old = client.ingest_daily_performance(stat_date="2026-12-08", boss_account_label="示例招聘号",
                                                  records=[all_rec], enqueue_on_failure=True)
            self.assertTrue(old["queued"])
            self.assertEqual(client.flush_retry_queue()["dropped"], 1)
            self.assertEqual(len(_PlatformStubHandler.state["perf_ingests"]), 2)

            self.assertEqual(len(list(state_dir.glob("daily-*.expired"))), 1)

            # 5) Batch mapping metrics sync hits POST /api/v1/mappings/batch
            batch_res = client.sync_daily_mappings_batch(
                [
                    {
                        "boss_published_title": "短期工+年底结清/7-8K",
                        "company_id": 101,
                        "job_id": 201,
                        "boss_job_status": "开放中",
                        "boss_city": "宁波",
                        "boss_salary": "7-8K",
                        "viewed_me_count": 55,
                        "chatted_count": 18,
                        "interested_count": 4,
                    }
                ],
                boss_account_label="示例招聘号",
            )
            self.assertTrue(batch_res["ok"])
            self.assertEqual(len(_PlatformStubHandler.state["batch_posts"]), 1)
            b_item = _PlatformStubHandler.state["batch_posts"][0]["items"][0]
            self.assertEqual(b_item["viewed_me_count"], 55)
            self.assertEqual(b_item["chatted_count"], 18)
            self.assertEqual(b_item["interested_count"], 4)


class PerformanceCollectionRetryTests(unittest.TestCase):
    def _advance_server(self, collect_results: list[dict], dates: list[str]):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configs = root / "configs"
            configs.mkdir(parents=True)
            state_dir = root / "state"
            state_dir.mkdir(parents=True)
            provider = config_provider.LocalDesktopConfigProvider(
                configs_root=configs,
                secrets_store=secrets_dpapi.SecretsStore(
                    state_dir / "secrets.dpapi",
                    cipher=_MemoryCipher(),
                ),
            )
            client = pc.PlatformClient("http://127.0.0.1:9", in_memory=True)
            client._user = {"id": 7, "username": "recruiter_demo"}
            client._access_token = "tok_test_perf_retry_123456"
            ingests: list[dict] = []

            def fake_ingest(**kwargs):
                ingests.append(kwargs)
                return {
                    "ok": True,
                    "results": [
                        {"scope_type": item["scope_type"], "result": "written"}
                        for item in kwargs["records"]
                    ],
                }

            client.ingest_daily_performance = fake_ingest

            class _Boss:
                def read_operation_session(self):
                    return 1

                def __init__(self) -> None:
                    self.calls: list[dict] = []

                def collect_daily_performance(self, **kwargs):
                    self.calls.append(dict(kwargs))
                    return dict(collect_results[len(self.calls) - 1])

            boss = _Boss()
            srv = server.SidecarServer(
                bearer_token=protocol.generate_bearer_token(),
                provider=provider,
                boss_adapter=boss,
                platform_client=client,
                db_path=state_dir / "ledger.db",
                reply_db_path=state_dir / "reply.db",
            )
            date_iter = iter(dates)

            def fake_today() -> str:
                return next(date_iter, dates[-1])

            with patch.object(pc, "_china_today_iso", side_effect=fake_today):
                result = srv.dispatch("boss.sync_yesterday_performance", {"force": True, "collect_per_job": False})
            return result, boss.calls, ingests

    def _complete_record(self, date: str) -> dict:
        metrics = {key: 1 for key in pc._PERFORMANCE_COUNTS}
        metrics["viewed_me"] = 0
        return {
            "ok": True,
            "code": "ok",
            "date_selected": True,
            "captured_stat_date": date,
            "boss_account_label": "示例招聘号",
            "boss_account_id": "sample-account",
            "records": [{
                "scope_type": "all_jobs",
                "boss_job_title": "",
                "collection_status": "success",
                **metrics,
                "metric_status": {key: "observed" for key in pc._PERFORMANCE_COUNTS},
            }],
            "all_jobs_metrics": metrics,
            "per_job_count": 0,
            "skipped_jobs": [],
            "metric_status": {key: "observed" for key in pc._PERFORMANCE_COUNTS},
        }

    def test_midnight_rollover_recollects_new_yesterday(self) -> None:
        result, calls, ingests = self._advance_server(
            [
                {
                    "ok": False,
                    "code": "performance_day_changed",
                    "date_selected": False,
                    "captured_stat_date": None,
                    "records": [],
                    "boss_account_label": "示例招聘号",
                    "metric_status": {},
                },
                self._complete_record("2026-12-11"),
            ],
            ["2026-12-11", "2026-12-12", "2026-12-12", "2026-12-12"],
        )
        self.assertEqual([c["stat_date"] for c in calls], ["2026-12-10", "2026-12-11"])
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["synced"])
        self.assertTrue(result["uploaded"])
        self.assertEqual(result["stat_date"], "2026-12-11")
        self.assertEqual(result["synced_on_date"], "2026-12-12")
        self.assertEqual(result["captured_stat_date"], "2026-12-11")
        self.assertEqual(len(ingests), 1)
        self.assertEqual(ingests[0]["captured_stat_date"], "2026-12-11")
        self.assertEqual(ingests[0]["records"][0]["viewed_me"], 0)

    def test_unverified_selection_recollects_before_failure(self) -> None:
        wrong = self._complete_record("2026-12-09")
        result, calls, ingests = self._advance_server(
            [
                wrong,
                self._complete_record("2026-12-10"),
            ],
            ["2026-12-11", "2026-12-11", "2026-12-11", "2026-12-11"],
        )
        self.assertEqual([c["stat_date"] for c in calls], ["2026-12-10", "2026-12-10"])
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["synced"])
        self.assertEqual(result["captured_stat_date"], "2026-12-10")
        self.assertEqual(len(ingests), 1)
        self.assertEqual(ingests[0]["captured_stat_date"], "2026-12-10")

    def test_openapi_route_supports_reverse_proxy_prefix(self) -> None:
        client = pc.PlatformClient("http://127.0.0.1:9", in_memory=True)
        record_props = {key: {} for key in ("boss_job_id", "collection_status", "metric_status")}
        request_props = {key: {} for key in ("boss_account_id", "captured_stat_date")}
        schemas = {
            "PerformanceIngestRequest": {"properties": request_props},
            "PerformanceRecordIn": {"properties": record_props},
        }
        prefixed = {
            "paths": {"/platform/api/v1/performance/daily/ingest": {"post": {}}},
            "components": {"schemas": schemas},
        }
        with patch.object(client, "_request_json", return_value=prefixed):
            self.assertTrue(client._supports_performance_collection_status())
        legacy = {
            "paths": {"/api/v1/performance/daily/ingest": {"post": {}}},
            "components": {"schemas": {"PerformanceIngestRequest": {"properties": {}}}},
        }
        with patch.object(client, "_request_json", return_value=legacy):
            self.assertFalse(client._supports_performance_collection_status())


class OpenJobsStrictFilteringTests(unittest.TestCase):
    def test_is_closed_job_title_and_dropdown_skip_closed_jobs(self) -> None:
        closed_samples = [
            "望春操作普工+8K+不挑人(关闭)",
            "仓库6.5—7.5K+缴纳社保(关闭)",
            "夜班操作工（关闭）",
            "质检员[关闭]",
            "组装工【关闭】",
            "已关闭-产线主管",
            "机加工操作工 关闭",
            "装配普工关闭",
            "仓管员(已关闭)",
        ]
        for title in closed_samples:
            self.assertTrue(be.is_closed_job_title(title), f"expected closed: {title}")
            self.assertIsNone(
                be.parse_boss_job_dropdown_option(title, source="data_recruit_dropdown"),
                f"dropdown must skip closed job: {title}",
            )
            parsed_inc = be.parse_boss_job_dropdown_option(
                title, source="data_recruit_dropdown", include_closed=True
            )
            self.assertIsNotNone(parsed_inc)
            assert parsed_inc is not None
            self.assertEqual(parsed_inc["status"], "inactive")
            self.assertFalse(be.is_open_boss_job(parsed_inc))

        open_samples = [
            "望春操作普工+8K+不挑人",
            "仓库6.5—7.5K+缴纳社保",
            "短期工+年底结清/7-8K",
        ]
        for title in open_samples:
            self.assertFalse(be.is_closed_job_title(title), f"expected open: {title}")
            parsed = be.parse_boss_job_dropdown_option(title, source="data_recruit_dropdown")
            self.assertIsNotNone(parsed)
            assert parsed is not None
            self.assertEqual(parsed["status"], "active")
            self.assertTrue(be.is_open_boss_job(parsed))

    def test_fetch_published_jobs_selects_open_tab_and_filters_pending_closed_rejected(self) -> None:
        clock = _FakeClock()
        backend = _FakeBackend()
        clicked_state = {"open_tab_clicked": False, "closed_dropdown_clicked": False}

        # Job Management doc with status filter tabs (全部 / 开放中 / 待开放 / 已关闭 / 审核未通过)
        # and mixed-status job cards.
        filter_bar = _Node(
            be.CT_GROUP,
            children=[
                _Node(be.CT_TEXT, name="全部", legacy_action="点击"),
                _Node(
                    be.CT_TEXT,
                    name="开放中",
                    legacy_action="点击",
                    on_invoke=lambda: clicked_state.__setitem__("open_tab_clicked", True),
                ),
                _Node(be.CT_TEXT, name="待开放", legacy_action="点击"),
                _Node(be.CT_TEXT, name="已关闭", legacy_action="点击"),
                _Node(be.CT_TEXT, name="审核未通过", legacy_action="点击"),
            ],
        )
        open_card = _Node(
            be.CT_LIST_ITEM,
            children=[
                _Node(be.CT_HYPERLINK, name="望春操作普工+8K+不挑人"),
                _Node(be.CT_TEXT, name="示例制造A · 宁波 · 7-8K"),
                _Node(be.CT_TEXT, name="开放中"),
            ],
        )
        pending_card = _Node(
            be.CT_LIST_ITEM,
            children=[
                _Node(be.CT_HYPERLINK, name="待开测试岗位/7K"),
                _Node(be.CT_TEXT, name="示例制造A · 宁波 · 7K"),
                _Node(be.CT_TEXT, name="待开放"),
            ],
        )
        closed_card = _Node(
            be.CT_LIST_ITEM,
            children=[
                _Node(be.CT_HYPERLINK, name="仓库6.5—7.5K+缴纳社保(关闭)"),
                _Node(be.CT_TEXT, name="示例制造A · 宁波 · 6.5-7.5K"),
                _Node(be.CT_TEXT, name="已关闭"),
            ],
        )
        rejected_card = _Node(
            be.CT_LIST_ITEM,
            children=[
                _Node(be.CT_HYPERLINK, name="审核失败测试岗位"),
                _Node(be.CT_TEXT, name="示例制造A · 宁波 · 6-7K"),
                _Node(be.CT_TEXT, name="审核未通过"),
            ],
        )
        job_doc = _Node(
            be.CT_DOCUMENT,
            children=[
                filter_bar,
                _Node(be.CT_LIST, children=[open_card, pending_card, closed_card, rejected_card]),
            ],
        )

        # Data-Recruit doc with closed jobs in the「全部职位」dropdown
        data_doc = _Node(
            be.CT_DOCUMENT,
            children=[
                _Node(be.CT_TEXT, name="数据概览"),
                _Node(be.CT_TEXT, name="回查2026-12-10"),
                _Node(be.CT_TEXT, name="我看过"),
                _Node(be.CT_TEXT, name="88"),
                _Node(be.CT_TEXT, name="看过我"),
                _Node(be.CT_TEXT, name="21"),
                _Node(be.CT_BUTTON, name="全部职位", legacy_action="点击"),
                _Node(
                    be.CT_LIST_ITEM,
                    name="望春操作普工+8K+不挑人(关闭)",
                    legacy_action="点击",
                    on_invoke=lambda: clicked_state.__setitem__("closed_dropdown_clicked", True),
                ),
                _Node(
                    be.CT_LIST_ITEM,
                    name="仓库6.5—7.5K+缴纳社保(关闭)",
                    legacy_action="点击",
                    on_invoke=lambda: clicked_state.__setitem__("closed_dropdown_clicked", True),
                ),
                _Node(
                    be.CT_LIST_ITEM,
                    name="望春操作普工+8K+不挑人",
                    legacy_action="点击",
                ),
            ],
        )

        w_job = _TreeWalker(job_doc)
        w_data = _TreeWalker(data_doc)

        class _CombWalker:
            def GetFirstChildElement(self, el):
                return w_job.GetFirstChildElement(el) or w_data.GetFirstChildElement(el)

            def GetNextSiblingElement(self, el):
                return w_job.GetNextSiblingElement(el) or w_data.GetNextSiblingElement(el)

        backend.walker = _CombWalker()
        backend.docs_by_hwnd[0x6100] = [
            be.DocumentInfo(
                runtime_id=(88, 1),
                url="https://www.zhipin.com/web/client/job/list",
                source_hwnd=0x6100,
                element=job_doc,
            ),
            be.DocumentInfo(
                runtime_id=(88, 2),
                url="https://www.zhipin.com/web/client/data-recruit",
                source_hwnd=0x6100,
                element=data_doc,
            ),
        ]

        adapter = be.BossElectronAdapter(
            backend=backend,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
        )

        # 1) fetch_published_jobs(include_closed=False) clicks 开放中 tab and returns ONLY open jobs
        res = adapter.fetch_published_jobs(allow_navigation=False, include_closed=False)
        self.assertTrue(res["ok"])
        self.assertTrue(clicked_state["open_tab_clicked"])
        self.assertEqual([j["title"] for j in res["jobs"]], ["望春操作普工+8K+不挑人"])
        self.assertEqual(res["active_count"], 1)
        self.assertEqual(res["closed_count"], 3)

        # 2) A date-like text node and partial counters cannot authorize any collection clicks.
        perf = adapter.collect_daily_performance(
            stat_date="2026-12-10",
            collect_per_job=True,
            allow_navigation=False,
        )
        self.assertFalse(perf["ok"])
        self.assertFalse(clicked_state["closed_dropdown_clicked"])
        self.assertEqual(perf["records"], [])


if __name__ == "__main__":
    unittest.main()
