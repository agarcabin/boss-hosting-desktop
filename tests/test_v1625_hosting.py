"""Synthetic hosting regressions. Never use a live BOSS window or real messages."""
import threading
import time
import unittest
from datetime import date, timedelta
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from electron_greeting_loop import ElectronGreetingLoop
from hosting_sidecar.server import SidecarServer
from operation_counts import OperationSession
from platform_client import ReplyBinding, PlatformClient, PlatformClientError, _china_today_iso
import test_sidecar_rpc as fixture


class HostingImprovements(unittest.TestCase):
    def server(self):
        test = fixture.SidecarProtocolAndRpcTests()
        test.setUp()
        self.addCleanup(test.doCleanups)
        srv = test.server
        self.addCleanup(srv.shutdown)
        return srv

    def test_reply_elapsed_excludes_pauses_and_resets_for_new_run(self):
        srv = self.server()
        ctrl = srv.auto_reply_controller
        ctrl._monotonic = Mock(return_value=100.0)
        # Keep all real UI work disabled. Simulate a live worker and the control path.
        with patch.object(threading.Thread, "start"), patch.object(ctrl, "_emit_queue_event"):
            scope = (ReplyBinding(("test", 1), "account", "slot", "title:岗位甲", "岗位甲", 1, 2),)
            ctrl.start_standalone(elapsed_before=40, reply_scope=scope)
            srv._reply_only_hosting_active = True
            ctrl._thread.is_alive = Mock(return_value=True)
            ctrl._monotonic.return_value = 106.75
            self.assertEqual(srv._rpc_run_status({"include_health": True})["active_seconds"], 46)
            self.assertEqual(ctrl.pause_standalone()["active_seconds"], 46)
            ctrl._monotonic.return_value = 250.0
            self.assertEqual(srv._idle_run_status()["active_seconds"], 46)
            ctrl.resume_standalone()
            ctrl._monotonic.return_value = 251.5
            self.assertEqual(srv._idle_run_status()["active_seconds"], 48)
            ctrl._thread.is_alive.return_value = False
            self.assertEqual(ctrl.stop_standalone()["active_seconds"], 0)
            self.assertEqual(ctrl.start_standalone(reply_scope=scope)["active_seconds"], 0)
            ctrl.stop_standalone()

    def test_followup_clock_includes_previous_greeting_time(self):
        srv = self.server()
        follow = srv.followup_controller
        with patch.object(threading.Thread, "start"), patch("followup_reply.time.monotonic", return_value=500.0) as clock:
            follow.start(trigger="after_greeting", elapsed_before=345)
            clock.return_value = 502.8
            self.assertEqual(srv._idle_run_status()["active_seconds"], 347)
            result = follow._finalize_run(final_state="completed", stop_reason="done", active_alert=None, outcomes=[])
            self.assertEqual(result["active_seconds"], 347)
            self.assertEqual(srv._idle_run_status()["active_seconds"], 0)

    def test_hud_greeting_intervals_are_elapsed_between_confirmed_sends(self):
        loop = object.__new__(ElectronGreetingLoop)
        loop.active_seconds = Mock(side_effect=[15, 18, 24])
        self.assertIsNone(loop.greeting_average())
        loop._record_greet_speed(150.)
        self.assertIsNone(loop.greeting_average())
        loop._record_greet_speed(162.)
        self.assertEqual(loop.greeting_average(), 12.)
        loop._record_greet_speed(240.)
        self.assertEqual(loop.greeting_average(), 45.)
        srv = self.server()
        srv._active_loop = loop
        srv._active_run_id = "example"
        with patch.object(srv, "_run_summary", return_value={}):
            self.assertEqual(srv._rpc_run_status({"include_health": True})["health"]["greeting_average"], 45.)
        srv._active_run_id = srv._active_loop = None
        srv._reply_only_hosting_active = True
        srv._reply_greet_average = ("same-round", 45.)
        srv.auto_reply_controller.status = Mock(return_value={"standalone_state": "running"})
        srv.auto_reply_controller._latest_run_id = "same-round"
        self.assertEqual(srv._rpc_run_status({"include_health": True})["health"]["greeting_average"], 45.)
        srv.auto_reply_controller._latest_run_id = "new-round"
        self.assertIsNone(srv._rpc_run_status({"include_health": True})["health"]["greeting_average"])

    def test_eta_samples_receipts_and_excludes_pauses(self):
        loop = object.__new__(ElectronGreetingLoop)
        loop.active_seconds = Mock(return_value=60)
        self.assertIsNone(loop.greeting_eta(10))
        loop._record_greet_speed()
        self.assertEqual(loop.greeting_eta(9), 540)
        loop.active_seconds.return_value = 75
        self.assertEqual(loop.greeting_eta(9), 525)
        self.assertEqual(loop.greeting_eta(9), 525)
        loop.active_seconds.return_value = 100
        loop._record_greet_speed()
        self.assertEqual(loop.greeting_eta(8), 432)
        self.assertEqual(loop.greeting_eta(0), 0)

    def test_config_persists_and_applies_without_restart(self):
        srv = self.server()
        self.assertTrue(srv._keep_awake)
        self.assertTrue(srv._prevent_lock)
        srv._rpc_config_save({"behavior": {"prevent_lock": True}})
        self.assertTrue(srv._prevent_lock)
        self.assertTrue(srv._keep_awake)
        self.assertTrue(srv.provider.get_settings()["settings"]["prevent_lock"])
        srv._rpc_config_save({"behavior": {"keep_awake": False}})
        self.assertFalse(srv._keep_awake)
        self.assertTrue(srv._rpc_config_get({})["behavior"]["prevent_lock"])
        srv._rpc_config_save({"behavior": {"prevent_lock": False}})
        self.assertFalse(srv._prevent_lock)
        self.assertFalse(srv._rpc_config_get({})["behavior"]["keep_awake"])

    def test_recall_does_not_suppress_new_turn(self):
        notice = {"role": "system", "text": "对方撤回了一条消息"}
        item = {"role": "candidate", "text": "新提问"}
        self.assertTrue(be.latest_turn_recalled({"all_messages": [item, notice]}))
        self.assertFalse(be.latest_turn_recalled({"all_messages": [notice, item]}))
        self.assertFalse(be.latest_turn_recalled({"messages": [dict(notice, role="candidate")]}))

    def test_renew_only_expired_same_person(self):
        pc = PlatformClient(in_memory=True)
        pc._user = dict(id=101, username="synthetic", role="recruiter")
        pc._access_token = "stale"
        pc._saved_username, pc._saved_password = "synthetic", "synthetic"
        pc._remember_password = True
        person = pc.operation_person_stamp()
        pc._request_json = Mock(side_effect=[
            PlatformClientError("expired", status_code=401, code="session_expired"),
            {"access_token": "fresh", "user": pc._user},
            {"ok": True},
        ])
        self.assertTrue(pc.current_performance_request(person, "GET", "status")["ok"])
        self.assertEqual(pc._request_json.call_args_list[-1].kwargs["operation_person"], person)
        pc._request_json = Mock(side_effect=PlatformClientError("revoked", status_code=401, code="revoked"))
        with self.assertRaises(PlatformClientError):
            pc.current_performance_request(person, "GET", "status")
        pc._request_json.assert_called_once()

    def test_only_self_check_queues_yesterday_and_ignores_prior_dates(self):
        srv = self.server()
        client = srv.platform_client
        client._user = dict(id=101, username="synthetic", role="recruiter")
        client._access_token = "fake"
        client._offline_mode = False
        today = "2026-12-30"
        clock = patch("platform_client._china_today_iso", return_value=today)
        clock.start()
        self.addCleanup(clock.stop)
        yesterday = (date.fromisoformat(today)-timedelta(days=1)).isoformat()
        origin = OperationSession(client.operation_person_stamp(), 1)
        srv.operation_counts.observe = Mock(return_value=origin)
        srv.current_performance.start_snapshot = Mock(return_value=None)
        srv.current_performance.awaiting_activation = Mock(return_value=False)
        srv.current_performance.publish_result = Mock(return_value="applied")
        def row(day):
            return dict(stat_date=day, interview_accepted=2, **dict.fromkeys(be.MONTHLY_METRIC_COLUMNS.values(), 4))
        days = [yesterday, (date.fromisoformat(yesterday)-timedelta(days=1)).isoformat()]
        srv.boss.collect_monthly_performance = Mock(return_value={
            "boss_account_label": "synthetic", "boss_account_id": "bound", "scopes": [{"scope_index":0,"items": [row(day) for day in [today, *days, "2099-01-01"]]}]})
        srv.boss.collect_daily_performance = Mock(side_effect=AssertionError("unnecessary daily navigation"))
        client.ingest_daily_performance = Mock(return_value={"ok": True})
        srv._published_jobs_date, srv._published_jobs_meta = today, {"ok":True}
        srv._daily_check_key = Mock(return_value=(today, client.operation_person_stamp()[0], "bound"))
        client.boss_monthly_missing = Mock(return_value=[[yesterday]])
        client.ingest_boss_monthly_missing = Mock(return_value={"ok":True,"saved_count":1,"existing_count":0})
        client.ingest_boss_history = Mock(side_effect=AssertionError("no upserts"))
        self.assertFalse(srv.schedule_background_yesterday_performance_sync(delay_seconds=0, force=True))
        srv._self_check_in_progress = 0
        self.assertTrue(srv._sync_self_check_history(threading.Event())["skipped"])
        srv.boss.collect_monthly_performance.assert_not_called()
        srv._self_check_in_progress = 1
        srv._queue_monthly_batch = Mock(return_value=True)
        result = srv._sync_self_check_history(threading.Event())
        self.assertEqual(result["code"], "queued")
        self.assertFalse(result["uploaded"])
        self.assertEqual(client.boss_monthly_missing.call_args.args, (yesterday, yesterday))
        srv._self_check_in_progress = 0
        client.ingest_daily_performance.assert_not_called()
        client.ingest_boss_history.assert_not_called()
        client.ingest_boss_monthly_missing.assert_not_called()
        srv._queue_monthly_batch.assert_called_once()
        bodies = srv._queue_monthly_batch.call_args.args[1]
        self.assertEqual([[r["stat_date"] for r in body["items"]] for body in bodies], [[yesterday]])
        self.assertFalse(srv.schedule_background_yesterday_performance_sync(delay_seconds=0))
        srv.boss.collect_monthly_performance.assert_called_once()

    def test_foreground_monthly_distinguishes_timeout_from_other_sync(self):
        srv = self.server()
        srv._self_check_in_progress = 1
        client = srv.platform_client
        client._user = dict(id=101, username="synthetic", role="recruiter")
        client._access_token = "fake"
        client._offline_mode = False
        origin = OperationSession(client.operation_person_stamp(), 1)
        srv.operation_counts.observe = Mock(return_value=origin)
        srv.current_performance.start_snapshot = Mock(return_value=None)
        srv.current_performance.awaiting_activation = Mock(return_value=False)
        srv.boss.collect_daily_performance = Mock()
        today = "2026-12-30"
        fixed = patch("platform_client._china_today_iso", return_value=today)
        fixed.start()
        self.addCleanup(fixed.stop)
        srv._published_jobs_date, srv._published_jobs_meta = today, {"ok":True}
        srv._daily_check_key = Mock(return_value=(today, origin.person[0], "bound"))
        client.boss_monthly_missing = Mock(return_value=[["2026-12-29"]])
        clock = [100.]
        def slow(*args, **kwargs):
            clock[0] += 104.219
            return {}
        srv.boss.collect_monthly_performance = Mock(side_effect=slow)
        with srv._performance_sync_lock:
            seq = srv._performance_request_seq
            self.assertEqual(srv._sync_self_check_history(threading.Event())["code"], "performance_busy")
            self.assertEqual(srv._performance_request_seq, seq)
        with patch("hosting_sidecar.server.time.monotonic", side_effect=lambda: clock[0]):
            result = srv._sync_self_check_history(threading.Event())
        self.assertEqual(result["code"], "monthly_timeout")
        self.assertEqual(result["monthly_ms"], 104219)
        srv.boss.collect_daily_performance.assert_not_called()
        srv._self_check_in_progress = 0

    @patch("platform_client._china_today_iso", new=lambda: "2026-12-29")
    def test_monthly_cache_persists_only_for_successful_scope(self):
        srv = self.server()
        client = srv.platform_client
        client._user = dict(id=101, username="synthetic", role="recruiter")
        client._access_token = "fake"
        client._offline_mode = False
        key = ("2026-12-29", client.operation_person_stamp()[0], "scope-a")
        client.boss_monthly_day = Mock(return_value=None)
        srv._daily_check_key = Mock(return_value=key)
        srv._update_self_check_step = Mock()
        srv._sync_self_check_history = Mock(return_value={"uploaded": True, "history_complete": True, "history_days": 4})
        srv._check_monthly({}, key, {}, True, threading.Event(), None)
        self.assertEqual(srv._update_self_check_step.call_args.kwargs["monthly_outcome"], "complete")
        other = self.server()
        other._self_check_timings_path = srv._self_check_timings_path
        self.assertTrue(other._daily_check_read(key)["monthly"]["uploaded"])
        for alternate in [("1999-01-01", *key[1:]), (*key[:2], "scope-b"), (key[0], "another", key[2])]:
            self.assertNotIn("monthly", other._daily_check_read(alternate))

    def test_verified_summary_cannot_hide_skipped_jobs_on_next_check(self):
        srv = self.server()
        client = srv.platform_client
        client._user = dict(id=101, username="synthetic", role="recruiter")
        client._access_token = "fake"
        client._offline_mode = False
        key = ("2026-12-29", client.operation_person_stamp()[0], "workbench:sample")
        client.boss_monthly_day = Mock(return_value=None)
        srv._daily_check_key = Mock(return_value=key)
        srv._update_self_check_step = Mock()
        srv._sync_self_check_history = Mock(return_value={
            "uploaded": True, "monthly_synced": True, "monthly_jobs_skipped": 5,
            "history_complete": False, "history_days": 28, "monthly_ms": 106625})
        with patch("hosting_sidecar.server.platform_mod._china_today_iso", return_value=key[0]):
            srv._check_monthly({}, key, {}, True, threading.Event(), None)
            saved = srv._daily_check_read(key)
            report = {}
            srv._check_monthly(report, key, saved, True, threading.Event(), None)
            self.assertNotIn("monthly", saved)
            self.assertEqual(srv._sync_self_check_history.call_count, 2)
            ui = srv._update_self_check_step.call_args.kwargs
            self.assertEqual(ui["monthly_outcome"], "partial")
            self.assertIn("5 个岗位", ui["detail"])
            self.assertNotIn("monthly", srv._daily_check_read(("2026-12-30", *key[1:])))

    def test_no_perf_navigation_during_quiet_reply_window(self):
        srv = self.server()
        ctrl = srv.auto_reply_controller
        ctrl.status = Mock(return_value={"standalone_state":"running"})
        self.assertFalse(srv.is_idle_for_background_boss_ui())
        ctrl.last_empty_poll = time.monotonic()
        self.assertFalse(srv.is_idle_for_background_boss_ui())
        self.assertFalse(srv.schedule_background_yesterday_performance_sync(force=True))
        ctrl.status.return_value = {"standalone_state":"paused"}
        self.assertFalse(srv.is_idle_for_background_boss_ui())

    def test_explicit_closing_without_fallback_or_exchange(self):
        from cloud import Cloud, candidate_declined
        from followup_reply import is_recruiter_closing_message
        from electron_auto_reply import evaluate_exchange_trigger
        def dialog(answer, prompt="请问您大概多大了？"):
            return {"messages": [
                {"role": "recruiter", "text": prompt},
                {"role": "recruiter", "text": "方便加个微信？发您岗位详情看看"},
                {"role": "system", "text": "请求交换微信已发送"},
                {"role": "candidate", "text": answer},
            ]}
        for answer in ("我超了", "我年龄超了", "不合适", "不了，谢谢", "不考虑了"):
            snapshot = dialog(answer)
            result = Cloud.generate(Mock(), {"snapshot":snapshot})
            self.assertEqual(result["action"], "reply", answer)
            self.assertIn("祝您一切顺利", result["text"])
            self.assertTrue(is_recruiter_closing_message(result["text"]))
            self.assertFalse(result.get("needs_verification"))
            self.assertFalse(evaluate_exchange_trigger(result["text"], result)[0])
            snapshot["messages"] += [{"role":"recruiter","text":result["text"]},
                                     {"role":"candidate","text":"不了，谢谢"}]
            self.assertEqual(Cloud.generate(Mock(), {"snapshot":snapshot})["action"], "skip")
        for answer in ("我超了还能做吗", "我超了？", "我超了，还有别的吗", "我48岁", "不是不合适"):
            self.assertFalse(candidate_declined(dialog(answer), [answer]))
        self.assertFalse(candidate_declined(dialog("我超了", "您之前有做过吗"), ["我超了"]))
        self.assertFalse(candidate_declined(dialog("我超了"), ["我超了", "还有其他岗位吗"]))

    def test_repeat_summary_redaction_and_throttle(self):
        srv = self.server()
        called = threading.Event()
        srv._safe_auto_report = Mock(side_effect=lambda **kw: called.set())
        for n in range(6):
            srv.log("warning", "auto_reply", "示例姓名 skip_issue=reply_input_failed")
            if n in (0, 2):
                self.assertTrue(called.wait(2))
                called.clear()
        self.assertEqual(srv._safe_auto_report.call_count, 2)
        payload = srv._safe_auto_report.call_args.kwargs
        context = dict(payload["context_json"])
        times = context.pop("trigger_times")
        self.assertEqual(len(times), 3)
        self.assertTrue(all(type(t) is int and abs(t-time.time()) < 30 for t in times))
        self.assertEqual(times, sorted(times))
        self.assertEqual(context, {"code":"reply_input_failed", "repeat_window":"3in30"})
        self.assertFalse(payload["include_recent_logs"])
        self.assertNotIn("示例姓名", str(payload))

    def test_skip_report_safe_fields_only_and_rate_limited(self):
        srv = self.server()
        called = threading.Event()
        srv._safe_auto_report = Mock(side_effect=lambda **kw: called.set())
        srv.log("warning", "auto_reply", "已跳过 skip_issue=message_recalled")
        self.assertTrue(called.wait(2))
        srv.log("warning", "auto_reply", "已跳过 skip_issue=message_recalled")
        srv.log("warning", "auto_reply", "已跳过 skip_issue=untrusted")
        srv._safe_auto_report.assert_called_once()
        self.assertFalse(srv._safe_auto_report.call_args.kwargs["include_recent_logs"])
