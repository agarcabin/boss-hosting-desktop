"""Offline unit tests for engine/adapters/boss_electron.py (Gate 0 contract)."""
from __future__ import annotations

import copy
from pathlib import Path
import sys
from types import SimpleNamespace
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
        self.monitors: list[dict[str, object]] = [
            {
                "index": 0,
                "is_primary": True,
                "device": r"\\.\DISPLAY1",
                "rect": [0, 0, 2560, 1600],
                "work_rect": [0, 0, 2560, 1520],
                "width": 2560,
                "height": 1600,
                "work_width": 2560,
                "work_height": 1520,
            }
        ]
        self.moved_to_monitors: list[tuple[int, dict[str, object]]] = []

    def list_display_monitors(self) -> list[dict[str, object]]:
        return [dict(m) for m in self.monitors]

    def move_window_to_monitor(self, hwnd: int, target_monitor: dict[str, object]) -> dict[str, object]:
        self.moved_to_monitors.append((int(hwnd), dict(target_monitor)))
        on_primary = bool(target_monitor.get("is_primary"))
        return {
            "ok": True,
            "state": "moved",
            "hwnd": int(hwnd),
            "was_zoomed": False,
            "display_target": "primary" if on_primary else "secondary",
            "display": "主屏" if on_primary else "副屏",
            "on_secondary_display": not on_primary,
            "device": str(target_monitor.get("device") or ""),
        }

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
    def test_window_buttons_and_unsafe_renderer_points_are_never_clicked(self):
        for name in ("最小化", "最大化", "Minimize", "Restore Window"):
            with self.assertRaisesRegex(be.BossElectronError, "forbidden_window_command"):
                be.assert_safe_action_target(_MockUiaNode(be.CT_BUTTON, name=name))
        backend = be.Win32BossBackend()
        user = SimpleNamespace(GetAncestor=lambda *_: 1, IsWindowVisible=lambda _: True,
                               GetDpiForWindow=lambda _: 144)
        backend.get_window_rect = lambda _: (-1600, 0, 0, 900)
        self.assertFalse(backend._safe_render_click(user, 1, 1, -500, 200))
        self.assertFalse(backend._safe_render_click(user, 1, 2, -200, 60))
        self.assertFalse(backend._safe_render_click(user, 1, 2, 20, 500))
        self.assertTrue(backend._safe_render_click(user, 1, 2, -500, 200))

    def test_filtered_account_view_prunes_documents_but_keeps_ambiguous_labels(self):
        root = SimpleNamespace(CurrentControlType=be.CT_DOCUMENT)
        nested = SimpleNamespace(CurrentControlType=be.CT_DOCUMENT, parent=root)
        def label(parent, key):
            return SimpleNamespace(CurrentControlType=be.CT_GROUP, parent=parent,
                                   CurrentClassName="ui-dropmenu-label", CurrentIsOffscreen=False,
                                   CurrentAutomationId="bossAccountId:" + key)
        outer = label(root, "one")
        second = label(outer, "two")
        visited = []
        def first(node):
            visited.append(node)
            if node is nested:
                self.fail("nested business document must not be searched")
            return nested if node is root else second if node is outer else None
        view = SimpleNamespace(GetFirstChildElement=first,
                               GetNextSiblingElement=lambda node: outer if node is nested else None)
        walker = SimpleNamespace(GetParentElement=lambda node: node.parent)
        uia = SimpleNamespace(CreateTreeWalker=lambda _: view, CompareElements=lambda a,b: a is b,
                              CreateOrCondition=lambda *_: None, CreatePropertyCondition=lambda *_: None,
                              CreatePropertyConditionEx=lambda *_: None, CreateCacheRequest=SimpleNamespace,
                              RawViewCondition=None)
        backend = be.Win32BossBackend()
        backend._get_uia = lambda: uia
        doc = be.DocumentInfo((1,), "", 1, element=root)
        root.FindAllBuildCache = lambda *_: self.fail("unexpected fallback")
        self.assertEqual(be._extract_boss_account_id([doc], walker, backend.find_account_controls), "")
        self.assertEqual([id(n) for n in visited], [id(root), id(outer), id(second)])
        second.CurrentIsOffscreen = True
        self.assertEqual(be._extract_boss_account_id([doc], walker, backend.find_account_controls), "one")
        outer.CurrentAutomationId = "bossAccountId:changed"
        self.assertEqual(be._extract_boss_account_id([doc], walker, backend.find_account_controls), "changed")
        # An invalidated view discards partial matches and rechecks ownership.
        foreign = label(nested, "foreign")
        view.GetNextSiblingElement = lambda _: (_ for _ in ()).throw(RuntimeError("provider changed"))
        root.FindAllBuildCache = lambda *_: SimpleNamespace(Length=2, GetElement=[foreign, outer].__getitem__)
        self.assertEqual(be._extract_boss_account_id([doc], walker, backend.find_account_controls), "changed")

    def test_provider_account_query_stops_at_embedded_document(self):
        root = SimpleNamespace(CurrentControlType=be.CT_DOCUMENT)
        nested = SimpleNamespace(CurrentControlType=be.CT_DOCUMENT, parent=root)
        owned = SimpleNamespace(CurrentControlType=be.CT_GROUP, parent=root)
        foreign = SimpleNamespace(CurrentControlType=be.CT_GROUP, parent=nested)
        matches = [owned, nested, foreign]
        root.FindAllBuildCache = lambda *_: SimpleNamespace(Length=len(matches), GetElement=matches.__getitem__)
        backend = be.Win32BossBackend()
        backend._get_uia = lambda: SimpleNamespace(
            CreateCacheRequest=SimpleNamespace, RawViewCondition=None,
            CreatePropertyConditionEx=lambda *_: None, CompareElements=lambda a, b: a is b,
        )
        walker = SimpleNamespace(GetParentElement=lambda node: node.parent)
        self.assertEqual(backend.find_account_controls(root, walker), [owned])

    def test_provider_snapshot_is_reused_within_one_read_and_discarded_before_actions(self):
        source = SimpleNamespace(CurrentControlType=be.CT_DOCUMENT, BuildUpdatedCache=True)
        child = SimpleNamespace(CurrentName="live value")
        calls = []

        def snapshot(root):
            self.assertIs(root, source)
            calls.append(True)
            child.CachedName = child.CurrentName
            children = SimpleNamespace(Length=1, GetElement=lambda _: child)
            return SimpleNamespace(GetCachedChildren=lambda: children)

        adapter = be.BossElectronAdapter(backend=SimpleNamespace(snapshot_raw_tree=snapshot))
        with be.uia_observation(adapter):
            cached_child, = be.iter_raw_children(source)
            child.CurrentName = "updated value"
            self.assertEqual(be._element_name(cached_child), "live value")
            with be.uia_observation(adapter, reuse_current=True):
                self.assertEqual(be.iter_raw_children(source), [cached_child])
        self.assertEqual(calls, [True])
        self.assertEqual(be._element_name(cached_child), "updated value")
        with be.uia_observation(adapter):
            self.assertEqual(be._element_name(be.iter_raw_children(source)[0]), "updated value")
        self.assertEqual(calls, [True, True])

    def test_missing_overlay_walks_root_once_and_deep_dialog_still_opens(self):
        from unittest.mock import Mock
        walker = _MockRawViewWalker()
        walker.GetFirstChildElement = Mock(wraps=walker.GetFirstChildElement)
        root = _MockUiaNode(be.CT_DOCUMENT)
        self.assertIsNone(be.extract_resume_overlay(root, walker=walker))
        walker.GetFirstChildElement.assert_called_once_with(root)
        dialog = _MockUiaNode(be.CT_GROUP, automation_id="boss-dynamic-dialog-test")
        child = dialog
        for _ in range(7):
            child = _MockUiaNode(be.CT_GROUP, children=[child])
        root.raw_children = [child]
        self.assertIs(be.extract_resume_overlay(root, walker=walker).dialog_element, dialog)

    def test_nested_document_is_shared_only_inside_current_inspection(self):
        calls = []
        def document(key, children):
            node = SimpleNamespace(CurrentControlType=be.CT_DOCUMENT, BuildUpdatedCache=True,
                                   CachedControlType=be.CT_DOCUMENT, GetRuntimeId=lambda: (key,))
            node.GetCachedChildren = lambda: SimpleNamespace(Length=len(children), GetElement=children.__getitem__)
            return node
        embedded = document(2, [SimpleNamespace(CachedName="alert", CachedControlType=be.CT_TEXT)])
        outer, inner = document(1, [embedded]), document(2, [])
        docs = [be.DocumentInfo((i,), "", 1, element=node) for i, node in enumerate((outer, inner), 1)]
        def snapshot(node):
            calls.append(node)
            return copy.copy(node)
        boss = SimpleNamespace(backend=SimpleNamespace(snapshot_raw_tree=snapshot))
        with be.uia_observation(boss) as read:
            read.track_documents(docs)
            be.iter_raw_children(outer)
            self.assertEqual(be._element_name(be.iter_raw_children(inner)[0]), "alert")
            self.assertEqual(calls, [outer])
        with be.uia_observation(boss) as read:
            read.track_documents(docs)
            self.assertEqual(be.iter_raw_children(inner), [])
            self.assertEqual(calls, [outer, inner])

    def test_changed_live_sibling_is_not_used(self):
        backend = be.Win32BossBackend()
        backend._get_uia = lambda: SimpleNamespace(CompareElements=lambda a, b: False)
        walker = SimpleNamespace(GetPreviousSiblingElement=lambda _: object(),
                                 GetNextSiblingElement=lambda _: object())
        with self.assertRaisesRegex(be.BossElectronError, "resume_control_changed"):
            backend.live_peer(object(), walker)

    def test_reject_wrapper_and_reason_prompt_are_observed_without_dispatch(self):
        walker = _MockRawViewWalker()
        reject = _MockUiaNode(
            be.CT_GROUP, legacy_action="点击", children=[_MockUiaNode(be.CT_TEXT, name="不合适")],
        )
        root = _MockUiaNode(be.CT_DOCUMENT, children=[reject])
        adapter = be.BossElectronAdapter(backend=_FakeBackend())
        adapter._resolve_walker = lambda *_: walker
        adapter.bound_layers = be.DocumentLayers(
            recommend_frame=be.DocumentInfo(runtime_id=(1,), url="", source_hwnd=1, element=root),
        )
        with self.assertRaisesRegex(be.BossElectronError, "forbidden_destructive_control"):
            adapter.dispatch_action(reject)
        self.assertFalse(adapter.has_resume_rejection_prompt())
        root.raw_children.append(_MockUiaNode(be.CT_TEXT, name="选择原因，推荐更合适牛人"))
        self.assertTrue(adapter.has_resume_rejection_prompt())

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

    def test_wake_from_tray_launches_only_when_no_main_process(self):
        clock = _FakeClock()
        backend = _FakeBackend()
        exe = Path(r"C:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe")

        def become_visible():
            backend.processes = [be.ProcessInfo(pid=200, exe="boss-zhipin.exe", path=str(exe))]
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
        self.assertTrue(res["launched"])
        self.assertFalse(res["reused_existing"])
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

        class UncertainLegacyPat:
            def DoDefaultAction(self):
                called.append("legacy_uncertain")
                raise RuntimeError("dispatch outcome unknown")

        class UncertainLegacyElem(BothElem):
            def GetCurrentPattern(self, pid):
                if pid == be.PAT_LEGACY:
                    return UncertainLegacyPat()
                return super().GetCurrentPattern(pid)

        called.clear()
        with self.assertRaisesRegex(be.BossElectronError, "uia3_action_dispatch_failed:legacy"):
            be.dispatch_uia3_action(UncertainLegacyElem(), retry_after_dispatch=False)
        self.assertEqual(called, ["legacy_uncertain"])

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

        # Verify self_check Gate 0.6 diagnostics & verified/pending subviews
        report = adapter.self_check(include_screenshot=True)
        self.assertTrue(report["healthy"])
        self.assertTrue(report["selectors_verified_post_login"])
        self.assertEqual(report["selector_schema"], "gate0.6-verified-resume/v3")
        self.assertEqual(report["scroll_strategy"], "scroll_item_into_view_first")
        self.assertIn("resume_overlay", report["verified_views"])
        self.assertNotIn("resume_overlay", report["pending_views"])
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

        left_card.CurrentClassName = "candidate-card-wrap has-viewed"
        right_card.raw_children.append(_MockUiaNode(be.CT_TEXT, name="已查看", is_offscreen=True))
        refreshed = adapter.extract_recommend_cards(recommend_doc, walker=walker)
        self.assertEqual([card.already_viewed for card in refreshed], [True, False, False])
        left_card.CurrentClassName = "candidate-card-wrap"
        right_card.raw_children.append(_MockUiaNode(be.CT_TEXT, name="已查看"))
        refreshed = adapter.extract_recommend_cards(recommend_doc, walker=walker)
        self.assertEqual([card.already_viewed for card in refreshed], [False, True, False])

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

    def test_receipt_queries_only_visible_greeting_buttons_in_one_provider_request(self):
        visible = SimpleNamespace(CachedIsOffscreen=False, CachedName="继续沟通")
        controls = [visible, SimpleNamespace(CachedIsOffscreen=True, CachedName="打招呼"),
                    SimpleNamespace(CachedIsOffscreen=False, CachedName="关闭")]
        props = []
        calls = []
        uia = SimpleNamespace(CreatePropertyCondition=lambda *args: args, RawViewCondition=object(),
                              CreateCacheRequest=lambda: SimpleNamespace(AddProperty=props.append))
        def query(scope, condition, request):
            calls.append((scope, condition))
            return SimpleNamespace(Length=len(controls), GetElement=controls.__getitem__)
        dialog = SimpleNamespace(FindAllBuildCache=query)
        backend = SimpleNamespace(_get_uia=lambda: uia)
        result = be.Win32BossBackend.find_dialog_greeting_buttons(backend, dialog)
        self.assertEqual(result, [visible])
        self.assertEqual(calls, [(be.SCOPE_DESCENDANTS, (30003, be.CT_BUTTON))])
        self.assertEqual(props, [30005, 30022])

    def test_probe_bypasses_dialog_children_and_rechecks_live_controls(self):
        walker = _MockRawViewWalker()
        canvas = _MockUiaNode(be.CT_IMAGE, automation_id="resume",
                              bounds={"x": 1, "y": 2, "width": 90, "height": 80})
        canvas.GetRuntimeId = lambda: (10, 2)
        button = _MockUiaNode(be.CT_BUTTON, name="打招呼", legacy_action="按")
        modal = _MockUiaNode(be.CT_GROUP, automation_id="boss-dynamic-dialog-sample",
                             children=[canvas, button])
        modal.GetRuntimeId = lambda: (10, 1)
        root = _MockUiaNode(be.CT_DOCUMENT, children=[modal])
        adapter = be.BossElectronAdapter(backend=_FakeBackend())
        adapter.backend.get_raw_view_walker = lambda: walker
        adapter.bound_layers = SimpleNamespace(recommend_frame=root, resume_frame=None, client_host=None, shell=None)
        dialog = adapter.probe_resume_dialog()
        self.assertIs(dialog, modal)
        self.assertNotIn(id(canvas), walker._parent_map)
        ov = adapter.extract_resume_overlay(dialog=dialog)
        self.assertIs(ov.greeting_button, button)
        self.assertTrue(adapter.resume_control_current(dialog, ov, button))
        canvas.CurrentBoundingRectangle = {"x": 3, "y": 2, "width": 90, "height": 80}
        self.assertEqual(adapter.resume_surface_bounds(ov)["x"], 3)
        replacement = copy.copy(modal)
        replacement.GetRuntimeId = lambda: (10, 3)
        self.assertFalse(adapter.resume_control_current(replacement, ov, button))
        canvas.GetRuntimeId = lambda: (10, 4)
        self.assertIsNone(adapter.resume_surface_bounds(ov))
        self.assertFalse(adapter.resume_control_current(dialog, ov, button))

    def test_gate06_resume_overlay_selectors_relative_controls_and_destructive_guard(self):
        walker = _MockRawViewWalker()
        greet_btn = _MockUiaNode(
            be.CT_BUTTON,
            name="打招呼",
            bounds={"x": 1711, "y": 303, "width": 525, "height": 75},
            legacy_action="按",
        )
        report_group = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 1973, "y": 179, "width": 132, "height": 103},
            legacy_action="点击",
            children=[_MockUiaNode(be.CT_TEXT, name="举报")],
        )
        unsuitable_group = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 2104, "y": 179, "width": 132, "height": 103},
            legacy_action="点击",
            children=[_MockUiaNode(be.CT_TEXT, name="不合适")],
        )
        coworker_tab = _MockUiaNode(
            be.CT_TEXT,
            name="同事沟通进度",
            bounds={"x": 1711, "y": 420, "width": 140, "height": 32},
        )
        coworker_line = _MockUiaNode(
            be.CT_TEXT,
            name="2026-12-09 10:30 同事向Ta发起沟通",
            bounds={"x": 1711, "y": 460, "width": 320, "height": 28},
        )
        prev_group = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 530, "y": 813, "width": 56, "height": 56},
            legacy_action="点击",
        )
        next_group = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 2220, "y": 813, "width": 57, "height": 56},
            legacy_action="点击",
        )
        close_group = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 2242, "y": 134, "width": 46, "height": 46},
            legacy_action="点击",
            children=[_MockUiaNode(be.CT_IMAGE, is_offscreen=True)],
        )
        resume_img = _MockUiaNode(
            be.CT_IMAGE,
            automation_id="resume",
            bounds={"x": 508, "y": 123, "width": 1147, "height": 981},
            legacy_action="点击",
        )
        resume_doc_node = _MockUiaNode(
            be.CT_DOCUMENT,
            name="BOSS直聘",
            value="https://www.zhipin.com/web/frame/c-resume/?id=demo",
            bounds={"x": 508, "y": 123, "width": 1148, "height": 980},
            children=[
                _MockUiaNode(
                    be.CT_GROUP,
                    automation_id="resume",
                    bounds={"x": 508, "y": 123, "width": 1148, "height": 981},
                    children=[resume_img],
                )
            ],
        )
        dialog_node = _MockUiaNode(
            be.CT_GROUP,
            automation_id="boss-dynamic-dialog-1k9fskt91",
            bounds={"x": 508, "y": 123, "width": 1791, "height": 1435},
            children=[
                _MockUiaNode(
                    be.CT_GROUP,
                    bounds={"x": 508, "y": 123, "width": 1791, "height": 1435},
                    children=[
                        _MockUiaNode(be.CT_PANE, children=[resume_doc_node]),
                        _MockUiaNode(
                            be.CT_GROUP,
                            bounds={"x": 1654, "y": 123, "width": 645, "height": 1435},
                            children=[report_group, unsuitable_group, greet_btn, coworker_tab, coworker_line],
                        ),
                    ],
                ),
                prev_group,
                next_group,
                close_group,
            ],
        )
        recommend_doc = _MockUiaNode(be.CT_DOCUMENT, children=[dialog_node])

        adapter = be.BossElectronAdapter(backend=_FakeBackend())
        overlay = adapter.extract_resume_overlay(recommend_doc, walker=walker)
        self.assertIsNotNone(overlay)
        assert overlay is not None
        self.assertEqual(overlay.dialog_automation_id, "boss-dynamic-dialog-1k9fskt91")
        snapshots = []
        def snapshot(root):
            snapshots.append(root)
            def cache(node):
                result = copy.copy(node)
                result.live = node
                for prop in be._UIA_READ_PROPERTIES:
                    setattr(result, "Cached" + prop[7:], getattr(node, prop, None))
                children = [cache(child) for child in node.raw_children]
                result.GetCachedChildren = lambda: SimpleNamespace(Length=len(children), GetElement=children.__getitem__)
                result.GetCachedPropertyValue = lambda pid: node._value if pid == 30045 else ""
                return result
            return cache(root)
        dialog_node.BuildUpdatedCache = True
        adapter.backend.snapshot_raw_tree = snapshot
        sample = adapter.extract_resume_overlay(recommend_doc, walker=walker, identity_only=True)
        self.assertEqual(sample.identity_signature(), overlay.identity_signature())
        self.assertEqual(sample.capture_bounds(), overlay.capture_bounds())
        self.assertIsNot(sample.greeting_button, greet_btn)
        self.assertIs(adapter.extract_resume_overlay(recommend_doc, walker=walker).greeting_button, greet_btn)
        self.assertEqual(snapshots, [dialog_node])
        peers = []
        def reacquire(node, walker):
            peers.append(node.live)
            return node.live
        adapter.backend.live_peer = reacquire
        live = adapter.extract_resume_overlay(recommend_doc, walker=walker)
        self.assertIn(greet_btn, peers)
        self.assertIs(live.greeting_button, greet_btn)
        self.assertIs(live.close_button, close_group)
        self.assertIs(live.resume_canvas_element, resume_img)
        self.assertEqual(live.identity_signature(), overlay.identity_signature())
        def changed(node, walker):
            if node.live is greet_btn:
                greet_btn.CurrentName = "继续沟通"
            return node.live
        adapter.backend.live_peer = changed
        changed_overlay = adapter.extract_resume_overlay(recommend_doc, walker=walker)
        self.assertEqual(changed_overlay.greeting_button_name, "继续沟通")
        self.assertTrue(changed_overlay.greeted)
        greet_btn.CurrentName = "打招呼"
        del adapter.backend.live_peer
        self.assertIs(overlay.resume_canvas_element, resume_img)
        self.assertEqual(overlay.capture_bounds(), {"x": 508, "y": 123, "width": 1147, "height": 981})
        self.assertIs(overlay.greeting_button, greet_btn)
        self.assertEqual(overlay.greeting_button_name, "打招呼")
        self.assertFalse(overlay.greeted)
        self.assertIs(overlay.close_button, close_group)
        self.assertIsNone(overlay.next_button)
        self.assertIsNone(overlay.prev_button)
        dialog_node.raw_children.append(copy.copy(close_group))
        self.assertIsNone(adapter.extract_resume_overlay(recommend_doc, walker=walker).close_button)
        dialog_node.raw_children.pop()
        dialog_node.raw_children.remove(close_group)
        wide_dialog = dialog_node.CurrentBoundingRectangle
        dialog_node.CurrentBoundingRectangle = {"x": 393, "y": 123, "width": 2021, "height": 1435}
        inset = _MockUiaNode(be.CT_GROUP, bounds={"x": 508, "y": 123, "width": 1791, "height": 1435},
                             children=[close_group])
        dialog_node.raw_children.append(inset)
        self.assertIs(adapter.extract_resume_overlay(recommend_doc, walker=walker).close_button, close_group)
        dialog_node.raw_children.remove(inset)
        dialog_node.CurrentBoundingRectangle = wide_dialog
        close_group.CurrentClassName = "close-btn"
        shell = _MockUiaNode(be.CT_GROUP, children=[close_group])
        shell.CurrentClassName = "lib-standard-resume"
        dialog_node.raw_children.append(shell)
        self.assertIs(adapter.extract_resume_overlay(recommend_doc, walker=walker).close_button, close_group)
        self.assertIs(overlay.coworker_tab, coworker_tab)
        self.assertEqual(overlay.coworker_tab_name, "同事沟通进度")
        self.assertIn("2026-12-09 10:30 同事向Ta发起沟通", overlay.coworker_texts)

        # Verify selector registry carries Gate 0.6 metadata
        sel_dialog = adapter.get_selector("resume_dialog")
        self.assertEqual(sel_dialog["automation_id_prefix"], "boss-dynamic-dialog-")
        self.assertEqual(sel_dialog["resume_canvas_automation_id"], "resume")
        self.assertIn("举报", adapter.get_selector("forbidden_destructive_controls")["names"])

        # Hard destructive-control block prevents clicking 举报 or 不合适
        with self.assertRaises(be.BossElectronError):
            adapter.dispatch_action(report_group)
        with self.assertRaises(be.BossElectronError):
            adapter.dispatch_action(unsuitable_group)
        with self.assertRaises(be.BossElectronError):
            adapter.dispatch_action(_MockUiaNode(be.CT_BUTTON, name="删除"))

    def test_gate06_capture_region_frame_crop_and_black_screen_guard(self):
        backend = _FakeBackend()
        backend.processes = [be.ProcessInfo(pid=600, exe="boss-zhipin.exe")]
        backend.windows = [
            be.WindowInfo(
                hwnd=0x3102A,
                pid=600,
                class_name="Chrome_WidgetWin_0",
                title="BOSS直聘",
                is_visible=True,
                width=500,
                height=400,
                rect=(100, 50, 600, 450),
            )
        ]
        backend.docs_by_hwnd[0x3102A] = [
            be.DocumentInfo(runtime_id=(1, 1), url="https://www.zhipin.com/web/client/recommend", source_hwnd=0x3102A)
        ]
        adapter = be.BossElectronAdapter(backend=backend)
        adapter.detect_state()

        # Rich window -> cropped AutomationId="resume" region passes health check
        backend.capture_result = (_make_rich_bgra(500, 400), 500, 400)
        res_ok = adapter.capture_region_frame({"x": 120, "y": 70, "width": 120, "height": 100})
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["width"], 120)
        self.assertEqual(res_ok["height"], 100)
        self.assertEqual(res_ok["relative_crop"], {"x": 20, "y": 20, "width": 120, "height": 100})
        self.assertEqual(backend.capture_flags_seen[-1], be.PW_RENDERFULLCONTENT)

        # Black window -> cropped region fails closed to review
        backend.capture_result = (_make_solid_bgra(0, 500, 400), 500, 400)
        res_black = adapter.capture_region_frame({"x": 120, "y": 70, "width": 120, "height": 100})
        self.assertFalse(res_black["ok"])
        self.assertEqual(res_black["fallback_decision"], "review")
        self.assertIsNone(res_black["bgra"])

    def test_resolve_card_open_target_selects_clickable_body_and_blocks_action_bar(self):
        walker = _MockRawViewWalker()

        # Mirror exact live BOSS Electron v1.7.5.1078 RawView card subtree:
        # outer Group has "点击祖先实体" (unresponsive), child 0 Group has "点击" + avatar + texts,
        # child 1 Group is the right action bar with small icon Groups + Button("打招呼").
        avatar_group = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 143, "y": 122, "width": 51, "height": 51},
            legacy_action="点击",
            children=[_MockUiaNode(be.CT_IMAGE, bounds={"x": 143, "y": 122, "width": 51, "height": 51})],
        )
        body_group = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 137, "y": 122, "width": 281, "height": 139},
            legacy_action="点击",
            children=[
                _MockUiaNode(be.CT_GROUP, legacy_action="点击祖先实体", children=[avatar_group]),
                _MockUiaNode(be.CT_TEXT, name="测试候选人"),
                _MockUiaNode(be.CT_TEXT, name="刚刚活跃"),
                _MockUiaNode(be.CT_TEXT, name="5年经验"),
            ],
        )
        greet_btn = _MockUiaNode(
            be.CT_BUTTON,
            name="打招呼",
            bounds={"x": 451, "y": 127, "width": 97, "height": 34},
            legacy_action="按",
        )
        greet_wrapper = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 451, "y": 127, "width": 97, "height": 34},
            legacy_action="点击",
            children=[greet_btn],
        )
        icon_btn_1 = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 371, "y": 132, "width": 24, "height": 23},
            legacy_action="点击",
        )
        icon_btn_2 = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 411, "y": 132, "width": 24, "height": 23},
            legacy_action="点击",
        )
        action_bar_group = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 371, "y": 127, "width": 177, "height": 34},
            legacy_action="点击祖先实体",
            children=[icon_btn_1, icon_btn_2, greet_wrapper],
        )
        card_shell = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 110, "y": 102, "width": 466, "height": 181},
            legacy_action="点击祖先实体",
            children=[body_group, action_bar_group],
        )

        # Offscreen card (0x0 bounds) with identical structure must also resolve to body_group
        offscreen_body = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 0, "y": 0, "width": 0, "height": 0},
            is_offscreen=True,
            legacy_action="点击",
            children=[_MockUiaNode(be.CT_IMAGE, is_offscreen=True), _MockUiaNode(be.CT_TEXT, name="离屏候选人")],
        )
        offscreen_greet = _MockUiaNode(be.CT_BUTTON, name="打招呼", legacy_action="按", is_offscreen=True)
        offscreen_card = _MockUiaNode(
            be.CT_GROUP,
            is_offscreen=True,
            legacy_action="点击祖先实体",
            children=[
                offscreen_body,
                _MockUiaNode(be.CT_GROUP, legacy_action="点击祖先实体", children=[offscreen_greet]),
            ],
        )

        # Deeper nested clickable candidate-name Hyperlink when direct body wrapper has "点击祖先实体"
        name_link = _MockUiaNode(
            be.CT_HYPERLINK,
            name="嵌套候选人",
            bounds={"x": 220, "y": 320, "width": 90, "height": 24},
            legacy_action="点击",
        )
        nested_card = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 110, "y": 300, "width": 466, "height": 181},
            legacy_action="点击祖先实体",
            children=[
                _MockUiaNode(
                    be.CT_GROUP,
                    legacy_action="点击祖先实体",
                    children=[_MockUiaNode(be.CT_IMAGE), name_link],
                ),
                _MockUiaNode(
                    be.CT_GROUP,
                    legacy_action="点击祖先实体",
                    children=[_MockUiaNode(be.CT_BUTTON, name="打招呼", legacy_action="按")],
                ),
            ],
        )

        recommend_doc = _MockUiaNode(
            be.CT_DOCUMENT,
            children=[
                _MockUiaNode(
                    be.CT_GROUP,
                    automation_id="recommend-list",
                    children=[
                        _MockUiaNode(
                            be.CT_LIST,
                            children=[
                                _MockUiaNode(be.CT_LIST_ITEM, children=[card_shell, offscreen_card]),
                                _MockUiaNode(be.CT_LIST_ITEM, children=[nested_card]),
                            ],
                        )
                    ],
                )
            ],
        )

        adapter = be.BossElectronAdapter(backend=_FakeBackend())
        cards = adapter.extract_recommend_cards(recommend_doc, walker=walker)
        self.assertEqual(len(cards), 3)

        # Only the chosen card should incur live action-pattern probes.
        from electron_greeting_loop import ElectronGreetingLoop
        from unittest.mock import patch
        adapter.bound_layers = be.DocumentLayers(recommend_frame=recommend_doc)
        adapter.backend.get_raw_view_walker = lambda: walker
        with patch.object(be, "resolve_card_open_target", wraps=be.resolve_card_open_target) as resolve:
            scan_costs = []
            loop = SimpleNamespace(boss=adapter, _observe_list_cost=lambda *args: scan_costs.append(args))
            light = ElectronGreetingLoop._scan_greeting_cards(loop)
            self.assertEqual(len(scan_costs), 1)
            self.assertEqual([c.texts for c in light], [c.texts for c in cards])
            self.assertEqual([c.native_geek_id for c in light], [c.native_geek_id for c in cards])
            resolve.assert_not_called()
            self.assertIs(adapter.resolve_card_open_target(light[0]), body_group)
            resolve.assert_called_once()
        # Card 0: picks clickable body_group (card.0), NOT outer shell / action bar / greet button
        self.assertIs(cards[0].open_target, body_group)
        self.assertIs(adapter.resolve_card_open_target(cards[0], walker=walker), body_group)
        self.assertIsNot(cards[0].open_target, card_shell)
        self.assertIsNot(cards[0].open_target, action_bar_group)
        self.assertIsNot(cards[0].open_target, greet_wrapper)
        self.assertIsNot(cards[0].open_target, greet_btn)
        self.assertIsNot(cards[0].open_target, icon_btn_1)
        self.assertIsNot(cards[0].open_target, icon_btn_2)
        self.assertTrue(cards[0].to_summary()["has_open_target"])

        # Card 1 (offscreen): still resolves to offscreen_body
        self.assertIs(cards[1].open_target, offscreen_body)

        # Card 2 (nested): resolves to inner clickable name_link
        self.assertIs(cards[2].open_target, name_link)

        # Safety guard blocks clicking 打招呼 / 继续沟通 / action bar wrapper / 举报 / 不合适
        for forbidden in (
            greet_btn,
            greet_wrapper,
            action_bar_group,
            _MockUiaNode(be.CT_BUTTON, name="继续沟通", legacy_action="按"),
            _MockUiaNode(be.CT_GROUP, legacy_action="点击", children=[_MockUiaNode(be.CT_TEXT, name="举报")]),
            _MockUiaNode(be.CT_GROUP, legacy_action="点击", children=[_MockUiaNode(be.CT_TEXT, name="不合适")]),
        ):
            with self.assertRaises(be.BossElectronError):
                be.assert_safe_card_open_target(
                    forbidden,
                    card_root=card_shell,
                    action_button=greet_btn,
                    walker=walker,
                )

    def test_list_display_monitors_and_switch_display_dual_and_single_monitor(self):
        # 1. Module-level Win32 enumeration returns a list of well-formed monitor dicts (or [] headless)
        live_monitors = be.list_display_monitors()
        self.assertIsInstance(live_monitors, list)
        for m in live_monitors:
            for key in ("index", "is_primary", "rect", "work_rect", "width", "height"):
                self.assertIn(key, m)

        # 2. Single-monitor backend -> self_check reports secondary_display_available=False,
        #    switch_display returns friendly no_secondary_display without raising
        backend = _FakeBackend()
        backend.processes = [be.ProcessInfo(pid=700, exe="boss-zhipin.exe")]
        backend.windows = [
            be.WindowInfo(
                hwnd=0x4100,
                pid=700,
                class_name="Chrome_WidgetWin_0",
                title="BOSS直聘",
                is_visible=True,
                width=2358,
                height=1491,
                is_on_primary_monitor=True,
                monitor_device=r"\\.\DISPLAY1",
            )
        ]
        backend.docs_by_hwnd[0x4100] = [
            be.DocumentInfo(runtime_id=(11, 1), url="https://www.zhipin.com/web/client/recommend", source_hwnd=0x4100)
        ]
        adapter = be.BossElectronAdapter(backend=backend)
        sc_single = adapter.self_check(include_screenshot=False)
        self.assertEqual(sc_single["monitor_count"], 1)
        self.assertFalse(sc_single["secondary_display_available"])

        single_switch = adapter.switch_display()
        self.assertFalse(single_switch["ok"])
        self.assertEqual(single_switch["code"], "no_secondary_display")
        self.assertIn("1 块主显示器", single_switch["message"])
        self.assertEqual(single_switch["display_target"], "primary")
        self.assertFalse(single_switch["on_secondary_display"])
        self.assertEqual(backend.moved_to_monitors, [])

        # 3. Dual-monitor backend -> self_check reports secondary_display_available=True,
        #    switch_display moves BOSS to secondary and toggles back to primary
        backend.monitors.append(
            {
                "index": 1,
                "is_primary": False,
                "device": r"\\.\DISPLAY2",
                "rect": [2560, 0, 4480, 1080],
                "work_rect": [2560, 0, 4480, 1040],
                "width": 1920,
                "height": 1080,
                "work_width": 1920,
                "work_height": 1040,
            }
        )
        sc_dual = adapter.self_check(include_screenshot=False)
        self.assertEqual(sc_dual["monitor_count"], 2)
        self.assertTrue(sc_dual["secondary_display_available"])

        to_sec = adapter.switch_display()
        self.assertTrue(to_sec["ok"])
        self.assertEqual(to_sec["display_target"], "secondary")
        self.assertEqual(to_sec["display"], "副屏")
        self.assertTrue(to_sec["on_secondary_display"])
        self.assertTrue(adapter.is_on_secondary_display())
        self.assertEqual(len(backend.moved_to_monitors), 1)
        self.assertEqual(backend.moved_to_monitors[-1][0], 0x4100)
        self.assertEqual(backend.moved_to_monitors[-1][1]["device"], r"\\.\DISPLAY2")

        to_pri = adapter.switch_display()
        self.assertTrue(to_pri["ok"])
        self.assertEqual(to_pri["display_target"], "primary")
        self.assertEqual(to_pri["display"], "主屏")
        self.assertFalse(to_pri["on_secondary_display"])
        self.assertFalse(adapter.is_on_secondary_display())
        self.assertEqual(len(backend.moved_to_monitors), 2)
        self.assertEqual(backend.moved_to_monitors[-1][1]["device"], r"\\.\DISPLAY1")

    def test_fetch_published_jobs_real_adapter_uses_discover_documents_signature(self):
        """Regression test: real BossElectronAdapter.fetch_published_jobs() must call
        real discover_documents(hwnd, timeout_s=...) without invalid kwargs (e.g. ax_timeout_s)
        both directly on job/list and during nav_jobs -> 职位管理 navigation, as well as via
        SidecarServer boss.fetch_published_jobs and system.self_check."""
        import os
        import tempfile
        from unittest import mock

        from hosting_sidecar import protocol, server
        import config_provider
        import secrets_dpapi

        clock = _FakeClock()
        backend = _FakeBackend()
        walker = _MockRawViewWalker()
        backend.raw_view_walker = walker
        backend.processes = [be.ProcessInfo(pid=800, exe="boss-zhipin.exe")]
        backend.windows = [
            be.WindowInfo(
                hwnd=0x5200,
                pid=800,
                class_name="Chrome_WidgetWin_0",
                title="BOSS直聘",
                is_visible=True,
                width=1920,
                height=1040,
                is_on_primary_monitor=True,
                monitor_device=r"\\.\DISPLAY1",
            )
        ]

        job_list_el = _MockUiaNode(
            be.CT_DOCUMENT,
            children=[
                _MockUiaNode(
                    be.CT_LIST_ITEM,
                    children=[
                        _MockUiaNode(be.CT_TEXT, name="CNC操作员"),
                        _MockUiaNode(be.CT_TEXT, name="示例工厂"),
                        _MockUiaNode(be.CT_TEXT, name="苏州"),
                        _MockUiaNode(be.CT_TEXT, name="7-9K"),
                        _MockUiaNode(be.CT_TEXT, name="开放中"),
                    ],
                ),
            ],
        )

        # Case 1: Already on job/list document -> exercises discover_documents(win.hwnd, timeout_s=0.35)
        backend.docs_by_hwnd[0x5200] = [
            be.DocumentInfo(
                runtime_id=(42, 1),
                url="https://www.zhipin.com/web/client/job/list",
                source_hwnd=0x5200,
                element=job_list_el,
            )
        ]
        adapter = be.BossElectronAdapter(
            backend=backend,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
        )
        res = adapter.fetch_published_jobs(allow_navigation=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["source"], "job_management")
        self.assertEqual(res["total_count"], 1)
        self.assertEqual(res["jobs"][0]["title"], "CNC操作员")

        # Case 2: Start on Recommend page and click nav_jobs -> exercises BOTH discover_documents calls
        # (initial timeout_s=0.35 AND navigation poll timeout_s=0.25) with real discover_documents().
        switched_to_jobs = {"done": False}
        restored_to_rec = {"done": False}

        class _NavButtonNode(_MockUiaNode):
            def __init__(self, label: str, on_invoke):
                super().__init__(
                    be.CT_HYPERLINK,
                    name=label,
                    bounds={"x": 10, "y": 100, "width": 60, "height": 32},
                    legacy_action="press",
                )
                self._on_invoke = on_invoke

            def GetCurrentPattern(self, pattern_id: int):
                if pattern_id == be.PAT_LEGACY:
                    cb = self._on_invoke

                    class _Leg:
                        CurrentDefaultAction = "press"

                        def DoDefaultAction(self_inner):
                            cb()

                    return _Leg()
                return super().GetCurrentPattern(pattern_id)

        def _enter_jobs():
            switched_to_jobs["done"] = True
            backend.docs_by_hwnd[0x5200] = [
                be.DocumentInfo(
                    runtime_id=(42, 10),
                    url="https://www.zhipin.com/web/client/job/list",
                    source_hwnd=0x5200,
                    element=job_list_el,
                )
            ]

        def _restore_rec():
            restored_to_rec["done"] = True

        shell_el = _MockUiaNode(
            be.CT_DOCUMENT,
            children=[
                _NavButtonNode("推荐牛人", _restore_rec),
                _NavButtonNode("职位管理", _enter_jobs),
            ],
        )
        backend.docs_by_hwnd[0x5200] = [
            be.DocumentInfo(
                runtime_id=(42, 2),
                url="https://www.zhipin.com/web/client/recommend",
                source_hwnd=0x5200,
                element=shell_el,
            )
        ]

        res_nav = adapter.fetch_published_jobs(allow_navigation=True, wait_seconds=1.0)
        self.assertTrue(switched_to_jobs["done"])
        self.assertTrue(restored_to_rec["done"])
        self.assertTrue(res_nav["ok"])
        self.assertEqual(res_nav["source"], "job_management")
        self.assertEqual(res_nav["total_count"], 1)

        # Case 3: SidecarServer end-to-end with real BossElectronAdapter (self_check + boss.fetch_published_jobs)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configs = root / "configs"
            configs.mkdir(parents=True)
            state_dir = root / "state"
            state_dir.mkdir(parents=True)

            class _MemCipher:
                def protect(self, data: bytes) -> bytes:
                    return data

                def unprotect(self, data: bytes) -> bytes:
                    return data

            provider = config_provider.LocalDesktopConfigProvider(
                configs_root=configs,
                secrets_store=secrets_dpapi.SecretsStore(
                    state_dir / "secrets.dpapi",
                    cipher=_MemCipher(),
                ),
            )
            srv = server.SidecarServer(
                bearer_token=protocol.generate_bearer_token(),
                provider=provider,
                boss_adapter=adapter,
                db_path=state_dir / "ledger.db",
                reply_db_path=state_dir / "reply.db",
            )
            rpc_jobs = srv.dispatch("boss.fetch_published_jobs", {"allow_navigation": True})
            self.assertTrue(rpc_jobs["ok"])
            self.assertEqual(rpc_jobs["total_count"], 1)

            rpc_sc = srv.dispatch(
                "system.self_check",
                {
                    "include_screenshot": False,
                    "fetch_jobs": True,
                    "verify_display_switch": False,
                    "check_updates": False,
                },
            )
            self.assertEqual(rpc_sc["state"], "workbench_ready")
            self.assertEqual(len(rpc_sc["published_jobs"]), 1)

            # Case 4: BOSS exe discovery via BOSS_ZHIPIN_EXE and search directory fallback
            fake_install = root / "BOSS直聘" / "boss-zhipin"
            fake_install.mkdir(parents=True)
            fake_exe = fake_install / "boss-zhipin.exe"
            fake_exe.write_bytes(b"stub")
            with mock.patch.dict(os.environ, {"BOSS_ZHIPIN_EXE": str(fake_exe)}, clear=False):
                resolved = adapter.resolve_exe_path(processes=[])
                self.assertEqual(resolved, fake_exe)


if __name__ == "__main__":
    unittest.main()
