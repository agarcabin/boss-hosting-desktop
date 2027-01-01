"""0.3.1-beta.23 regression tests:
1) Req 1: Primary display recall / switch unloads active virtual secondary display (never physical),
   realigns shifted Chromium `Intermediate D3D Window` (-36,-20 black border root cause) & `RedrawWindow`,
   and brings BOSS to foreground.
2) Req 2: Pure Win32 zero-focus background reply input (`write_chat_editor_direct(..., activate_window=False)`)
   uses temporary `WS_EX_NOACTIVATE`, posted `WM_ACTIVATE(WA_ACTIVE)`/`WM_SETFOCUS`, client click, and
   UTF-16LE `WM_CHAR` (`\\n` -> `0x0A`, never `0x0D`), with zero `editor.SetFocus()` or `restore_foreground`.
3) Req 3: Unified 10-item reverse-chronological HR summary feed (`recent_hr_records_by_scope`) merging
   greeting records and reply/followup/takeover records across `session` / `today` / `total`.
4) Req 5: Per-stage real-time `+1` (`list_judged` -> `resume_opened` -> `candidate_processed`) with
   idempotent SQLite `candidate_progress` + `assessments` delta reconciliation (zero `+2` / `-1` bounce,
   `session <= today <= total`, mid-resume stop retention, and live reply/takeover `event.run_state` push).
5) Req 6: Multi-job sequential top-to-bottom greeting completion (no round-robin alternating after each `sent`),
   exhaustion fallback logging, and persisted `platform_job_sort_order_json` across restarts and job refreshes.
6) Full-repo version alignment for 0.3.1-beta.24 / app.manifest 0.3.1.24.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
for p in (str(ENGINE_DIR), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from adapters import boss_electron as be  # noqa: E402
import anomaly_monitor as am  # noqa: E402
import config_provider as cp  # noqa: E402
import electron_greeting_loop as egl  # noqa: E402
from hosting_sidecar import server as sidecar_server  # noqa: E402
import ledger  # noqa: E402
from platform_client import PlatformClient  # noqa: E402
import run_admission  # noqa: E402
from secrets_dpapi import InMemoryMockCipher, SecretsStore  # noqa: E402
import updater as updater_mod  # noqa: E402

from tests.test_electron_greeting_loop import (  # noqa: E402
    _CandidateFixture,
    _MockBossHarness,
    _write_job_md,
)


def _make_server(tmp_path: Path) -> sidecar_server.SidecarServer:
    configs_dir = tmp_path / "configs"
    configs_dir.mkdir(parents=True, exist_ok=True)
    profile = configs_dir / "01 示例制造" / "电子测试工程师.md"
    profile.parent.mkdir(parents=True, exist_ok=True)
    template_md = (ENGINE_DIR / "templates" / "HR-JOB-TEMPLATE.md").read_text(encoding="utf-8")
    template_md = template_md.replace("{{岗位名称}}", "电子测试工程师")
    template_md = template_md.replace("### 1. 初筛词库\n", "### 1. 初筛词库\n\n电子、测试\n", 1)
    profile.write_text(template_md, encoding="utf-8")

    secrets = SecretsStore(path=tmp_path / "secrets.dpapi", cipher=InMemoryMockCipher())
    prov = cp.LocalDesktopConfigProvider(
        configs_root=configs_dir,
        settings_file=tmp_path / "settings.json",
        secrets_store=secrets,
    )

    class _HealthyCollector:
        def collect(self, *, check_screenshot: bool = False, check_selectors: bool = False):
            return am.BossSignalSnapshot(boss_state="workbench_ready")

    plat = PlatformClient(secrets_store=secrets, in_memory=True)
    plat._base_url = "https://platform.example.test/platform"
    plat._access_token = "tok_synthetic_unit_test_only"
    plat._user = {
        "id": 101,
        "username": "recruiter_demo",
        "display_name": "测试招聘专员",
        "role": "recruiter",
        "is_active": True,
    }
    srv = sidecar_server.SidecarServer(
        bearer_token="c" * 64,
        provider=prov,
        platform_client=plat,
        anomaly_monitor=am.AnomalyMonitor(collector=_HealthyCollector(), is_hosting_active=lambda: True),
        db_path=tmp_path / "ledger.sqlite3",
        reply_db_path=tmp_path / "reply.sqlite3",
        reply_prefs_root=tmp_path / "reply_prefs",
        auto_run_loop=False,
    )
    srv.boss.read_bound_native_account_id = lambda: "native-boss-acc-01"
    srv.boss.detect_state = lambda ax_timeout_s=0.2: {
        "state": "workbench_ready",
        "window": {"hwnd": 1117152, "is_on_primary_monitor": True},
    }
    return srv


class Beta23Req1PrimaryRecallAndD3DBorderTests(unittest.TestCase):
    def test_sync_chromium_window_frame_realigns_negative_shifted_d3d_child_and_redraws(self) -> None:
        backend = be.Win32BossBackend()
        user32 = Mock()
        boss_hwnd = 1117152
        d3d_hwnd = 657964
        rwh_hwnd = 1509402

        user32.IsWindow.return_value = True
        user32.IsIconic.return_value = False
        user32.IsZoomed.return_value = True
        user32.IsWindowVisible.return_value = True
        user32.GetParent.side_effect = lambda ch: boss_hwnd if ch in (d3d_hwnd, rwh_hwnd) else 0

        def fake_get_client_rect(hwnd, rc_ptr):
            rc = rc_ptr._obj
            rc.left, rc.top, rc.right, rc.bottom = 0, 0, 1895, 1516
            return True

        def fake_client_to_screen(hwnd, pt_ptr):
            pt = pt_ptr._obj
            pt.x, pt.y = 0, 0
            return True

        def fake_get_class_name(hwnd, buf, max_len):
            val = "Intermediate D3D Window" if hwnd == d3d_hwnd else "Chrome_RenderWidgetHostHWND"
            buf.value = val
            return len(val)

        def fake_get_window_rect(hwnd, rc_ptr):
            rc = rc_ptr._obj
            if hwnd == d3d_hwnd:
                # Exact (-36, -20) live offset that uncovered 36px right & 20px bottom black border
                rc.left, rc.top, rc.right, rc.bottom = -36, -20, 1859, 1496
            else:
                rc.left, rc.top, rc.right, rc.bottom = 0, 0, 1897, 1518
            return True

        def fake_enum_children(hwnd, cb, lparam):
            cb(rwh_hwnd, lparam)
            cb(d3d_hwnd, lparam)
            return True

        user32.GetClientRect.side_effect = fake_get_client_rect
        user32.ClientToScreen.side_effect = fake_client_to_screen
        user32.GetClassNameW.side_effect = fake_get_class_name
        user32.GetWindowRect.side_effect = fake_get_window_rect
        user32.EnumChildWindows.side_effect = fake_enum_children
        user32.SetWindowPos.return_value = True
        user32.RedrawWindow.return_value = True

        with (
            patch.object(be.os, "name", "nt"),
            patch.object(backend, "_enable_dpi"),
            patch.object(be.ctypes, "WinDLL", return_value=user32, create=True),
        ):
            res = backend.sync_chromium_window_frame(boss_hwnd)

        self.assertTrue(res["ok"])
        self.assertEqual(res["client_size"], [1895, 1516])
        self.assertEqual(len(res["realigned_children"]), 1)
        self.assertEqual(res["realigned_children"][0]["class"], "Intermediate D3D Window")
        self.assertEqual(res["realigned_children"][0]["from"], [-36, -20, 1895, 1516])
        self.assertEqual(res["realigned_children"][0]["to"], [0, 0, 1895, 1516])

        # Verify SetWindowPos on d3d_hwnd did NOT pass SWP_NOMOVE (0x0002) and snapped to (0, 0, 1895, 1516)
        d3d_calls = [c for c in user32.SetWindowPos.call_args_list if c.args[0] == d3d_hwnd]
        self.assertEqual(len(d3d_calls), 1)
        _, _, x, y, w, h, flags = d3d_calls[0].args
        self.assertEqual((x, y, w, h), (0, 0, 1895, 1516))
        self.assertEqual(flags & 0x0002, 0, "Must NOT pass SWP_NOMOVE when healing shifted D3D child")
        self.assertNotEqual(flags & 0x0020, 0, "Must include SWP_FRAMECHANGED")
        user32.RedrawWindow.assert_called_once()

    def test_switch_display_primary_and_recall_keep_virtual_display_resync_and_foreground(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            srv._display_side = "secondary"
            srv.boss.switch_display = Mock(
                return_value={
                    "ok": True,
                    "hwnd": 1117152,
                    "display_target": "primary",
                    "display": "主屏",
                    "on_secondary_display": False,
                }
            )
            srv.boss.recall_to_primary = Mock(
                return_value={
                    "ok": True,
                    "hwnd": 1117152,
                    "display": "主屏",
                    "brought_to_foreground": True,
                }
            )
            srv.boss.list_display_monitors = Mock(
                return_value=[{"device": "\\\\.\\DISPLAY1", "is_primary": True, "rect": [0, 0, 2560, 1600]}]
            )
            import virtual_display as vdd_mod

            with (
                patch.object(vdd_mod, "is_virtual_active", return_value=True),
                patch.object(
                    vdd_mod,
                    "close_virtual_display_only",
                    return_value={"ok": True, "virtual_display_closed": True, "physical_monitors_untouched": True},
                ) as close_vdd,
                patch.object(sidecar_server.time, "sleep"),
            ):
                srv.boss.backend = Mock()
                with patch("focus_guard.restore_foreground", return_value=True):
                    res = srv._rpc_run_switch_display({"target": "primary"})
                    srv.boss.recall_to_primary.assert_not_called()
                    srv.boss.backend.sync_chromium_window_frame.assert_called_once_with(1117152)
                    recalled = srv._rpc_system_recall_boss({})

            self.assertTrue(res["ok"])
            self.assertFalse(res["on_secondary_display"])
            self.assertFalse(res["virtual_display_closed"])
            self.assertTrue(recalled["ok"])
            close_vdd.assert_not_called()
            srv.boss.recall_to_primary.assert_called_once_with()


    def test_repeat_switch_keeps_existing_virtual_display_until_exit(self):
        import virtual_display as vdd_mod

        with tempfile.TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            srv.boss.backend = Mock()
            srv.boss.list_display_monitors = Mock(return_value=[
                {"device": "primary", "is_primary": True},
                {"device": "virtual", "is_primary": False},
            ])
            srv.boss.switch_display = Mock(side_effect=lambda target: {
                "ok": True, "display_target": target, "on_secondary_display": target == "secondary",
                "secondary_display_available": True,
            })
            with (
                patch.object(srv, "_physical_secondary_monitors", return_value=[]),
                patch.object(vdd_mod, "sync_virtual_display_to_primary", return_value={"changed": False}),
                patch.object(vdd_mod, "is_virtual_active", return_value=True),
                patch.object(vdd_mod, "activate_virtual_display") as activate,
                patch.object(vdd_mod, "close_virtual_display_only") as close,
            ):
                for target in ("secondary", "primary", "secondary", "primary"):
                    result = srv._rpc_run_switch_display({"target": target})
                    self.assertTrue(result["ok"])
                    self.assertEqual(result["display_target"], target)
                    self.assertTrue(result["secondary_display_available"])
                close.assert_not_called()
                activate.assert_not_called()


class Beta23Req2ZeroFocusReplyInputTests(unittest.TestCase):
    def test_write_chat_editor_direct_zero_focus_preserves_foreground_and_maps_newlines_to_lf(self) -> None:
        backend = be.Win32BossBackend()
        user32 = Mock()
        boss_hwnd = 1001
        render_hwnd = 2002
        keeper_fg_hwnd = 9999

        user32.IsWindowEnabled.return_value = True
        user32.IsIconic.return_value = False
        user32.GetForegroundWindow.return_value = keeper_fg_hwnd
        user32.GetAncestor.return_value = boss_hwnd
        user32.GetWindowLongW.return_value = 0x00040000
        user32.SetWindowLongW.return_value = 0x00040000
        user32.PostMessageW.return_value = True

        def fake_screen_to_client(hwnd, pt_ptr):
            pt = pt_ptr._obj
            pt.x, pt.y = 420, 960
            return True

        user32.ScreenToClient.side_effect = fake_screen_to_client

        editor = SimpleNamespace(
            CurrentControlType=be.CT_GROUP,
            CurrentName="",
            CurrentClassName="chat-editor",
            CurrentIsOffscreen=False,
            CurrentBoundingRectangle=SimpleNamespace(left=800, top=1300, right=1400, bottom=1420),
            SetFocus=Mock(side_effect=AssertionError("Zero-focus path must NEVER call UIA editor.SetFocus()")),
        )
        import focus_guard

        with (
            patch.object(be.os, "name", "nt"),
            patch.object(backend, "_enable_dpi"),
            patch.object(backend, "_get_uia", return_value=SimpleNamespace(RawViewWalker=None)),
            patch.object(be, "assert_safe_action_target"),
            patch.object(backend, "map_uia_point_to_physical_screen", return_value=(900, 1360)),
            patch.object(backend, "list_render_child_hwnds", return_value=[render_hwnd]),
            patch.object(backend, "_select_render_target_hwnd", return_value=render_hwnd),
            patch.object(be.ctypes, "WinDLL", return_value=user32, create=True),
            patch.object(be.time, "sleep"),
            patch.object(
                focus_guard,
                "restore_foreground",
                side_effect=AssertionError("Zero-focus path must NEVER call restore_foreground"),
            ),
        ):
            ok = backend.write_chat_editor_direct(
                boss_hwnd,
                editor,
                "您好，方便沟通吗？\r\n期待回复！",
                activate_window=False,
            )

        self.assertTrue(ok)
        editor.SetFocus.assert_not_called()
        diag = backend._last_chat_write_diag
        self.assertEqual(diag["route"], "win32_zero_focus_wm_char")
        self.assertTrue(diag["fg_preserved"])
        self.assertEqual((diag["fg_before"], diag["fg_after"]), (keeper_fg_hwnd, keeper_fg_hwnd))

        # Dual-layer temporary WS_EX_NOACTIVATE (0x08000000) applied to boss_hwnd + render_hwnd and restored in reverse
        self.assertEqual(user32.SetWindowLongW.call_count, 4)
        self.assertEqual(
            [c.args for c in user32.SetWindowLongW.call_args_list],
            [
                (boss_hwnd, -20, 0x00040000 | 0x08000000),
                (render_hwnd, -20, 0x00040000 | 0x08000000),
                (render_hwnd, -20, 0x00040000),
                (boss_hwnd, -20, 0x00040000),
            ],
        )

        # Verify posted message sequence: WM_SETFOCUS to render_hwnd ONLY (never WM_ACTIVATE or cold WM_LBUTTONDOWN!),
        # followed by UTF-16LE WM_CHAR (0x0A, zero 0x0D!)
        posted = [(c.args[0], c.args[1], c.args[2]) for c in user32.PostMessageW.call_args_list]
        self.assertNotIn((boss_hwnd, 0x0006, 1), posted, "Must NEVER post WM_ACTIVATE(WA_ACTIVE) to background BOSS")
        self.assertFalse(
            any(msg == 0x0201 for (_target, msg, _wparam) in posted),
            "Must NEVER post WM_LBUTTONDOWN to cold background render HWND",
        )
        self.assertIn((render_hwnd, 0x0007, 0), posted)
        char_codes = [wparam for (target, msg, wparam) in posted if target == render_hwnd and msg == 0x0102]
        expected_text = "您好，方便沟通吗？\n期待回复！"
        self.assertEqual(char_codes, [ord(ch) for ch in expected_text])
        self.assertNotIn(0x0D, char_codes, "Must never post CR (0x0D) that could prematurely submit BOSS chat")

    def test_adapter_background_reply_routes_edit_and_group_through_zero_focus_writer(self) -> None:
        calls: list[tuple[int, str, bool]] = []
        backend = SimpleNamespace(
            write_chat_editor_direct=lambda hwnd, el, txt, *, activate_window=False: (
                calls.append((hwnd, txt, activate_window)) or True
            )
        )
        adapter = be.BossElectronAdapter(backend=backend)
        adapter.bound_window = SimpleNamespace(hwnd=4321)
        adapter._chat_ignore_foreground_guard = True

        edit_node = SimpleNamespace(
            CurrentControlType=be.CT_EDIT,
            GetCurrentPattern=Mock(side_effect=AssertionError("Background reply should use zero-focus WM_CHAR writer")),
        )
        self.assertTrue(adapter._write_chat_editor_text(edit_node, "岗位还在招，欢迎沟通"))
        self.assertEqual(calls, [(4321, "岗位还在招，欢迎沟通", False)])


class Beta23Req3And5MetricsAndHrFeedTests(unittest.TestCase):
    def test_per_stage_realtime_plus_one_no_double_count_and_mid_resume_stop_retention(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            srv = _make_server(tmp_dir)
            _, _, owner = srv._business_record_access(strict=True, require_native=True)
            today_iso = srv._records_today()

            # Seed an earlier run from TODAY (already finalized: 3 judged, 2 viewed, 1 sent)
            with contextlib.closing(ledger.connect(srv.db_path)) as db:
                with run_admission.start(db):
                    db.execute(
                        "INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, min_score, admission_build_id) "
                        "VALUES (?, ?, '', 10, 'job.md', 'h', 60, ?)",
                        ("earlier-today-run", f"{today_iso}T08:00:00+08:00", run_admission.BUILD_ID),
                    )
                    db.execute(
                        "INSERT INTO run_control(run_id, state, updated_at) VALUES ('earlier-today-run', 'stopped', ?)",
                        (f"{today_iso}T08:10:00+08:00",),
                    )
                db.execute(
                    """CREATE TABLE IF NOT EXISTS assessments (
                        run_id TEXT NOT NULL,
                        candidate_hash TEXT NOT NULL,
                        candidate_name TEXT NOT NULL,
                        started_at TEXT NOT NULL,
                        ended_at TEXT NOT NULL,
                        electronic_score INTEGER,
                        electronic_evidence TEXT NOT NULL DEFAULT '',
                        overall_score INTEGER NOT NULL DEFAULT 0,
                        hard_requirements TEXT NOT NULL DEFAULT '',
                        decision TEXT NOT NULL,
                        pros TEXT NOT NULL DEFAULT '',
                        cons TEXT NOT NULL DEFAULT '',
                        electronic_enabled INTEGER NOT NULL DEFAULT 1,
                        send_status TEXT NOT NULL,
                        resume_image_path TEXT,
                        updated_at TEXT NOT NULL,
                        assessed_at TEXT,
                        PRIMARY KEY(run_id, candidate_hash)
                    )"""
                )
                db.execute(
                    "INSERT INTO greeting_record_owners VALUES ('earlier-today-run', '', ?)",
                    (owner,),
                )
                for idx, (dec, elec, reason_code) in enumerate(
                    (("sent", 1, "hr_job_eligible"), ("skipped", 1, "hr_job_below_threshold"), ("skipped", 0, "list_veto")),
                    start=1,
                ):
                    chash = f"{idx:064x}"
                    ts = f"{today_iso}T08:05:0{idx}+08:00"
                    db.execute(
                        "INSERT INTO candidate_progress(run_id, candidate_hash, ordinal, started_at, electronic_opened_at, finished_at) "
                        "VALUES ('earlier-today-run', ?, ?, ?, ?, ?)",
                        (chash, idx, ts, ts if elec else None, ts),
                    )
                    db.execute(
                        "INSERT INTO assessments(run_id, candidate_hash, candidate_name, started_at, ended_at, electronic_evidence, "
                        "overall_score, hard_requirements, decision, pros, cons, electronic_enabled, send_status, updated_at, assessed_at) "
                        "VALUES ('earlier-today-run', ?, ?, ?, ?, ?, 80, 'ok', ?, '', '测试', ?, ?, ?, ?)",
                        (chash, f"晨间样本{idx}", ts, ts, json.dumps({"reason_code": reason_code}), dec, elec, dec, ts, ts),
                    )
                    db.execute(
                        "INSERT INTO greeting_record_owners VALUES ('earlier-today-run', ?, ?)",
                        (chash, owner),
                    )
                db.commit()
            # Ensure session_start is strictly after the 08:05 seeded records
            srv._started_at = datetime.fromisoformat(f"{today_iso}T09:00:00+08:00").timestamp()

            idle_before = srv._idle_run_status()
            self.assertEqual(idle_before["metrics_by_scope"]["session"]["judged"], 0)
            self.assertEqual(idle_before["metrics_by_scope"]["today"]["judged"], 3)
            self.assertEqual(idle_before["metrics_by_scope"]["today"]["viewed"], 2)

            # Now run a live ElectronGreetingLoop with 2 candidates:
            # Candidate 1 completes end-to-end ('sent'); Candidate 2 opens resume and then user clicks Stop during OCR!
            profile = _write_job_md(tmp_dir, min_view_s=0)
            harness = _MockBossHarness(
                [
                    _CandidateFixture(
                        "cand-complete",
                        ["电子测试工程师 5年经验"],
                        "五年电子测试与产线检验经验，熟练使用万用表、示波器执行检验标准。",
                    ),
                    _CandidateFixture(
                        "cand-stop-mid-resume",
                        ["电子测试技术员 4年经验"],
                        "四年电子测试与产线检验经验，熟悉万用表与示波器。",
                    ),
                ]
            )
            run_id = "live-session-run-1"
            srv._session_run_ids.add(run_id)
            srv._active_run_id = run_id

            emitted_snapshots: list[tuple[str, dict]] = []
            srv.emit_event = lambda method, params: (
                emitted_snapshots.append((str(params.get("stage") or ""), params))
                if method == "event.run_state"
                else None
            )

            now_clock = lambda: datetime.fromisoformat(f"{today_iso}T10:30:00+08:00")
            loop = egl.ElectronGreetingLoop(
                config=egl.LoopConfig(
                    profile_path=profile,
                    db_path=srv.db_path,
                    run_id=run_id,
                    target=5,
                    min_score=60,
                    poll_interval_s=0.01,
                    greeting_record_owner=lambda _acc: owner,
                ),
                boss_adapter=harness,
                anomaly_monitor=am.AnomalyMonitor(collector=harness, db_path=srv.db_path, clock_fn=now_clock),
                config_provider=srv.provider,
                ocr_fn=harness.ocr_fn,
                on_progress=lambda payload: srv._on_loop_progress(run_id, payload),
                composition_visible_fn=lambda: False,
                foreground_window_fn=lambda: 0x3102A,
                sleep_fn=lambda _s: None,
                clock_fn=now_clock,
            )
            loop._ensure_run_record()
            with contextlib.closing(ledger.connect(srv.db_path)) as db:
                db.execute("INSERT OR IGNORE INTO greeting_record_owners VALUES (?, '', ?)", (run_id, owner))
                db.commit()

            orig_ocr = loop._capture_and_ocr_resume
            ocr_calls = 0

            def ocr_with_second_stop(overlay, **kwargs):
                nonlocal ocr_calls
                ocr_calls += 1
                if ocr_calls == 2:
                    loop.request_stop()
                    raise egl._LoopHalt("manual_stop", state="stopped")
                return orig_ocr(overlay, **kwargs)

            loop._capture_and_ocr_resume = ocr_with_second_stop
            result = loop.run()
            self.assertEqual(result.state, "stopped")
            self.assertEqual(result.viewed, 2)
            self.assertEqual(result.electronic_opened, 2)
            self.assertEqual(result.sent, 1)

            stage_seq = [
                (
                    st,
                    snap["metrics_by_scope"]["session"]["judged"],
                    snap["metrics_by_scope"]["session"]["viewed"],
                    snap["metrics_by_scope"]["session"]["greeted"],
                    snap["metrics_by_scope"]["today"]["judged"],
                    snap["metrics_by_scope"]["today"]["viewed"],
                )
                for st, snap in emitted_snapshots
                if st in ("list_judged", "resume_opened", "candidate_processed")
            ]
            # Exact step-by-step +1 progression with ZERO +2 double-count and ZERO -1 rollback:
            self.assertEqual(
                stage_seq,
                [
                    ("list_judged", 1, 0, 0, 4, 2),
                    ("resume_opened", 1, 1, 0, 4, 3),
                    ("candidate_processed", 1, 1, 1, 4, 3),
                    ("list_judged", 2, 1, 1, 5, 3),
                    ("resume_opened", 2, 2, 1, 5, 4),
                ],
            )

            # After run stops mid-resume on Candidate 2, SQLite permanently retains judged=2, viewed=2!
            srv._active_run_id = None
            srv._active_loop_stats = None
            after_stop = srv._idle_run_status()
            m_sess = after_stop["metrics_by_scope"]["session"]
            m_today = after_stop["metrics_by_scope"]["today"]
            m_total = after_stop["metrics_by_scope"]["total"]
            self.assertEqual((m_sess["judged"], m_sess["viewed"], m_sess["greeted"]), (2, 2, 1))
            self.assertEqual((m_today["judged"], m_today["viewed"], m_today["greeted"]), (5, 4, 2))
            for key in ("judged", "viewed", "greeted", "skipped", "review"):
                self.assertLessEqual(m_sess[key], m_today[key])
                self.assertLessEqual(m_today[key], m_total[key])

            for scope, counts in (("recent", m_sess), ("today", m_today), ("all", m_total)):
                for metric in ("judged", "viewed", "greeted", "skipped", "review"):
                    page = srv._rpc_run_greeting_records(
                        {"records_account": owner, "scope": scope, "dashboard_metric": metric})
                    self.assertEqual(len(page["items"]), counts[metric], (scope, metric))
            with self.assertRaises(sidecar_server.protocol.ProtocolError):
                srv._rpc_run_greeting_records({"records_account": "another", "dashboard_metric": "judged"})

    def test_legacy_exchange_requests_and_duplicate_aliases(self):
        with tempfile.TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            _, _, owner = srv._business_record_access(strict=True, require_native=True)
            stamp = srv._records_today() + "T09:00:00+08:00"
            with contextlib.closing(srv.auto_reply_controller._open_reply_ledger_db()) as db, db:
                db.execute("DROP TABLE dashboard_exchanges")
                for key in ("chat", "native", "person"):
                    db.execute("""INSERT INTO conversation_exchanges
                        (record_owner,conv_key,candidate_uid,updated_at,phone_exchanged)
                        VALUES(?,?,?,?,1)""", (owner, key, "person", stamp))
            history = [
                dict(conversation_key="other", sent_at=stamp, phone_exchanged=True),
                dict(conversation_key="other", sent_at=stamp, resume_exchanged=True),
                dict(conversation_key="pending", sent_at=stamp, wechat_exchanged=True,
                     exchange_action={"state": "exchange_clicked", "kind": "wechat"}),
            ]
            data = srv._dashboard_exchange_rows(owner, history, set(), srv._records_today())
            self.assertEqual(len(data["today"]), 2)
            other = next(item for item in data["total"] if item["conversation_key"] == "other")
            self.assertTrue(other["phone_exchanged"] and other["resume_exchanged"])

    def test_exchange_dashboard_counts_chats_not_requests_aliases_or_replies(self):
        with tempfile.TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            _, _, owner = srv._business_record_access(strict=True, require_native=True)
            ctrl = srv.auto_reply_controller
            now = datetime.fromisoformat(srv._records_today() + "T12:00:00+08:00")
            srv._started_at = now.timestamp() - 60
            def observe(chat, kind, at=now, account=owner, request=False):
                ctrl._clock = lambda: at
                ctrl._update_conversation_exchange_flags(
                    record_owner=account, keys=[chat, "row-" + chat, "uid-" + chat],
                    candidate_uid="uid-" + chat, candidate_name="同名示例", job_title="测试工程师",
                    flags={kind + "_exchanged": True},
                    exchange_result={"kind": kind, "state": "exchange_sent"} if request else None)
            observe("one", "wechat")
            observe("one", "phone")
            observe("one", "resume")
            observe("two", "phone", now - timedelta(hours=1))
            observe("three", "resume", now - timedelta(days=1))
            observe("three", "resume")  # rescanning history cannot redate a completed exchange
            observe("four", "wechat", request=True)
            observe("foreign", "resume", account="other")
            args = dict(records_account=owner, dashboard_metric="exchanged")
            with contextlib.closing(srv._open_ledger()) as db:
                counts = srv._compute_metrics_by_scope(db, record_owner=owner)
            for key, scope, expected in (("session", "recent", 1), ("today", "today", 2), ("total", "all", 3)):
                self.assertEqual(counts[key]["exchanged"], expected)
                self.assertEqual(counts[key]["replied"], 0)
                page = srv._rpc_reply_records_list(dict(args, scope=scope))
                self.assertEqual(page["total"], expected)
                self.assertEqual(len(page["sent_records"]), expected)
                self.assertFalse(page["takeovers"])
                first = page["sent_records"][0]
                self.assertEqual(first["conversation_key"], "one")
                self.assertTrue(all(first[k + "_exchanged"] for k in ("wechat", "phone", "resume")))
            observe("four", "wechat")
            page = srv._rpc_reply_records_list(dict(args, scope="all", offset=2, limit=1))
            self.assertEqual((page["total"], len(page["sent_records"])), (4, 1))
            self.assertEqual(page["sent_records"][0]["conversation_key"], "two")
            with self.assertRaises(sidecar_server.protocol.ProtocolError):
                srv._rpc_reply_records_list(dict(args, records_account="other"))

    def test_unified_10_item_hr_feed_merges_greeting_and_reply_records_and_pushes_on_reply_event(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            _, _, owner = srv._business_record_access(strict=True, require_native=True)
            today_iso = srv._records_today()
            srv._started_at = datetime.fromisoformat(f"{today_iso}T09:00:00+08:00").timestamp()
            srv._session_run_ids.add("run-hr-feed")

            with contextlib.closing(ledger.connect(srv.db_path)) as db:
                with run_admission.start(db):
                    db.execute(
                        "INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, min_score, admission_build_id) "
                        "VALUES ('run-hr-feed', ?, '', 20, 'job.md', 'h', 60, ?)",
                        (f"{today_iso}T09:01:00+08:00", run_admission.BUILD_ID),
                    )
                    db.execute(
                        "INSERT INTO run_control(run_id, state, updated_at) VALUES ('run-hr-feed', 'stopped', ?)",
                        (f"{today_iso}T10:00:00+08:00",),
                    )
                db.execute(
                    """CREATE TABLE IF NOT EXISTS assessments (
                        run_id TEXT NOT NULL,
                        candidate_hash TEXT NOT NULL,
                        candidate_name TEXT NOT NULL,
                        started_at TEXT NOT NULL,
                        ended_at TEXT NOT NULL,
                        electronic_score INTEGER,
                        electronic_evidence TEXT NOT NULL DEFAULT '',
                        overall_score INTEGER NOT NULL DEFAULT 0,
                        hard_requirements TEXT NOT NULL DEFAULT '',
                        decision TEXT NOT NULL,
                        pros TEXT NOT NULL DEFAULT '',
                        cons TEXT NOT NULL DEFAULT '',
                        electronic_enabled INTEGER NOT NULL DEFAULT 1,
                        send_status TEXT NOT NULL,
                        resume_image_path TEXT,
                        updated_at TEXT NOT NULL,
                        assessed_at TEXT,
                        PRIMARY KEY(run_id, candidate_hash)
                    )"""
                )
                db.execute("INSERT INTO greeting_record_owners VALUES ('run-hr-feed', '', ?)", (owner,))
                for i in range(1, 8):
                    ch = f"{i:064x}"
                    ts = f"{today_iso}T09:{10 + i:02d}:00+08:00"
                    dec = "sent" if i % 2 == 1 else "review"
                    ev = json.dumps(
                        {
                            "candidate_name": f"合成候选人{i}号",
                            "job_title": "电子测试工程师",
                            "reason_zh": "命中正向词库达标",
                        },
                        ensure_ascii=False,
                    )
                    db.execute(
                        "INSERT INTO assessments(run_id, candidate_hash, candidate_name, started_at, ended_at, electronic_evidence, "
                        "overall_score, hard_requirements, decision, pros, cons, electronic_enabled, send_status, updated_at, assessed_at) "
                        "VALUES ('run-hr-feed', ?, ?, ?, ?, ?, 85, 'ok', ?, '', '命中正向词库达标', 1, ?, ?, ?)",
                        (ch, f"合成候选人{i}号", ts, ts, ev, dec, dec, ts, ts),
                    )
                    db.execute("INSERT INTO greeting_record_owners VALUES ('run-hr-feed', ?, ?)", (ch, owner))
                db.commit()

            prefs = srv._open_reply_preferences()
            prefs.data["sent_replies"] = [
                {
                    "id": f"rep-{j}",
                    "record_owner": owner,
                    "run_id": "run-hr-feed",
                    "candidate_name": f"合成沟通人{j}号",
                    "source_name_masked": False,
                    "job_title": "硬件工程师",
                    "question_summary": "请问上班时间？",
                    "reply_text": "您好，双休早九晚六。",
                    "reply_source": "followup" if j == 5 else "rag",
                    "wechat_exchanged": j == 4,
                    "sent_at": f"{today_iso}T09:{30 + j:02d}:00+08:00",
                    "conversation_key": f"conv-synth-{j}",
                }
                for j in range(1, 6)
            ]
            prefs.flush()

            pushed_events: list[tuple[str, dict]] = []
            srv.emit_event = lambda m, p: pushed_events.append((m, p))
            srv._on_reply_subsystem_event(
                "event.reply_queue",
                {"pending_count": 0, "stats": {"replied": 5, "handoffs": 0}},
            )
            run_pushes = [p for m, p in pushed_events if m == "event.run_state"]
            self.assertEqual(len(run_pushes), 1)

            feed = run_pushes[0]["recent_hr_records_by_scope"]["session"]
            self.assertEqual(len(feed), 10, "Must cap unified HR summary feed at 10 items")
            # Newest 5 are replies (09:35 down to 09:31), followed by newest 5 greetings (09:17 down to 09:13)
            self.assertEqual([it["kind"] for it in feed[:5]], ["reply"] * 5)
            self.assertEqual([it["kind"] for it in feed[5:]], ["greeting"] * 5)
            self.assertEqual(feed[0]["status_label"], "跟进回复")
            self.assertEqual(feed[0]["candidate_name"], "合成沟通人5号")
            self.assertIn("已换微信", feed[1]["exchange_badges"])
            self.assertEqual(run_pushes[0]["metrics_by_scope"]["session"]["exchanged"], 1)
            exchanges = srv._rpc_reply_records_list({"records_account": owner, "dashboard_metric": "exchanged"})
            self.assertEqual(exchanges["total"], 1)
            self.assertTrue(exchanges["sent_records"][0]["wechat_exchanged"])
            self.assertIsNotNone(feed[0]["reply_record"])
            self.assertIsNotNone(feed[5]["greeting_record"])
            page = srv._rpc_reply_records_list({
                "records_account": owner, "dashboard_metric": "replied", "scope": "recent", "limit": 2, "offset": 3})
            self.assertEqual(page["total"], 5)
            self.assertEqual(len(page["sent_records"]), 2)
            self.assertFalse(page["takeovers"])
            now = srv._started_at + 100
            with patch.object(srv, "_read_reply_takeovers", return_value={
                "handoffs": [{"updated": now}, {"updated": now - 86400}],
                "manual_conversations": [{"id": "not-a-handoff"}],
            }):
                for scope, expected in [("recent", 1), ("today", 1), ("all", 2)]:
                    page = srv._rpc_reply_records_list({
                        "records_account": owner, "dashboard_metric": "pending_takeover", "scope": scope})
                    self.assertEqual(page["total"], expected)
                    self.assertEqual(len(page["takeovers"]), expected)
                    self.assertFalse(page["sent_records"])


class Beta23Req6SequentialMultiJobAndOrderPersistenceTests(unittest.TestCase):
    def test_multi_job_greets_strictly_top_to_bottom_until_each_target_filled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            profile = _write_job_md(tmp_dir, min_view_s=0)
            store = egl.GreetingQuotas(tmp_dir / "quota.sqlite3")
            store.set_target("acc-seq", "岗位甲", 2)
            store.set_target("acc-seq", "岗位乙", 2)
            store.set_target("acc-seq", "岗位丙", 1)

            fixtures = [
                _CandidateFixture(
                    f"seq-cand-{i}",
                    [f"电子测试工程师 第{i}号 5年"],
                    "五年电子测试与产线检验经验，熟练操作万用表与示波器执行检验标准。",
                )
                for i in range(1, 10)
            ]
            harness = _MockBossHarness(fixtures)
            all_cards = harness.extract_recommend_cards()
            by_job = {
                "岗位甲": all_cards[0:3],
                "岗位乙": all_cards[3:6],
                "岗位丙": all_cards[6:9],
            }

            sent_job_order: list[str] = []
            logs: list[str] = []
            loop = egl.ElectronGreetingLoop(
                config=egl.LoopConfig(
                    profile_path=profile,
                    db_path=tmp_dir / "ledger.sqlite3",
                    target=5,
                    min_score=60,
                    poll_interval_s=0.01,
                    rest_after_greetings_override=1,
                    rest_seconds_override=0.01,
                    quota_store=store,
                    quota_account="acc-seq",
                    quota_jobs=(
                        ("岗位甲", profile, {"boss_published_title": "岗位甲"}),
                        ("岗位乙", profile, {"boss_published_title": "岗位乙"}),
                        ("岗位丙", profile, {"boss_published_title": "岗位丙"}),
                    ),
                    boss_job_title="岗位甲",
                ),
                boss_adapter=harness,
                anomaly_monitor=am.AnomalyMonitor(collector=harness, db_path=tmp_dir / "ledger.sqlite3"),
                ocr_fn=harness.ocr_fn,
                on_progress=lambda payload: (
                    sent_job_order.append(loop.boss_job_title)
                    if payload.get("stage") == "candidate_processed" and payload.get("detail") == "sent"
                    else None
                ),
                on_log=lambda entry: logs.append(str(entry.get("message") or "")),
                composition_visible_fn=lambda: False,
                foreground_window_fn=lambda: 0x3102A,
                sleep_fn=lambda _s: None,
            )
            harness.read_current_recommend_job_title = lambda: loop.boss_job_title
            harness.extract_recommend_cards = lambda: list(by_job[loop.boss_job_title])
            orig_build = harness._build_overlay

            def identified_overlay(cand):
                ov = orig_build(cand)
                ov.resume_anchor_id = cand.label
                return ov

            harness._build_overlay = identified_overlay

            res = loop.run()
            self.assertEqual(res.stop_reason, "job_quotas_finished")
            # Even with rest_after_greetings=1, MUST finish 岗位甲 (2) -> 岗位乙 (2) -> 岗位丙 (1) sequentially!
            self.assertEqual(sent_job_order, ["岗位甲", "岗位甲", "岗位乙", "岗位乙", "岗位丙"])
            self.assertTrue(any("岗位「岗位甲」已完成设定打招呼目标，按列表顺序切换至下一岗位「岗位乙」" in m for m in logs))
            self.assertTrue(any("岗位「岗位乙」已完成设定打招呼目标，按列表顺序切换至下一岗位「岗位丙」" in m for m in logs))

    def test_job_sort_order_persists_across_restart_and_appends_newly_fetched_jobs_at_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            srv = _make_server(tmp_dir)
            srv._published_jobs = [
                {"boss_job_id": "101", "boss_job_key": "boss-id:101", "boss_published_title": "岗位一", "status_label": "开放中"},
                {"boss_job_id": "102", "boss_job_key": "boss-id:102", "boss_published_title": "岗位二", "status_label": "开放中"},
                {"boss_job_id": "103", "boss_job_key": "boss-id:103", "boss_published_title": "岗位三", "status_label": "开放中"},
            ]
            srv._published_jobs_date = srv._records_today()

            # Drag reorder to: 岗位三 -> 岗位一 -> 岗位二 (even before binding cloud jobs!)
            saved = srv._rpc_platform_job_configs_save(
                {
                    "order_only": True,
                    "order_keys": ["boss-id:103", "boss-id:101", "boss-id:102"],
                    "items": [
                        {"boss_job_key": "boss-id:103", "boss_published_title": "岗位三", "auto_greet": False, "auto_reply": False, "greet_target": 0},
                        {"boss_job_key": "boss-id:101", "boss_published_title": "岗位一", "auto_greet": False, "auto_reply": False, "greet_target": 0},
                        {"boss_job_key": "boss-id:102", "boss_published_title": "岗位二", "auto_greet": False, "auto_reply": False, "greet_target": 0},
                    ],
                }
            )
            self.assertEqual([it["boss_published_title"] for it in saved["items"]], ["岗位三", "岗位一", "岗位二"])

            # Simulate restarting PlatformClient from the same persisted SecretsStore + fetching a new 4th BOSS job!
            reloaded_client = PlatformClient(secrets_store=srv.platform_client._store, in_memory=False)
            srv.platform_client = reloaded_client
            srv._published_jobs = [
                {"boss_job_id": "101", "boss_job_key": "boss-id:101", "boss_published_title": "岗位一", "status_label": "开放中"},
                {"boss_job_id": "104", "boss_job_key": "boss-id:104", "boss_published_title": "新发布岗位四", "status_label": "开放中"},
                {"boss_job_id": "102", "boss_job_key": "boss-id:102", "boss_published_title": "岗位二", "status_label": "开放中"},
                {"boss_job_id": "103", "boss_job_key": "boss-id:103", "boss_published_title": "岗位三", "status_label": "开放中"},
            ]
            snap_after_refresh = srv._rpc_platform_job_configs_get({})
            self.assertEqual(
                [it["boss_published_title"] for it in snap_after_refresh["items"]],
                ["岗位三", "岗位一", "岗位二", "新发布岗位四"],
            )


class Beta23VersionAlignmentTests(unittest.TestCase):
    def test_beta23_version_alignment(self) -> None:
        expected = "1.6.133"
        expected_manifest = "1.6.133.0"
        self.assertEqual(updater_mod.APP_VERSION, expected)
        ver_json = json.loads((REPO_ROOT / "engine" / "version.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(ver_json["version"], expected)
        self.assertEqual(ver_json["channel"], "stable")
        self.assertEqual(ver_json["epoch"], 2)

        pkg = json.loads((REPO_ROOT / "apps" / "desktop" / "package.json").read_text(encoding="utf-8-sig"))
        pkg_lock = json.loads((REPO_ROOT / "apps" / "desktop" / "package-lock.json").read_text(encoding="utf-8-sig"))
        tauri_conf = json.loads(
            (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8-sig")
        )
        cargo_toml = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8-sig")
        cargo_lock = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.lock").read_text(encoding="utf-8-sig")
        app_manifest = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "app.manifest").read_text(encoding="utf-8-sig")

        self.assertEqual(pkg["version"], expected)
        self.assertEqual(pkg_lock["version"], expected)
        self.assertEqual(pkg_lock["packages"][""]["version"], expected)
        self.assertEqual(tauri_conf["version"], expected)
        self.assertIn(f'version = "{expected}"', cargo_toml)
        self.assertIn(f'name = "boss-hosting-desktop"\nversion = "{expected}"', cargo_lock)
        self.assertIn(f'version="{expected_manifest}"', app_manifest)


if __name__ == "__main__":
    unittest.main()
