"""Unit tests for BOSS Recommend auto-navigation, job switching, diagnostics, DeepSeek models, and beta version."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
for p in (str(ENGINE_DIR), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from adapters import boss_electron as be
import config_provider as cfg_mod
import electron_greeting_loop as loop_mod
import llm_client
import platform_client
import updater


class _FakeLegacy:
    def __init__(self, default_action: str = "", on_action=None) -> None:
        self.CurrentDefaultAction = default_action
        self._on_action = on_action

    def DoDefaultAction(self) -> None:
        if callable(self._on_action):
            self._on_action()


class _FakeValue:
    def __init__(self, val: str = "") -> None:
        self.CurrentValue = val


class _FakeScrollItem:
    def ScrollIntoView(self) -> None:
        return None


class _FakeRect:
    def __init__(self, x: int, y: int, w: int, h: int) -> None:
        self.left = x
        self.top = y
        self.right = x + w
        self.bottom = y + h


class FakeUiaNode:
    """Minimal UIA3 node mock matching comtypes property/pattern interface."""

    def __init__(
        self,
        ct: int,
        *,
        name: str = "",
        aid: str = "",
        value: str = "",
        default_action: str = "",
        bounds: tuple[int, int, int, int] = (0, 0, 0, 0),
        offscreen: bool = False,
        children: list["FakeUiaNode"] | None = None,
        on_action=None,
    ) -> None:
        self.CurrentControlType = ct
        self.CurrentName = name
        self.CurrentAutomationId = aid
        self.CurrentIsOffscreen = 1 if offscreen else 0
        self.CurrentBoundingRectangle = _FakeRect(*bounds)
        self._value = value
        self._default_action = default_action
        self._on_action = on_action
        self.children = list(children or [])
        self.action_count = 0

    def _trigger(self) -> None:
        self.action_count += 1
        if callable(self._on_action):
            self._on_action(self)

    def GetCurrentPattern(self, pattern_id: int):
        if pattern_id == be.PAT_LEGACY:
            return _FakeLegacy(self._default_action, on_action=self._trigger)
        if pattern_id == be.PAT_VALUE and self._value:
            return _FakeValue(self._value)
        if pattern_id == be.PAT_SCROLL_ITEM:
            return _FakeScrollItem()
        return None


class FakeWalker:
    """RawViewWalker mock over FakeUiaNode trees."""

    def __init__(self) -> None:
        self._parents: dict[int, tuple[FakeUiaNode, int]] = {}

    def _index(self, node: FakeUiaNode) -> None:
        for idx, child in enumerate(node.children):
            self._parents[id(child)] = (node, idx)
            self._index(child)

    def GetFirstChildElement(self, node: FakeUiaNode):
        self._index(node)
        return node.children[0] if node.children else None

    def GetNextSiblingElement(self, node: FakeUiaNode):
        parent_info = self._parents.get(id(node))
        if parent_info is None:
            return None
        parent, idx = parent_info
        return parent.children[idx + 1] if idx + 1 < len(parent.children) else None


def _make_card_group(name: str, expected_role: str, greeting_label: str = "打招呼") -> FakeUiaNode:
    return FakeUiaNode(
        be.CT_GROUP,
        default_action="点击",
        bounds=(192, 200, 800, 260),
        children=[
            FakeUiaNode(be.CT_IMAGE, bounds=(210, 220, 64, 64)),
            FakeUiaNode(be.CT_TEXT, name=name, bounds=(290, 220, 120, 24)),
            FakeUiaNode(be.CT_TEXT, name="26岁", bounds=(290, 250, 60, 20)),
            FakeUiaNode(be.CT_TEXT, name=expected_role, bounds=(290, 280, 200, 20)),
            FakeUiaNode(be.CT_BUTTON, name=greeting_label, default_action="按", bounds=(860, 220, 100, 36)),
        ],
    )


def _make_recommend_doc(
    current_job: str,
    cards: list[FakeUiaNode],
    *,
    dropdown_open: bool = False,
    dropdown_options: list[tuple[str, object]] | None = None,
    on_selector_click=None,
    empty_hint: str = "",
) -> FakeUiaNode:
    selector = FakeUiaNode(
        be.CT_GROUP,
        default_action="点击",
        bounds=(725, 80, 819, 64),
        on_action=on_selector_click,
        children=[
            FakeUiaNode(be.CT_TEXT, name=current_job, bounds=(740, 95, 740, 32)),
        ],
    )
    sub_tabs = FakeUiaNode(
        be.CT_LIST,
        bounds=(192, 79, 281, 67),
        children=[
            FakeUiaNode(be.CT_LIST_ITEM, name="推荐", default_action="点击", bounds=(192, 79, 60, 67)),
            FakeUiaNode(be.CT_LIST_ITEM, name="精选牛人", default_action="点击", bounds=(303, 79, 59, 67)),
            FakeUiaNode(be.CT_LIST_ITEM, name="新牛人", default_action="点击", bounds=(413, 79, 60, 67)),
        ],
    )
    header = FakeUiaNode(
        be.CT_GROUP,
        aid="headerWrap",
        bounds=(192, 79, 1640, 68),
        children=[sub_tabs, selector],
    )
    rows: list[FakeUiaNode] = []
    for i in range(0, len(cards), 2):
        rows.append(
            FakeUiaNode(
                be.CT_LIST_ITEM,
                bounds=(192, 178 + (i // 2) * 280, 1640, 260),
                children=cards[i : i + 2],
            )
        )
    rec_list = FakeUiaNode(
        be.CT_GROUP,
        aid="recommend-list",
        bounds=(192, 178, 1640, 1000),
        children=[FakeUiaNode(be.CT_LIST, bounds=(192, 178, 1640, 1000), children=rows)],
    )
    doc_children: list[FakeUiaNode] = [header, rec_list]
    if empty_hint:
        doc_children.append(FakeUiaNode(be.CT_TEXT, name=empty_hint, bounds=(600, 400, 300, 30)))
    if dropdown_open and dropdown_options:
        dd_items = []
        for idx, (label, cb) in enumerate(dropdown_options):
            dd_items.append(
                FakeUiaNode(
                    be.CT_LIST_ITEM,
                    default_action="点击",
                    bounds=(744, 240 + idx * 82, 791, 82),
                    on_action=cb,
                    children=[FakeUiaNode(be.CT_TEXT, name=label, bounds=(760, 255 + idx * 82, 700, 30))],
                )
            )
        doc_children.append(FakeUiaNode(be.CT_LIST, bounds=(744, 240, 791, 82 * len(dd_items)), children=dd_items))
    return FakeUiaNode(be.CT_DOCUMENT, name="推荐牛人", bounds=(192, 67, 1700, 1435), children=doc_children)


class FakeLiveBossBackend:
    """Simulates BOSS Electron v1.7.5 state transitions: Jobs -> Recommend -> Delayed Cards -> Job Switch."""

    def __init__(self, *, initial_module: str = "jobs", delayed_card_polls: int = 2) -> None:
        self.module = initial_module
        self.recommend_polls = 0
        self.delayed_card_polls = delayed_card_polls
        self.dropdown_open = False
        self.current_job = "旧岗位标题 _ 示例公司A _ 宁波 5000-6000元/月"
        self.target_job = "示例操作工白班计时6K _ 示例公司B _ 宁波 5600-6500元/月"
        self.nav_recommend_clicks = 0
        self.job_switch_clicks = 0
        self.walker = FakeWalker()
        self.no_cards_mode = False

    def list_boss_processes(self):
        return [be.ProcessInfo(pid=1001, exe="boss-zhipin.exe")]

    def list_top_windows(self, pids):
        return [
            be.WindowInfo(
                hwnd=0x16C0E42,
                pid=1001,
                exe="boss-zhipin.exe",
                class_name="Chrome_WidgetWin_0",
                title="BOSS直聘",
                is_visible=True,
                is_iconic=False,
                is_zoomed=False,
                is_foreground=True,
                width=1895,
                height=1516,
                rect=(0, 0, 1895, 1516),
                dwm_rect=(0, 0, 1895, 1516),
                dpi=168,
                monitor_device=r"\\.\DISPLAY1",
                monitor_work=(0, 0, 2560, 1516),
                is_on_primary_monitor=True,
            )
        ]

    def list_render_child_hwnds(self, hwnd):
        return []

    def get_raw_view_walker(self):
        return self.walker

    def list_display_monitors(self):
        return [{"device": r"\\.\DISPLAY1", "is_primary": True, "rect": (0, 0, 2560, 1600), "work_rect": (0, 0, 2560, 1516)}]

    def _on_click_recommend_nav(self, _node) -> None:
        self.nav_recommend_clicks += 1
        self.module = "recommend"
        self.recommend_polls = 0

    def _on_click_selector(self, _node) -> None:
        self.dropdown_open = not self.dropdown_open

    def _make_option_cb(self, label: str):
        def _cb(_node) -> None:
            self.job_switch_clicks += 1
            self.current_job = label
            self.dropdown_open = False
        return _cb

    def _build_client_host_doc(self) -> FakeUiaNode:
        # Exact collapsed icon-only sidebar layout observed on live BOSS Electron v1.7.5 (1895px @ 175% DPI):
        # nav_recommend has empty Name and empty Value/href, strictly between nav_chat and menu-geeksearch!
        return FakeUiaNode(
            be.CT_DOCUMENT,
            name="BOSS直聘",
            children=[
                FakeUiaNode(
                    be.CT_LIST,
                    bounds=(1, 328, 101, 78),
                    children=[
                        FakeUiaNode(
                            be.CT_HYPERLINK,
                            name="10",
                            value="https://www.zhipin.com/web/client/index",
                            default_action="略过",
                            bounds=(12, 328, 101, 78),
                        )
                    ],
                ),
                FakeUiaNode(
                    be.CT_LIST,
                    bounds=(1, 413, 101, 78),
                    children=[
                        FakeUiaNode(
                            be.CT_HYPERLINK,
                            name="",
                            value="",
                            default_action="略过",
                            bounds=(12, 413, 101, 78),
                            on_action=self._on_click_recommend_nav,
                        )
                    ],
                ),
                FakeUiaNode(
                    be.CT_LIST,
                    aid="menu-geeksearch",
                    bounds=(1, 497, 101, 79),
                    children=[
                        FakeUiaNode(
                            be.CT_HYPERLINK,
                            name="",
                            value="",
                            default_action="略过",
                            bounds=(12, 497, 101, 79),
                        )
                    ],
                ),
                FakeUiaNode(
                    be.CT_LIST,
                    bounds=(1, 582, 101, 78),
                    children=[
                        FakeUiaNode(
                            be.CT_HYPERLINK,
                            name="",
                            value="https://www.zhipin.com/web/client/job/list",
                            default_action="略过",
                            bounds=(12, 582, 101, 78),
                        )
                    ],
                ),
                FakeUiaNode(
                    be.CT_LIST,
                    bounds=(1, 835, 101, 79),
                    children=[
                        FakeUiaNode(
                            be.CT_HYPERLINK,
                            name="",
                            value="https://www.zhipin.com/web/client/data-recruit",
                            default_action="略过",
                            bounds=(12, 835, 101, 79),
                        )
                    ],
                ),
            ],
        )

    def find_documents_for_hwnd(self, hwnd):
        shell_doc = be.DocumentInfo(
            runtime_id=(42, 1),
            url="file:///C:/APP/BOSS/resources/app.asar/index.html#/main/webview",
            source_hwnd=hwnd,
            name="BOSS直聘",
            element=FakeUiaNode(be.CT_DOCUMENT, name="BOSS直聘"),
        )
        host_url = (
            "https://www.zhipin.com/web/client/recommend"
            if self.module == "recommend"
            else "https://www.zhipin.com/web/client/job/list"
        )
        client_doc = be.DocumentInfo(
            runtime_id=(42, 2),
            url=host_url,
            source_hwnd=hwnd,
            name="BOSS直聘",
            element=self._build_client_host_doc(),
        )
        docs = [shell_doc, client_doc]
        if self.module == "recommend":
            self.recommend_polls += 1
            if self.no_cards_mode:
                cards: list[FakeUiaNode] = []
                hint = "暂无推荐牛人"
            elif self.recommend_polls <= self.delayed_card_polls:
                cards = []
                hint = ""
            else:
                cards = [
                    _make_card_group("测试候选人甲", "操作工"),
                    _make_card_group("测试候选人乙", "检验员"),
                ]
                hint = ""
            rec_el = _make_recommend_doc(
                self.current_job,
                cards,
                dropdown_open=self.dropdown_open,
                dropdown_options=[
                    (self.current_job, self._make_option_cb(self.current_job)),
                    (self.target_job, self._make_option_cb(self.target_job)),
                ],
                on_selector_click=self._on_click_selector,
                empty_hint=hint,
            )
            docs.append(
                be.DocumentInfo(
                    runtime_id=(42, 3),
                    url="https://www.zhipin.com/web/frame/recommend/",
                    source_hwnd=hwnd,
                    name="推荐牛人",
                    element=rec_el,
                )
            )
        else:
            docs.append(
                be.DocumentInfo(
                    runtime_id=(42, 4),
                    url="https://www.zhipin.com/web/frame/job_v2/list",
                    source_hwnd=hwnd,
                    name="BOSS直聘",
                    element=FakeUiaNode(be.CT_DOCUMENT, name="BOSS直聘"),
                )
            )
        return docs


def _write_minimal_hr_profile(tmp_dir: Path) -> Path:
    template = (ENGINE_DIR / "templates" / "HR-JOB-TEMPLATE.md").read_text(encoding="utf-8")
    md = template.replace("{{岗位名称}}", "操作工").replace("### 1. 初筛词库\n", "### 1. 初筛词库\n\n操作工\n", 1)
    path = tmp_dir / "操作工.md"
    path.write_text(md, encoding="utf-8")
    return path


class TestRecommendNavigationAndJobSwitch(unittest.TestCase):
    def test_extract_left_nav_collapsed_icon_only_sidebar(self):
        backend = FakeLiveBossBackend(initial_module="jobs")
        adapter = be.BossElectronAdapter(backend=backend, sleep_fn=lambda _s: None)
        st = adapter.detect_state(ax_timeout_s=0.1)
        self.assertEqual(st["active_module"], "jobs")
        nav = adapter.extract_left_nav()
        self.assertIsNotNone(nav["nav_chat"])
        self.assertIsNotNone(nav["nav_recommend"], "Collapsed icon-only sidebar must locate nav_recommend")
        self.assertIsNotNone(nav["nav_search"])
        self.assertIsNotNone(nav["nav_jobs"])
        self.assertIsNotNone(nav["nav_data"])

    def test_ensure_recommend_page_navigates_and_waits_for_cards(self):
        backend = FakeLiveBossBackend(initial_module="jobs", delayed_card_polls=2)
        clock = [0.0]

        def fake_monotonic():
            clock[0] += 0.1
            return clock[0]

        adapter = be.BossElectronAdapter(
            backend=backend,
            sleep_fn=lambda _s: None,
            monotonic_fn=fake_monotonic,
        )
        res = adapter.ensure_recommend_page(timeout_s=8.0, poll_interval_s=0.1)
        self.assertTrue(res["ok"])
        self.assertTrue(res["navigated"])
        self.assertEqual(res["previous_module"], "jobs")
        self.assertEqual(res["active_module"], "recommend")
        self.assertTrue(res["recommend_frame_found"])
        self.assertTrue(res["header_found"])
        self.assertEqual(res["cards_count"], 2)
        self.assertEqual(backend.nav_recommend_clicks, 1)

    def test_refresh_clicks_only_live_recommend_header_and_matching_job(self):
        backend = FakeLiveBossBackend(initial_module="recommend")
        adapter = be.BossElectronAdapter(backend=backend, sleep_fn=lambda _s: None)
        adapter.detect_state()
        header = adapter._extract_live_recommend_header(adapter.bound_layers.recommend_frame)
        tabs = header["sub_tabs"]
        title = header["current_job_title"]
        self.assertTrue(title)
        self.assertFalse(adapter.refresh_recommend_tab("完全不同的岗位"))
        self.assertTrue(adapter.refresh_recommend_tab(title))
        self.assertEqual([t["element"].action_count for t in tabs], [1,0,0])
        self.assertEqual(backend.nav_recommend_clicks, 0)
        tabs[0]["element"].CurrentIsOffscreen = 1
        self.assertFalse(adapter.refresh_recommend_tab(title))

    def test_select_recommend_job_switches_dropdown_and_matches_prefix(self):
        self.assertGreater(
            be.match_recommend_job_title(
                "示例操作工白班计时6K _ 示例公司B _ 宁波 5600-6500元/月",
                "示例操作工白班计时6K",
            ),
            0,
        )
        backend = FakeLiveBossBackend(initial_module="recommend", delayed_card_polls=0)
        clock = [0.0]

        def fake_monotonic():
            clock[0] += 0.2
            return clock[0]

        adapter = be.BossElectronAdapter(
            backend=backend,
            sleep_fn=lambda _s: None,
            monotonic_fn=fake_monotonic,
        )
        adapter.detect_state(ax_timeout_s=0.1)
        sw = adapter.select_recommend_job("示例操作工白班计时6K", wait_cards_timeout_s=3.0, poll_interval_s=0.1)
        self.assertTrue(sw["ok"])
        self.assertTrue(sw["switched"])
        self.assertEqual(backend.job_switch_clicks, 1)
        self.assertIn("示例操作工白班计时6K", sw["current_job_title"])
        self.assertEqual(sw["cards_count"], 2)

        # Calling again with the already-selected job is a fast no-op
        sw2 = adapter.select_recommend_job("示例操作工白班计时6K")
        self.assertTrue(sw2["ok"])
        self.assertFalse(sw2["switched"])
        self.assertTrue(sw2["already_selected"])
        self.assertEqual(backend.job_switch_clicks, 1)

    def test_greeting_loop_auto_navigates_switches_job_and_emits_diagnostics_when_empty(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            profile = _write_minimal_hr_profile(tmp)
            db_path = tmp / "ledger.db"

            # Case 1: Starts on Jobs page -> auto navigates to Recommend -> switches mapped job -> finds cards
            backend = FakeLiveBossBackend(initial_module="jobs", delayed_card_polls=1)
            clock = [0.0]

            def fake_monotonic():
                clock[0] += 0.2
                return clock[0]

            adapter = be.BossElectronAdapter(
                backend=backend,
                sleep_fn=lambda _s: None,
                monotonic_fn=fake_monotonic,
            )
            logs: list[dict] = []
            cfg = loop_mod.LoopConfig(
                profile_path=profile,
                target=1,
                max_views=2,
                dry_run=True,
                db_path=db_path,
                boss_job_title="示例操作工白班计时6K",
                poll_interval_s=0.05,
                focus_quiet_seconds=0.0,
                empty_cards_retry_rounds=1,
            )
            loop = loop_mod.ElectronGreetingLoop(
                cfg,
                boss_adapter=adapter,
                on_log=logs.append,
                composition_visible_fn=lambda: False,
                foreground_window_fn=lambda: 0,
                sleep_fn=lambda _s: None,
                monotonic_fn=fake_monotonic,
            )
            # Verify navigation + job sync occur cleanly before card scan
            state_info = adapter.detect_state(ax_timeout_s=0.1)
            nav_res = loop._ensure_recommend_ready(state_info)
            self.assertTrue(nav_res["ok"])
            self.assertTrue(nav_res["navigated"])
            self.assertEqual(backend.nav_recommend_clicks, 1)
            self.assertEqual(backend.job_switch_clicks, 1)
            cards = adapter.extract_recommend_cards()
            self.assertEqual(len(cards), 2)

            # Case 2: Genuine empty recommend list logs detailed diagnostic info
            backend.no_cards_mode = True
            logs.clear()
            loop2 = loop_mod.ElectronGreetingLoop(
                loop_mod.LoopConfig(
                    profile_path=profile,
                    target=1,
                    max_views=2,
                    dry_run=True,
                    db_path=tmp / "ledger2.db",
                    boss_job_title="示例操作工白班计时6K",
                    poll_interval_s=0.01,
                    focus_quiet_seconds=0.0,
                    empty_cards_retry_rounds=1,
                ),
                boss_adapter=adapter,
                on_log=logs.append,
                composition_visible_fn=lambda: False,
                foreground_window_fn=lambda: 0,
                sleep_fn=lambda _s: None,
                monotonic_fn=fake_monotonic,
            )
            summary = loop2.run()
            self.assertEqual(summary.stop_reason, "no_recommend_cards")
            diag_logs = [e["message"] for e in logs if "no_recommend_cards_diagnostic" in e.get("message", "")]
            self.assertTrue(diag_logs, "Expected rich no_recommend_cards_diagnostic log")
            self.assertIn("active_module=recommend", diag_logs[0])
            self.assertIn("empty_hint='暂无推荐牛人'", diag_logs[0])
            self.assertIn("docs=3", diag_logs[0])


class TestDeepSeekModelsAndBetaVersion(unittest.TestCase):
    def test_deepseek_default_and_legacy_alias_compatibility(self):
        self.assertEqual(llm_client.DEFAULT_MODEL, "deepseek-flash")
        self.assertEqual(llm_client.DEEPSEEK_PRO_MODEL, "deepseek-v4-pro")
        self.assertEqual(llm_client.normalize_llm_model_name("deepseek-chat"), "deepseek-flash")
        self.assertEqual(llm_client.normalize_llm_model_name("deepseek-reasoner"), "deepseek-v4-pro")
        self.assertEqual(llm_client.normalize_llm_model_name("deepseek-flash"), "deepseek-flash")
        self.assertEqual(llm_client.normalize_llm_model_name("deepseek-v4-pro"), "deepseek-v4-pro")
        self.assertEqual(llm_client.normalize_llm_model_name("gpt-4o-mini"), "gpt-4o-mini")
        self.assertEqual(llm_client.LLMConfig(model="deepseek-chat").model, "deepseek-flash")
        self.assertEqual(llm_client.LLMConfig(model="deepseek-reasoner").model, "deepseek-v4-pro")

        self.assertEqual(cfg_mod.DEFAULT_SETTINGS["llm_model"], "deepseek-flash")
        self.assertEqual(cfg_mod.DEFAULT_LLM_PRESETS["deepseek"]["model"], "deepseek-flash")

        norm_profile = platform_client._normalize_ai_profile({"configured": True, "model": "deepseek-chat"})
        self.assertEqual(norm_profile["model"], "deepseek-flash")
        norm_pro = platform_client._normalize_ai_profile({"configured": True, "model": "deepseek-reasoner"})
        self.assertEqual(norm_pro["model"], "deepseek-v4-pro")

    def test_desktop_version_alignment(self):
        expected = "1.6.139"
        self.assertEqual(updater.APP_VERSION, expected)
        ver_json = json.loads((ENGINE_DIR / "version.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(ver_json["version"], expected)
        self.assertEqual(ver_json["channel"], "stable")
        self.assertEqual(ver_json["epoch"], 2)

        pkg_json = json.loads((ROOT / "apps" / "desktop" / "package.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(pkg_json["version"], expected)
        npm_lock = json.loads((ROOT / "apps/desktop/package-lock.json").read_text(encoding="utf-8"))
        self.assertEqual(npm_lock["version"], expected)
        self.assertEqual(npm_lock["packages"][""]["version"], expected)
        tauri_json = json.loads(
            (ROOT / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8-sig")
        )
        self.assertEqual(tauri_json["version"], expected)
        cargo_toml = (ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8-sig")
        self.assertIn(f'version = "{expected}"', cargo_toml)
        cargo_lock = (ROOT / "apps/desktop/src-tauri/Cargo.lock").read_text(encoding="utf-8")
        self.assertIn(f'name = "boss-hosting-desktop"\nversion = "{expected}"', cargo_lock)
        self.assertTrue(updater.requires_pair_preflight(expected))
        self.assertGreater(updater.compare_versions(expected, "0.0.2-beta.23"), 0)
        app_manifest = (ROOT / "apps" / "desktop" / "src-tauri" / "app.manifest").read_text(encoding="utf-8-sig")
        self.assertIn(f'version="{expected}.0"', app_manifest)


if __name__ == "__main__":
    unittest.main()
