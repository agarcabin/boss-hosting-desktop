"""0.3.1-beta.14 unit tests: BOSS first-launch maximize & virtual-only display resolution/DPI sync."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from adapters import boss_electron as be
import virtual_display as vdd


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, sec: float) -> None:
        self.sleeps.append(sec)
        self.now += sec


class _FakeWakeMaximizeBackend:
    def __init__(self, exe: Path, *, initially_running: bool = False, iconic: bool = False) -> None:
        self.exe = exe
        self.processes: list[be.ProcessInfo] = (
            [be.ProcessInfo(pid=300, exe="boss-zhipin.exe", path=str(exe))] if initially_running else []
        )
        self.windows: list[be.WindowInfo] = []
        self.docs_by_hwnd: dict[int, list[be.DocumentInfo]] = {}
        self.launched: list[Path] = []
        self.wake_calls: list[int] = []
        self.maximize_calls: list[int] = []
        self._poll_step = 0
        self._iconic = iconic
        if initially_running:
            self.windows = [
                be.WindowInfo(
                    hwnd=0x3102A,
                    pid=300,
                    class_name="Chrome_WidgetWin_0",
                    title="BOSS直聘",
                    is_visible=True,
                    is_iconic=iconic,
                    is_zoomed=False,
                    width=1200,
                    height=800,
                )
            ]
            self.docs_by_hwnd[0x3102A] = [
                be.DocumentInfo(runtime_id=(1, 2), url="https://www.zhipin.com/web/chat/recommend", source_hwnd=0x3102A)
            ]

    def list_boss_processes(self):
        return list(self.processes)

    def list_top_windows(self, pids):
        self._poll_step += 1
        # Simulate Electron splash (untitled) on first poll after launch, then real titled main window
        if self.launched and self._poll_step == 1:
            return [
                be.WindowInfo(
                    hwnd=0x99999,
                    pid=400,
                    class_name="Chrome_WidgetWin_0",
                    title="",
                    is_visible=True,
                    is_iconic=False,
                    is_zoomed=False,
                    width=500,
                    height=400,
                )
            ]
        return [w for w in self.windows if w.pid in pids]

    def list_window_documents(self, hwnd, **_kwargs):
        return list(self.docs_by_hwnd.get(hwnd, []))

    def find_documents_for_hwnd(self, hwnd):
        return list(self.docs_by_hwnd.get(hwnd, []))

    def list_render_child_hwnds(self, _hwnd):
        return []

    def list_display_monitors(self):
        return [
            {"index": 0, "is_primary": True, "device": r"\\.\DISPLAY1", "rect": [0, 0, 2560, 1600], "work_rect": [0, 0, 2560, 1516], "width": 2560, "height": 1600}
        ]

    def wake_window(self, hwnd: int) -> bool:
        self.wake_calls.append(hwnd)
        for w in self.windows:
            if w.hwnd == hwnd:
                w.is_iconic = False
                w.is_visible = True
        return True

    def maximize_window(self, hwnd: int) -> bool:
        self.maximize_calls.append(hwnd)
        for w in self.windows:
            if w.hwnd == hwnd:
                w.is_zoomed = True
                w.is_iconic = False
        return True

    def launch_exe(self, exe_path: Path) -> None:
        self.launched.append(Path(exe_path))
        self._poll_step = 0
        self.processes = [be.ProcessInfo(pid=400, exe="boss-zhipin.exe", path=str(exe_path))]
        self.windows = [
            be.WindowInfo(
                hwnd=0x4102A,
                pid=400,
                class_name="Chrome_WidgetWin_0",
                title="BOSS直聘",
                is_visible=True,
                is_iconic=False,
                is_zoomed=False,
                width=1280,
                height=860,
            )
        ]
        self.docs_by_hwnd[0x4102A] = [
            be.DocumentInfo(runtime_id=(2, 3), url="https://www.zhipin.com/web/chat/recommend", source_hwnd=0x4102A)
        ]

    def capture_print_window_bgra(self, _hwnd, flags=be.PW_RENDERFULLCONTENT):
        return b"", 0, 0


class BossLaunchMaximizeTests(unittest.TestCase):
    def test_wake_from_tray_skips_untitled_splash_and_maximizes_new_boss_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "boss-zhipin.exe"
            exe.write_bytes(b"stub")
            backend = _FakeWakeMaximizeBackend(exe, initially_running=False)
            clock = _FakeClock()
            adapter = be.BossElectronAdapter(
                backend=backend, exe_path=exe, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic
            )
            res = adapter.wake_from_tray(timeout_s=3.0, poll_interval_s=0.2)
            self.assertTrue(res["woke"])
            self.assertTrue(res["launched"])
            self.assertTrue(res["maximized"])
            self.assertEqual(backend.maximize_calls, [0x4102A])

    def test_wake_from_tray_wakes_iconic_existing_window_and_maximizes_without_relaunch(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "boss-zhipin.exe"
            exe.write_bytes(b"stub")
            backend = _FakeWakeMaximizeBackend(exe, initially_running=True, iconic=True)
            clock = _FakeClock()
            adapter = be.BossElectronAdapter(
                backend=backend, exe_path=exe, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic
            )
            res = adapter.wake_from_tray(timeout_s=3.0, poll_interval_s=0.2)
            self.assertTrue(res["woke"])
            self.assertTrue(res["reused_existing"])
            self.assertFalse(res["launched"])
            self.assertTrue(res["maximized"])
            self.assertEqual(backend.launched, [])
            self.assertEqual(backend.wake_calls, [0x3102A])
            self.assertEqual(backend.maximize_calls, [0x3102A])


class VirtualDisplaySyncTests(unittest.TestCase):
    def _make_monitors(self, sec_device: str, sec_w: int = 1920, sec_h: int = 1080) -> list[dict]:
        return [
            {
                "handle": 1,
                "device": r"\\.\DISPLAY1",
                "primary": True,
                "is_primary": True,
                "bounds": (0, 0, 2560, 1600),
                "work": (0, 0, 2560, 1516),
                "width": 2560,
                "height": 1600,
            },
            {
                "handle": 2,
                "device": sec_device,
                "primary": False,
                "is_primary": False,
                "bounds": (2560, 0, 2560 + sec_w, sec_h),
                "work": (2560, 0, 2560 + sec_w, sec_h),
                "width": sec_w,
                "height": sec_h,
            },
        ]

    def test_primary_display_is_never_modified(self):
        monitors = self._make_monitors(r"\\.\DISPLAY2")
        meta = {
            r"\\.\DISPLAY1": {
                "device": r"\\.\DISPLAY1",
                "adapter_string": "Parsec Virtual Display Adapter",  # even if spoofed, primary flag protects it
                "state_flags": vdd.DISPLAY_DEVICE_ATTACHED_TO_DESKTOP | vdd.DISPLAY_DEVICE_PRIMARY_DEVICE,
                "is_primary_flag": True,
            },
            r"\\.\DISPLAY2": {
                "device": r"\\.\DISPLAY2",
                "adapter_string": "NVIDIA GeForce RTX 4060",
                "state_flags": vdd.DISPLAY_DEVICE_ATTACHED_TO_DESKTOP,
                "is_primary_flag": False,
            },
        }
        res_writes = []
        dpi_writes = []
        res = vdd.sync_virtual_display_to_primary(
            monitors=monitors,
            target_device=r"\\.\DISPLAY1",
            device_metadata=meta,
            managed_devices=set(),
            ops={
                "apply_resolution": lambda *a: (res_writes.append(a) or True, 0),
                "set_dpi_scale": lambda *a: (dpi_writes.append(a) or True, 0),
            },
        )
        self.assertEqual(res["status"], "primary_display_protected")
        self.assertFalse(res["changed"])
        self.assertEqual(res_writes, [])
        self.assertEqual(dpi_writes, [])

    def test_physical_and_unknown_secondary_displays_are_strictly_untouched(self):
        for adapter_name, monitor_id in [
            ("NVIDIA GeForce RTX 4070", r"MONITOR\DELA123\4&1234"),
            ("Intel(R) UHD Graphics", r"MONITOR\LEN41A0\4&5678"),
            ("", ""),  # unknown device
        ]:
            monitors = self._make_monitors(r"\\.\DISPLAY2", sec_w=1920, sec_h=1080)
            meta = {
                r"\\.\DISPLAY1": {
                    "device": r"\\.\DISPLAY1",
                    "adapter_string": "Intel(R) Iris(R) Xe Graphics",
                    "state_flags": vdd.DISPLAY_DEVICE_ATTACHED_TO_DESKTOP | vdd.DISPLAY_DEVICE_PRIMARY_DEVICE,
                    "is_primary_flag": True,
                },
                r"\\.\DISPLAY2": {
                    "device": r"\\.\DISPLAY2",
                    "adapter_string": adapter_name,
                    "monitor_id": monitor_id,
                    "state_flags": vdd.DISPLAY_DEVICE_ATTACHED_TO_DESKTOP,
                    "is_primary_flag": False,
                },
            }
            res_writes = []
            dpi_writes = []
            res = vdd.sync_virtual_display_to_primary(
                monitors=monitors,
                device_metadata=meta,
                managed_devices=set(),
                ops={
                    "apply_resolution": lambda *a: (res_writes.append(a) or True, 0),
                    "set_dpi_scale": lambda *a: (dpi_writes.append(a) or True, 0),
                },
            )
            self.assertEqual(res["status"], "physical_monitor_untouched", adapter_name)
            self.assertFalse(res["changed"])
            self.assertTrue(res["physical_monitors_untouched"])
            self.assertEqual(res["physical_skipped"], [r"\\.\DISPLAY2"])
            self.assertEqual(res_writes, [])
            self.assertEqual(dpi_writes, [])

    def test_confirmed_virtual_displays_align_resolution_and_clamped_dpi_scale(self):
        for driver_name in (
            "Parsec Virtual Display Adapter",
            "IddSampleDriver Device HDR",
            "Virtual Display Driver",
            "MttVDD",
            "SudoMaker Virtual Display",
        ):
            monitors = self._make_monitors(r"\\.\DISPLAY2", sec_w=1920, sec_h=1080)
            meta = {
                r"\\.\DISPLAY1": {
                    "device": r"\\.\DISPLAY1",
                    "adapter_string": "AMD Radeon Graphics",
                    "state_flags": vdd.DISPLAY_DEVICE_ATTACHED_TO_DESKTOP | vdd.DISPLAY_DEVICE_PRIMARY_DEVICE,
                    "is_primary_flag": True,
                },
                r"\\.\DISPLAY2": {
                    "device": r"\\.\DISPLAY2",
                    "adapter_string": driver_name,
                    "state_flags": vdd.DISPLAY_DEVICE_ATTACHED_TO_DESKTOP,
                    "is_primary_flag": False,
                },
            }
            res_writes = []
            dpi_writes = []
            current_modes = {
                r"\\.\DISPLAY1": {"width": 2560, "height": 1600},
                r"\\.\DISPLAY2": {"width": 1920, "height": 1080},
            }
            dpi_sources = {
                # Primary: recommended 200% (min=-4), current 175% (cur=-1)
                r"\\.\DISPLAY1": {"device": r"\\.\DISPLAY1", "source_id": 0, "min_rel": -4, "cur_rel": -1, "max_rel": 2, "current_percent": 175},
                # Virtual: recommended 150% (min=-2), current 100% (cur=-2), max 200% (max=2) -> target 175% => rel=+1
                r"\\.\DISPLAY2": {"device": r"\\.\DISPLAY2", "source_id": 1, "min_rel": -2, "cur_rel": -2, "max_rel": 2, "current_percent": 100},
            }
            res = vdd.sync_virtual_display_to_primary(
                monitors=monitors,
                device_metadata=meta,
                managed_devices=set(),
                ops={
                    "get_current_mode": lambda d: current_modes[d],
                    "get_supported_modes": lambda _d: [(1920, 1080, 60), (2560, 1600, 60), (2560, 1440, 60)],
                    "apply_resolution": lambda d, w, h, f: (res_writes.append((d, w, h, f)) or True, 0),
                    "query_dpi_sources": lambda: dpi_sources,
                    "set_dpi_scale": lambda s, rel: (dpi_writes.append((s["device"], rel)) or True, 0),
                    "sleep": lambda _s: None,
                },
            )
            self.assertEqual(res["status"], "virtual_display_aligned", driver_name)
            self.assertTrue(res["changed"])
            self.assertEqual(res_writes, [(r"\\.\DISPLAY2", 2560, 1600, 60)])
            self.assertEqual(dpi_writes, [(r"\\.\DISPLAY2", 1)])
            self.assertEqual(res["virtual_targets"][0]["dpi_percent"], 175)

        # Verify strict clamping to [min_rel, max_rel]
        plan_hi = vdd.compute_dpi_scale_plan(target_percent=300, min_rel=-1, cur_rel=0, max_rel=2)
        self.assertEqual(plan_hi["target_rel"], 2)  # clamped to max_rel
        self.assertEqual(plan_hi["effective_percent"], 175)
        self.assertFalse(plan_hi["exact_match"])

        plan_lo = vdd.compute_dpi_scale_plan(target_percent=100, min_rel=-2, cur_rel=0, max_rel=2)
        self.assertEqual(plan_lo["target_rel"], -2)
        self.assertEqual(plan_lo["effective_percent"], 100)
        self.assertTrue(plan_lo["exact_match"])

    def test_already_aligned_virtual_display_is_idempotent_noop(self):
        monitors = self._make_monitors(r"\\.\DISPLAY2", sec_w=2560, sec_h=1600)
        meta = {
            r"\\.\DISPLAY1": {"device": r"\\.\DISPLAY1", "adapter_string": "Intel", "is_primary_flag": True},
            r"\\.\DISPLAY2": {"device": r"\\.\DISPLAY2", "adapter_string": "Parsec Virtual Display Adapter", "is_primary_flag": False},
        }
        res_writes = []
        dpi_writes = []
        res = vdd.sync_virtual_display_to_primary(
            monitors=monitors,
            device_metadata=meta,
            managed_devices={r"\\.\DISPLAY2"},
            ops={
                "get_current_mode": lambda _d: {"width": 2560, "height": 1600},
                "get_supported_modes": lambda _d: [(2560, 1600, 60)],
                "apply_resolution": lambda *a: (res_writes.append(a) or True, 0),
                "query_dpi_sources": lambda: {
                    r"\\.\DISPLAY1": {"device": r"\\.\DISPLAY1", "source_id": 0, "min_rel": -4, "cur_rel": -1, "max_rel": 2, "current_percent": 175},
                    r"\\.\DISPLAY2": {"device": r"\\.\DISPLAY2", "source_id": 1, "min_rel": -2, "cur_rel": 1, "max_rel": 2, "current_percent": 175},
                },
                "set_dpi_scale": lambda *a: (dpi_writes.append(a) or True, 0),
                "sleep": lambda _s: None,
            },
        )
        self.assertEqual(res["status"], "virtual_display_already_aligned")
        self.assertFalse(res["changed"])
        self.assertEqual(res_writes, [])
        self.assertEqual(dpi_writes, [])

    def test_missing_exact_resolution_selects_closest_working_fallback(self):
        picked = vdd.select_best_display_mode(
            [(800, 600, 60), (1920, 1080, 60), (2560, 1440, 60), (3840, 2160, 60)],
            2560,
            1600,
        )
        self.assertIsNotNone(picked)
        self.assertEqual((picked["width"], picked["height"], picked["exact"]), (2560, 1440, False))

        monitors = self._make_monitors(r"\\.\DISPLAY2", sec_w=1920, sec_h=1080)
        meta = {
            r"\\.\DISPLAY1": {"device": r"\\.\DISPLAY1", "adapter_string": "Intel", "is_primary_flag": True},
            r"\\.\DISPLAY2": {"device": r"\\.\DISPLAY2", "adapter_string": "Parsec Virtual Display Adapter", "is_primary_flag": False},
        }
        res_writes = []
        res = vdd.sync_virtual_display_to_primary(
            monitors=monitors,
            device_metadata=meta,
            managed_devices={r"\\.\DISPLAY2"},
            ops={
                "get_current_mode": lambda d: {"width": 2560, "height": 1600} if d.endswith("1") else {"width": 1920, "height": 1080},
                "get_supported_modes": lambda _d: [(1920, 1080, 60), (2560, 1440, 60)],
                "apply_resolution": lambda d, w, h, f: (res_writes.append((d, w, h, f)) or True, 0),
                "query_dpi_sources": lambda: {
                    r"\\.\DISPLAY1": {"device": r"\\.\DISPLAY1", "source_id": 0, "min_rel": -4, "cur_rel": -1, "max_rel": 2, "current_percent": 175},
                    r"\\.\DISPLAY2": {"device": r"\\.\DISPLAY2", "source_id": 1, "min_rel": -2, "cur_rel": 1, "max_rel": 2, "current_percent": 175},
                },
                "set_dpi_scale": lambda *_a: (True, 0),
                "sleep": lambda _s: None,
            },
        )
        self.assertEqual(res["status"], "virtual_display_align_fallback")
        self.assertEqual(res_writes, [(r"\\.\DISPLAY2", 2560, 1440, 60)])
        self.assertFalse(res["virtual_targets"][0]["resolution_exact"])

    def test_api_errors_degrade_safely_without_raising(self):
        monitors = self._make_monitors(r"\\.\DISPLAY2", sec_w=1920, sec_h=1080)
        meta = {
            r"\\.\DISPLAY1": {"device": r"\\.\DISPLAY1", "adapter_string": "Intel", "is_primary_flag": True},
            r"\\.\DISPLAY2": {"device": r"\\.\DISPLAY2", "adapter_string": "Parsec Virtual Display Adapter", "is_primary_flag": False},
        }
        res = vdd.sync_virtual_display_to_primary(
            monitors=monitors,
            device_metadata=meta,
            managed_devices={r"\\.\DISPLAY2"},
            ops={
                "get_current_mode": lambda d: {"width": 2560, "height": 1600} if d.endswith("1") else {"width": 1920, "height": 1080},
                "get_supported_modes": lambda _d: (_ for _ in ()).throw(PermissionError("access denied")),
                "query_dpi_sources": lambda: {
                    r"\\.\DISPLAY1": {"device": r"\\.\DISPLAY1", "source_id": 0, "min_rel": -4, "cur_rel": -1, "max_rel": 2, "current_percent": 175},
                    r"\\.\DISPLAY2": {"device": r"\\.\DISPLAY2", "source_id": 1, "min_rel": -2, "cur_rel": -2, "max_rel": 2, "current_percent": 100},
                },
                "set_dpi_scale": lambda *_a: (False, 5),
                "sleep": lambda _s: None,
            },
        )
        self.assertEqual(res["status"], "virtual_display_align_fallback")
        self.assertFalse(res["changed"])
        self.assertIn("access denied", res["virtual_targets"][0]["resolution_error"])
        self.assertIn("set_dpi_scale_failed:5", res["virtual_targets"][0]["dpi_error"])

    def test_ensure_vdd_config_resolution_preserves_fallbacks_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            xml_path = Path(tmp) / "vdd_settings.xml"
            xml_path.write_text(
                "<vdd_settings><resolutions><resolution><width>1920</width><height>1080</height><refresh_rate>60</refresh_rate></resolution></resolutions></vdd_settings>\n",
                encoding="utf-8",
            )
            r1 = vdd.ensure_vdd_config_resolution(xml_path, 2560, 1600, 60)
            self.assertTrue(r1["changed"])
            xml_text = xml_path.read_text(encoding="utf-8")
            self.assertIn("<width>1920</width>", xml_text)
            self.assertIn("<width>2560</width>", xml_text)
            self.assertIn("<height>1600</height>", xml_text)
            r2 = vdd.ensure_vdd_config_resolution(xml_path, 2560, 1600, 60)
            self.assertFalse(r2["changed"])
            self.assertEqual(r2["status"], "already_present")

            opt_path = Path(tmp) / "option.txt"
            opt_path.write_text("1\n1920, 1080, 60\n", encoding="utf-8")
            o1 = vdd.ensure_vdd_config_resolution(opt_path, 2560, 1600, 60)
            self.assertTrue(o1["changed"])
            opt_text = opt_path.read_text(encoding="utf-8")
            self.assertIn("1920, 1080, 60", opt_text)
            self.assertIn("2560, 1600, 60", opt_text)
            o2 = vdd.ensure_vdd_config_resolution(opt_path, 2560, 1600, 60)
            self.assertFalse(o2["changed"])
            self.assertEqual(o2["status"], "already_present")

    def test_self_check_wording_distinguishes_physical_untouched_vs_virtual_aligned(self):
        from hosting_sidecar.server import SidecarServer

        class _StubBoss:
            def list_display_monitors(self):
                return []

        srv = object.__new__(SidecarServer)
        srv.boss = _StubBoss()
        srv.provider = type("P", (), {"get_settings": lambda _s: {}})()
        srv.platform_client = type("C", (), {"can_use_cloud_ai": lambda _s: True, "can_use_cloud_rag": lambda _s: True})()
        srv._format_config_response = lambda *_a, **_kw: {"configured": True, "llm": {"model": "deepseek", "api_key_set": True}}
        srv._boss_state_summary = lambda st: st

        phys_monitors = [
            {"index": 0, "is_primary": True, "device": r"\\.\DISPLAY1", "width": 2560, "height": 1600},
            {"index": 1, "is_primary": False, "device": r"\\.\DISPLAY2", "width": 1920, "height": 1080},
        ]
        with patch.object(SidecarServer, "_physical_secondary_monitors", return_value=[phys_monitors[1]]):
            items_phys = srv._build_self_check_items(
                {
                    "state": "workbench_ready",
                    "main_process_count": 1,
                    "document_count": 2,
                    "monitors": phys_monitors,
                    "virtual_display_alignment": {"status": "physical_monitor_untouched"},
                }
            )
        disp_phys = next(i for i in items_phys if i["key"] == "secondary_display")
        self.assertIn("实体副屏不干涉", disp_phys["detail"])

        with patch.object(SidecarServer, "_physical_secondary_monitors", return_value=[]):
            items_virt = srv._build_self_check_items(
                {
                    "state": "workbench_ready",
                    "main_process_count": 1,
                    "document_count": 2,
                    "monitors": phys_monitors,
                    "virtual_display_alignment": {
                        "status": "virtual_display_aligned",
                        "virtual_targets": [{"device": r"\\.\DISPLAY2", "width": 2560, "height": 1600, "dpi_percent": 175}],
                    },
                }
            )
        disp_virt = next(i for i in items_virt if i["key"] == "secondary_display")
        self.assertIn("虚拟副屏已对齐主屏", disp_virt["detail"])
        self.assertIn("2560x1600 @ 175%", disp_virt["detail"])


if __name__ == "__main__":
    unittest.main()
