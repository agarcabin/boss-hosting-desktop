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


if __name__ == "__main__":
    unittest.main()
