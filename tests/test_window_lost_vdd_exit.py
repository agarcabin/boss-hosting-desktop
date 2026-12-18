"""Unit tests for window_lost auto-clear, live HWND recall, no-auto-switch VDD, and exit cleanup."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

import anomaly_monitor as am  # noqa: E402
import config_provider as cp  # noqa: E402
import secrets_dpapi  # noqa: E402
import virtual_display as vdd  # noqa: E402
from adapters import boss_electron as be  # noqa: E402
from hosting_sidecar import protocol  # noqa: E402
from hosting_sidecar.server import SidecarServer  # noqa: E402


def _rpc_call(conn, method: str, params: dict | None = None, req_id: int = 1):
    req = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
    conn.write_line(protocol.encode_message(req))
    events = []
    while True:
        raw = conn.read_line()
        assert raw is not None, "connection closed unexpectedly"
        msg = json.loads(raw.decode("utf-8"))
        if msg.get("id") == req_id:
            return msg, events
        events.append(msg)


class _MultiHwndBackend:
    """Simulates BOSS Electron with multiple auxiliary/hidden/offscreen/main HWNDs."""

    def __init__(self, monitors: list[dict], windows: list[be.WindowInfo]) -> None:
        self.processes = [be.ProcessInfo(pid=7001, exe="boss-zhipin.exe")]
        self.monitors = list(monitors)
        self.windows = list(windows)
        self.docs_by_hwnd: dict[int, list[be.DocumentInfo]] = {}
        self.recalled_hwnds: list[int] = []
        self.moved_calls: list[tuple[int, str]] = []

    def list_boss_processes(self):
        return list(self.processes)

    def list_top_windows(self, pids):
        return [w for w in self.windows if w.pid in pids]

    def list_render_child_hwnds(self, hwnd):
        return []

    def find_documents_for_hwnd(self, hwnd):
        return list(self.docs_by_hwnd.get(hwnd, []))

    def list_display_monitors(self):
        return [dict(m) for m in self.monitors]

    def move_window_to_monitor(self, hwnd: int, target_mon: dict):
        is_primary = bool(target_mon.get("is_primary"))
        self.moved_calls.append((hwnd, "primary" if is_primary else "secondary"))
        wr = tuple(target_mon.get("work_rect") or (0, 0, 1920, 1040))
        for w in self.windows:
            if w.hwnd == hwnd:
                w.is_on_primary_monitor = is_primary
                w.is_visible = True
                w.is_iconic = False
                w.monitor_work = wr
                w.rect = (wr[0] + 60, wr[1] + 40, wr[0] + 1340, wr[1] + 920)
                w.dwm_rect = w.rect
                w.monitor_device = str(target_mon.get("device") or "")
        return {
            "ok": True,
            "state": "moved",
            "hwnd": hwnd,
            "display_target": "primary" if is_primary else "secondary",
            "display": "主屏" if is_primary else "副屏",
            "on_secondary_display": not is_primary,
            "device": str(target_mon.get("device") or ""),
        }

    def recall_window_to_primary(self, hwnd: int):
        self.recalled_hwnds.append(hwnd)
        primary = next((m for m in self.monitors if m.get("is_primary")), self.monitors[0])
        wr = tuple(primary.get("work_rect") or (0, 0, 2560, 1520))
        for w in self.windows:
            if w.hwnd == hwnd:
                w.is_visible = True
                w.is_iconic = False
                w.is_on_primary_monitor = True
                w.is_foreground = True
                w.monitor_work = wr
                w.rect = (wr[0] + 80, wr[1] + 60, wr[0] + 1480, wr[1] + 960)
                w.dwm_rect = w.rect
                w.monitor_device = str(primary.get("device") or "")
        return {
            "ok": True,
            "hwnd": hwnd,
            "was_on_secondary_display": True,
            "moved_to_primary": True,
            "display": "主屏",
            "device": str(primary.get("device") or ""),
            "brought_to_foreground": True,
        }

    def launch_exe(self, exe_path):
        pass

    def capture_print_window_bgra(self, hwnd, flags=be.PW_RENDERFULLCONTENT):
        return b"", 0, 0


class WindowLostVddExitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.token = "a1b2c3d4" * 8
        self.provider = cp.LocalDesktopConfigProvider(
            configs_root=self.root / "Desktop" / "自动招呼" / "02 招呼配置",
            settings_file=self.root / "settings.json",
            secrets_store=secrets_dpapi.SecretsStore(self.root / "secrets.dpapi"),
        )
        self.primary_mon = {
            "index": 0,
            "is_primary": True,
            "device": r"\\.\DISPLAY1",
            "rect": [0, 0, 2560, 1600],
            "work_rect": [0, 0, 2560, 1520],
            "width": 2560,
            "height": 1600,
        }
        self.secondary_mon = {
            "index": 1,
            "is_primary": False,
            "device": r"\\.\DISPLAY2",
            "rect": [2560, 0, 4480, 1080],
            "work_rect": [2560, 0, 4480, 1040],
            "width": 1920,
            "height": 1080,
        }

    def test_multi_hwnd_prefers_real_boss_main_window_and_recovers_offscreen_window(self):
        helper_win = be.WindowInfo(
            hwnd=0x1001,
            pid=7001,
            class_name="Chrome_WidgetWin_1",
            title="",
            is_visible=True,
            width=1200,
            height=900,
            is_foreground=True,
            rect=(100, 100, 1300, 1000),
            is_on_primary_monitor=True,
        )
        # Main BOSS window stranded off-screen at x=2700 after virtual display closed
        stranded_main = be.WindowInfo(
            hwnd=0x2002,
            pid=7001,
            class_name="Chrome_WidgetWin_0",
            title="BOSS直聘",
            is_visible=True,
            width=1400,
            height=900,
            is_foreground=False,
            rect=(2700, 100, 4100, 1000),
            dwm_rect=(2700, 100, 4100, 1000),
            is_on_primary_monitor=False,
        )
        hidden_win = be.WindowInfo(
            hwnd=0x3003,
            pid=7001,
            class_name="Chrome_WidgetWin_0",
            title="BOSS直聘",
            is_visible=False,
            width=1400,
            height=900,
        )
        backend = _MultiHwndBackend([self.primary_mon], [helper_win, stranded_main, hidden_win])
        backend.docs_by_hwnd[0x2002] = [
            be.DocumentInfo(
                runtime_id=(2, 1),
                url="https://www.zhipin.com/web/client/recommend",
                source_hwnd=0x2002,
            )
        ]
        adapter = be.BossElectronAdapter(backend=backend)
        state = adapter.detect_state(ax_timeout_s=0.1)
        self.assertEqual(state["state"], "workbench_ready")
        self.assertEqual(state["window"]["hwnd"], 0x2002)
        # Offscreen stranded BOSS window must have been automatically recalled to primary
        self.assertEqual(backend.recalled_hwnds, [0x2002])
        self.assertTrue(state["window"]["is_on_primary_monitor"])
        self.assertLess(state["window"]["rect"][0], 2560)

    def test_window_lost_auto_clears_when_boss_visible_on_primary_while_captcha_stays_latched(self):
        main_win = be.WindowInfo(
            hwnd=0x4004,
            pid=7001,
            class_name="Chrome_WidgetWin_0",
            title="BOSS直聘",
            is_visible=False,
            width=1400,
            height=900,
            rect=(100, 80, 1500, 980),
            is_on_primary_monitor=True,
        )
        backend = _MultiHwndBackend([self.primary_mon], [main_win])
        backend.docs_by_hwnd[0x4004] = [
            be.DocumentInfo(
                runtime_id=(4, 1),
                url="https://www.zhipin.com/web/client/recommend",
                source_hwnd=0x4004,
            )
        ]
        adapter = be.BossElectronAdapter(backend=backend)
        cleared_events: list[dict] = []
        monitor = am.AnomalyMonitor(
            boss_adapter=adapter,
            on_clear=cleared_events.append,
        )

        # Step 1: BOSS hidden -> triggers window_lost
        r1 = monitor.inspect_once()
        self.assertTrue(r1.anomaly_detected)
        self.assertEqual(monitor.active_alert.code, am.AnomalyCode.WINDOW_LOST)
        self.assertEqual(adapter.detect_state()["window_unavailable_reason"], "hidden")
        main_win.is_visible = True
        main_win.is_iconic = True
        self.assertEqual(adapter.detect_state()["window_unavailable_reason"], "minimized")

        # Step 2: BOSS becomes visible on primary -> inspect_once auto-clears window_lost!
        main_win.is_visible = True
        main_win.is_iconic = False
        r2 = monitor.inspect_once()
        self.assertFalse(r2.anomaly_detected)
        self.assertTrue(r2.screen_clear)
        self.assertIsNone(monitor.active_alert)
        self.assertEqual(len(cleared_events), 1)
        self.assertTrue(cleared_events[0]["cleared"])
        self.assertEqual(cleared_events[0]["cleared_code"], "window_lost")

        # Step 3: Verify recall_boss re-enumerates fresh live HWND (ignores stale bound_window) & clears window_lost
        main_win.is_visible = False
        monitor.inspect_once()
        self.assertEqual(monitor.active_alert.code, am.AnomalyCode.WINDOW_LOST)
        # Inject stale HWND into bound_window to ensure recall_to_primary ignores it
        adapter.bound_window = be.WindowInfo(
            hwnd=0xDEAD,
            pid=7001,
            class_name="Chrome_WidgetWin_0",
            title="BOSS直聘",
            is_visible=False,
            width=1400,
            height=900,
        )
        srv = SidecarServer(
            bearer_token=self.token,
            provider=self.provider,
            boss_adapter=adapter,
            anomaly_monitor=monitor,
            db_path=self.root / "ledger_recall.sqlite3",
            reply_db_path=self.root / "reply_recall.sqlite3",
            reply_prefs_root=self.root / "Desktop" / "自动招呼" / "04 回复配置",
        )
        res = srv.dispatch("system.recall_boss", {})
        self.assertTrue(res["ok"])
        self.assertEqual(backend.recalled_hwnds[-1], 0x4004)
        self.assertIsNone(res["active_alert"])
        self.assertTrue(res["cleared_window_lost"])
        self.assertIsNone(monitor.active_alert)

        # Step 4: anomaly.status with clear_if_resolved=True clears resolved latched alerts even with no_active_run
        monitor._active_alert = am.build_alert(
            am.AnomalyCode.LOGIN_EXPIRED,
            "mock expired",
            source="test",
        )
        st = srv.dispatch("anomaly.status", {"inspect": True, "clear_if_resolved": True})
        self.assertIsNone(st["active_alert"])

    def test_install_vdd_and_self_check_never_auto_switch_boss_to_secondary(self):
        main_win = be.WindowInfo(
            hwnd=0x5005,
            pid=7001,
            class_name="Chrome_WidgetWin_0",
            title="BOSS直聘",
            is_visible=True,
            width=1400,
            height=900,
            rect=(100, 80, 1500, 980),
            is_on_primary_monitor=True,
        )
        backend = _MultiHwndBackend([self.primary_mon], [main_win])
        backend.docs_by_hwnd[0x5005] = [
            be.DocumentInfo(
                runtime_id=(5, 1),
                url="https://www.zhipin.com/web/client/recommend",
                source_hwnd=0x5005,
                provider_description="MSAA Proxy",
            ),
            be.DocumentInfo(runtime_id=(5, 2), url="file:///index.html#/main/webview", source_hwnd=0x5005),
            be.DocumentInfo(runtime_id=(5, 3), url="https://www.zhipin.com/web/client/chat", source_hwnd=0x5005),
        ]
        adapter = be.BossElectronAdapter(backend=backend)

        def fake_vdd_activate(*, hwnd):
            self.assertEqual(hwnd, main_win.hwnd)
            backend.monitors = [self.primary_mon, self.secondary_mon]
            return {"ok": True}

        srv = SidecarServer(
            bearer_token=self.token,
            provider=self.provider,
            boss_adapter=adapter,
            db_path=self.root / "ledger_vdd.sqlite3",
            reply_db_path=self.root / "reply_vdd.sqlite3",
            reply_prefs_root=self.root / "Desktop" / "自动招呼" / "04 回复配置",
        )
        with patch.object(vdd, "install_virtual_display_driver", return_value={"ok": True, "driver_installed": True}):
            inst = srv.dispatch("display.install_virtual_display", {"verify_after": True})
        self.assertTrue(inst["ok"])
        self.assertFalse(inst["secondary_display_available"])
        self.assertFalse(inst["secondary_display_ready"])
        self.assertFalse(inst["window_moved"])
        self.assertEqual(backend.moved_calls, [])
        self.assertFalse(adapter.is_on_secondary_display())

        with patch.object(vdd, "driver_status", return_value={"installed": True}), \
             patch.object(vdd, "is_virtual_active", return_value=False), \
             patch.object(vdd, "activate_virtual_display", side_effect=fake_vdd_activate) as activate:
            sc = srv.dispatch("system.self_check", {
                "include_screenshot": False, "fetch_jobs": False, "sync_performance": False,
            })
            self.assertTrue(sc["msaa_proxy_detected"])
            self.assertEqual(sc["document_count"], 3)
            items = {item["key"]: item for item in sc["items"]}
            self.assertEqual(items["uia3"]["status"], "pass")
            self.assertEqual(items["secondary_display"]["status"], "pass")
            self.assertIn("自动启用", items["secondary_display"]["detail"])
            self.assertFalse(sc["secondary_display_available"])
            empty = srv._build_self_check_items({**sc, "document_count": 0})
            self.assertEqual(next(i for i in empty if i["key"] == "uia3")["status"], "warn")
            activate.assert_not_called()
            self.assertEqual(backend.moved_calls, [])

            switched = srv.dispatch("run.switch_display", {"target": "secondary"})
            self.assertTrue(switched["ok"])
            activate.assert_called_once_with(hwnd=main_win.hwnd)
            self.assertEqual(backend.moved_calls, [(main_win.hwnd, "secondary")])

            physical = {**self.secondary_mon, "device": "PHYSICAL"}
            backend.monitors.append(physical)
            with patch.object(srv, "_physical_secondary_monitors", return_value=[physical]):
                switched = srv.dispatch("run.switch_display", {"target": "secondary"})
            self.assertTrue(switched["ok"])
            self.assertEqual(switched["device"], "PHYSICAL")
            activate.assert_called_once()

    def test_exit_cleanup_moves_boss_to_primary_before_closing_virtual_display_only(self):
        order: list[str] = []
        main_win = be.WindowInfo(
            hwnd=0x6006,
            pid=7001,
            class_name="Chrome_WidgetWin_0",
            title="BOSS直聘",
            is_visible=True,
            width=1400,
            height=900,
            rect=(2620, 80, 4020, 980),
            dwm_rect=(2620, 80, 4020, 980),
            is_on_primary_monitor=False,
            monitor_device=r"\\.\DISPLAY2",
        )
        backend = _MultiHwndBackend([self.primary_mon, self.secondary_mon], [main_win])
        backend.docs_by_hwnd[0x6006] = [
            be.DocumentInfo(
                runtime_id=(6, 1),
                url="https://www.zhipin.com/web/client/recommend",
                source_hwnd=0x6006,
            )
        ]
        orig_move = backend.move_window_to_monitor

        def tracked_move(hwnd, mon):
            order.append(f"move:{'primary' if mon.get('is_primary') else 'secondary'}")
            return orig_move(hwnd, mon)

        backend.move_window_to_monitor = tracked_move
        adapter = be.BossElectronAdapter(backend=backend)

        def tracked_vdd_close():
            order.append("close_virtual_display_only")
            return {
                "ok": True,
                "action": "released_session",
                "virtual_display_closed": True,
                "physical_monitors_untouched": True,
            }

        srv = SidecarServer(
            bearer_token=self.token,
            provider=self.provider,
            boss_adapter=adapter,
            db_path=self.root / "ledger_exit.sqlite3",
            reply_db_path=self.root / "reply_exit.sqlite3",
            reply_prefs_root=self.root / "Desktop" / "自动招呼" / "04 回复配置",
            vdd_closer_fn=tracked_vdd_close,
        )
        srv._display_side = "secondary"

        res1 = srv.dispatch("system.prepare_exit", {})
        self.assertTrue(res1["ok"])
        self.assertTrue(res1["boss_returned_to_primary"])
        self.assertTrue(res1["virtual_display_closed"])
        self.assertTrue(res1["physical_monitors_untouched"])
        # Strict order: BOSS returned to primary BEFORE virtual display is closed!
        self.assertEqual(order, ["move:primary", "close_virtual_display_only"])

        # Idempotent on subsequent shutdown()
        res2 = srv.prepare_exit_cleanup()
        self.assertTrue(res2["already_cleaned"])
        self.assertEqual(len(order), 2)

    def test_close_virtual_display_only_never_touches_physical_secondary_monitor(self):
        class _PhysicalDualNative:
            def monitors(self):
                return [
                    {"device": r"\\.\DISPLAY1", "primary": True, "bounds": (0, 0, 2560, 1600)},
                    {"device": r"\\.\DISPLAY2", "primary": False, "bounds": (2560, 0, 4480, 1080)},
                ]

        with (
            patch.object(vdd, "_session", None),
            patch.object(
                vdd,
                "adapter_names",
                return_value={
                    r"\\.\DISPLAY1": "NVIDIA GeForce RTX",
                    r"\\.\DISPLAY2": "Dell U2723QE Physical Monitor",
                },
            ),
            patch.object(vdd, "_open_device") as mock_open,
        ):
            res = vdd.close_virtual_display_only(native=_PhysicalDualNative())
            self.assertTrue(res["ok"])
            self.assertEqual(res["action"], "noop")
            self.assertFalse(res["virtual_display_closed"])
            self.assertTrue(res["physical_monitors_untouched"])
            mock_open.assert_not_called()

        # When an active Parsec VDD _session exists, only that session is released
        released = []

        class _FakeSession:
            device = r"\\.\DISPLAY2"

            def release(self):
                released.append("released")

        with patch.object(vdd, "_session", _FakeSession()):
            res_sess = vdd.close_virtual_display_only(native=_PhysicalDualNative())
            self.assertTrue(res_sess["ok"])
            self.assertEqual(res_sess["action"], "released_session")
            self.assertTrue(res_sess["virtual_display_closed"])
            self.assertTrue(res_sess["physical_monitors_untouched"])
            self.assertEqual(released, ["released"])


if __name__ == "__main__":
    unittest.main()
