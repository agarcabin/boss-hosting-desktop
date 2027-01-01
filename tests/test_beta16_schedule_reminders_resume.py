"""0.3.1-beta.16 unit tests:
1. Multi-slot hosting scheduler (same-day, overnight, overlapping OR-merge, greet/reply/combined,
   cross-slot mode switch, out-of-window auto-stop, manual stop same-day same-slot respect,
   anomaly freeze never auto-starts, restart persistence).
2. Persistent manual reminder clearing (greeting, reply, all; preserves assessments & reply history;
   persists across restart; new events after clear resume counting).
3. Chat online resume backfill NameError root-cause fix (_bounds_available module-level, sanitized
   exception logging, unconditional finally close, multi-strategy escalating close_chat_online_resume,
   and open_chat_conversation pre-switch & retry overlay rescue).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

import anomaly_monitor as am  # noqa: E402
import config_provider as cp  # noqa: E402
import electron_auto_reply as ear  # noqa: E402
import hosting_schedule as hs  # noqa: E402
import ledger  # noqa: E402
from hosting_sidecar import protocol
import platform_client as platform_mod
import manual_reminders as mr  # noqa: E402
import run_admission  # noqa: E402
import secrets_dpapi  # noqa: E402
from adapters import boss_electron as be  # noqa: E402
from hosting_sidecar.server import SidecarServer  # noqa: E402

CN_TZ = timezone(timedelta(hours=8))


def _make_server(tmp_dir: Path) -> SidecarServer:
    db_path = tmp_dir / "ledger.sqlite3"
    reply_db_path = tmp_dir / "reply.sqlite3"
    provider = cp.LocalDesktopConfigProvider(
        configs_root=tmp_dir / "configs",
        settings_file=tmp_dir / "settings.json",
        secrets_store=secrets_dpapi.SecretsStore(tmp_dir / "secrets.dpapi", in_memory=True),
    )
    server = SidecarServer(
        bearer_token="a" * 64,
        db_path=db_path,
        reply_db_path=reply_db_path,
        reply_prefs_root=tmp_dir / "reply_prefs",
        provider=provider,
        # Never load or persist the user's login, mappings or pending uploads.
        platform_client=platform_mod.PlatformClient(
            base_url="https://example.test/platform",
            secrets_store=secrets_dpapi.SecretsStore(tmp_dir / "platform_session.dpapi", in_memory=True),
            in_memory=True,
        ),
        auto_start_monitor=False,
    )
    # No background report thread or HTTP request may outlive a fixture.
    server._safe_auto_report = MagicMock()
    server.platform_client._offline_mode = False
    server.platform_client._access_token = "tok-test"
    server.platform_client._user = {"id": 42, "username": "hr_demo", "role": "recruiter"}
    server.platform_client.hosting_request = MagicMock(return_value={"queued": True})
    # Drain simulated events synchronously so all SQLite handles close before cleanup.
    server._hosting_notices.busy = True
    return server


def _seed_assessment(
    db: sqlite3.Connection,
    *,
    run_id: str,
    owner: str,
    cand_id: str,
    decision: str,
    stamp: str,
) -> None:
    digest = hashlib.sha256(f"{run_id}\x00{cand_id}".encode("utf-8")).hexdigest()
    db.execute(
        """INSERT OR REPLACE INTO candidate_progress(
               run_id, candidate_hash, ordinal, started_at, electronic_opened_at, finished_at
           ) VALUES (?, ?, 1, ?, ?, ?)""",
        (run_id, digest, stamp, stamp, stamp),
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
    db.execute(
        """INSERT OR REPLACE INTO assessments(
               run_id, candidate_hash, candidate_name, started_at, ended_at,
               electronic_score, electronic_evidence, overall_score, hard_requirements,
               decision, pros, cons, electronic_enabled, send_status, resume_image_path,
               updated_at, assessed_at
           ) VALUES (?, ?, ?, ?, ?, 60, '{}', 60, '', ?, '', '', 1, ?, NULL, ?, ?)""",
        (run_id, digest, cand_id, stamp, stamp, decision, decision, stamp, stamp),
    )
    db.execute("INSERT OR REPLACE INTO greeting_record_owners VALUES (?, ?, ?)", (run_id, digest, owner))


class FakeElement:
    def __init__(
        self,
        *,
        ct: int = be.CT_GROUP,
        name: str = "",
        cls: str = "",
        aid: str = "",
        bounds: dict[str, int] | None = None,
        children: list["FakeElement"] | None = None,
        value: str = "",
        offscreen: bool = False,
        default_action: str = "",
    ) -> None:
        self.CurrentControlType = ct
        self.CurrentName = name
        self.CurrentClassName = cls
        self.CurrentAutomationId = aid
        self.CurrentBoundingRectangle = bounds or {"x": 0, "y": 0, "width": 0, "height": 0}
        self.CurrentIsOffscreen = offscreen
        self._children = list(children or [])
        self._value = value
        self._default_action = default_action

    def GetCurrentPattern(self, pat_id: int):
        if pat_id == be.PAT_VALUE and self._value:
            return SimpleNamespace(CurrentValue=self._value)
        if pat_id == be.PAT_LEGACY and self._default_action:
            return SimpleNamespace(CurrentDefaultAction=self._default_action, DoDefaultAction=lambda: None)
        return None


class FakeWalker:
    def __init__(self) -> None:
        self._parent: dict[int, FakeElement] = {}

    def register(self, root: FakeElement) -> None:
        for ch in root._children:
            self._parent[id(ch)] = root
            self.register(ch)

    def GetFirstChildElement(self, el: FakeElement):
        return el._children[0] if getattr(el, "_children", None) else None

    def GetNextSiblingElement(self, el: FakeElement):
        p = self._parent.get(id(el))
        if p is None:
            return None
        idx = p._children.index(el)
        return p._children[idx + 1] if idx + 1 < len(p._children) else None

    def GetParentElement(self, el: FakeElement):
        return self._parent.get(id(el))


class TestIndependentJobReadiness(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.server = s = _make_server(self.root)
        self.client = c = s.platform_client
        s._published_jobs = [dict(key=f"key{i}", title=f"local{i}", status="active") for i in range(1, 6)]
        s._published_jobs_meta = {"account_label": "test"}
        s._published_jobs_date = platform_mod._china_today_iso()
        c.sync_daily_mappings_batch = MagicMock()
        self.rows = [dict(boss_job_key=f"key{i}", boss_published_title=f"local{i}", boss_account_label="test",
            company_id=20, cloud_job_id=i, auto_greet=True, auto_reply=True, greet_target=2) for i in range(1, 6)]
        self.jobs = [dict(job_id=i, title=f"cloud{i}", status="paused" if i == 3 else "active",
            wordbook={"id": 100+i} if i in (2, 4, 5) else None, rag_sync={"rag_ready": i in (3, 4)})
            for i in range(1, 6)]
        self.catalog()
        s.auto_reply_controller.start_standalone = MagicMock()
        s._prepare_hosting_display = MagicMock()
        s._idle_run_status = MagicMock(return_value={})

    def catalog(self):
        self.client._request_json = MagicMock(side_effect=[
            {"items": [dict(company_id=20, company_name="example", jobs=self.jobs)]}, {"items": []}])
        self.client.get_selector_catalog(include_paused=True)

    def test_config_save_is_isolated_from_desktop_session(self):
        self.assertTrue(self.client._store.in_memory)
        self.assertEqual(self.client._store.path.parent, self.root)
        self.assertIsNone(self.client._retry_queue_path)
        self.server._save_job_configs_internal(self.rows)
        self.assertEqual(self.client._store.get("platform_base_url"), "https://example.test/platform")
        self.assertFalse((self.root / "platform_session.dpapi").exists())
        self.assertFalse((self.root / "platform_session.dpapi.lock").exists())

    def test_missing_pair_never_rebinds_to_another_company_and_can_recover(self):
        self.client.save_local_job_configs([self.rows[3]], active_title="local4")
        self.assertTrue(self.client.active_mapping["auto_reply"])
        original = self.jobs.pop(3)
        self.catalog()
        def check_disabled():
            saved = self.client.daily_mappings_list()[0]
            self.assertEqual((saved["company_id"], saved["job_id"]), (20, 4))
            self.assertFalse(saved["auto_reply"] or saved["auto_greet"])
            self.assertFalse(self.client.active_mapping["reply_enabled"])
        check_disabled()
        self.client._request_json = MagicMock(side_effect=[
            {"items": [dict(company_id=21, jobs=[original])]}, {"items": []}])
        self.client.get_selector_catalog(include_paused=True)
        check_disabled()
        self.jobs.append(original)
        self.catalog()
        restored = self.client.active_mapping
        self.assertTrue(restored["auto_reply"] and restored["auto_greet"])
        self.client._request_json = MagicMock(return_value={})
        with self.assertRaises(platform_mod.PlatformClientError):
            self.client.get_selector_catalog(include_paused=True)
        self.assertTrue(self.client.active_mapping["auto_reply"])

    def test_scheduled_actions_match_storage_and_snapshot(self):
        snap = self.server._save_job_configs_internal(self.rows)
        self.assertEqual((snap["auto_greet_job_count"], snap["auto_reply_job_count"], snap["total_greet_target"]),
                         (3, 2, 6))
        rows = self.server._selected_hosting_jobs()
        self.assertEqual([(r["auto_greet"], r["auto_reply"]) for r in rows],
                         [(False, False), (True, False), (False, True), (True, True), (True, False)])
        self.assertEqual(rows[0]["company_name"], "example")
        self.assertEqual(rows[0]["cloud_job_name"], "cloud1")
        self.assertEqual(rows[0]["cloud_job_id"], 1)
        self.assertFalse(self.client.daily_mappings_list()[0]["reply_enabled"])
        self.jobs[3].update(wordbook=None, rag_sync={"rag_ready":False})
        self.catalog()
        refreshed = self.server._selected_hosting_jobs()
        self.assertFalse(refreshed[3]["auto_reply"] or refreshed[3]["auto_greet"])
        self.assertTrue(refreshed[1]["auto_greet"])

    def test_unchecked_and_reply_only_do_not_require_any_book(self):
        s = self.server
        self.rows[0].update(auto_greet=False, auto_reply=False)
        s._startup_wordbook = MagicMock(side_effect=AssertionError("no book expected"))
        out = s._rpc_run_start({"job_configs": [self.rows[0], self.rows[2]]})
        self.assertEqual(out["detail"], "reply_only_hosting_started")
        s.auto_reply_controller.start_standalone.assert_called_once()
        s._startup_wordbook.assert_not_called()

    def test_book_removed_during_start_does_not_block_replies(self):
        s = self.server
        s._startup_wordbook = MagicMock(side_effect=platform_mod.PlatformClientError("empty", code="wordbook_empty"))
        out = s._rpc_run_start({"job_configs": [self.rows[3]]})
        self.assertEqual(out["detail"], "reply_only_hosting_started")
        s.auto_reply_controller.start_standalone.assert_called_once()

    def test_invalid_pair_is_not_pushed_when_saving_another_job(self):
        stale = dict(self.rows[3], company_id=99)
        self.server._save_job_configs_internal([stale, self.rows[1]])
        synced = self.client.sync_daily_mappings_batch.call_args.args[0]
        self.assertEqual([item["job_id"] for item in synced], [2])
        saved = self.client.daily_mappings_list()[0]
        self.assertEqual((saved["company_id"], saved["cloud_job_id"]), (99, 4))
        self.assertFalse(saved["auto_reply"] or saved["auto_greet"])

    def test_valid_job_target_mismatch_still_blocks_start(self):
        s = self.server
        s._startup_wordbook = MagicMock(return_value={"job_id": 4, "cache_path": str(self.root/"demo.md")})
        with patch.object(s.greeting_quotas, "set_target", return_value=None):
            with self.assertRaises(protocol.ProtocolError) as err:
                s._rpc_run_start({"job_configs": [self.rows[3]], "dry_run": True})
        self.assertEqual(err.exception.message, "greeting_target_changed")

    def test_missing_primary_and_secondary_books_leave_valid_job(self):
        s = self.server
        missing = platform_mod.PlatformClientError("not found", code="wordbook_not_found")
        s._startup_wordbook = MagicMock(side_effect=[
            missing, {"job_id": 4, "cache_path": str(self.root/"demo.md")}, missing])
        class ReachedLedger(Exception):
            pass
        with patch.object(ledger, "start", side_effect=ReachedLedger):
            with self.assertRaises(ReachedLedger):
                s._rpc_run_start({"job_configs": self.rows, "dry_run": True})
        self.assertEqual([call.kwargs["job_id"] for call in s._startup_wordbook.call_args_list], [2, 4, 5])

    def test_real_errors_still_block_and_no_action_is_rejected(self):
        s = self.server
        with self.assertRaises(protocol.ProtocolError) as err:
            s._rpc_run_start({"job_configs": self.rows[:1]})
        self.assertEqual(err.exception.message, "no_hosting_action_selected")
        s._startup_wordbook = MagicMock(side_effect=platform_mod.PlatformClientError("expired", status_code=401))
        with self.assertRaises(platform_mod.PlatformClientError):
            s._rpc_run_start({"job_configs": self.rows})
        s.auto_reply_controller.start_standalone.assert_not_called()


class TestStartupRecovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.server = _make_server(self.root)
        self.server.anomaly_monitor.active_alert_dict = lambda: None
        self.server._published_jobs_date = platform_mod._china_today_iso()
        self.server._published_jobs = [{"title": "demo"}]
        self.server._rpc_schedule_config_save(dict(enabled=True, start_now=True, reply_scope="slots",
            slots=[dict(id="am", start_time="06:00", end_time="09:00")]))
        self.now = datetime(2026, 12, 23, 8, 59, 57, tzinfo=CN_TZ)

    def test_transient_platform_failure_rechecks_plan_before_retry(self):
        s = self.server
        s.platform_client.verify_schedule_session = MagicMock(side_effect=[
            platform_mod.PlatformClientError("private", code="network_error", retryable=True), None])
        s._rpc_run_start = MagicMock()
        result = s.check_hosting_schedule_tick(now=self.now)
        self.assertEqual(result["reason"], "platform_unavailable")
        self.assertIn("自动重试", result["status"]["notice"])
        s.check_hosting_schedule_tick(now=self.now + timedelta(seconds=4))
        s._rpc_run_start.assert_not_called()
        self.assertEqual(s.platform_client.verify_schedule_session.call_count, 1)

    def test_scheduler_fast_recovery_backoff_and_reset(self):
        s = self.server
        waits = []
        def wait(delay):
            waits.append(delay)
            if len(waits) == 8:
                s._hosting_sched_stop.set()
        s._hosting_sched_wake.wait = wait
        s.check_hosting_schedule_tick = MagicMock(side_effect=[
            *[{"action": "start_failed", "reason": "platform_unavailable"}] * 5,
            {"action": "started"}, {"action": "switch_failed", "reason": "platform_unavailable"}])
        s._hosting_scheduler_loop()
        self.assertEqual(waits, [12, 1, 2, 4, 8, 12, 12, 1])

    def test_platform_errors_have_separate_safe_messages(self):
        s = self.server
        for code, expected in [(401, "platform_login"), (403, "platform_forbidden"),
                               (429, "platform_busy"), (503, "platform_unavailable")]:
            exc = platform_mod.PlatformClientError("private", code="private", status_code=code)
            result = s._schedule_failure("start_failed", exc, {})
            self.assertEqual(result["reason"], expected)
            self.assertNotIn("private", str(result))
        self.assertNotIn("private", str([e["message"] for e in s._snapshot_logs() if e["component"] == "schedule"]))

    def test_startup_timeouts_apply_to_auth_and_secondary_wordbooks(self):
        s = self.server
        c = s.platform_client
        c._request_json = MagicMock(return_value={})
        c.verify_schedule_session()
        self.assertLessEqual(c._request_json.call_args.kwargs["timeout_seconds"], 4)
        c._request_json.reset_mock()
        with self.assertRaises(platform_mod.PlatformClientError):
            s._load_quota_profile({"job_id": 12, "wordbook_id": 3}, scheduled=True)
        self.assertEqual(c._request_json.call_count, 3)
        for call in c._request_json.call_args_list:
            self.assertLessEqual(call.kwargs["timeout_seconds"], 4)

    def test_platform_cache_survives_workbench_changes_but_records_stay_unbound(self):
        window = SimpleNamespace(pid=11, hwnd=22)
        docs = [be.DocumentInfo((1, 2), "file:///app.html#/main/webview", 23),
                be.DocumentInfo((1, 3), "https://www.zhipin.com/web/client/chat", 23)]
        def attach(server):
            adapter = be.BossElectronAdapter(backend=MagicMock())
            adapter.find_main_windows = lambda *_: [window]
            adapter.discover_documents = lambda *a, **kw: docs
            server.boss = adapter
        with patch.object(be, "_process_birth", return_value=123) as birth, \
                patch.object(be, "_visible_account_controls", return_value=[]), \
                patch.object(secrets_dpapi, "dpapi_protect", side_effect=lambda b: b), \
                patch.object(secrets_dpapi, "dpapi_unprotect", side_effect=lambda b: b):
            s = self.server
            attach(s)
            key = s._daily_check_key()
            self.assertTrue(key[2].startswith("platform-session:"))
            self.assertEqual(s._read_record_identity(), "")
            s._daily_check_save(key, "jobs", {"ok": True, "jobs": [{"title": "demo"}]})
            s._daily_check_save(key, "monthly", {"uploaded": True, "history_complete": True})
            other = _make_server(self.root)
            attach(other)
            read = lambda: other._daily_check_read(other._daily_check_key())
            self.assertEqual(set(read()), {"jobs", "monthly"})
            self.assertTrue(other._restore_daily_jobs(read())["daily_cached"])
            birth.return_value = 124
            docs[1].runtime_id = (1, 4)
            self.assertEqual(set(read()), {"jobs", "monthly"})
            with patch.object(other.platform_client, "operation_person_stamp", return_value=("another", 2)):
                self.assertFalse(read())
            with patch.object(other.platform_client, "operation_person_stamp", return_value=("", 3)):
                self.assertIsNone(other._daily_check_key())


class TestHostingScheduleEngine(unittest.TestCase):
    def test_slot_restricts_only_greetings_and_changes_at_boundary(self):
        import hosting_schedule as schedule
        rows=[dict(boss_job_id=k, auto_greet=True, auto_reply=True) for k in ("a","b")]
        self.assertEqual([r["auto_greet"] for r in schedule.restrict_greetings(rows,["id:b"])],[False,True])
        self.assertTrue(all(r["auto_reply"] for r in schedule.restrict_greetings(rows,["missing"])))
        self.assertFalse(any(r["auto_greet"] for r in schedule.restrict_greetings(rows,["missing"])))
        self.assertTrue(all(r["auto_greet"] for r in rows))
        with tempfile.TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            srv._schedule_can_operate_account = lambda: True
            srv._has_blocking_anomaly_for_schedule = lambda: False
            srv._current_hosting_runtime_state = lambda: ("idle", None)
            srv._schedule_prepare_jobs = MagicMock(return_value=None)
            srv._schedule_start_mode = MagicMock()
            srv._schedule_stop_current_hosting = MagicMock()
            acct=srv._schedule_account_key()
            slots=[dict(id="am",start_time="09:00",end_time="11:00",job_keys=["id:a"]),
                   dict(id="late",start_time="10:00",end_time="12:00",job_keys=["id:b"]),
                   dict(id="all",start_time="11:00",end_time="12:00")]
            srv.schedule_store.save_config(acct,enabled=True,slots=slots,armed=True)
            def tick(h):
                return srv.check_hosting_schedule_tick(now=datetime(2026,12,23,h,30,tzinfo=CN_TZ))
            self.assertEqual(tick(9)["action"],"started")
            self.assertEqual(srv._schedule_start_mode.call_args.kwargs["job_keys"],("id:a",))
            srv._schedule_managed_run=True
            srv._current_hosting_runtime_state=lambda: ("running","combined")
            self.assertEqual(tick(10)["action"],"switched_mode")
            self.assertEqual(srv._schedule_start_mode.call_args.kwargs["job_keys"],("id:a","id:b"))
            self.assertEqual(tick(10)["action"],"already_running")
            self.assertEqual(tick(11)["action"],"switched_mode")
            self.assertNotIn("job_keys",srv._schedule_start_mode.call_args.kwargs)

    def test_edit_is_draft_until_explicit_start_in_both_reply_modes(self):
        for scope in ("slots", "all_day"):
            with self.subTest(scope=scope), tempfile.TemporaryDirectory() as td:
                srv = _make_server(Path(td))
                srv._schedule_can_operate_account = lambda: True
                srv._has_blocking_anomaly_for_schedule = lambda: False
                srv._current_hosting_runtime_state = lambda: ("idle", None)
                srv._schedule_prepare_jobs = MagicMock(return_value=None)
                srv._schedule_start_mode = MagicMock()
                def tick(hour):
                    return srv.check_hosting_schedule_tick(now=datetime(2026,12,23,hour,30,tzinfo=CN_TZ))
                cfg = dict(enabled=True, reply_scope=scope, slots=[dict(id="am",start_time="09:00",end_time="11:00")])
                draft = srv._rpc_schedule_config_save(cfg)
                self.assertTrue(draft["enabled"])
                self.assertFalse(draft["status"]["armed"])
                self.assertFalse(draft["status"]["active"])
                self.assertIsNone(draft["status"]["next_slot"])
                for hour in (8,9,10,12):
                    self.assertEqual(tick(hour)["action"], "disabled")
                srv._schedule_prepare_jobs.assert_not_called()
                srv._schedule_start_mode.assert_not_called()
                self.assertTrue(srv._rpc_schedule_config_save(dict(cfg, start_now=True))["status"]["armed"])
                tick(8)
                if scope == "slots":
                    srv._schedule_start_mode.assert_not_called()
                else:
                    self.assertEqual(srv._schedule_start_mode.call_args.args[0], "reply_only")
                tick(10)
                self.assertEqual(srv._schedule_start_mode.call_args.args[0], "combined")
                cfg["slots"][0]["start_time"] = "08:00"
                srv._rpc_schedule_config_save(cfg)
                self.assertEqual(tick(10)["action"], "disabled")

    def test_schedule_handover_wait_recovers_or_reports_only_after_timeout(self):
        with tempfile.TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            srv._has_blocking_anomaly_for_schedule = lambda: False
            srv._schedule_prepare_jobs = MagicMock(return_value=None)
            srv._safe_auto_report = MagicMock()
            srv._rpc_schedule_config_save(dict(enabled=True, start_now=True, reply_scope="slots",
                slots=[dict(id="night", start_time="18:20", end_time="13:00")]))
            srv._current_hosting_runtime_state = lambda: ("running", "reply_only")
            srv._schedule_stop_current_hosting = MagicMock(side_effect=protocol.ProtocolError(
                protocol.FAILED_PRECONDITION, "hosting_stop_pending"))
            srv._schedule_start_mode = MagicMock()

            def tick(second):
                with patch("hosting_sidecar.server.time.monotonic", return_value=second):
                    return srv.check_hosting_schedule_tick(now=datetime(2026, 12, 26, 18, 20, tzinfo=CN_TZ))

            self.assertEqual(tick(10)["action"], "stop_pending")
            srv._schedule_start_mode.assert_not_called()
            srv._current_hosting_runtime_state = lambda: ("idle", None)
            self.assertEqual(tick(22)["action"], "started")
            self.assertEqual(srv._schedule_notice, "")
            srv._schedule_start_mode.side_effect = protocol.ProtocolError(
                protocol.CONFLICT, "auto_reply_worker_still_stopping")
            self.assertEqual(tick(200)["action"], "stop_pending")
            self.assertEqual(tick(319)["action"], "stop_pending")
            self.assertFalse(srv._hosting_notices.pending)
            self.assertFalse(srv._hosting_notices.cooldown)
            srv._safe_auto_report.assert_not_called()
            self.assertEqual(tick(320)["reason"], "hosting_stop_timeout")
            self.assertEqual(tick(332)["reason"], "hosting_stop_timeout")
            srv._hosting_notices._drain()
            srv.platform_client.hosting_request.assert_called_once()
            body = srv.platform_client.hosting_request.call_args.kwargs["body"]
            self.assertEqual(body["event"], "schedule_error")
            self.assertEqual(body["details"]["reason"], "hosting_stop_timeout")

    def test_cold_schedule_waits_for_check_then_rechecks_end_time_after_refresh(self):
        with tempfile.TemporaryDirectory() as td:
            server = _make_server(Path(td))
            server.anomaly_monitor.active_alert_dict = lambda: None
            server._rpc_schedule_config_save(dict(enabled=True, start_now=True, reply_scope="slots",
                slots=[dict(id="am", start_time="06:00", end_time="09:00")]))
            server._schedule_start_mode = MagicMock()
            def fetch(params):
                server._published_jobs = [{"title": "示例岗位", "status": "active"}]
                server._published_jobs_date = platform_mod._china_today_iso()
                return {"ok": True}
            server._rpc_boss_fetch_published_jobs = MagicMock(side_effect=fetch)
            before = datetime(2026, 12, 23, 8, 59, 57, tzinfo=CN_TZ)
            server.is_self_check_running = lambda: True
            self.assertEqual(server.check_hosting_schedule_tick(now=before)["action"], "self_check_pending")
            server._rpc_boss_fetch_published_jobs.assert_not_called()
            server.is_self_check_running = lambda: False
            self.assertEqual(server.check_hosting_schedule_tick(now=before)["action"], "refresh_jobs")
            server._rpc_boss_fetch_published_jobs.assert_called_once()
            self.assertEqual(server.check_hosting_schedule_tick(now=before+timedelta(seconds=5))["action"], "idle")
            server._schedule_start_mode.assert_not_called()

    def test_schedule_uses_platform_login_even_when_display_label_changes(self):
        with tempfile.TemporaryDirectory() as td:
            server = _make_server(Path(td))
            try:
                server._published_jobs_date = platform_mod._china_today_iso()
                server._published_jobs_meta = {"ok": True, "account_label": "当前BOSS账号"}
                server._published_jobs = [{"title": t, "status": "active"} for t in ("测试甲", "测试乙")]
                server.platform_client._daily_mappings = {
                    t: dict(boss_published_title=t, job_id=i, boss_account_label="hr_demo",
                            auto_greet=True, greet_target=10, auto_reply=True)
                    for i, t in enumerate(("测试甲", "测试乙"), 1)
                }
                selected = server._selected_hosting_jobs()
                self.assertEqual([r["cloud_job_id"] for r in selected], [1, 2])
                self.assertTrue(all(r["auto_greet"] and r["auto_reply"] for r in selected))
                server.platform_client._daily_mappings["测试甲"]["boss_account_label"] = "其他账号"
                self.assertEqual([r["cloud_job_id"] for r in server._selected_hosting_jobs()], [1, 2])
                self.assertTrue(server.auto_reply_controller._resolve_job_mapping("测试甲")["mapped"])
                self.assertTrue(server.auto_reply_controller._resolve_job_mapping("测试乙")["mapped"])
                server.platform_client.sync_daily_mappings_batch = MagicMock()
                server._sync_mapped_job_metrics_batch(server._published_jobs, account_label="hr_demo")
                # Incomplete counters must not overwrite live metrics with zeros.
                partial = server.platform_client.sync_daily_mappings_batch.call_args.args[0]
                self.assertEqual([row["job_id"] for row in partial], [1, 2])
                for row in partial:
                    self.assertTrue({"viewed_me_count", "chatted_count", "interested_count"}.isdisjoint(row))
                server.platform_client.sync_daily_mappings_batch.reset_mock()
                complete = [dict(job, viewed_me_count=7, chatted_count=3, interested_count=1)
                            for job in server._published_jobs]
                server._sync_mapped_job_metrics_batch(complete, account_label="hr_demo")
                server.platform_client.sync_daily_mappings_batch.assert_called_once()
                batch = server.platform_client.sync_daily_mappings_batch.call_args.args[0]
                self.assertEqual([row["job_id"] for row in batch], [1, 2])
                self.assertEqual(batch[0]["viewed_me_count"], 7)
            finally:
                server.shutdown(timeout_seconds=3)

    def test_schedule_failed_fetch_backoff_and_specific_private_diagnostics(self):
        with tempfile.TemporaryDirectory() as td:
            server = _make_server(Path(td))
            server.anomaly_monitor.active_alert_dict = lambda: None
            server._rpc_schedule_config_save(dict(enabled=True, start_now=True, reply_scope="slots",
                slots=[dict(id="am", start_time="06:00", end_time="09:00")]))
            server._rpc_boss_fetch_published_jobs = MagicMock(return_value={"ok":False})
            before = datetime(2026, 12, 23, 8, 59, 57, tzinfo=CN_TZ)
            tick = lambda: server.check_hosting_schedule_tick(now=before)
            self.assertEqual(tick()["reason"], "schedule_fetch_failed")
            self.assertEqual(tick()["action"], "refresh_pending")
            server._hosting_notices._drain()
            server._hosting_notices.busy = True
            self.assertEqual(server.platform_client.hosting_request.call_args.kwargs["body"]["event"], "schedule_error")
            server._rpc_boss_fetch_published_jobs.assert_called_once()
            server._published_jobs = [{"title":"sensitive-title"}]
            server._published_jobs_date = platform_mod._china_today_iso()
            server._schedule_start_mode = MagicMock(side_effect=protocol.ProtocolError(
                protocol.FAILED_PRECONDITION, "no_hosting_action_selected", {"message":"sensitive-payload"}))
            self.assertEqual(tick()["reason"], "no_hosting_action_selected")
            self.assertIn("招呼目标", tick()["status"]["notice"])
            server._schedule_start_mode.side_effect = protocol.ProtocolError(
                protocol.FAILED_PRECONDITION, "sensitive-internal-error")
            tick()
            lines = [e["message"] for e in server._snapshot_logs() if e["component"] == "schedule"]
            self.assertEqual(sum("reason=no_hosting_action_selected" in line for line in lines), 1)
            self.assertIn("code=-32020", str(lines))
            self.assertNotIn("sensitive", str(lines))

    def test_all_day_reply_boundaries_and_manual_stop_across_midnight(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "schedule.json"
            store = hs.HostingScheduleStore(path)
            slot = dict(id="am", start_time="06:00", end_time="09:00",
                        greet_enabled=True, reply_enabled=False)
            self.assertEqual(store.get_config("new")["reply_scope"], "all_day")
            saved, err = store.save_config("new", enabled=True, armed=True, slots=[slot])
            self.assertIsNone(err)
            self.assertEqual(saved["reply_scope"], "all_day")
            store = hs.HostingScheduleStore(path)

            def at(day, h, m=0):
                return datetime(2026, 12, day, h, m, tzinfo=CN_TZ)

            def status(day, h, m=0):
                return store.evaluate("new", now=at(day, h, m))

            self.assertEqual(status(22, 23)["mode"], "reply_only")
            self.assertFalse(status(22, 23)["in_window"])
            self.assertTrue(status(22, 23)["next_greet"]["is_tomorrow"])
            self.assertEqual(status(23, 5, 59)["mode"], "reply_only")
            self.assertEqual(status(23, 6)["mode"], "combined")
            self.assertEqual(status(23, 8, 59)["mode"], "combined")
            self.assertEqual(status(23, 9)["mode"], "reply_only")
            store.mark_manual_stop("new", now=at(23, 18))
            self.assertTrue(status(24, 0)["manual_stopped_current"])
            self.assertFalse(status(24, 5, 59)["active"])
            self.assertEqual(status(24, 6)["mode"], "combined")
            store.mark_manual_stop("new", now=at(24, 7))
            self.assertFalse(status(24, 9)["active"])
            self.assertEqual(status(25, 6)["mode"], "combined")
            store.save_config("new", enabled=True, armed=True, slots=[slot], reply_scope="slots")
            self.assertEqual(status(25, 6)["mode"], "greeting_only")
            self.assertFalse(status(25, 9)["active"])
            self.assertFalse(store.get_config("new")["slots"][0]["reply_enabled"])
            self.assertIsNotNone(store.save_config("new", enabled=True, armed=True, slots=[], reply_scope="bad")[1])

    def test_legacy_enabled_plan_is_not_silently_extended(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "schedule.json"
            slot = dict(start_time="22:00", end_time="02:00")
            path.write_text(json.dumps({"accounts": {"old": {"enabled": True, "slots": [slot]}}}))
            store = hs.HostingScheduleStore(path)
            self.assertEqual(store.get_config("old")["reply_scope"], "slots")
            self.assertEqual(store.get_config("other")["reply_scope"], "all_day")
            self.assertFalse(store.evaluate("old", now=datetime(2026, 12, 23, 2))["active"])
            self.assertFalse(store.evaluate("old", now=datetime(2026, 12, 23, 1))["active"])

    def test_all_day_scheduler_switches_and_respects_handoff_and_disable(self):
        with tempfile.TemporaryDirectory() as td:
            server = _make_server(Path(td))
            server._published_jobs_date = platform_mod._china_today_iso()
            server._published_jobs = [{"title": "示例岗位"}]
            state = ["idle", None]
            events = []
            def start(mode, **kwargs):
                events.append(mode)
                state[:] = ["running", mode]
                server._schedule_managed_mode = mode
                server._schedule_managed_run = True
            def stop(**kwargs):
                events.append("stop")
                state[:] = ["idle", None]
            server._current_hosting_runtime_state = lambda: tuple(state)
            server._schedule_start_mode = start
            server._schedule_stop_current_hosting = stop
            server.anomaly_monitor.active_alert_dict = lambda: None
            def tick(hour, minute=0):
                return server.check_hosting_schedule_tick(now=datetime(2026, 12, 23, hour, minute, tzinfo=CN_TZ))
            payload = dict(enabled=True, start_now=True, reply_scope="all_day",
                           slots=[dict(id="am", start_time="06:00", end_time="09:00")])
            self.assertEqual(server._rpc_schedule_config_save(payload)["reply_scope"], "all_day")
            self.assertEqual(tick(5, 59)["mode"], "reply_only")
            self.assertEqual(tick(6)["mode"], "combined")
            self.assertEqual(tick(9)["mode"], "reply_only")
            self.assertEqual(events, ["reply_only", "stop", "combined", "stop", "reply_only"])
            server._rpc_schedule_config_save({"enabled": False})
            tick(10)
            self.assertEqual(events[-1], "stop")
            server._rpc_schedule_config_save(payload)
            tick(6)
            state[:] = ["running", "reply_only"]
            self.assertEqual(tick(7)["action"], "already_running")
            self.assertEqual(events[-1], "combined")

    def test_next_day_refresh_finishes_before_any_greeting(self):
        with tempfile.TemporaryDirectory() as td:
            server = _make_server(Path(td))
            server.anomaly_monitor.active_alert_dict = lambda: None
            server._published_jobs_date = "2020-01-01"
            server._rpc_schedule_config_save(dict(enabled=True, start_now=True, reply_scope="all_day",
                slots=[dict(id="am", start_time="06:00", end_time="09:00")]))
            called = []
            def fetch(params):
                called.append("fetch")
                server._published_jobs_date = platform_mod._china_today_iso()
                server._published_jobs = [{"title": "示例岗位"}]
                return {"ok": True}
            server._rpc_boss_fetch_published_jobs = fetch
            server._schedule_start_mode = lambda mode, **kwargs: called.append(mode)
            tick = server.check_hosting_schedule_tick(now=datetime(2026, 12, 23, 6, tzinfo=CN_TZ))
            self.assertEqual(tick["action"], "refresh_jobs")
            self.assertEqual(called, ["fetch"])
            self.assertTrue(server._hosting_sched_wake.is_set())


    def test_validation_persistence_and_overlapping_mode_merge(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "hosting_schedule.json"
            store = hs.HostingScheduleStore(path)

            # Invalid: equal start and end
            saved, err = store.save_config(
                "acct-1",
                enabled=True,
                slots=[{"start_time": "09:00", "end_time": "09:00", "greet_enabled": True, "reply_enabled": True}],
            )
            self.assertIsNone(saved)
            self.assertIn("不能相同", err or "")

            # Invalid: neither greet nor reply checked
            saved, err = store.save_config(
                "acct-1",
                enabled=True,
                slots=[{"start_time": "09:00", "end_time": "12:00", "greet_enabled": False, "reply_enabled": False}],
            )
            self.assertIsNone(saved)
            self.assertIn("至少勾选", err or "")

            # Valid overlapping slots: slot1 (09:00-12:00 greet only) + slot2 (10:00-11:00 reply only)
            saved, err = store.save_config(
                "acct-1",
                enabled=True, armed=True,
                reply_scope="slots",
                slots=[
                    {"id": "s1", "enabled": True, "start_time": "09:00", "end_time": "12:00", "greet_enabled": True, "reply_enabled": False},
                    {"id": "s2", "enabled": True, "start_time": "10:00", "end_time": "11:00", "greet_enabled": False, "reply_enabled": True},
                    {"id": "s3", "enabled": True, "start_time": "14:00", "end_time": "18:00", "greet_enabled": False, "reply_enabled": True},
                ],
            )
            self.assertIsNone(err)
            self.assertIsNotNone(saved)

            # Reload from disk simulates desktop restart
            reloaded = hs.HostingScheduleStore(path)
            cfg = reloaded.get_config("acct-1")
            self.assertTrue(cfg["enabled"])
            self.assertEqual(len(cfg["slots"]), 3)

            # 09:30 -> greeting_only
            st_0930 = reloaded.evaluate("acct-1", now=datetime(2026, 12, 19, 9, 30, tzinfo=CN_TZ), actual_running=True)
            self.assertTrue(st_0930["active"])
            self.assertEqual(st_0930["mode"], "greeting_only")
            self.assertIn("仅打招呼", st_0930["summary_text"])

            # 10:30 -> overlapping OR merge => combined
            st_1030 = reloaded.evaluate("acct-1", now=datetime(2026, 12, 19, 10, 30, tzinfo=CN_TZ), actual_running=True)
            self.assertTrue(st_1030["active"])
            self.assertEqual(st_1030["mode"], "combined")
            self.assertIn("打招呼 + 回复", st_1030["summary_text"])

            # 12:30 -> waiting for 14:00 (only reply)
            st_1230 = reloaded.evaluate("acct-1", now=datetime(2026, 12, 19, 12, 30, tzinfo=CN_TZ))
            self.assertFalse(st_1230["active"])
            self.assertIn("等待下个时段：14:00 开始（仅回复）", st_1230["summary_text"])

    def test_scheduler_transitions_manual_stop_and_anomaly_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            server = _make_server(Path(td))
            server._published_jobs_date = platform_mod._china_today_iso()
            server._published_jobs = [{"title": "示例岗位"}]
            started_modes: list[str] = []
            stopped_reasons: list[str] = []
            runtime = {"phase": "idle", "mode": None}

            def fake_state():
                return runtime["phase"], runtime["mode"]

            def fake_start(mode: str, *, window_label: str, mode_label: str) -> bool:
                started_modes.append(mode)
                runtime["phase"] = "running"
                runtime["mode"] = mode
                server._schedule_managed_run = True
                server._schedule_managed_mode = mode
                return True

            def fake_stop(*, reason: str) -> None:
                stopped_reasons.append(reason)
                runtime["phase"] = "idle"
                runtime["mode"] = None

            server._current_hosting_runtime_state = fake_state  # type: ignore[method-assign]
            server._schedule_start_mode = fake_start  # type: ignore[method-assign]
            server._schedule_stop_current_hosting = fake_stop  # type: ignore[method-assign]

            res = server._rpc_schedule_config_save(
                {
                    "enabled": True,
                    "start_now": True,
                    "reply_scope": "slots",
                    "slots": [
                        {"id": "am", "enabled": True, "start_time": "09:00", "end_time": "11:00", "greet_enabled": True, "reply_enabled": True},
                        {"id": "pm", "enabled": True, "start_time": "11:00", "end_time": "12:00", "greet_enabled": False, "reply_enabled": True},
                    ],
                }
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["enabled"])

            # 1) Anomaly freeze blocks auto-start
            server.anomaly_monitor.active_alert_dict = lambda: {  # type: ignore[method-assign]
                "code": "human_verification_required",
                "severity": "critical",
                "requires_manual_resume": True,
            }
            t_am = datetime(2026, 12, 19, 9, 15, tzinfo=CN_TZ)
            r_blocked = server.check_hosting_schedule_tick(now=t_am)
            self.assertEqual(r_blocked["action"], "blocked_by_anomaly")
            self.assertEqual(started_modes, [])

            # 2) Clear anomaly -> enters 09:00-11:00 combined slot -> auto starts
            server.anomaly_monitor.active_alert_dict = lambda: None  # type: ignore[method-assign]
            r_start = server.check_hosting_schedule_tick(now=t_am)
            self.assertEqual(r_start["action"], "started")
            self.assertEqual(r_start["mode"], "combined")
            self.assertEqual(started_modes, ["combined"])

            # 3) User manually stops during 09:00-11:00 -> must NOT restart 10s later!
            runtime["phase"] = "idle"
            runtime["mode"] = None
            server._mark_schedule_manual_stop(now=datetime(2026, 12, 19, 9, 20, tzinfo=CN_TZ))
            r_after_manual = server.check_hosting_schedule_tick(now=datetime(2026, 12, 19, 9, 21, tzinfo=CN_TZ))
            self.assertEqual(r_after_manual["action"], "idle")
            self.assertEqual(started_modes, ["combined"])

            # 4) Next slot 11:00-12:00 (reply_only) resumes auto-triggering
            r_pm = server.check_hosting_schedule_tick(now=datetime(2026, 12, 19, 11, 5, tzinfo=CN_TZ))
            self.assertEqual(r_pm["action"], "started")
            self.assertEqual(r_pm["mode"], "reply_only")
            self.assertEqual(started_modes, ["combined", "reply_only"])

            # 5) Leaving all windows at 12:05 -> auto stops managed run
            r_end = server.check_hosting_schedule_tick(now=datetime(2026, 12, 19, 12, 5, tzinfo=CN_TZ))
            self.assertEqual(r_end["action"], "stopped_window_ended")
            self.assertEqual(stopped_reasons, ["schedule_window_ended"])
            self.assertFalse(server._schedule_managed_run)

            # 6) Next day 09:15 -> previously aborted AM slot triggers again!
            r_next_day = server.check_hosting_schedule_tick(now=datetime(2026, 12, 20, 9, 15, tzinfo=CN_TZ))
            self.assertEqual(r_next_day["action"], "started")
            self.assertEqual(r_next_day["mode"], "combined")


class TestManualReminderClearing(unittest.TestCase):
    def test_clear_greeting_and_reply_reminders_persist_without_deleting_history(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            server = _make_server(tmp)
            owner = "owner-acct-beta16"
            server._business_record_access = lambda **kw: (None, "plat-owner", owner)  # type: ignore[method-assign]
            server._record_account_is_current = lambda *a, **kw: True  # type: ignore[method-assign]

            now_ts = time.time() - 120.0
            old_iso = datetime.fromtimestamp(now_ts, tz=CN_TZ).replace(microsecond=0).isoformat()

            # Seed ledger with 2 greeting reviews and 1 sent
            with contextlib.closing(server._open_ledger()) as db:
                with run_admission.start(db):
                    db.execute(
                        "INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, min_score, admission_build_id) VALUES (?, ?, '', 20, 'p.md', 'h', 70, ?)",
                        ("run-b16", old_iso, run_admission.BUILD_ID),
                    )
                    db.execute("INSERT INTO run_control(run_id, state, updated_at) VALUES ('run-b16', 'stopped', ?)", (old_iso,))
                    db.execute("INSERT OR REPLACE INTO greeting_record_owners VALUES ('run-b16', '', ?)", (owner,))
                _seed_assessment(db, run_id="run-b16", owner=owner, cand_id="cand-r1", decision="review", stamp=old_iso)
                _seed_assessment(db, run_id="run-b16", owner=owner, cand_id="cand-r2", decision="review", stamp=old_iso)
                _seed_assessment(db, run_id="run-b16", owner=owner, cand_id="cand-s1", decision="sent", stamp=old_iso)
                db.commit()

            # Seed reply.sqlite3 with 2 handoffs
            with contextlib.closing(sqlite3.connect(str(server.reply_db_path))) as rdb:
                rdb.execute(
                    "CREATE TABLE handoffs(conversation TEXT PRIMARY KEY, question TEXT, reason TEXT, source TEXT, request TEXT, created REAL, updated REAL, candidate_name TEXT)"
                )
                rdb.execute("CREATE TABLE handoff_owners(conversation TEXT PRIMARY KEY, owner TEXT)")
                rdb.execute(
                    "INSERT INTO handoffs VALUES ('chat:c1', '薪资怎么算', '需人工核实', '装配工', '', ?, ?, '王小明')",
                    (now_ts, now_ts),
                )
                rdb.execute(
                    "INSERT INTO handoffs VALUES ('chat:c2', '五险一金', '需人工核实', '装配工', '', ?, ?, '李小红')",
                    (now_ts, now_ts),
                )
                rdb.execute("INSERT INTO handoff_owners VALUES ('chat:c1', ?)", (owner,))
                rdb.execute("INSERT INTO handoff_owners VALUES ('chat:c2', ?)", (owner,))
                rdb.commit()

            # Before clear: 2 greeting reviews, 2 reply takeovers
            before_metrics = server._safe_compute_metrics_by_scope(record_owner=owner)
            self.assertEqual(before_metrics["total"]["review"], 2)
            self.assertEqual(before_metrics["total"]["pending_takeover"], 2)
            before_tk = server._read_reply_takeovers(owner)["handoffs"]
            self.assertEqual(len(before_tk), 2)

            # Clear ONLY greeting reminders
            res_g = server._rpc_reminders_clear_manual({"scope": "greeting", "records_account": owner})
            self.assertTrue(res_g["ok"])
            self.assertEqual(res_g["remaining_greeting_reminders"], 0)
            self.assertEqual(res_g["remaining_reply_takeovers"], 2)

            # Verify assessments history is NOT deleted and run.greeting_records still returns all 2 historical reviews
            rec_g = server._rpc_run_greeting_records({"scope": "all", "records_account": owner})
            self.assertEqual(rec_g["counts"]["review"], 2)
            self.assertEqual(rec_g["review_reminder_count"], 0)
            self.assertEqual(len(rec_g["items"]), 3)

            # Clear reply reminders
            res_r = server._rpc_reminders_clear_manual({"scope": "reply", "records_account": owner})
            self.assertTrue(res_r["ok"])
            self.assertEqual(res_r["remaining_reply_takeovers"], 0)
            self.assertEqual(len(server._read_reply_takeovers(owner)["handoffs"]), 0)
            # Handoff rows still exist in DB (marked cleared_at, not physically purged)
            with contextlib.closing(sqlite3.connect(str(server.reply_db_path))) as rdb:
                total_rows = rdb.execute("SELECT COUNT(*) FROM handoffs").fetchone()[0]
                self.assertEqual(total_rows, 2)

            # Simulate restart (fresh SidecarServer instance on same state dir) -> stays cleared!
            restarted = _make_server(tmp)
            restarted._business_record_access = lambda **kw: (None, "plat-owner", owner)  # type: ignore[method-assign]
            restarted._record_account_is_current = lambda *a, **kw: True  # type: ignore[method-assign]
            after_restart_metrics = restarted._safe_compute_metrics_by_scope(record_owner=owner)
            self.assertEqual(after_restart_metrics["total"]["review"], 0)
            self.assertEqual(after_restart_metrics["total"]["pending_takeover"], 0)

            # Add NEW review & NEW handoff AFTER clear -> counts resume to 1 and 1!
            future_ts = time.time() + 10.0
            future_iso = datetime.fromtimestamp(future_ts, tz=CN_TZ).replace(microsecond=0).isoformat()
            with contextlib.closing(restarted._open_ledger()) as db:
                _seed_assessment(db, run_id="run-b16", owner=owner, cand_id="cand-r3-new", decision="review", stamp=future_iso)
                db.commit()
            with contextlib.closing(sqlite3.connect(str(restarted.reply_db_path))) as rdb:
                rdb.execute(
                    "UPDATE handoffs SET updated = ?, cleared_at = NULL WHERE conversation = 'chat:c1'",
                    (future_ts,),
                )
                rdb.commit()

            new_metrics = restarted._safe_compute_metrics_by_scope(record_owner=owner)
            self.assertEqual(new_metrics["total"]["review"], 1)
            self.assertEqual(new_metrics["total"]["pending_takeover"], 1)
            self.assertEqual(len(restarted._read_reply_takeovers(owner)["handoffs"]), 1)


class TestChatResumeNameErrorAndClose(unittest.TestCase):
    def test_module_level_bounds_available_and_extract_chat_resume_no_nameerror(self) -> None:
        self.assertTrue(callable(getattr(be, "_bounds_available", None)))
        self.assertTrue(be._bounds_available({"x": 10, "y": 20, "width": 300, "height": 500}))
        self.assertFalse(be._bounds_available({"x": 10, "y": 20, "width": 0, "height": 500}))
        self.assertFalse(be._bounds_available(None))

        # Build a chat page with a fallback online resume drawer (no boss-dynamic-dialog-* id)
        close_btn = FakeElement(
            ct=be.CT_BUTTON,
            name="关闭",
            cls="boss-dialog__close",
            bounds={"x": 860, "y": 110, "width": 28, "height": 28},
            default_action="click",
        )
        canvas = FakeElement(
            ct=be.CT_IMAGE,
            aid="resume",
            bounds={"x": 320, "y": 150, "width": 540, "height": 680},
        )
        drawer = FakeElement(
            ct=be.CT_GROUP,
            cls="online-resume-dialog",
            bounds={"x": 300, "y": 100, "width": 600, "height": 760},
            children=[close_btn, canvas],
        )
        chat_root = FakeElement(
            ct=be.CT_DOCUMENT,
            bounds={"x": 0, "y": 0, "width": 1200, "height": 900},
            children=[drawer],
        )
        walker = FakeWalker()
        walker.register(chat_root)

        adapter = be.BossElectronAdapter(backend=MagicMock())
        adapter._resolve_walker = lambda w=None: walker  # type: ignore[method-assign]
        adapter._find_chat_document = lambda: be.DocumentInfo(  # type: ignore[method-assign]
            element=chat_root,
            url="https://www.zhipin.com/web/chat/index",
            name="chat",
            runtime_id=(1, 2),
            source_hwnd=12345,
            is_offscreen=False,
        )
        adapter.read_bound_native_account_id = lambda: "boss-acct-1"  # type: ignore[method-assign]

        # Must NOT raise NameError!
        overlay = adapter.extract_chat_resume_overlay(refresh_state=False)
        self.assertIsNotNone(overlay)
        assert overlay is not None
        self.assertIs(overlay.close_button, close_btn)
        self.assertEqual(overlay.resume_anchor_id, "chat-online-resume")

    def test_backfill_exception_logs_detail_and_finally_always_closes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            boss = MagicMock()
            boss.open_chat_online_resume.side_effect = RuntimeError("synthetic_ocr_boom")
            boss.close_chat_online_resume.return_value = True
            boss.capture_region_frame.return_value = {"ok": False}

            pc = MagicMock()
            pc.offline_mode = False
            pc.is_guest = False
            pc.is_authenticated = True
            pc.base_url = "https://example.test/platform"
            pc.user = {"id": 42, "username": "hr_demo"}
            pc.candidate_name_scope.return_value = "plat-scope-1"
            pc.get_candidate_resume_status.return_value = {"ok": True, "has_electronic_resume": False}

            logs: list[tuple[str, str]] = []
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=MagicMock(active_alert_dict=MagicMock(return_value=None)),
                platform_client=pc,
                config_provider=MagicMock(),
                reply_db_path=tmp / "reply.sqlite3",
                reply_prefs_root=tmp / "prefs",
                on_log=lambda lvl, msg: logs.append((lvl, msg)),
            )
            ctrl._safety_check = lambda **kw: None  # type: ignore[method-assign]

            res = ctrl.maybe_backfill_electronic_resume_on_exchange(
                dialog={
                    "ok": True,
                    "candidate_name": "测试候选人",
                    "job_title": "装配普工",
                    "conversation_id": "conv-1",
                    "native_conversation_id": "conv-1",
                    "all_messages": [{"role": "system", "kind": "contact_exchange", "card_type": "wechat_exchange",
                                      "exchange_state": "exchanged", "card_text": "[交换微信] demo_wx_01"}],
                },
                exchange_details={"wechat_exchanged": True, "phone_exchanged": False, "resume_exchanged": False},
            )
            self.assertFalse(res["ok"])
            self.assertIn("RuntimeError: synthetic_ocr_boom", res.get("error_detail", ""))
            # Must log full sanitized exception detail, never bare "RuntimeError"
            self.assertTrue(any("RuntimeError: synthetic_ocr_boom" in m for _, m in logs))
            # Even though open_chat_online_resume raised BEFORE returning overlay, finally MUST still call close!
            boss.close_chat_online_resume.assert_called_once_with(None)

    def test_close_chat_online_resume_escalating_strategies_and_verification(self) -> None:
        close_btn = FakeElement(
            ct=be.CT_BUTTON,
            name="关闭",
            bounds={"x": 860, "y": 110, "width": 28, "height": 28},
        )
        overlay = be.ResumeOverlay(
            dialog_element=FakeElement(bounds={"x": 300, "y": 100, "width": 600, "height": 760}),
            dialog_automation_id="chat-online-resume",
            dialog_bounds={"x": 300, "y": 100, "width": 600, "height": 760},
            close_button=close_btn,
            resume_anchor_id="chat-online-resume",
        )
        state = {"open": True, "steps": []}

        backend = MagicMock()
        backend.noactivate_window_scope = None  # Exercise the guarded close without a live desktop.
        backend.click_render_point_for_element.side_effect = lambda hwnd, el: (state["steps"].append("render_close") or True)

        def fake_esc(hwnd, all_renderers=False):
            state["steps"].append(f"escape_all={all_renderers}")
            return True

        def fake_backdrop(hwnd, x, y):
            state["steps"].append(("backdrop", x, y))
            state["open"] = False
            return True

        backend.send_escape_key_to_renderer.side_effect = fake_esc
        backend.click_render_point.side_effect = fake_backdrop

        adapter = be.BossElectronAdapter(backend=backend, sleep_fn=lambda _: None)
        adapter.bound_window = SimpleNamespace(hwnd=12345, rect=(0, 0, 1200, 900))
        adapter._find_chat_document = lambda: be.DocumentInfo(  # type: ignore[method-assign]
            element=FakeElement(ct=be.CT_DOCUMENT, bounds={"x": 0, "y": 0, "width": 1200, "height": 900}),
            url="https://www.zhipin.com/web/chat/index",
            name="chat",
            runtime_id=(1, 2),
            source_hwnd=12345,
            is_offscreen=False,
        )
        adapter.dispatch_action = lambda el: (state["steps"].append("uia_close") or {"ok": False})  # type: ignore[method-assign]
        adapter.extract_chat_resume_overlay = lambda **kw: overlay if state["open"] else None  # type: ignore[method-assign]

        adapter.detect_state = MagicMock(return_value={"active_module": "chat", "state": "workbench_ready"})
        adapter.detect_boss_app_error_window = MagicMock(return_value=None)
        adapter.has_resume_rejection_prompt = MagicMock(return_value=False)
        adapter.capture_region_frame = MagicMock(return_value={
            "ok": True, "width": 1200, "height": 900,
            "bgra": (bytes([100,100,100,255])*300 + bytes([255])*2400 + bytes([100,100,100,255])*300)*900,
        })
        ok = adapter.close_chat_online_resume(overlay, timeout_s=1.0, poll_interval_s=0.05)
        self.assertTrue(ok)
        self.assertIn("uia_close", state["steps"])
        self.assertIn("render_close", state["steps"])
        self.assertIn("escape_all=True", state["steps"])
        backdrop_calls = [s for s in state["steps"] if isinstance(s, tuple) and s[0] == "backdrop"]
        self.assertEqual(len(backdrop_calls), 1)
        # Safe backdrop x must avoid left nav bar (>= 24% of 1200) and lie outside dialog [300..900]
        self.assertGreater(backdrop_calls[0][1], 900)

        # If overlay refuses to close, must return False (never silently claim True!)
        state["open"] = True
        backend.click_render_point.side_effect = lambda hwnd, x, y: True
        self.assertFalse(adapter.close_chat_online_resume(overlay, timeout_s=0.2, poll_interval_s=0.05))

    def test_open_chat_conversation_rescues_lingering_resume_overlay(self) -> None:
        overlay = be.ResumeOverlay(
            dialog_element=FakeElement(bounds={"x": 300, "y": 100, "width": 600, "height": 760}),
            dialog_automation_id="chat-online-resume",
            dialog_bounds={"x": 300, "y": 100, "width": 600, "height": 760},
            resume_anchor_id="chat-online-resume",
        )
        overlay_state = {"open": True, "closed_calls": 0}
        adapter = be.BossElectronAdapter(backend=MagicMock(), sleep_fn=lambda _: None)
        adapter.detect_state = lambda **kw: {"active_module": "chat"}  # type: ignore[method-assign]
        adapter.detect_boss_app_error_window = lambda: None  # type: ignore[method-assign]
        adapter.extract_chat_resume_overlay = lambda **kw: overlay if overlay_state["open"] else None  # type: ignore[method-assign]

        def fake_close(ov=None, **kw):
            overlay_state["closed_calls"] += 1
            overlay_state["open"] = False
            return True

        adapter.close_chat_online_resume = fake_close  # type: ignore[method-assign]
        adapter._click_chat_row = lambda *a, **kw: (True, (200, 300))  # type: ignore[method-assign]

        def fake_read_dialog(**kw):
            if overlay_state["open"]:
                return {
                    "ok": False,
                    "reason": "no_messages",
                    "chat_diagnostics": {
                        "has_header_name": True,
                        "transcript_list_count": 3,
                        "message_row_count": 0,
                    },
                }
            return {
                "ok": True,
                "candidate_name": "罗仔龙",
                "job_title": "装配普工",
                "conversation_id": "conv-2",
                "selected_row_id": "conv-2",
                "messages": [{"role": "candidate", "text": "您好"}],
                "chat_diagnostics": {"transcript_list_count": 2, "message_row_count": 1},
            }

        adapter.read_current_chat_dialog = fake_read_dialog  # type: ignore[method-assign]

        res = adapter.open_chat_conversation(
            {"candidate_name": "罗仔龙", "job_title": "装配普工", "conversation_id": "conv-2"},
            timeout_s=1.0,
            poll_interval_s=0.05,
        )
        self.assertTrue(res.get("ok"))
        self.assertEqual(res.get("candidate_name"), "罗仔龙")
        self.assertEqual(overlay_state["closed_calls"], 1)


if __name__ == "__main__":
    unittest.main()
