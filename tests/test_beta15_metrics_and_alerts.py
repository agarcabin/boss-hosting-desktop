"""0.3.1-beta.15 unit tests: list_judged vs resume_views metrics across 3 scopes,
window_lost toast preservation after freeze, phase label localization, and clean self-check copy.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

import anomaly_monitor as am  # noqa: E402
import config_provider as cp  # noqa: E402
import ledger  # noqa: E402
import run_admission  # noqa: E402
import secrets_dpapi  # noqa: E402
from adapters import boss_electron as be  # noqa: E402
from hosting_sidecar.server import SidecarServer  # noqa: E402


def _cn_now() -> datetime:
    return datetime.now(timezone(timedelta(hours=8)))


def _seed_candidate(
    db,
    *,
    run_id: str,
    owner: str,
    cand_id: str,
    ordinal: int,
    decision: str,
    electronic_opened: bool,
    reason_code: str,
    stamp: str,
) -> None:
    digest = hashlib.sha256(f"{run_id}\x00{cand_id}".encode("utf-8")).hexdigest()
    db.execute(
        """INSERT OR REPLACE INTO candidate_progress(
               run_id, candidate_hash, ordinal, started_at, electronic_opened_at, finished_at
           ) VALUES (?, ?, ?, ?, ?, ?)""",
        (run_id, digest, ordinal, stamp, stamp if electronic_opened else None, stamp),
    )
    db.execute(
        """INSERT OR REPLACE INTO candidates(
               candidate_hash, project, run_id, status, token, created_at, sent_at, updated_at
           ) VALUES (?, 'proj', ?, ?, NULL, ?, ?, ?)""",
        (digest, run_id, decision, stamp, stamp if decision == "sent" else None, stamp),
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
    evidence = json.dumps({"reason_code": reason_code, "decision": decision}, ensure_ascii=False)
    db.execute(
        """INSERT OR REPLACE INTO assessments(
               run_id, candidate_hash, candidate_name, started_at, ended_at,
               electronic_score, electronic_evidence, overall_score, hard_requirements,
               decision, pros, cons, electronic_enabled, send_status, resume_image_path,
               updated_at, assessed_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', ?, '', '', ?, ?, NULL, ?, ?)""",
        (
            run_id,
            digest,
            cand_id,
            stamp,
            stamp,
            80 if electronic_opened else None,
            evidence,
            80 if electronic_opened else 0,
            decision,
            1 if electronic_opened else 0,
            decision,
            stamp,
            stamp,
        ),
    )
    db.execute("INSERT OR REPLACE INTO greeting_record_owners VALUES (?, ?, ?)", (run_id, digest, owner))


