"""Targeted unit tests for 0.3.1-beta.7 streamlined one-click self-check."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import os
from unittest.mock import Mock, patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import adapters.boss_electron as be  # noqa: E402
import config_provider  # noqa: E402
import error_reporter  # noqa: E402
from hosting_sidecar.server import SidecarServer  # noqa: E402
import platform_client  # noqa: E402
import secrets_dpapi  # noqa: E402
import updater as updater_mod  # noqa: E402


EXPECTED_9_SELF_CHECK_IDS = [
    "bootstrap_self_check",
    "boss_proc",
    "boss_login",
    "uia3",
    "screenshot",
    "anomaly",
    "secondary_display",
    "config",
    "cloud_jobs",
    "boss_published_jobs",
    "monthly_data",
]


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, sec: float) -> None:
        self.now += max(0.0, float(sec))


class _MockNode:
    def __init__(
        self,
        control_type: int,
        *,
        name: str = "",
        bounds: dict[str, int] | None = None,
        children: list[_MockNode] | None = None,
        on_invoke=None,
    ) -> None:
        self.CurrentControlType = control_type
        self.CurrentName = name
        self.CurrentAutomationId = ""
        self.CurrentClassName = ""
        self.CurrentIsOffscreen = False
        self.CurrentIsEnabled = True
        self._bounds = bounds or {"x": 0, "y": 0, "width": 0, "height": 0}
        self._children = list(children or [])
        self._on_invoke = on_invoke
        self.CurrentBoundingRectangle = dict(self._bounds)

    def GetCurrentPattern(self, pattern_id: int):
        if pattern_id == be.PAT_LEGACY and self._on_invoke is not None:
            cb = self._on_invoke

            class _Leg:
                CurrentDefaultAction = "press"

                def DoDefaultAction(self_inner):
                    cb()

            return _Leg()
        return None


class _MockWalker:
    def GetFirstChildElement(self, el):
        return el._children[0] if getattr(el, "_children", None) else None

    def GetNextSiblingElement(self, el):
        return getattr(el, "_next", None)

    def link(self, root: _MockNode) -> _MockNode:
        for idx, ch in enumerate(root._children):
            ch._next = root._children[idx + 1] if idx + 1 < len(root._children) else None
            self.link(ch)
        return root


class _MockBackend:
    def __init__(self, walker: _MockWalker) -> None:
        self.raw_view_walker = walker
        self.processes = [be.ProcessInfo(pid=900, exe="boss-zhipin.exe")]
        self.windows = [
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

    def get_raw_view_walker(self):
        return self.raw_view_walker

    def list_boss_processes(self):
        return list(self.processes)

    def list_top_windows(self, pids: set[int]):
        return [w for w in self.windows if w.pid in pids]

    def list_render_child_hwnds(self, _hwnd: int):
        return []

    def find_documents_for_hwnd(self, hwnd: int):
        return list(self.docs_by_hwnd.get(hwnd, []))

    def list_display_monitors(self):
        return [{"index": 0, "is_primary": True, "device": r"\\.\DISPLAY1", "width": 1920, "height": 1080}]


def _make_open_job_list_el(walker: _MockWalker) -> _MockNode:
    return walker.link(
        _MockNode(
            be.CT_DOCUMENT,
            children=[
                _MockNode(
                    be.CT_LIST_ITEM,
                    children=[
                        _MockNode(be.CT_TEXT, name="质量工程师"),
                        _MockNode(be.CT_TEXT, name="合成科技"),
                        _MockNode(be.CT_TEXT, name="深圳"),
                        _MockNode(be.CT_TEXT, name="10-15K"),
                        _MockNode(be.CT_TEXT, name="开放中"),
                    ],
                )
            ],
        )
    )


class TestBeta7SelfCheckStreamline(unittest.TestCase):
    def test_fetch_published_jobs_never_jumps_to_data_page_when_job_list_succeeds(self) -> None:
        clock = _FakeClock()
        walker = _MockWalker()
        backend = _MockBackend(walker)
        job_list_el = _make_open_job_list_el(walker)

        # Case 1: Already on /job/list -> 0 page jumps, never touches data page
        nav_clicks: list[str] = []
        backend.docs_by_hwnd[0x6100] = [
            be.DocumentInfo(
                runtime_id=(1, 1),
                url="https://www.zhipin.com/web/client/job/list",
                source_hwnd=0x6100,
                element=job_list_el,
            )
        ]
        adapter = be.BossElectronAdapter(backend=backend, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)
        adapter._read_data_recruit_dropdown_jobs = Mock(
            side_effect=AssertionError("must not read data dropdown when job_list succeeded")
        )
        res_same_page = adapter.fetch_published_jobs(allow_navigation=True, include_closed=False)
        self.assertTrue(res_same_page["ok"])
        self.assertEqual(res_same_page["total_count"], 1)
        self.assertEqual(res_same_page["jobs"][0]["title"], "质量工程师")
        self.assertEqual(res_same_page["sources"], ["job_management"])
        adapter._read_data_recruit_dropdown_jobs.assert_not_called()

        # Case 2: Start on /recommend -> jumps ONCE to 职位, restores 推荐, NEVER clicks 数据
        def _enter_jobs():
            nav_clicks.append("nav_jobs")
            backend.docs_by_hwnd[0x6100] = [
                be.DocumentInfo(
                    runtime_id=(1, 2),
                    url="https://www.zhipin.com/web/client/job/list",
                    source_hwnd=0x6100,
                    element=job_list_el,
                )
            ]

        def _enter_data():
            nav_clicks.append("nav_data")
            raise AssertionError("must not navigate to data page when job_list succeeded")

        def _restore_rec():
            nav_clicks.append("nav_recommend")

        shell_el = walker.link(
            _MockNode(
                be.CT_DOCUMENT,
                children=[
                    _MockNode(be.CT_HYPERLINK, name="推荐牛人", bounds={"x": 10, "y": 80, "width": 60, "height": 30}, on_invoke=_restore_rec),
                    _MockNode(be.CT_HYPERLINK, name="职位管理", bounds={"x": 10, "y": 120, "width": 60, "height": 30}, on_invoke=_enter_jobs),
                    _MockNode(be.CT_HYPERLINK, name="数据", bounds={"x": 10, "y": 160, "width": 60, "height": 30}, on_invoke=_enter_data),
                ],
            )
        )
        backend.docs_by_hwnd[0x6100] = [
            be.DocumentInfo(
                runtime_id=(1, 3),
                url="https://www.zhipin.com/web/client/recommend",
                source_hwnd=0x6100,
                element=shell_el,
            )
        ]

        res_nav = adapter.fetch_published_jobs(allow_navigation=True, include_closed=False, wait_seconds=0.6)
        self.assertTrue(res_nav["ok"])
        self.assertEqual(res_nav["total_count"], 1)
        self.assertEqual(nav_clicks, ["nav_jobs", "nav_recommend"])
        adapter._read_data_recruit_dropdown_jobs.assert_not_called()

        # Case 3 (fallback): If 职位 returns empty, fallback to 数据 dropdown IS allowed
        empty_job_el = walker.link(_MockNode(be.CT_DOCUMENT, children=[]))
        data_doc_el = walker.link(_MockNode(be.CT_DOCUMENT, children=[]))
        fallback_clicks: list[str] = []

        def _enter_empty_jobs():
            fallback_clicks.append("nav_jobs")
            backend.docs_by_hwnd[0x6100] = [
                be.DocumentInfo(
                    runtime_id=(2, 1),
                    url="https://www.zhipin.com/web/client/job/list",
                    source_hwnd=0x6100,
                    element=empty_job_el,
                )
            ]

        def _enter_data_fallback():
            fallback_clicks.append("nav_data")
            backend.docs_by_hwnd[0x6100] = [
                be.DocumentInfo(
                    runtime_id=(2, 2),
                    url="https://www.zhipin.com/web/client/data-recruit",
                    source_hwnd=0x6100,
                    element=data_doc_el,
                )
            ]

        def _restore_rec_fallback():
            fallback_clicks.append("nav_recommend")

        shell_el_fb = walker.link(
            _MockNode(
                be.CT_DOCUMENT,
                children=[
                    _MockNode(be.CT_HYPERLINK, name="推荐牛人", bounds={"x": 10, "y": 80, "width": 60, "height": 30}, on_invoke=_restore_rec_fallback),
                    _MockNode(be.CT_HYPERLINK, name="职位管理", bounds={"x": 10, "y": 120, "width": 60, "height": 30}, on_invoke=_enter_empty_jobs),
                    _MockNode(be.CT_HYPERLINK, name="数据", bounds={"x": 10, "y": 160, "width": 60, "height": 30}, on_invoke=_enter_data_fallback),
                ],
            )
        )
        backend.docs_by_hwnd[0x6100] = [
            be.DocumentInfo(
                runtime_id=(2, 0),
                url="https://www.zhipin.com/web/client/recommend",
                source_hwnd=0x6100,
                element=shell_el_fb,
            )
        ]
        adapter._read_data_recruit_dropdown_jobs = Mock(
            return_value=[
                {
                    "title": "兜底开放岗",
                    "raw_title": "兜底开放岗",
                    "status": "active",
                    "status_label": "开放中",
                    "source": "data_recruit_dropdown",
                }
            ]
        )
        res_fb = adapter.fetch_published_jobs(allow_navigation=True, include_closed=False, wait_seconds=0.6)
        self.assertTrue(res_fb["ok"])
        self.assertEqual(res_fb["total_count"], 1)
        self.assertEqual(res_fb["jobs"][0]["title"], "兜底开放岗")
        self.assertEqual(fallback_clicks, ["nav_jobs", "nav_data", "nav_recommend"])

    def test_self_check_and_status_have_only_8_fast_items_and_nonblocking_update_and_flush(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            update_started = threading.Event()
            release_update = threading.Event()
            update_events: list[dict] = []

            buf = io.BytesIO()
            with ZipFile(buf, "w") as zf:
                zf.writestr("boss-hosting-desktop.exe", b"NEW")
                zf.writestr("engine/hosting_sidecar/server.py", "# new")
                zf.writestr("engine/version.json", json.dumps({"version": "0.3.1-beta.99", "channel": "beta"}))
            zip_bytes = buf.getvalue()
            good_sha = hashlib.sha256(zip_bytes).hexdigest()

            def slow_get_json(_url, _headers, _timeout):
                update_started.set()
                release_update.wait(timeout=3.0)
                return {
                    "has_update": True,
                    "latest_version": "0.3.1-beta.99",
                    "channel": "beta",
                    "epoch": 2,
                    "published_at": "2026-12-18T12:00:00Z",
                    "portable_url": "https://example.test/BossHostingDesktop-0.3.1-beta.99-win64-portable.zip",
                    "sha256": good_sha,
                }

            install_dir = root / "portable"
            (install_dir / "engine" / "hosting_sidecar").mkdir(parents=True)
            (install_dir / "engine" / "hosting_sidecar" / "server.py").write_text("# old", encoding="utf-8")
            (install_dir / "boss-hosting-desktop.exe").write_bytes(b"OLD")

            upd = updater_mod.DesktopUpdater(
                platform_base_url_getter=lambda: "https://platform.example.invalid",
                updates_dir=root / "updates",
                install_dir=install_dir,
                current_version="0.3.1-beta.7",
                current_channel="beta",
                http_get_json=slow_get_json,
                http_get_text=lambda *_a: good_sha,
                http_download=lambda _u, dest, _h, _t, prog: (
                    dest.write_bytes(zip_bytes),
                    prog(len(zip_bytes), len(zip_bytes)),
                ),
            )
            provider = config_provider.LocalDesktopConfigProvider(
                configs_root=root / "configs",
                settings_file=root / "settings.json",
                secrets_store=secrets_dpapi.SecretsStore(root / "secrets.dpapi", in_memory=True),
            )
            plat = platform_client.PlatformClient(in_memory=True)
            plat._user = {"id": 101, "username": "recruiter_demo", "role": "recruiter"}
            plat._access_token = "tok_synthetic"
            plat._base_url = "https://platform.example.invalid/platform"
            plat._ai_profile = {"configured": True, "provider": "deepseek", "model": "deepseek-flash"}
            plat.can_use_cloud_rag = Mock(return_value=True)
            plat.can_use_cloud_ai = Mock(return_value=True)
            plat.get_selector_catalog = Mock(
                return_value={"items": [], "company_count": 2, "job_count": 5}
            )

            server = SidecarServer(
                bearer_token="b" * 64,
                provider=provider,
                platform_client=plat,
                db_path=root / "ledger.sqlite3",
                reply_db_path=root / "reply.sqlite3",
                updater=upd,
                error_reporter=error_reporter.ErrorReporter(queue_path=root / "err.json"),
                auto_start_monitor=False,
            )
            server.boss.self_check = Mock(
                return_value={
                    "state": "workbench_ready",
                    "healthy": True,
                    "main_process_count": 1,
                    "document_count": 3,
                    "blocking_issues": [],
                    "window": {"pid": 7491},
                    "screenshot_check": {"ok": True, "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
                                         "width": 1460, "height": 940},
                    "monitors": [{"index": 0, "is_primary": True, "width": 1920, "height": 1080}],
                }
            )
            server.anomaly_monitor.clear_if_resolved = Mock(return_value={"active_alert": None})
            server.boss.fetch_published_jobs = Mock(
                return_value={
                    "ok": True,
                    "code": "ok",
                    "source": "job_management",
                    "sources": ["job_management"],
                    "account_label": "测试账号",
                    "jobs": [
                        {
                            "boss_job_id": "bj-77",
                            "title": "质量工程师",
                            "raw_title": "质量工程师",
                            "status": "active",
                            "status_label": "开放中",
                        }
                    ],
                }
            )
            # Keep operation identity synthetic, too, so the test never probes a live workbench.
            server.operation_counts.workbench = Mock(return_value=1)
            server.boss.read_current_native_account_id = Mock(return_value="demo-native-id")
            # This test times updater/flush scheduling. Do not include real process
            # enumeration or an HTTP timeout against the synthetic platform URL.
            server._check_render_launch = Mock(return_value="ready")
            plat.boss_monthly_day = Mock(return_value=None)
            plat.boss_monthly_missing = Mock(side_effect=lambda first, last, **kw: [[last],[]])
            plat.ingest_boss_history = Mock(return_value={"ok": True, "saved_count": 1})
            # A failed foreground read must not cancel the rest of self-check.
            server.current_performance.start_snapshot = Mock(return_value=None)
            server.current_performance.awaiting_activation = Mock(return_value=False)
            def unavailable(**kwargs):
                self.assertTrue(server.is_self_check_running())
                raise RuntimeError("synthetic collector unavailable")
            server.boss.collect_daily_performance = Mock(side_effect=unavailable)
            server.boss.collect_monthly_performance = Mock(return_value={})

            orig_emit = server.emit_event

            def _capture_emit(method, params):
                if method == "event.update_status":
                    update_events.append(dict(params))
                return orig_emit(method, params)

            with patch.object(server, "emit_event", side_effect=_capture_emit):
                t0 = time.monotonic()
                report = server._rpc_system_self_check(
                    {
                        "include_screenshot": True,
                        "fetch_jobs": True,
                        "sync_performance": True,
                        "check_updates": True,
                        "auto_download_update": False,
                        "check_beta_updates": True,
                    }
                )
                elapsed = time.monotonic() - t0

                # Returned immediately WITHOUT waiting for release_update!
                self.assertLess(elapsed, 1.0)
                self.assertTrue(report["ok"])
                self.assertTrue(report.get("update_check_scheduled"))

                check_ids = [it["id"] for it in report["check_items"]]
                self.assertEqual(check_ids, EXPECTED_9_SELF_CHECK_IDS)
                details = {it["id"]: it["detail"] for it in report["check_items"]}
                self.assertIn("JSON-RPC 2.0", details["bootstrap_self_check"])
                self.assertIn("PID 7491", details["boss_proc"])
                self.assertEqual(details["config"], "已挂载 Ds API 以及云端 RAG 授权")
                self.assertIn("UIA3 已解析 3", details["uia3"])
                self.assertEqual(details["screenshot"], "PrintWindow 已捕获有效帧，1460 × 940")
                self.assertIn("/selector/catalog 返回 5", details["cloud_jobs"])
                self.assertTrue(details["boss_published_jobs"].startswith("职位管理页已读取 1 个开放岗位"))
                self.assertIn("下次自检重试", details["monthly_data"])
                self.assertEqual(report["check_items"][-1]["monthly_outcome"], "incomplete")
                self.assertNotIn("yesterday_performance", check_ids)
                self.assertNotIn("desktop_update", check_ids)

                legacy_keys = [it["key"] for it in report["items"]]
                self.assertNotIn("yesterday_performance", legacy_keys)
                self.assertNotIn("desktop_update", legacy_keys)

                status = server._rpc_system_self_check_status({})
                self.assertFalse(status["running"])
                self.assertEqual([it["id"] for it in status["items"]], EXPECTED_9_SELF_CHECK_IDS)
                self.assertTrue(all(it["status"] == "passed" for it in status["items"]))
                self.assertEqual(len(status["cached_open_jobs"]), 1)
                self.assertEqual(status["cached_open_jobs"][0]["boss_published_title"], "质量工程师")

                server.boss.collect_daily_performance.assert_not_called()
                server.boss.collect_monthly_performance.assert_called_once()
                plat.boss_monthly_missing.assert_called_once()
                self.assertFalse(server._monthly_reading.is_set())
                self.assertFalse(report["performance_sync"]["uploaded"])

                # Release the slow background update check and verify async push event arrives
                self.assertTrue(update_started.wait(timeout=2.0))
                release_update.set()
                deadline = time.monotonic() + 3.0
                while not any(ev.get("has_update") for ev in update_events) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(any(ev.get("latest_version") == "0.3.1-beta.99" for ev in update_events))
                if os.name == "nt":
                    # Repeat after a partial result, then after a fully successful one.
                    server._sync_self_check_history = Mock(return_value={
                        "ok": True, "uploaded": True, "history_complete": True, "history_days": 2})
                    count = server.boss.fetch_published_jobs.call_count
                    cached = server._rpc_system_self_check({"check_updates": False})
                    self.assertTrue(cached["published_jobs_meta"]["daily_cached"])
                    self.assertEqual(cached["check_items"][-1]["monthly_outcome"], "complete")
                    again = server._rpc_system_self_check({"check_updates": False})
                    self.assertNotIn("daily_cached", again["performance_sync"])
                    self.assertEqual(again["check_items"][-1]["monthly_outcome"], "complete")
                    self.assertEqual(server.boss.fetch_published_jobs.call_count, count)
                    self.assertEqual(server._sync_self_check_history.call_count, 2)

            server.stop_retry_flush_worker()

    def test_background_yesterday_performance_respects_self_check_hosting_and_ui_locks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = config_provider.LocalDesktopConfigProvider(
                configs_root=root / "configs",
                settings_file=root / "settings.json",
                secrets_store=secrets_dpapi.SecretsStore(root / "secrets.dpapi", in_memory=True),
            )
            plat = platform_client.PlatformClient(in_memory=True)
            plat._user = {"id": 202, "username": "recruiter_demo", "role": "recruiter"}
            plat._access_token = "tok_synthetic"
            plat._base_url = "https://platform.example.invalid/platform"
            plat.ingest_daily_performance = Mock(return_value={"ok": True, "results": []})

            server = SidecarServer(
                bearer_token="c" * 64,
                provider=provider,
                platform_client=plat,
                db_path=root / "ledger.sqlite3",
                reply_db_path=root / "reply.sqlite3",
                error_reporter=error_reporter.ErrorReporter(queue_path=root / "err.json"),
                auto_start_monitor=False,
            )
            yesterday = be.yesterday_china_iso()
            collect_done = threading.Event()

            def fake_collect_daily(*, stat_date, collect_per_job=True, allow_navigation=True):
                collect_done.set()
                return {
                    "ok": True,
                    "date_selected": True,
                    "captured_stat_date": stat_date,
                    "boss_account_label": "测试账号",
                    "records": [
                        {
                            "scope_type": "all_jobs",
                            "collection_status": "success",
                            "viewed_me": 5,
                            "chatted": 3,
                            "resumes_received": 2,
                            "exchanged_contact": 1,
                            "interviews_scheduled": 0,
                            "hired": 0,
                            "metric_status": {},
                        }
                    ],
                }

            server.boss.collect_daily_performance = Mock(side_effect=fake_collect_daily)
            server.boss.collect_monthly_performance = Mock(return_value={})
            server.boss.read_operation_session = Mock(return_value=("boss-acc-1", 1))
            server.operation_counts.observe = Mock(
                return_value=type("_Origin", (), {"person": ("https://platform.example.invalid/platform", "202")})()
            )
            server.current_performance.start_snapshot = Mock(return_value=None)
            server.current_performance.awaiting_activation = Mock(return_value=False)

            # 1) Blocked when self-check is running
            server._self_check_in_progress = 1
            res_sc = server._run_background_yesterday_performance_once(force=True, delay_seconds=0.0)
            self.assertEqual(res_sc["code"], "busy_deferred")
            server.boss.collect_daily_performance.assert_not_called()
            server._self_check_in_progress = 0

            # 2) Blocked when hosting loop is active
            with patch.object(server, "has_active_loop", return_value=True):
                res_host = server._run_background_yesterday_performance_once(force=True, delay_seconds=0.0)
                self.assertEqual(res_host["code"], "busy_deferred")
            server.boss.collect_daily_performance.assert_not_called()

            # 3) Blocked without waiting when _boss_ui_lock is held by another thread
            lock_acquired = threading.Event()
            release_lock = threading.Event()

            def _hold_ui_lock():
                with server._boss_ui_lock:
                    lock_acquired.set()
                    release_lock.wait(timeout=3.0)

            holder = threading.Thread(target=_hold_ui_lock, daemon=True)
            holder.start()
            self.assertTrue(lock_acquired.wait(timeout=2.0))
            try:
                res_busy = server._run_background_yesterday_performance_once(force=True, delay_seconds=0.0)
                self.assertEqual(res_busy["code"], "boss_ui_busy")
                server.boss.collect_daily_performance.assert_not_called()
            finally:
                release_lock.set()
                holder.join(timeout=2.0)

            # 4) Idle background auto-scheduling is permanently disabled (manual RPC only)
            scheduled = server.schedule_background_yesterday_performance_sync(delay_seconds=0.0, force=True)
            self.assertFalse(scheduled)
            server.boss.collect_daily_performance.assert_not_called()

            # 5) Explicit manual RPC invocation still collects and uploads yesterday performance
            manual_res = server._rpc_boss_sync_yesterday_performance({"force": True})
            self.assertTrue(manual_res.get("ok"))
            server.boss.collect_daily_performance.assert_called_once()
            plat.ingest_daily_performance.assert_called_once()
            call_kw = plat.ingest_daily_performance.call_args.kwargs
            self.assertEqual(call_kw["stat_date"], yesterday)
            server.stop_retry_flush_worker()


if __name__ == "__main__":
    unittest.main()
