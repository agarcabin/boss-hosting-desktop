"""Offline unit tests for engine/adapters/boss_electron.py (Gate 0 contract)."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

from adapters import boss_electron as be  # noqa: E402


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class _FakeBackend:
    def __init__(self) -> None:
        self.processes: list[be.ProcessInfo] = []
        self.windows: list[be.WindowInfo] = []
        self.render_children: dict[int, list[int]] = {}
        self.docs_by_hwnd: dict[int, list[be.DocumentInfo]] = {}
        self.launched: list[Path] = []
        self.on_launch = None
        self.capture_result: tuple[bytes, int, int] = (b"", 0, 0)
        self.capture_flags_seen: list[int] = []
        self.doc_poll_counter = 0
        self.docs_ready_after_polls = 0

    def list_boss_processes(self) -> list[be.ProcessInfo]:
        return list(self.processes)

    def list_top_windows(self, pids: set[int]) -> list[be.WindowInfo]:
        return [w for w in self.windows if w.pid in pids]

    def list_render_child_hwnds(self, hwnd: int) -> list[int]:
        return list(self.render_children.get(hwnd, []))

    def find_documents_for_hwnd(self, hwnd: int) -> list[be.DocumentInfo]:
        self.doc_poll_counter += 1
        if self.doc_poll_counter <= self.docs_ready_after_polls:
            return []
        return list(self.docs_by_hwnd.get(hwnd, []))

    def launch_exe(self, exe_path: Path) -> None:
        self.launched.append(exe_path)
        if self.on_launch:
            self.on_launch()

    def capture_print_window_bgra(self, hwnd: int, flags: int = be.PW_RENDERFULLCONTENT) -> tuple[bytes, int, int]:
        self.capture_flags_seen.append(flags)
        return self.capture_result


def _make_rich_bgra(width: int = 80, height: int = 60) -> bytes:
    buf = bytearray(width * height * 4)
    for y in range(height):
        for x in range(width):
            off = (y * width + x) * 4
            buf[off] = (x * 7 + y * 3) % 256
            buf[off + 1] = (x * 5 + y * 11) % 256
            buf[off + 2] = (x * 13 + y * 2) % 256
            buf[off + 3] = 255
    return bytes(buf)


def _make_solid_bgra(value: int, width: int = 80, height: int = 60) -> bytes:
    return bytes([value, value, value, 255] * (width * height))


class _MockUiaNode:
    """Offline mock UIA3 node with empty CurrentClassName (Gate 0.5 MSAA Proxy behavior)."""

    def __init__(
        self,
        control_type: int,
        *,
        name: str = "",
        automation_id: str = "",
        bounds: dict[str, int] | None = None,
        is_offscreen: bool = False,
        legacy_action: str = "",
        value: str = "",
        scroll_item: bool = True,
        children: list["_MockUiaNode"] | None = None,
    ) -> None:
        self.CurrentControlType = control_type
        self.CurrentName = name
        self.CurrentClassName = ""  # Gate 0.5: 100% empty under MSAA Proxy!
        self.CurrentAutomationId = automation_id
        self.CurrentBoundingRectangle = bounds or {"x": 0, "y": 0, "width": 0, "height": 0}
        self.CurrentIsOffscreen = is_offscreen
        self._legacy_action = legacy_action
        self._value = value
        self._scroll_item = scroll_item
        self.scrolled_into_view = 0
        self.raw_children = list(children or [])

    def GetCurrentPattern(self, pattern_id: int):
        node = self
        if pattern_id == be.PAT_LEGACY:
            class _Legacy:
                CurrentDefaultAction = node._legacy_action

                def DoDefaultAction(self):
                    return None

            return _Legacy()
        if pattern_id == be.PAT_VALUE and self._value:
            class _Val:
                CurrentValue = node._value

            return _Val()
        if pattern_id == be.PAT_SCROLL_ITEM and self._scroll_item:
            class _ScrollItem:
                def ScrollIntoView(self):
                    node.scrolled_into_view += 1

            return _ScrollItem()
        return None


class _MockRawViewWalker:
    """Offline mock IUIAutomationTreeWalker mirroring RawViewWalker sibling iteration."""

    def __init__(self) -> None:
        self._parent_map: dict[int, tuple[list[_MockUiaNode], int]] = {}

    def _register(self, children: list[_MockUiaNode]) -> None:
        for idx, child in enumerate(children):
            self._parent_map[id(child)] = (children, idx)

    def GetFirstChildElement(self, element: _MockUiaNode):
        kids = element.raw_children
        if not kids:
            return None
        self._register(kids)
        return kids[0]

    def GetNextSiblingElement(self, element: _MockUiaNode):
        entry = self._parent_map.get(id(element))
        if not entry:
            return None
        siblings, idx = entry
        if idx + 1 >= len(siblings):
            return None
        return siblings[idx + 1]


class BossElectronAdapterTests(unittest.TestCase):
    def test_four_states_and_seamless_login_to_workbench_rebind(self):
        clock = _FakeClock()
        backend = _FakeBackend()
        adapter = be.BossElectronAdapter(backend=backend, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)

        # 1. not_running
        s0 = adapter.detect_state()
        self.assertEqual(s0["state"], "not_running")

        # 2. tray_hidden (main + daemon running, no eligible visible window)
        backend.processes = [
            be.ProcessInfo(pid=100, exe="boss-zhipin.exe", path=r"C:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe"),
            be.ProcessInfo(pid=101, exe="boss-zhipin-daemon.exe"),
        ]
        backend.windows = [
            be.WindowInfo(hwnd=0x3102A, pid=100, class_name="Chrome_WidgetWin_0", title="BOSS直聘", is_visible=False, width=2358, height=1491),
            be.WindowInfo(hwnd=0x7A09C2, pid=100, class_name="Chrome_WidgetWin_0", title="BOSS直聘", is_visible=True, width=81, height=65),
            be.WindowInfo(hwnd=0x120BD4, pid=100, class_name="Electron_NotifyIconHostWindow", title="", is_visible=False, width=0, height=0),
        ]
        s1 = adapter.detect_state()
        self.assertEqual(s1["state"], "tray_hidden")

        # 3. login_page (Chrome_WidgetWin_0 visible 627x921 with #/login)
        backend.windows.append(
            be.WindowInfo(hwnd=0x3B097E, pid=100, class_name="Chrome_WidgetWin_0", title="BOSS直聘", is_visible=True, width=627, height=921, dpi=168)
        )
        backend.docs_by_hwnd[0x3B097E] = [
            be.DocumentInfo(
                runtime_id=(42, 1),
                url="file:///C:/APP/BOSS/resources/app.asar/index.html#/login",
                source_hwnd=0x3B097E,
                provider_description="Microsoft: MSAA Proxy (IAccessible2)",
            )
        ]
        s2 = adapter.detect_state()
        self.assertEqual(s2["state"], "login_page")
        self.assertEqual(s2["window"]["hwnd"], 0x3B097E)
        self.assertFalse(s2["rebound"])

        # 4. workbench_ready after login: login window hides, pre-allocated 0x3102a becomes visible
        for w in backend.windows:
            if w.hwnd == 0x3B097E:
                w.is_visible = False
            if w.hwnd == 0x3102A:
                w.is_visible = True
        backend.render_children[0x3102A] = [0x290F1C]
        backend.docs_by_hwnd[0x3102A] = []
        backend.docs_by_hwnd[0x290F1C] = [
            be.DocumentInfo(runtime_id=(42, 10), url="file:///C:/APP/BOSS/resources/app.asar/index.html#/main/webview", source_hwnd=0x290F1C),
            be.DocumentInfo(runtime_id=(42, 11), url="https://www.zhipin.com/web/chat/recommend", source_hwnd=0x290F1C),
        ]
        s3 = adapter.detect_state()
        self.assertEqual(s3["state"], "workbench_ready")
        self.assertEqual(s3["window"]["hwnd"], 0x3102A)
        self.assertTrue(s3["rebound"])
        self.assertEqual(s3["previous_hwnd"], 0x3B097E)
        self.assertEqual(len(s3["documents"]), 2)

    def test_document_discovery_deduplicates_and_retries_axtree(self):
        clock = _FakeClock()
        backend = _FakeBackend()
        backend.docs_ready_after_polls = 2
        backend.render_children[0x3102A] = [0x290F1C]
        dup_doc = be.DocumentInfo(runtime_id=(42, 99), url="https://www.zhipin.com/web/chat/recommend", source_hwnd=0x3102A)
        backend.docs_by_hwnd[0x3102A] = [dup_doc]
        backend.docs_by_hwnd[0x290F1C] = [
            dup_doc,
            be.DocumentInfo(runtime_id=(42, 100), url="https://www.zhipin.com/web/frame/c-resume/", source_hwnd=0x290F1C),
        ]
        adapter = be.BossElectronAdapter(backend=backend, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)
        docs = adapter.discover_documents(0x3102A, timeout_s=2.0, poll_interval_s=0.2)
        self.assertEqual(len(docs), 2)
        self.assertEqual({d.runtime_id for d in docs}, {(42, 99), (42, 100)})
        self.assertEqual(clock.sleeps, [0.2])

    def test_wake_from_tray_single_instance_polling(self):
        clock = _FakeClock()
        backend = _FakeBackend()
        exe = Path(r"C:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe")
        backend.processes = [be.ProcessInfo(pid=200, exe="boss-zhipin.exe", path=str(exe))]

        def become_visible():
            backend.windows = [
                be.WindowInfo(hwnd=0x3102A, pid=200, class_name="Chrome_WidgetWin_1", title="BOSS直聘", is_visible=True, width=1200, height=800)
            ]
            backend.docs_by_hwnd[0x3102A] = [
                be.DocumentInfo(runtime_id=(1, 2), url="https://www.zhipin.com/web/chat/recommend", source_hwnd=0x3102A)
            ]

        backend.on_launch = become_visible
        adapter = be.BossElectronAdapter(backend=backend, exe_path=exe, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)
        res = adapter.wake_from_tray(timeout_s=5.0, poll_interval_s=0.2)
        self.assertTrue(res["woke"])
        self.assertEqual(res["state"], "workbench_ready")
        self.assertEqual(backend.launched, [exe])

    def test_uia3_action_dispatch_prefers_legacy_then_invoke_fallback(self):
        called = []

        class LegacyPat:
            def DoDefaultAction(self):
                called.append("legacy")

        class InvokePat:
            def Invoke(self):
                called.append("invoke")

        class BothElem:
            def GetCurrentPattern(self, pid):
                if pid == be.PAT_LEGACY:
                    return LegacyPat()
                if pid == be.PAT_INVOKE:
                    return InvokePat()
                return None

        res1 = be.dispatch_uia3_action(BothElem())
        self.assertEqual(res1["pattern_id"], be.PAT_LEGACY)
        self.assertEqual(called, ["legacy"])

        class InvokeOnlyElem:
            def GetCurrentPattern(self, pid):
                if pid == be.PAT_LEGACY:
                    raise RuntimeError("legacy_unavailable")
                if pid == be.PAT_INVOKE:
                    return InvokePat()
                return None

        called.clear()
        res2 = be.dispatch_uia3_action(InvokeOnlyElem())
        self.assertEqual(res2["pattern_id"], be.PAT_INVOKE)
        self.assertEqual(called, ["invoke"])

    def test_screenshot_print_window_flag_and_blank_flat_frame_fail_closed(self):
        backend = _FakeBackend()
        backend.processes = [be.ProcessInfo(pid=300, exe="boss-zhipin.exe")]
        backend.windows = [
            be.WindowInfo(hwnd=0x5000, pid=300, class_name="Chrome_WidgetWin_0", title="BOSS直聘", is_visible=True, width=1000, height=700)
        ]
        backend.docs_by_hwnd[0x5000] = [
            be.DocumentInfo(runtime_id=(7, 1), url="https://www.zhipin.com/web/chat/recommend", source_hwnd=0x5000)
        ]
        adapter = be.BossElectronAdapter(backend=backend)
        adapter.detect_state()

        backend.capture_result = (_make_solid_bgra(0), 80, 60)
        black = adapter.capture_window_frame()
        self.assertFalse(black["ok"])
        self.assertEqual(black["fallback_decision"], "review")
        self.assertEqual(backend.capture_flags_seen[-1], be.PW_RENDERFULLCONTENT)

        backend.capture_result = (_make_solid_bgra(255), 80, 60)
        white = adapter.capture_window_frame()
        self.assertFalse(white["ok"])
        self.assertEqual(white["fallback_decision"], "review")

        backend.capture_result = (_make_rich_bgra(), 80, 60)
        rich = adapter.capture_window_frame()
        self.assertTrue(rich["ok"])
        self.assertIsNone(rich["fallback_decision"])
        self.assertGreaterEqual(rich["stats"]["unique_luma_buckets"], 10)

    def test_pluggable_selectors_and_self_check(self):
        backend = _FakeBackend()
        backend.processes = [be.ProcessInfo(pid=300, exe="boss-zhipin.exe")]
        backend.windows = [
            be.WindowInfo(hwnd=0x5000, pid=300, class_name="Chrome_WidgetWin_0", title="BOSS直聘", is_visible=True, width=1000, height=700)
        ]
        backend.docs_by_hwnd[0x5000] = [
            be.DocumentInfo(
                runtime_id=(7, 1),
                url="https://www.zhipin.com/web/chat/recommend",
                source_hwnd=0x5000,
                provider_description="Microsoft: MSAA Proxy (IAccessible2)",
            )
        ]
        backend.capture_result = (_make_rich_bgra(), 80, 60)
        adapter = be.BossElectronAdapter(backend=backend)
        report = adapter.self_check(include_screenshot=True)
        self.assertTrue(report["healthy"])
        self.assertEqual(report["state"], "workbench_ready")
        self.assertTrue(report["msaa_proxy_detected"])
        self.assertTrue(report["screenshot_check"]["ok"])

        custom_table = {
            "schema_version": "gate0.5-verified/v2",
            "verified_post_login": True,
            "controls": {"greeting_button": {"names": ["打招呼"], "control_types": ["Button"]}},
        }
        adapter.register_selectors(custom_table)
        self.assertEqual(adapter.get_selector("greeting_button")["names"], ["打招呼"])
        report2 = adapter.self_check(include_screenshot=False)
        self.assertTrue(report2["selectors_verified_post_login"])

    def test_gate05_three_layer_document_routing_and_chat_module(self):
        backend = _FakeBackend()
        backend.processes = [be.ProcessInfo(pid=400, exe="boss-zhipin.exe")]
        backend.windows = [
            be.WindowInfo(
                hwnd=0x3102A,
                pid=400,
                class_name="Chrome_WidgetWin_0",
                title="BOSS直聘",
                is_visible=True,
                width=2358,
                height=1491,
                dpi=168,
                is_on_primary_monitor=False,
                monitor_device=r"\\.\DISPLAY2",
            )
        ]
        backend.render_children[0x3102A] = [0x290F1C]
        backend.docs_by_hwnd[0x290F1C] = [
            be.DocumentInfo(
                runtime_id=(42, 1),
                url="file:///C:/APP/BOSS/resources/app.asar/index.html#/main/webview",
                source_hwnd=0x290F1C,
                provider_description="Microsoft: MSAA Proxy (IAccessible2)",
            ),
            be.DocumentInfo(
                runtime_id=(42, 2),
                url="https://www.zhipin.com/web/client/recommend",
                source_hwnd=0x290F1C,
                provider_description="Microsoft: MSAA Proxy (IAccessible2)",
            ),
            be.DocumentInfo(
                runtime_id=(42, 3),
                url="https://www.zhipin.com/web/frame/recommend/?jobId=demo",
                source_hwnd=0x290F1C,
                provider_description="Microsoft: MSAA Proxy (IAccessible2)",
            ),
        ]
        backend.capture_result = (_make_rich_bgra(), 80, 60)
        adapter = be.BossElectronAdapter(backend=backend)
        state = adapter.detect_state()
        self.assertEqual(state["state"], "workbench_ready")
        self.assertEqual(state["active_module"], "recommend")
        layers = state["document_layers"]
        self.assertIn("#/main/webview", layers["layer0_shell"]["url"])
        self.assertEqual(layers["layer1_client_host"]["url"], "https://www.zhipin.com/web/client/recommend")
        self.assertEqual(layers["layer2_recommend_frame"]["url"], "https://www.zhipin.com/web/frame/recommend/")
        self.assertTrue(adapter.is_on_secondary_display())

        # Switch Layer 1 to /web/client/index (chat page)
        backend.docs_by_hwnd[0x290F1C] = [
            be.DocumentInfo(
                runtime_id=(42, 1),
                url="file:///C:/APP/BOSS/resources/app.asar/index.html#/main/webview",
                source_hwnd=0x290F1C,
            ),
            be.DocumentInfo(
                runtime_id=(42, 4),
                url="https://www.zhipin.com/web/client/index",
                source_hwnd=0x290F1C,
            ),
        ]
        chat_state = adapter.detect_state()
        self.assertEqual(chat_state["state"], "workbench_ready")
        self.assertEqual(chat_state["active_module"], "chat")

        # Verify self_check Gate 0.5 diagnostics & pending subviews
        report = adapter.self_check(include_screenshot=True)
        self.assertTrue(report["healthy"])
        self.assertTrue(report["selectors_verified_post_login"])
        self.assertEqual(report["selector_schema"], "gate0.5-verified-recommend/v2")
        self.assertEqual(report["scroll_strategy"], "scroll_item_into_view_first")
        self.assertIn("resume_overlay", report["pending_views"])
        self.assertIn("chat_index", report["pending_views"])
        self.assertEqual(report["screenshot_check"]["flags"], be.PW_RENDERFULLCONTENT)

    def test_gate05_raw_view_walker_two_column_cards_header_nav_and_scroll_item(self):
        walker = _MockRawViewWalker()

        # Build Layer 2 recommend frame with empty CurrentClassName everywhere
        left_card = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 394, "y": 190, "width": 976, "height": 260},
            children=[
                _MockUiaNode(be.CT_IMAGE, name="avatar"),
                _MockUiaNode(be.CT_TEXT, name="候选人甲"),
                _MockUiaNode(be.CT_TEXT, name="5年经验"),
                _MockUiaNode(be.CT_BUTTON, name="打招呼", legacy_action="按"),
            ],
        )
        right_card = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 1398, "y": 190, "width": 975, "height": 260},
            children=[
                _MockUiaNode(be.CT_IMAGE, name="avatar"),
                _MockUiaNode(be.CT_TEXT, name="候选人乙"),
                _MockUiaNode(be.CT_BUTTON, name="继续沟通", legacy_action="按"),
            ],
        )
        ad_row_group = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 394, "y": 470, "width": 1979, "height": 201},
            children=[
                _MockUiaNode(be.CT_TEXT, name="热搜牛人推荐"),
                _MockUiaNode(be.CT_LIST),
            ],
        )
        offscreen_card = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 394, "y": 1600, "width": 976, "height": 260},
            is_offscreen=True,
            children=[
                _MockUiaNode(be.CT_IMAGE),
                _MockUiaNode(be.CT_TEXT, name="候选人丙"),
                _MockUiaNode(be.CT_BUTTON, name="打招呼", legacy_action="按"),
            ],
        )
        empty_slot = _MockUiaNode(be.CT_GROUP, children=[_MockUiaNode(be.CT_TEXT, name="占位")])

        header_wrap = _MockUiaNode(
            be.CT_GROUP,
            automation_id="headerWrap",
            children=[
                _MockUiaNode(
                    be.CT_LIST,
                    children=[
                        _MockUiaNode(be.CT_LIST_ITEM, name="推荐", legacy_action="点击"),
                        _MockUiaNode(be.CT_LIST_ITEM, children=[_MockUiaNode(be.CT_TEXT, name="精选")]),
                        _MockUiaNode(be.CT_LIST_ITEM, children=[_MockUiaNode(be.CT_TEXT, name="最新")]),
                    ],
                ),
                _MockUiaNode(
                    be.CT_GROUP,
                    bounds={"x": 1266, "y": 91, "width": 819, "height": 64},
                    legacy_action="点击",
                    children=[_MockUiaNode(be.CT_TEXT, name="仓管_示例城市 6-8K")],
                ),
                _MockUiaNode(
                    be.CT_GROUP,
                    bounds={"x": 2244, "y": 91, "width": 129, "height": 64},
                    legacy_action="点击",
                    children=[_MockUiaNode(be.CT_TEXT, name="筛选")],
                ),
            ],
        )
        recommend_list = _MockUiaNode(
            be.CT_GROUP,
            automation_id="recommend-list",
            children=[
                _MockUiaNode(
                    be.CT_LIST,
                    children=[
                        _MockUiaNode(be.CT_LIST_ITEM, children=[left_card, right_card]),
                        _MockUiaNode(be.CT_LIST_ITEM, children=[ad_row_group]),
                        _MockUiaNode(be.CT_LIST_ITEM, is_offscreen=True, children=[offscreen_card, empty_slot]),
                    ],
                )
            ],
        )
        recommend_doc = _MockUiaNode(
            be.CT_DOCUMENT,
            children=[_MockUiaNode(be.CT_GROUP, automation_id="container", children=[header_wrap, recommend_list])],
        )

        # Extract 2-column grid cards via RawViewWalker (ad row and empty right slot filtered out!)
        adapter = be.BossElectronAdapter(backend=_FakeBackend())
        cards = adapter.extract_recommend_cards(recommend_doc, walker=walker)
        self.assertEqual(len(cards), 3)
        self.assertEqual((cards[0].row_index, cards[0].card_index, cards[0].greeted), (0, 0, False))
        self.assertEqual((cards[1].row_index, cards[1].card_index, cards[1].greeted), (0, 1, True))
        self.assertEqual((cards[2].row_index, cards[2].card_index, cards[2].is_offscreen), (2, 0, True))
        self.assertTrue(cards[2].scroll_item_supported)

        # Scroll offscreen card via Gate 0.5 default ScrollItemPattern (without ScrollPattern)
        scroll_res = adapter.scroll_into_view(cards[2].element)
        self.assertTrue(scroll_res["ok"])
        self.assertEqual(scroll_res["pattern_id"], be.PAT_SCROLL_ITEM)
        self.assertEqual(offscreen_card.scrolled_into_view, 1)

        # Header controls via headerWrap AutomationId
        header = adapter.extract_recommend_header(recommend_doc, walker=walker)
        self.assertTrue(header["found"])
        self.assertEqual(header["current_job_title"], "仓管_示例城市 6-8K")
        self.assertIsNotNone(header["job_selector"])
        self.assertIsNotNone(header["filter_button"])
        self.assertEqual([t["name"] for t in header["sub_tabs"]], ["推荐", "精选", "最新"])

        # Layer 1 left nav via menu-geeksearch + Hyperlink ValuePattern
        client_host_doc = _MockUiaNode(
            be.CT_DOCUMENT,
            children=[
                _MockUiaNode(be.CT_HYPERLINK, name="消息", value="https://www.zhipin.com/web/client/index"),
                _MockUiaNode(be.CT_HYPERLINK, name="推荐", value="https://www.zhipin.com/web/client/recommend"),
                _MockUiaNode(
                    be.CT_LIST,
                    automation_id="menu-geeksearch",
                    children=[_MockUiaNode(be.CT_LIST_ITEM, children=[_MockUiaNode(be.CT_HYPERLINK, name="搜索")])],
                ),
                _MockUiaNode(be.CT_HYPERLINK, name="职位", value="https://www.zhipin.com/web/client/job/list"),
            ],
        )
        nav = adapter.extract_left_nav(client_host_doc, walker=walker)
        self.assertIsNotNone(nav["nav_chat"])
        self.assertIsNotNone(nav["nav_recommend"])
        self.assertIsNotNone(nav["nav_search"])
        self.assertIsNotNone(nav["nav_jobs"])

    def test_recall_to_primary_clears_secondary_display_flag(self):
        backend = _FakeBackend()
        backend.processes = [be.ProcessInfo(pid=500, exe="boss-zhipin.exe")]
        backend.windows = [
            be.WindowInfo(
                hwnd=0x3102A,
                pid=500,
                class_name="Chrome_WidgetWin_0",
                title="BOSS直聘",
                is_visible=True,
                width=2358,
                height=1491,
                is_on_primary_monitor=False,
                monitor_device=r"\\.\DISPLAY2",
            )
        ]
        backend.docs_by_hwnd[0x3102A] = [
            be.DocumentInfo(runtime_id=(9, 1), url="https://www.zhipin.com/web/client/recommend", source_hwnd=0x3102A)
        ]
        adapter = be.BossElectronAdapter(backend=backend)
        adapter.detect_state()
        self.assertTrue(adapter.is_on_secondary_display())
        recalled = adapter.recall_to_primary()
        self.assertTrue(recalled["ok"])
        self.assertTrue(recalled["was_on_secondary_display"])
        self.assertEqual(recalled["display"], "主屏")
        self.assertFalse(adapter.is_on_secondary_display())


if __name__ == "__main__":
    unittest.main()