class Beta15MetricsAndAlertsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.provider = cp.LocalDesktopConfigProvider(
            configs_root=self.root / "Desktop" / "自动招呼" / "02 招呼配置",
            settings_file=self.root / "settings.json",
            secrets_store=secrets_dpapi.SecretsStore(self.root / "secrets.dpapi", in_memory=True),
        )

    def test_hud_contacts_exclude_resumes_pending_and_old_phone(self):
        from unittest.mock import patch
        srv = self._make_server()
        now = _cn_now()
        srv._started_at = now.timestamp() - 60
        history = []
        def add(key, **flags):
            history.append((now.timestamp(), now.date().isoformat(), {
                "conversation_key": key, "sent_at": now.isoformat(), **flags,
            }))
        add("both", wechat_exchanged=True, phone_exchanged=True)
        add("both", phone_exchanged=True)
        add("only-phone", phone_exchanged=True)
        add("only-wechat", wechat_exchanged=True)
        add("resume", resume_exchanged=True)
        add("prior", phone_exchanged=True, sent_at=(now - timedelta(days=2)).isoformat())
        add("prior", resume_exchanged=True)
        add("pending", wechat_exchanged=True, exchange_action={"kind": "wechat", "state": "exchange_sent"})
        with patch.object(srv, "_iter_deduped_sent_replies", return_value=history):
            with contextlib.closing(srv._open_ledger()) as db:
                session = srv._compute_metrics_by_scope(db, record_owner="demo")["session"]
        self.assertEqual(session["contact_exchanged"], 3)
        self.assertEqual(session["exchanged"], 5)

    def _make_server(self) -> SidecarServer:
        srv = SidecarServer(
            bearer_token="a" * 64,
            provider=self.provider,
            db_path=self.root / "ledger.sqlite3",
            reply_db_path=self.root / "reply.sqlite3",
            reply_prefs_root=self.root / "Desktop" / "自动招呼" / "04 回复配置",
            auto_start_monitor=False,
        )
        srv.boss.read_bound_native_account_id = lambda: "boss-acc-beta15"
        srv.boss.read_current_native_account_id = lambda: "boss-acc-beta15"
        srv.platform_client._user = {"id": 201, "username": "recruiter_b15", "role": "recruiter"}
        srv.platform_client._access_token = "tok_synthetic_b15"
        srv.platform_client._base_url = "https://platform.example.invalid/platform"
        return srv

    def test_three_scope_metrics_separate_list_judged_from_consumed_resume_views(self):
        srv = self._make_server()
        _, _, owner = srv._business_record_access()

        now = _cn_now().replace(hour=12, minute=0, second=0, microsecond=0)
        srv._records_today = lambda: now.date().isoformat()
        today_stamp = now.isoformat()
        yesterday_stamp = (now - timedelta(days=1)).isoformat()

        with contextlib.closing(ledger.connect(srv.db_path)) as db:
            with run_admission.start(db):
                for rid, st in (("run-yesterday", yesterday_stamp), ("run-today-earlier", today_stamp), ("run-session", today_stamp)):
                    db.execute(
                        "INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, min_score, admission_build_id) VALUES (?, ?, '', 25, 'job.md', 'h', 70, ?)",
                        (rid, st, run_admission.BUILD_ID),
                    )
                    db.execute("INSERT INTO run_control(run_id, state, updated_at) VALUES (?, 'running', ?)", (rid, st))
                    db.execute("INSERT OR REPLACE INTO greeting_record_owners VALUES (?, '', ?)", (rid, owner))

            # Yesterday run: 2 list-skips (0 resume opens) + 1 opened & greeted => judged=3, viewed=1
            _seed_candidate(db, run_id="run-yesterday", owner=owner, cand_id="y1", ordinal=1, decision="skipped", electronic_opened=False, reason_code="list_veto", stamp=yesterday_stamp)
            _seed_candidate(db, run_id="run-yesterday", owner=owner, cand_id="y2", ordinal=2, decision="skipped", electronic_opened=False, reason_code="list_filter_age", stamp=yesterday_stamp)
            _seed_candidate(db, run_id="run-yesterday", owner=owner, cand_id="y3", ordinal=3, decision="sent", electronic_opened=True, reason_code="hr_job_eligible", stamp=yesterday_stamp)

            # Earlier today (outside current session if started later): 1 list-skip + 1 opened review => judged=2, viewed=1
            earlier_today = (now - timedelta(minutes=20)).isoformat()
            srv._started_at = (now - timedelta(minutes=5)).timestamp()
            _seed_candidate(db, run_id="run-today-earlier", owner=owner, cand_id="t1", ordinal=1, decision="skipped", electronic_opened=False, reason_code="already_greeted", stamp=earlier_today)
            _seed_candidate(db, run_id="run-today-earlier", owner=owner, cand_id="t2", ordinal=2, decision="review", electronic_opened=True, reason_code="manual_review", stamp=earlier_today)

            # Current session run: 3 list-skips (0 resume opens) + 1 opened & greeted => session judged=4, viewed=1
            srv._active_run_id = "run-session"
            srv._session_run_ids.add("run-session")
            _seed_candidate(db, run_id="run-session", owner=owner, cand_id="s1", ordinal=1, decision="skipped", electronic_opened=False, reason_code="list_veto", stamp=today_stamp)
            _seed_candidate(db, run_id="run-session", owner=owner, cand_id="s2", ordinal=2, decision="skipped", electronic_opened=False, reason_code="list_filter_salary", stamp=today_stamp)
            _seed_candidate(db, run_id="run-session", owner=owner, cand_id="s3", ordinal=3, decision="skipped", electronic_opened=False, reason_code="already_greeted", stamp=today_stamp)
            _seed_candidate(db, run_id="run-session", owner=owner, cand_id="s4", ordinal=4, decision="sent", electronic_opened=True, reason_code="hr_job_eligible", stamp=today_stamp)

            summary = srv._run_summary(db, "run-session")

        # Active stats: 4 judged in list, ONLY 1 consumed resume view!
        self.assertEqual(summary["stats"]["judged"], 4)
        self.assertEqual(summary["stats"]["list_judged"], 4)
        self.assertEqual(summary["stats"]["viewed"], 1)
        self.assertEqual(summary["stats"]["resume_views"], 1)
        self.assertEqual(summary["stats"]["electronic_opened"], 1)

        scopes = summary["metrics_by_scope"]
        # Session: 4 judged, 1 viewed
        self.assertEqual(scopes["session"]["judged"], 4)
        self.assertEqual(scopes["session"]["viewed"], 1)
        self.assertEqual(scopes["session"]["greeted"], 1)
        self.assertEqual(scopes["session"]["skipped"], 3)

        # Today: earlier_today (2 judged, 1 viewed) + session (4 judged, 1 viewed) = 6 judged, 2 viewed
        self.assertEqual(scopes["today"]["judged"], 6)
        self.assertEqual(scopes["today"]["viewed"], 2)

        # Total: yesterday (3 judged, 1 viewed) + today (6 judged, 2 viewed) = 9 judged, 3 viewed
        self.assertEqual(scopes["total"]["judged"], 9)
        self.assertEqual(scopes["total"]["viewed"], 3)

    def test_loop_progress_override_preserves_distinct_judged_and_electronic_opened(self):
        srv = self._make_server()
        _, _, owner = srv._business_record_access()
        now_iso = _cn_now().isoformat()
        with contextlib.closing(ledger.connect(srv.db_path)) as db:
            with run_admission.start(db):
                db.execute(
                    "INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, min_score, admission_build_id) VALUES ('run-live', ?, '', 10, 'job.md', 'h', 70, ?)",
                    (now_iso, run_admission.BUILD_ID),
                )
                db.execute("INSERT INTO run_control(run_id, state, updated_at) VALUES ('run-live', 'running', ?)", (now_iso,))
                db.execute("INSERT OR REPLACE INTO greeting_record_owners VALUES ('run-live', '', ?)", (owner,))
        srv._active_run_id = "run-live"
        srv._session_run_ids.add("run-live")

        emitted: list[tuple[str, dict]] = []
        srv.emit_event = lambda m, p: emitted.append((m, p))  # type: ignore[method-assign]

        srv._on_loop_progress(
            "run-live",
            {
                "stage": "candidate_processed",
                "detail": "skipped",
                "stats": {
                    "viewed": 5,
                    "list_judged": 5,
                    "electronic_opened": 2,
                    "resume_views": 2,
                    "sent": 1,
                    "skipped": 4,
                    "review": 0,
                    "replied": 0,
                },
            },
        )
        run_events = [p for m, p in emitted if m == "event.run_state"]
        self.assertEqual(len(run_events), 1)
        self.assertEqual(run_events[0]["stats"]["judged"], 5)
        self.assertEqual(run_events[0]["stats"]["viewed"], 2)
        self.assertEqual(run_events[0]["metrics_by_scope"]["session"]["judged"], 5)
        self.assertEqual(run_events[0]["metrics_by_scope"]["session"]["viewed"], 2)

    def test_window_lost_while_running_preserves_send_toast_even_after_ledger_freeze(self):
        srv = self._make_server()
        now_iso = _cn_now().isoformat()
        with contextlib.closing(ledger.connect(srv.db_path)) as db:
            with run_admission.start(db):
                db.execute(
                    "INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, min_score, admission_build_id) VALUES ('run-wl', ?, '', 10, 'job.md', 'h', 70, ?)",
                    (now_iso, run_admission.BUILD_ID),
                )
                db.execute("INSERT INTO run_control(run_id, state, updated_at) VALUES ('run-wl', 'running', ?)", (now_iso,))
        srv._active_run_id = "run-wl"

        pushed: list[dict] = []
        srv.emit_event = lambda m, p: pushed.append(p) if m == "event.health_alert" else None  # type: ignore[method-assign]

        class _LostCollector:
            def collect(self, **_kwargs):
                return am.BossSignalSnapshot(boss_state="not_running")

        monitor = am.AnomalyMonitor(
            collector=_LostCollector(),
            db_path=srv.db_path,
            get_active_run_id=lambda: "run-wl",
            is_hosting_active=srv.is_hosting_active,
            on_alert=srv.emit_health_alert,
        )
        res = monitor.inspect_once()
        self.assertTrue(res.anomaly_detected)
        self.assertTrue(res.frozen)
        self.assertEqual(len(pushed), 1)
        self.assertEqual(pushed[0]["code"], "window_lost")
        # Regression check: ledger freeze ran BEFORE emit_health_alert, yet send_toast MUST stay True!
        self.assertTrue(pushed[0]["send_toast"])
        self.assertEqual(pushed[0]["severity"], "critical")
        self.assertNotIn("boss-zhipin.exe", pushed[0]["detail"])

    def test_phase_label_and_self_check_labels_hide_technical_jargon(self):
        self.assertEqual(SidecarServer._phase_label("paused", "window_lost"), "已暂停 · 窗口失联")
        self.assertEqual(
            SidecarServer._phase_label("paused", "overlay_stuck_same_candidate"),
            "已暂停 · 上一张简历未关闭",
        )
        self.assertEqual(
            SidecarServer._phase_label("paused", "foreground_input_deferred"),
            "已暂停 · 前台操作避让",
        )
        self.assertEqual(SidecarServer._phase_label("paused", "some_new_raw_code"), "已暂停")
        self.assertNotIn("window_lost", SidecarServer._phase_label("paused", "window_lost"))

        srv = self._make_server()
        items = srv._build_self_check_items(
            {
                "state": "workbench_ready",
                "main_process_count": 1,
                "document_count": 2,
                "screenshot_check": {"ok": True},
                "monitors": [{"is_primary": True, "width": 1920, "height": 1080}],
                "vdd_driver_installed": True,
            }
        )
        by_key = {it["key"]: it for it in items}
        self.assertEqual(by_key["bootstrap_self_check"]["label"], "启动自检程序")
        self.assertEqual(by_key["uia3"]["label"], "页面内容读取")
        self.assertEqual(by_key["screenshot"]["label"], "简历画面读取")
        self.assertEqual(by_key["config"]["label"], "云端服务状态")
        all_text = "\n".join(f"{it['label']} {it['detail']}" for it in items)
        for forbidden in ("Win32", "UIA3", "PrintWindow", "RAG", "DPAPI", "API Key"):
            self.assertNotIn(forbidden, all_text)


if __name__ == "__main__":
    unittest.main()
