"""No real BOSS or platform: exercise actual run completion, UI ownership and switches."""
import contextlib
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import run_admission
import test_reply_followup_engine as replies
import test_electron_greeting_loop as greeting


class ModeTests(unittest.TestCase):
    def test_no_badge_or_page_change_even_when_schedule_requests_combined(self):
        harness = greeting._MockBossHarness([])
        f = greeting.ElectronGreetingLoopTests()
        f.setUp()
        self.addCleanup(f.tearDown)
        loop = f._build_loop(greeting._write_job_md(f.tmp_dir), harness)
        loop.config.auto_reply_enabled = True
        loop.config.reply_jobs_enabled = False
        harness.read_unread_chat_badge = Mock(return_value=7)
        loop._auto_reply_handler = Mock()
        loop._auto_reply_due = Mock(return_value=True)
        self.assertIsNone(loop._pending_reply_badge("rest_interval", force_scan=True))
        self.assertFalse(loop._maybe_interleave_auto_reply(Mock(), trigger="batch_boundary"))
        harness.read_unread_chat_badge.assert_not_called()
        loop._auto_reply_handler.assert_not_called()
        loop._auto_reply_due.assert_not_called()

    def exercise_end(self, reason="target_reached", reply=True, follow=False, follow_result=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = replies.Task4SchedulingAndIPCTests()._make_server(Path(tmp.name))
        self.addCleanup(s.shutdown, timeout_seconds=0.3)
        rid = uuid4().hex[:12]
        ts = datetime.now(replies.CN_TZ).replace(microsecond=0).isoformat()
        with contextlib.closing(s._open_ledger()) as db, db:
            db.execute("""INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, min_score, admission_build_id)
                        VALUES (?, ?, ?, 2, 'cloud:201', 'fixture', 70, ?)""", (rid, ts, ts, run_admission.BUILD_ID))
        s._active_run_id = rid
        def start(**kwargs):
            if follow_result == "raise":
                raise RuntimeError("unavailable")
            kwargs["on_finished"](follow_result)
            return {"state":"running"}
        s.followup_controller.start = Mock(side_effect=start)
        s.auto_reply_controller.start_standalone = Mock(return_value={"standalone_state":"running","latest_run_id":"reply"})
        s.auto_reply_controller.status = Mock(return_value={"standalone_state":"running","latest_run_id":"reply"})
        cfg = SimpleNamespace(auto_reply_enabled=reply, reply_jobs_enabled=reply, target=20, max_views=300,
                              followup_jobs_enabled=follow, dry_run=False)
        loop = SimpleNamespace(config=cfg, _stop_event=threading.Event(), _pause_event=threading.Event(),
            run=lambda: {"state":"completed", "stop_reason":reason, "stats":{"viewed":2,"sent":2}})
        s._run_loop_worker(rid, loop)
        return s

    def test_only_greetings_never_open_inbox(self):
        s = self.exercise_end(reply=False)
        s.followup_controller.start.assert_not_called()
        s.auto_reply_controller.start_standalone.assert_not_called()
        self.assertFalse(s._reply_only_hosting_active)

    def test_handoff_including_view_limit(self):
        for reason in ("target_reached", "job_quotas_finished", "max_views_reached", "no_recommend_cards", "cards_exhausted"):
            with self.subTest(reason=reason):
                s = self.exercise_end(reason)
                s.followup_controller.start.assert_not_called()
                s.auto_reply_controller.start_standalone.assert_called_once()
                self.assertTrue(s._reply_only_hosting_active)

    def test_view_limit_handoff_reports_remaining_cards_until_next_session(self):
        s = self.exercise_end("max_views_reached")
        s._build_job_configs_snapshot = Mock(return_value={"items": [], "total_greet_target": 6})
        for _ in range(2):
            status = s._idle_run_status()
            self.assertEqual(status["hosting_mode"], "reply_only")
            self.assertEqual(status["remaining_count"], 6)
            self.assertEqual(status["reply_handoff"], {"reason": "max_views_reached", "target": 20, "max_views": 300})
        s.auto_reply_controller.status.return_value = {"standalone_state": "running", "latest_run_id": "new"}
        self.assertIsNone(s._idle_run_status()["reply_handoff"])

    def test_followup_failure_does_not_drop_new_unreads(self):
        for result in ({"state":"error","stop_reason":"chat_page_unavailable"}, "raise", {"state":"completed"}):
            with self.subTest(result=result):
                s = self.exercise_end(follow=True,follow_result=result)
                s.followup_controller.start.assert_called_once()
                s.auto_reply_controller.start_standalone.assert_called_once()
                self.assertTrue(s._reply_only_hosting_active)

    def test_no_handoff_if_manually_stopped_or_guarded(self):
        for result in ({"state":"stopped"}, {"state":"frozen"}, {"state":"error","stop_reason":"account_changed"},
                       {"state":"error","active_alert":{"code":"captcha"}}):
            with self.subTest(result=result):
                s = self.exercise_end(follow=True,follow_result=result)
                s.auto_reply_controller.start_standalone.assert_not_called()
