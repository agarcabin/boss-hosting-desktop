"""0.3.1-beta.17 targeted backend unit tests:
1. Non-blocking concurrent RPC dispatch: slow `run.switch_display` NEVER starves or times out
   lightweight RPCs (`schedule.config.save`, `run.greeting_records`, `reply.records.list`,
   `system.health`, `reminders.clear_manual`).
2. `_rpc_schedule_config_save` wakes the background scheduler without blocking on `_boss_ui_lock`,
   and `_switch_to_secondary_display` never holds `_boss_ui_lock` during virtual display activation.
3. `_usable_secondary_monitor` accepts non-overlapping vertical-offset / left-placed secondary
   monitors on 16:10 laptops (e.g. 2560x1600) while still rejecting overlapping bounds.
4. `run.greeting_records` and `reply.records.list` succeed when `records_account` is empty/omitted
   (eliminating startup race), strictly reject mismatched non-empty `records_account`, recover
   from empty latest runs and standalone restarts under `scope="recent"`, and retain full history
   after `reminders.clear_manual`.
5. Self-check begins with `bootstrap_self_check` (启动自检程序) and uses HR-friendly Chinese copy.
6. Version alignment across all manifests (`0.3.1-beta.17` / `app.manifest` `0.3.1.17`).
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
for _p in (str(ENGINE_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config_provider  # noqa: E402
import ledger  # noqa: E402
import run_admission  # noqa: E402
import secrets_dpapi  # noqa: E402
import virtual_display  # noqa: E402
from hosting_sidecar import protocol  # noqa: E402
from hosting_sidecar.server import ASYNC_RPC_METHODS, SidecarServer  # noqa: E402


def _make_server(tmp: Path) -> SidecarServer:
    provider = config_provider.LocalDesktopConfigProvider(
        configs_root=tmp / "configs",
        settings_file=tmp / "settings.json",
        secrets_store=secrets_dpapi.SecretsStore(tmp / "secrets.dpapi", in_memory=True),
    )
    srv = SidecarServer(
        bearer_token="b" * 64,
        provider=provider,
        db_path=tmp / "ledger.sqlite3",
        reply_db_path=tmp / "reply.sqlite3",
        reply_prefs_root=tmp / "reply-prefs",
        auto_start_monitor=False,
    )
    srv.platform_client._base_url = "https://platform.example.invalid/platform"
    srv.platform_client._access_token = "tok_synthetic_b17"
    srv.platform_client._offline_mode = False
    srv.platform_client._user = {"id": 301, "username": "hr_beta17", "role": "recruiter"}
    return srv


class TestBeta17DisplayRecordsAndSelfCheck(unittest.TestCase):
    def test_daily_cache_scoped_and_delete_local_only(self):
        from unittest.mock import Mock, patch
        from hosting_sidecar import server as srvmod
        with tempfile.TemporaryDirectory() as td, patch.object(secrets_dpapi, "dpapi_protect", side_effect=lambda x:x), \
                patch.object(secrets_dpapi, "dpapi_unprotect", side_effect=lambda x:x):
            root = Path(td)
            s = _make_server(root)
            s.boss.read_current_native_account_id = Mock(return_value="test-account")
            key = s._daily_check_key()
            self.assertTrue(key)
            jobs = [{"key": i, "title": i, "status": "active"} for i in ("alpha", "beta")]
            s._daily_check_save(key, "jobs", {"ok": True, "jobs": jobs, "account_label": "test"})
            s._daily_check_save(key, "monthly", {"uploaded": True})
            other = _make_server(root)
            other.boss.read_current_native_account_id = Mock(return_value="test-account")
            self.assertEqual(other._daily_check_key(), key)
            self.assertEqual(set(other._daily_check_read(key)), {"jobs", "monthly"})
            self.assertFalse(other._daily_check_read((key[0], key[1], "different")))
            self.assertFalse(other._daily_check_read((key[0], "different", key[2])))
            with patch.object(srvmod.platform_mod, "_china_today_iso", return_value="2088-04-02"):
                self.assertFalse(other._daily_check_read(other._daily_check_key()))
            s._restore_daily_jobs(s._daily_check_read(key))
            s.platform_client._persist_session = Mock()
            s.platform_client.save_local_job_configs([
                {"boss_published_title": i, "boss_job_key": i, "auto_greet": True,
                 "greet_target": 3, "job_id": 11} for i in ("alpha", "beta")], active_title="alpha")
            payload = {"delete_card_key": "alpha", "boss_account_label": "test"}
            with self.assertRaises(ValueError):
                s._rpc_platform_job_configs_save({**payload, "boss_account_label": "other"})
            with patch.object(s, "is_hosting_active", return_value=True), self.assertRaises(ValueError):
                s._rpc_platform_job_configs_save(payload)
            s._rpc_platform_job_configs_save(payload)
            self.assertNotIn("alpha", s.platform_client._daily_mappings)
            self.assertIn("beta", s.platform_client._daily_mappings)
            self.assertFalse(s.platform_client.active_mapping)
            cached = other._daily_check_read(key)
            self.assertTrue(cached["monthly"]["uploaded"])
            other._restore_daily_jobs(cached)
            self.assertEqual([r["title"] for r in other._cached_open_jobs_list()], ["beta"])
            other._daily_check_file(key).write_bytes(b"bad cache")
            self.assertEqual(other._daily_check_read(key), {})

    def test_background_setting_and_legacy_preference(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root/"settings.json").write_text('{"secondary_hosting":true}', encoding="utf8")
            s = _make_server(root)
            cfg = s.provider.get_settings()["settings"]
            self.assertTrue(cfg["background_hosting"])
            self.assertFalse(cfg["secondary_hosting"])
            s.provider.save_settings({"background_hosting": False})
            self.assertFalse(s.provider.get_settings()["settings"]["background_hosting"])

    def test_slow_display_switch_never_blocks_schedule_save_or_record_rpcs(self) -> None:
        self.assertIn("run.switch_display", ASYNC_RPC_METHODS)
        with tempfile.TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            entered = threading.Event()
            release = threading.Event()

            def slow_switch(_params: dict) -> dict:
                entered.set()
                release.wait(5.0)
                return {"ok": True, "display_target": "secondary", "on_secondary_display": True}

            # Keep this transport test independent of the live desktop's UIA latency.
            srv.boss.detect_state = lambda **_: {"state": "not_running", "main_process_count": 0}
            srv._methods["run.switch_display"] = slow_switch
            s_conn, c_conn = protocol.make_in_memory_pair()
            worker = threading.Thread(target=srv.serve_connection, args=(s_conn,), daemon=True)
            worker.start()
            try:
                def send(req_id: int, method: str, params: dict) -> None:
                    c_conn.write_line(protocol.encode_message(protocol.make_request(method, params, req_id)))

                def recv(timeout: float = 2.0) -> dict:
                    deadline = time.monotonic() + timeout
                    while True:
                        rem = max(0.05, deadline - time.monotonic())
                        raw = c_conn.read_line(rem)
                        self.assertIsNotNone(raw, "RPC response timed out")
                        msg = protocol.decode_message(raw)
                        if "id" in msg:
                            return msg

                send(1, "auth.hello", {"token": "b" * 64, "client": "boss-hosting-desktop"})
                self.assertTrue(recv()["result"]["authenticated"])

                # 1) Start a slow run.switch_display
                send(2, "run.switch_display", {"target": "secondary"})
                self.assertTrue(entered.wait(2.0), "slow run.switch_display did not start")

                # 2) While run.switch_display is still blocked, lightweight RPCs must complete immediately
                t0 = time.monotonic()
                send(
                    3,
                    "schedule.config.save",
                    {
                        "enabled": True,
                        "slots": [
                            {
                                "id": "s1",
                                "enabled": True,
                                "start_time": "09:00",
                                "end_time": "12:00",
                                "greet_enabled": True,
                                "reply_enabled": True,
                            }
                        ],
                    },
                )
                send(4, "run.greeting_records", {"scope": "all", "records_account": ""})
                send(5, "reply.records.list", {"scope": "all", "records_account": ""})
                send(6, "system.health", {})
                send(7, "reminders.clear_manual", {"scope": "all"})

                got = {}
                for _ in range(5):
                    resp = recv(2.0)
                    got[resp["id"]] = resp
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 1.5, f"Lightweight RPCs took too long ({elapsed:.2f}s)")
                self.assertEqual(set(got.keys()), {3, 4, 5, 6, 7})
                self.assertTrue(got[3]["result"]["ok"])
                self.assertTrue(got[4]["result"]["ok"])
                self.assertTrue(got[5]["result"]["ok"])
                self.assertIn("ok", got[6]["result"])
                self.assertTrue(got[7]["result"]["ok"])

                # 3) Release slow switch and collect id=2
                release.set()
                resp2 = recv(2.0)
                self.assertEqual(resp2["id"], 2)
                self.assertTrue(resp2["result"]["ok"])
            finally:
                release.set()
                c_conn.close()
                worker.join(timeout=2.0)

    def test_schedule_save_does_not_block_on_boss_ui_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            srv._boss_ui_lock.acquire()
            try:
                t0 = time.monotonic()
                res = srv._rpc_schedule_config_save(
                    {
                        "enabled": True,
                        "slots": [
                            {
                                "id": "all-day",
                                "enabled": True,
                                "start_time": "00:00",
                                "end_time": "23:59",
                                "greet_enabled": True,
                                "reply_enabled": True,
                            }
                        ],
                    }
                )
                self.assertTrue(res["ok"])
                self.assertLess(time.monotonic() - t0, 1.0)
                self.assertTrue(srv._hosting_sched_wake.is_set())
            finally:
                srv._boss_ui_lock.release()

    def test_usable_secondary_monitor_allows_vertical_offset_and_left_placement(self) -> None:
        primary = {"bounds": (0, 0, 2560, 1600)}
        right_aligned = {"bounds": (2560, 0, 4480, 1080)}
        right_offset = {"bounds": (2560, 260, 4480, 1340)}
        left_placed = {"bounds": (-1920, 0, 0, 1080)}
        overlapping = {"bounds": (1920, 0, 3840, 1080)}
        too_small = {"bounds": (2560, 0, 3000, 400)}

        self.assertTrue(virtual_display._usable_secondary_monitor(primary, right_aligned))
        self.assertTrue(virtual_display._usable_secondary_monitor(primary, right_offset))
        self.assertTrue(virtual_display._usable_secondary_monitor(primary, left_placed))
        self.assertFalse(virtual_display._usable_secondary_monitor(primary, overlapping))
        self.assertFalse(virtual_display._usable_secondary_monitor(primary, too_small))

    def test_records_recover_from_empty_recent_run_empty_records_account_and_preserve_history_after_clear(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            _, _, owner = srv._business_record_access(strict=True, require_native=True)

            # Seed ledger with a non-empty earlier run + a newer empty aborted run
            with contextlib.closing(ledger.connect(srv.db_path)) as db:
                with run_admission.start(db):
                    for rid, st in (
                        ("run-with-data", "2026-12-19T09:00:00+08:00"),
                        ("run-empty-latest", "2026-12-19T23:29:45+08:00"),
                    ):
                        db.execute(
                            "INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, min_score, admission_build_id) "
                            "VALUES (?, ?, '', 25, 'job.md', 'h', 70, ?)",
                            (rid, st, run_admission.BUILD_ID),
                        )
                        db.execute(
                            "INSERT INTO run_control(run_id, state, updated_at) VALUES (?, 'stopped', ?)",
                            (rid, st),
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
                # Newer empty run has an owner sentinel row (0 assessments)
                db.execute(
                    "INSERT INTO greeting_record_owners(run_id, record_key, owner) VALUES (?, '', ?)",
                    ("run-empty-latest", owner),
                )
                # Older run has 2 real assessments (1 sent + 1 review)
                for idx, (chash, dec) in enumerate((("a" * 32, "sent"), ("b" * 32, "review")), start=1):
                    db.execute(
                        "INSERT INTO assessments(run_id, candidate_hash, candidate_name, started_at, ended_at, overall_score, "
                        "hard_requirements, decision, pros, cons, electronic_enabled, send_status, updated_at, assessed_at) "
                        "VALUES (?, ?, ?, '2026-12-19T09:05:00+08:00', '2026-12-19T09:05:10+08:00', 85, '{}', ?, '匹配', '测试原因', 1, 'sent', "
                        "'2026-12-19T09:05:10+08:00', '2026-12-19T09:05:10+08:00')",
                        ("run-with-data", chash, f"样本候选人{idx}", dec),
                    )
                    db.execute(
                        "INSERT INTO greeting_record_owners(run_id, record_key, owner) VALUES (?, ?, ?)",
                        ("run-with-data", chash, owner),
                    )
                db.commit()

            # Seed standalone reply history (no run_id on record, latest_run_id=None after restart)
            prefs = srv._open_reply_preferences()
            prefs.data["sent_replies"] = [
                {
                    "id": "reply-1",
                    "record_owner": owner,
                    "candidate_name": "样本回复候选人",
                    "job_title": "前端工程师",
                    "question_summary": "请问薪资范围？",
                    "reply_text": "您好，薪资面议。",
                    "sent_at": "2026-12-19T15:30:00+08:00",
                    "conversation_key": "conv-1",
                }
            ]
            prefs.flush()

            # 1) Empty records_account="" must NOT falsely fail with records_identity_changed
            g_recent = srv._rpc_run_greeting_records({"scope": "recent", "records_account": ""})
            self.assertTrue(g_recent["ok"])
            self.assertEqual(g_recent["latest_run_id"], "run-with-data")
            self.assertEqual(len(g_recent["items"]), 2)
            self.assertEqual(g_recent["total_history"], 2)

            r_recent = srv._rpc_reply_records_list({"scope": "recent", "records_account": ""})
            self.assertTrue(r_recent["ok"])
            self.assertEqual(len(r_recent["sent_records"]), 1)
            self.assertEqual(r_recent["total"], 1)

            # 2) Non-empty foreign records_account MUST still raise records_identity_changed
            with self.assertRaisesRegex(protocol.ProtocolError, "records_identity_changed"):
                srv._rpc_run_greeting_records({"scope": "all", "records_account": "foreign-owner-hash"})
            with self.assertRaisesRegex(protocol.ProtocolError, "records_identity_changed"):
                srv._rpc_reply_records_list({"scope": "all", "records_account": "foreign-owner-hash"})

            # 3) Clearing manual reminders keeps all historical records readable
            clear_res = srv._rpc_reminders_clear_manual({"scope": "all"})
            self.assertTrue(clear_res["ok"])
            g_after = srv._rpc_run_greeting_records({"scope": "all", "records_account": owner})
            self.assertEqual(len(g_after["items"]), 2)
            self.assertEqual(g_after["review_reminder_count"], 0)
            r_after = srv._rpc_reply_records_list({"scope": "all", "records_account": owner})
            self.assertEqual(len(r_after["sent_records"]), 1)

    def test_self_check_starts_with_bootstrap_step_and_uses_hr_friendly_copy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            steps = srv._init_self_check_progress(
                include_screenshot=True,
                fetch_jobs_flag=True,
                allow_navigation=True,
            )
            self.assertEqual(steps[0]["id"], "bootstrap_self_check")
            self.assertEqual(steps[0]["title"], "启动自检程序")

            items = srv._build_self_check_items(
                {
                    "state": "workbench_ready",
                    "main_process_count": 1,
                    "document_count": 2,
                    "screenshot_check": {"ok": True},
                    "monitors": [{"is_primary": True, "width": 2560, "height": 1600}],
                    "vdd_driver_installed": True,
                    "cloud_jobs_meta": {"ok": True, "detail": "云端岗位已同步（6 个）"},
                    "published_jobs": [{"title": "测试岗位"}],
                    "published_jobs_meta": {"ok": True, "total_count": 1},
                }
            )
            self.assertEqual(items[0]["key"], "bootstrap_self_check")
            self.assertEqual(items[0]["label"], "启动自检程序")
            self.assertEqual(items[0]["detail"], "自检程序已就绪")
            combined = "\n".join(f"{it['label']} {it['detail']}" for it in items)
            for forbidden in ("虚拟副屏驱动", "网页文档节点", "窗口渲染帧", "凭据", "缓存", "句柄", "Win32", "UIA3", "PrintWindow", "Parsec"):
                self.assertNotIn(forbidden, combined)

    def test_beta_version_alignment(self) -> None:
        expected = "1.6.112"
        expected_manifest = "1.6.112.0"
        pkg = json.loads((REPO_ROOT / "apps" / "desktop" / "package.json").read_text(encoding="utf-8"))
        pkg_lock = json.loads((REPO_ROOT / "apps" / "desktop" / "package-lock.json").read_text(encoding="utf-8"))
        tauri_conf = json.loads((REPO_ROOT / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
        eng_ver = json.loads((REPO_ROOT / "engine" / "version.json").read_text(encoding="utf-8"))
        cargo_toml = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8")
        app_manifest = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "app.manifest").read_text(encoding="utf-8")
        updater_src = (REPO_ROOT / "engine" / "updater.py").read_text(encoding="utf-8")

        self.assertEqual(pkg["version"], expected)
        self.assertEqual(pkg_lock["version"], expected)
        self.assertEqual(tauri_conf["version"], expected)
        self.assertEqual(eng_ver["version"], expected)
        self.assertIn(f'version = "{expected}"', cargo_toml)
        self.assertIn(f'version="{expected_manifest}"', app_manifest)
        self.assertIn(f'APP_VERSION = "{expected}"', updater_src)


if __name__ == "__main__":
    unittest.main()
