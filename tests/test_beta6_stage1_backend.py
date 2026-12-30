from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import adapters.boss_electron as be
import anomaly_monitor as am
import config_provider
import electron_auto_reply as ear
import electron_greeting_loop as egl
from hosting_sidecar.server import SidecarServer
import ledger
from test_beta5_coworker_display_reply_force import _FakePlatformForReply, _make_test_provider
from test_beta6_codex_15_findings import _MockUiaNode
from test_beta11_auto_reply_identity import _IdentityReplyBoss, _row_item
from test_beta13_dialog_identity import _FakeClock


def _cn_now() -> datetime:
    return datetime.now(timezone(timedelta(hours=8))).replace(microsecond=0)


class Beta6Stage1BackendTests(unittest.TestCase):
    def test_auto_reply_ignores_third_party_foreground_and_confirms_composite_row_and_top_scroll(self):
        clock = _FakeClock()
        direct_clicks: list[tuple[int, object]] = []
        direct_writes: list[tuple[int, str, bool]] = []

        backend = SimpleNamespace(
            click_chat_point_direct=lambda hwnd, el, point=None: direct_clicks.append((hwnd, el)) or True,
            write_chat_editor_direct=lambda hwnd, el, text, *, activate_window=False: (
                direct_writes.append((hwnd, text, activate_window)) or (len(direct_writes) >= 2)
            ),
            click_render_point_for_element=Mock(side_effect=AssertionError("must_not_call_deferring_click")),
            type_unicode_into_focused_element=Mock(side_effect=AssertionError("must_not_call_deferring_type")),
        )
        adapter = be.BossElectronAdapter(backend=backend, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)
        adapter.bound_window = SimpleNamespace(hwnd=1001)

        editor = _MockUiaNode(be.CT_EDIT)
        send_btn = _MockUiaNode(be.CT_GROUP, name="发送")
        state = {
            "draft": "",
            "row_id": "conv-before-hash",
            "submitted": False,
            "visible_messages": [
                {"id": "msg-0-oldest", "role": "candidate", "text": "最早一条消息"},
                {"id": "msg-1-prev", "role": "recruiter", "text": "上一轮回复"},
                {"id": "msg-2-ask", "role": "candidate", "text": "请问岗位还在招吗？"},
            ],
        }

        def read_dialog():
            return {
                "ok": True,
                "closed": False,
                "candidate_name": "王先生",
                "job_title": "电子工程师",
                "conversation_id": "conv-pane-1",
                "selected_row_id": state["row_id"],
                "draft": state["draft"],
                "messages": list(state["visible_messages"]),
                "editor_element": editor,
                "send_button": send_btn,
                "chat_diagnostics": {
                    "header_name": "王先生",
                    "header_name_masked": "王先生",
                    "same_header_identity_count": 1,
                    "selected_row_count": 1,
                },
            }

        def fake_write(el, text):
            ok = adapter.backend.write_chat_editor_direct(
                adapter.bound_window.hwnd,
                el,
                text,
                activate_window=bool(getattr(adapter, "_chat_activate_on_write", False)),
            )
            if ok:
                state["draft"] = text
            return True

        def noop_invoke(_btn):
            # Only a verified lack of an action pattern permits direct submission.
            raise be.BossElectronError("uia3_no_supported_action_pattern")

        orig_click_direct = backend.click_chat_point_direct

        def click_direct_with_submit(hwnd, el, point=None):
            orig_click_direct(hwnd, el, point)
            if el is send_btn and state["draft"]:
                sent_txt = state["draft"]
                state["draft"] = ""
                state["submitted"] = True
                # Simulate full viewport scrolling oldest top bubble offscreen AND row preview hash updating.
                state["row_id"] = "conv-after-preview-updated"
                state["visible_messages"] = [
                    {"id": "msg-0-prev", "role": "recruiter", "text": "上一轮回复"},
                    {"id": "msg-1-ask", "role": "candidate", "text": "请问岗位还在招吗？"},
                    {"id": "msg-2-new", "role": "recruiter", "text": sent_txt},
                ]
            return True

        backend.click_chat_point_direct = click_direct_with_submit

        with (
            patch.object(adapter, "detect_state", return_value={"state": "workbench_ready", "active_module": "chat"}),
            patch.object(adapter, "read_current_chat_dialog", side_effect=read_dialog),
            patch.object(adapter, "_write_chat_editor_text", side_effect=fake_write),
            patch.object(be, "_invoke_chat_submit", side_effect=noop_invoke),
        ):
            res = adapter.send_chat_reply_segments(
                ["您好，岗位正在热招中"],
                expected_candidate_name="王先生",
                expected_job_title="电子工程师",
                expected_conversation_id="conv-pane-1",
                expected_selected_row_id="conv-before-hash",
                expected_messages=be._chat_message_identity(read_dialog()),
                ignore_foreground_guard=True,
                poll_interval_s=0.1,
            )

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["sent_texts"], ["您好，岗位正在热招中"])
        # Background auto-reply while third-party foreground is active must NEVER escalate activate_window to True.
        self.assertEqual(
            direct_writes,
            [(1001, "您好，岗位正在热招中", False), (1001, "您好，岗位正在热招中", False)],
        )
        self.assertTrue(any(el is send_btn for _, el in direct_clicks))

    def test_auto_reply_diagnostic_never_collapses_send_reasons_to_other(self):
        for code in (
            "send_receipt_unconfirmed",
            "conversation_changed_during_send",
            "conversation_changed_before_send",
            "conversation_changed_before_submit",
            "chat_editor_write_failed",
            "chat_submit_unavailable",
        ):
            self.assertEqual(ear._chat_diagnostic_reason(code), code)

    def test_coworker_reads_first_record_only_and_never_routes_incomplete_to_review(self):
        now_dt = datetime(2026, 12, 18, 15, 0, tzinfo=timezone(timedelta(hours=8)))
        more_btn = object()

        recent_overlay = be.ResumeOverlay(
            object(),
            "https://www.zhipin.com/web/frame/c-resume/",
            {"x": 0, "y": 0, "width": 800, "height": 600},
            candidate_name="测试甲",
            coworker_texts=["同事沟通记录", "2026-12-16 14:00 合成同事 发起了沟通"],
            coworker_more_control=more_btn,
            coworker_list_scrollable=True,
        )
        obs_recent = egl.parse_coworker_observation_from_overlay(recent_overlay, now_utc=now_dt)
        self.assertTrue(obs_recent["records_complete"])
        self.assertTrue(obs_recent["first_record_only"])
        self.assertEqual(len(obs_recent["records"]), 1)

        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.boss = Mock()
        loop.config = SimpleNamespace(strict_coworker_require_tab=False, poll_interval_s=0.05)
        loop.rules = {}
        loop.job_cfg = {"coworker_days": 4}
        loop._clock = lambda: now_dt
        loop._monotonic = lambda: 0.0
        loop._coworker_reader = None
        loop._pre_action_gate = Mock()

        skip_eval = loop._evaluate_coworker(recent_overlay)
        self.assertEqual(skip_eval["action"], "skip")
        self.assertIn("4", skip_eval["reason"])
        loop.boss.dispatch_action.assert_not_called()

        older_overlay = be.ResumeOverlay(
            object(),
            "https://www.zhipin.com/web/frame/c-resume/",
            {"x": 0, "y": 0, "width": 800, "height": 600},
            candidate_name="测试乙",
            coworker_texts=["同事沟通记录", "2026-12-10 10:00 合成同事 发起了沟通"],
            coworker_more_control=more_btn,
            coworker_list_scrollable=True,
        )
        pass_eval = loop._evaluate_coworker(older_overlay)
        self.assertEqual(pass_eval["action"], "continue")
        self.assertNotIn("incomplete", pass_eval["reason"])
        loop.boss.dispatch_action.assert_not_called()

        empty_overlay = be.ResumeOverlay(
            object(),
            "https://www.zhipin.com/web/frame/c-resume/",
            {"x": 0, "y": 0, "width": 800, "height": 600},
            candidate_name="测试丙",
            coworker_texts=["暂无同事沟通记录"],
            coworker_list_scrollable=True,
        )
        empty_eval = loop._evaluate_coworker(empty_overlay)
        self.assertEqual(empty_eval["action"], "continue")

    def test_recommend_card_reacquire_succeeds_without_native_geek_id_when_activity_text_mutates(self):
        clock = _FakeClock()
        original_card = be.RecommendCard(
            0,
            0,
            _MockUiaNode(be.CT_GROUP),
            None,
            "打招呼",
            False,
            False,
            {"x": 100, "y": 200, "width": 500, "height": 140},
            ["王先生", "刚刚活跃", "28岁", "5年", "本科", "期望：电子工程师", "合成制造厂"],
            open_target=_MockUiaNode(be.CT_GROUP),
            native_account_id="acc-1",
        )
        mutated_after_scroll = be.RecommendCard(
            1,
            0,
            _MockUiaNode(be.CT_GROUP),
            None,
            "打招呼",
            False,
            False,
            {"x": 100, "y": 180, "width": 500, "height": 140},
            ["王先生", "今日活跃", "28岁", "5年", "本科", "期望：电子工程师"],
            open_target=_MockUiaNode(be.CT_GROUP),
            native_account_id="acc-1",
        )
        boss = Mock()
        boss.extract_resume_overlay.return_value = None
        boss.extract_recommend_cards.return_value = [mutated_after_scroll]
        boss.read_bound_native_account_id.return_value = "acc-1"
        boss.scroll_recommend_card_into_view.return_value = {"ok": True, "scrolled": True}
        boss.resolve_card_open_target.side_effect = lambda c: c.open_target

        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.boss = boss
        loop.config = SimpleNamespace(poll_interval_s=0.05)
        loop._pre_action_gate = Mock()
        loop._monotonic, loop._sleep = clock.monotonic, clock.sleep
        loop._fresh_batch_cards_mono = -999.0
        loop._last_processed_overlay_sig = ""
        loop._last_processed_overlay = None
        expected_overlay = be.ResumeOverlay(object(), "https://www.zhipin.com/web/frame/c-resume/", {}, candidate_name="王先生")
        loop._wait_for_overlay_ready = Mock(return_value=expected_overlay)

        with patch.object(be, "assert_safe_card_open_target"):
            opened = loop._open_resume_overlay(original_card)

        self.assertIs(opened, expected_overlay)
        boss.dispatch_action_once.assert_called_once_with(mutated_after_scroll.open_target)

    def test_exact_boss_names_preserved_across_greeting_reply_takeovers_and_logs(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"BOSS_HOSTING_DESKTOP_STATE_DIR": tmp, "BOSS_HOSTING_REPLY_STATE_DIR": tmp}
        ):
            root = Path(tmp)
            server = SidecarServer(bearer_token="a" * 64, auto_start_monitor=False)
            server.boss.read_bound_native_account_id = lambda: "boss-acc-1"
            server.boss.read_current_native_account_id = lambda: "boss-acc-1"
            server.platform_client._user = {"id": 101, "username": "hr_demo", "role": "recruiter"}
            server.platform_client._access_token = "tok_synthetic"
            server.platform_client._base_url = "https://platform.example.invalid/platform"

            _, owner, account_key = server._business_record_access()
            self.assertTrue(account_key)
            run_id = "run-beta6-names"
            now_iso = _cn_now().isoformat()

            with contextlib.closing(server._open_ledger()) as db:
                db.execute(
                    """CREATE TABLE IF NOT EXISTS assessments (
                        run_id TEXT, candidate_hash TEXT, candidate_name TEXT, decision TEXT,
                        overall_score INTEGER, electronic_score INTEGER, electronic_evidence TEXT,
                        pros TEXT, cons TEXT, assessed_at TEXT, updated_at TEXT
                    )"""
                )
                for idx, (cand_id, cand_name, dec, reason_code) in enumerate(
                    (
                        ("c-list-skip", "王先生", "skipped", "initial_filter_rejected"),
                        ("c-overlay-skip", "欧阳测试", "skipped", "coworker_communicated_within_4_days"),
                        ("c-review", "张*", "review", "ai_review_borderline"),
                        ("c-sent", "测试甲", "sent", "rule_high_score_direct_greet"),
                    ),
                    start=1,
                ):
                    c_hash = ledger.candidate_hash(run_id, cand_id)
                    ev = json.dumps(
                        {
                            "candidate_id": cand_id,
                            "candidate_name": cand_name,
                            "candidate_alias": cand_name,
                            "job_title": "电子工程师",
                            "decision": dec,
                            "reason_code": reason_code,
                            "duration_seconds": 3.2,
                        },
                        ensure_ascii=False,
                    )
                    db.execute(
                        """INSERT INTO assessments (
                            run_id, candidate_hash, candidate_name, decision, overall_score,
                            electronic_score, electronic_evidence, pros, cons, assessed_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (run_id, c_hash, cand_name, dec, 80, 80, ev, "", reason_code, now_iso, now_iso),
                    )
                    db.execute(
                        "INSERT INTO greeting_record_owners (run_id, record_key, owner) VALUES (?, ?, ?)",
                        (run_id, c_hash, account_key),
                    )
                db.commit()

            server._active_run_id = run_id
            server._session_run_ids.add(run_id)

            g_res = server._rpc_run_greeting_records({"scope": "all"})
            by_name = {it["candidate_name"]: it for it in g_res["items"]}
            self.assertEqual(set(by_name.keys()), {"王先生", "欧阳测试", "张*", "测试甲"})
            for expected_name, item in by_name.items():
                self.assertEqual(item["candidate_display_name"], expected_name)
                self.assertEqual(item["candidate_alias"], expected_name)
                self.assertEqual(item["candidate_name_state"], "source_full")

            recent_ids = [it["id"] for it in g_res["items"][:3]]
            outcome_map = server._rpc_run_recent_outcome_names(
                {"ids": recent_ids, "run_id": run_id, "records_account": account_key}
            )
            for rid in recent_ids:
                matching_item = next(it for it in g_res["items"] if it["id"] == rid)
                self.assertEqual(outcome_map[rid], matching_item["candidate_name"])

            # Verify takeover timestamp formatting & candidate_name preservation
            with contextlib.closing(sqlite3.connect(server.reply_db_path)) as rdb, rdb:
                rdb.execute(
                    """CREATE TABLE IF NOT EXISTS handoffs (
                        conversation TEXT PRIMARY KEY,
                        question TEXT,
                        reason TEXT,
                        source TEXT,
                        created TEXT,
                        updated TEXT,
                        candidate_name TEXT
                    )"""
                )
                rdb.execute(
                    "CREATE TABLE IF NOT EXISTS handoff_owners (conversation TEXT PRIMARY KEY, owner TEXT NOT NULL)"
                )
                rdb.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
                rdb.execute(
                    "INSERT INTO handoffs VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("chat:conv-1", "请问薪资范围？", "salary_negotiation", "电子工程师", "1766041200.5", "1766041200.5", "王先生"),
                )
                rdb.execute("INSERT INTO handoff_owners VALUES (?, ?)", ("chat:conv-1", account_key))
                rdb.commit()

            raw_tk = server._rpc_reply_takeovers_list({"records_account": account_key})
            flat_tk = server._flatten_takeovers(raw_tk)
            self.assertEqual(len(flat_tk), 1)
            self.assertEqual(flat_tk[0]["candidate_name"], "王先生")
            self.assertEqual(flat_tk[0]["candidate_alias"], "王先生")
            self.assertRegex(flat_tk[0]["created_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
            self.assertTrue(flat_tk[0]["created_at_iso"].endswith("+08:00"))

            # Verify running logs, copy_text, and export preserve exact BOSS names
            server.log("info", "greeting", "[主屏] 已跳过：欧阳测试 · 同事4天内已沟通")
            server.log("info", "auto_reply", "[auto_reply] 已发送回复：张* · 电子工程师")
            copied = server._rpc_logs_copy_text({})["text"]
            export_path = root / "export.log"
            server._rpc_logs_export({"output_path": str(export_path)})
            exported = export_path.read_text(encoding="utf-8")
            for text_blob in (copied, exported):
                self.assertIn("欧阳测试", text_blob)
                self.assertIn("张*", text_blob)

    def test_self_check_emits_live_item_progress_and_caches_open_jobs(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"BOSS_HOSTING_DESKTOP_STATE_DIR": tmp, "BOSS_HOSTING_REPLY_STATE_DIR": tmp}
        ):
            server = SidecarServer(bearer_token="a" * 64, auto_start_monitor=False)
            server.platform_client._user = {"id": 101, "username": "hr_demo", "role": "recruiter"}
            server.platform_client._access_token = "tok_synthetic"
            server.platform_client._base_url = "https://platform.example.invalid/platform"
            server.platform_client.get_selector_catalog = Mock(
                return_value={"items": [], "company_count": 1, "job_count": 2}
            )

            server.boss.self_check = Mock(
                return_value={
                    "state": "workbench_ready",
                    "healthy": True,
                    "main_process_count": 1,
                    "document_count": 2,
                    "screenshot_check": {"ok": True},
                    "monitors": [{"device": "DISPLAY1", "is_primary": True}],
                    "blocking_issues": [],
                }
            )
            server.anomaly_monitor.clear_if_resolved = Mock(return_value={"active_alert": None})
            server.boss.fetch_published_jobs = Mock(
                return_value={
                    "ok": True,
                    "code": "ok",
                    "source": "job_management",
                    "sources": ["job_management"],
                    "account_label": "测试招聘账号",
                    "jobs": [
                        {
                            "boss_job_id": "bj-100",
                            "title": "电子工程师",
                            "raw_title": "电子工程师",
                            "city": "深圳",
                            "salary": "12-18K",
                            "status": "active",
                            "status_label": "开放中",
                        },
                        {
                            "boss_job_id": "bj-200",
                            "title": "已下架岗位",
                            "raw_title": "已下架岗位",
                            "status": "closed",
                            "status_label": "已关闭",
                        },
                    ],
                }
            )

            progress_events: list[dict] = []
            orig_emit = server.emit_event

            def capture_emit(method, params):
                if method == "event.self_check_progress":
                    progress_events.append(json.loads(json.dumps(params, ensure_ascii=False)))
                return orig_emit(method, params)

            with patch.object(server, "emit_event", side_effect=capture_emit):
                report = server._rpc_system_self_check({"sync_performance": False, "check_updates": False})

            self.assertTrue(report["ok"])
            self.assertGreaterEqual(len(progress_events), 4)
            # First event has all items pending
            self.assertTrue(all(it["status"] == "pending" for it in progress_events[0]["items"]))
            # Intermediate event observed running status
            self.assertTrue(
                any(it["status"] == "running" for ev in progress_events[1:-1] for it in ev["items"])
            )
            # Final status has all items passed & cached_open_jobs filtered to open jobs only
            final_status = server._rpc_system_self_check_status({})
            self.assertFalse(final_status["running"])
            self.assertTrue(all(it["status"] == "passed" for it in final_status["items"]))
            jobs_item = next(it for it in final_status["items"] if it["id"] == "boss_published_jobs")
            self.assertTrue(jobs_item["will_navigate"])

            cached_res = server._rpc_boss_cached_published_jobs({})
            self.assertEqual(cached_res["total_count"], 1)
            self.assertEqual(cached_res["jobs"][0]["boss_published_title"], "电子工程师")
            self.assertEqual(cached_res["jobs"][0]["boss_job_key"], "boss-id:bj-100")

    def test_restart_with_five_new_greetings_after_three(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"BOSS_HOSTING_DESKTOP_STATE_DIR": tmp, "BOSS_HOSTING_REPLY_STATE_DIR": tmp}
        ):
            srv = SidecarServer(bearer_token="a" * 64, auto_start_monitor=False)
            self.addCleanup(srv.shutdown)
            client = srv.platform_client
            client._user = {"id": 101, "username": "hr_demo", "role": "recruiter"}
            client._access_token = "tok_synthetic"
            client._base_url = "https://platform.example.invalid/platform"
            client.sync_daily_mappings_batch = Mock(return_value={"ok": True})
            srv.boss.read_bound_native_account_id = lambda: "synthetic-account"
            srv.boss.read_current_native_account_id = lambda: "synthetic-account"
            srv._published_jobs = [dict(boss_job_id="mock-1", title="样例岗位", status="active")]
            srv._published_jobs_meta = {"account_label": "测试招聘账号"}
            row = dict(boss_published_title="样例岗位", company_id=1, cloud_job_id=501,
                       auto_reply=True, auto_greet=True, greet_target=3)
            srv._rpc_platform_job_configs_save({"items": [row]})
            account = srv._quota_account()
            key = srv._quota_job(account, "cloud:501", "样例岗位")
            for i in range(3):
                token, _ = srv.greeting_quotas.reserve(account, key, f"synthetic-{i}")
                srv.greeting_quotas.resolve(account, token, "sent")
            row["greet_target"] = 5
            srv._rpc_platform_job_configs_save({"items": [row]})
            saved = srv._save_job_configs_internal(srv._selected_hosting_jobs([row]))
            self.assertEqual(saved["total_greet_target"], 5)
            snap = srv.greeting_quotas.snapshot(account, key)
            self.assertEqual((snap["completed"], snap["target"], snap["remaining"]), (3, 8, 5))

    def test_metrics_by_scope_multi_job_configs_reply_only_hosting_and_no_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"BOSS_HOSTING_DESKTOP_STATE_DIR": tmp, "BOSS_HOSTING_REPLY_STATE_DIR": tmp}
        ):
            server = SidecarServer(bearer_token="a" * 64, auto_start_monitor=False)
            server.boss.read_bound_native_account_id = lambda: "boss-acc-1"
            server.boss.read_current_native_account_id = lambda: "boss-acc-1"
            server.platform_client._user = {"id": 101, "username": "hr_demo", "role": "recruiter"}
            server.platform_client._access_token = "tok_synthetic"
            server.platform_client._base_url = "https://platform.example.invalid/platform"
            server.platform_client.sync_daily_mappings_batch = Mock(return_value={"ok": True})

            _, _, account_key = server._business_record_access()
            server._published_jobs = [
                {
                    "boss_job_id": "bj-100",
                    "title": "电子工程师",
                    "raw_title": "电子工程师",
                    "city": "深圳",
                    "salary": "12-18K",
                    "status": "active",
                    "status_label": "开放中",
                },
                {
                    "boss_job_id": "bj-101",
                    "title": "测试工程师",
                    "raw_title": "测试工程师",
                    "city": "深圳",
                    "salary": "10-15K",
                    "status": "active",
                    "status_label": "开放中",
                },
            ]
            server._published_jobs_meta = {"account_label": "测试招聘账号"}

            # 1) Multi-job save & live quota deduction
            saved = server._rpc_platform_job_configs_save(
                {
                    "items": [
                        {
                            "boss_published_title": "电子工程师",
                            "company_id": 1,
                            "cloud_job_id": 501,
                            "cloud_job_name": "云端电子工程师",
                            "auto_reply": True,
                            "auto_greet": True,
                            "greet_target": 3,
                        },
                        {
                            "boss_published_title": "测试工程师",
                            "company_id": 1,
                            "cloud_job_id": 502,
                            "cloud_job_name": "云端测试工程师",
                            "auto_reply": True,
                            "auto_greet": False,
                            "greet_target": 0,
                        },
                    ]
                }
            )
            self.assertEqual(saved["total_greet_target"], 3)
            self.assertEqual(saved["auto_greet_job_count"], 1)
            self.assertEqual(saved["auto_reply_job_count"], 2)

            q_acc = server._quota_account()
            q_key = server._quota_job(q_acc, "cloud:501", "电子工程师")
            tok, _ = server.greeting_quotas.reserve(q_acc, q_key, "attempt-1")
            server.greeting_quotas.resolve(q_acc, tok, "sent")

            after_deduct = server._rpc_platform_job_configs_get({})
            self.assertEqual(after_deduct["total_greet_target"], 2)
            job_a_cfg = next(x for x in after_deduct["items"] if x["boss_published_title"] == "电子工程师")
            self.assertEqual(job_a_cfg["greet_target"], 2)
            self.assertEqual(job_a_cfg["greet_completed"], 1)

            # 2) Legacy Preferences mapping & closed job are NOT used by auto-reply
            prefs = server._open_reply_preferences()
            prefs.update(
                "测试招聘账号",
                {"key": "title:历史下架岗", "title": "历史下架岗"},
                cloud_company="旧公司",
                cloud_position="旧岗位",
                enabled=True,
                confirmed=True,
            )
            self.assertTrue(server._rpc_reply_mappings_get({})["deprecated"])
            unmapped_res = server.auto_reply_controller._resolve_job_mapping("历史下架岗")
            self.assertFalse(unmapped_res["mapped"])
            resolved_open = server.auto_reply_controller._resolve_job_mapping("测试工程师")
            self.assertTrue(resolved_open["mapped"])
            self.assertEqual(resolved_open["job_id"], 502)
            self.assertTrue(resolved_open["reply_enabled"])

            # Disable auto_reply on 测试工程师 -> should return reply_enabled=False
            server._rpc_platform_job_configs_save(
                {
                    "items": [
                        {
                            "boss_published_title": "电子工程师",
                            "company_id": 1,
                            "cloud_job_id": 501,
                            "cloud_job_name": "云端电子工程师",
                            "auto_reply": True,
                            "auto_greet": False,
                            "greet_target": 0,
                        },
                        {
                            "boss_published_title": "测试工程师",
                            "company_id": 1,
                            "cloud_job_id": 502,
                            "cloud_job_name": "云端测试工程师",
                            "auto_reply": False,
                            "auto_greet": False,
                            "greet_target": 0,
                        },
                    ]
                }
            )
            disabled_map = server.auto_reply_controller._resolve_job_mapping("测试工程师")
            self.assertTrue(disabled_map["mapped"])
            self.assertFalse(disabled_map["reply_enabled"])

            # 3) 3-scope dashboard metrics (session vs today vs total) including replied count
            now_dt = _cn_now()
            yesterday_iso = (now_dt - timedelta(days=1)).isoformat()
            prefs = server._open_reply_preferences()
            prefs.data["sent_replies"] = [
                {
                    "id": "rep-yesterday",
                    "run_id": "old-run",
                    "record_owner": account_key,
                    "sent_at": yesterday_iso,
                    "timestamp": yesterday_iso,
                    "candidate_name": "历史候选人",
                    "job_title": "电子工程师",
                },
                {
                    "id": "rep-session",
                    "run_id": "session-run-1",
                    "record_owner": account_key,
                    "sent_at": now_dt.isoformat(),
                    "timestamp": now_dt.isoformat(),
                    "candidate_name": "今日候选人",
                    "job_title": "电子工程师",
                },
            ]
            prefs._save(prefs.data)
            server._session_run_ids.add("session-run-1")

            status_idle = server._rpc_run_status({})
            scopes = status_idle["metrics_by_scope"]
            self.assertEqual(scopes["session"]["replied"], 1)
            self.assertEqual(scopes["today"]["replied"], 1)
            self.assertEqual(scopes["total"]["replied"], 2)

            # 4) Reply-only hosting start, pause, resume & stop without starting greeting loop
            def fake_start_standalone():
                server.auto_reply_controller._standalone_state = "running"
                return server.auto_reply_controller.status()

            def fake_pause_standalone():
                server.auto_reply_controller._standalone_state = "paused"
                return server.auto_reply_controller.status()

            def fake_stop_standalone(**_kw):
                server.auto_reply_controller._standalone_state = "idle"
                return server.auto_reply_controller.status()

            with (
                patch.object(server.auto_reply_controller, "start_standalone", side_effect=fake_start_standalone) as start_reply_mock,
                patch.object(server.auto_reply_controller, "pause_standalone", side_effect=fake_pause_standalone) as pause_reply_mock,
                patch.object(server.auto_reply_controller, "stop_standalone", side_effect=fake_stop_standalone) as stop_reply_mock,
                patch.object(server.anomaly_monitor, "check_before_resume", return_value={"can_resume": True, "alert": None}),
            ):
                started = server._rpc_run_start(
                    {
                        "job_configs": [
                            {
                                "boss_published_title": "电子工程师",
                                "company_id": 1,
                                "cloud_job_id": 501,
                                "cloud_job_name": "云端电子工程师",
                                "auto_reply": True,
                                "auto_greet": False,
                                "greet_target": 0,
                            }
                        ]
                    }
                )
                self.assertEqual(started["state"], "running")
                self.assertEqual(started["hosting_mode"], "reply_only")
                self.assertEqual(started["detail"], "reply_only_hosting_started")
                self.assertFalse(started["reply_processing"])
                server.auto_reply_controller._emit_queue_event(pending_count=1, candidate_label="测试")
                self.assertTrue(server._idle_run_status()["reply_processing"])
                server.auto_reply_controller._emit_queue_event()
                self.assertFalse(server._idle_run_status()["reply_processing"])
                start_reply_mock.assert_called_once()
                self.assertIsNone(server._active_run_id)

                paused = server._rpc_run_pause({})
                self.assertEqual(paused["state"], "paused")
                pause_reply_mock.assert_called_once()

                resumed = server._rpc_run_resume({})
                self.assertEqual(resumed["state"], "running")

                stopped = server._rpc_run_stop({})
                self.assertEqual(stopped["state"], "idle")
                stop_reply_mock.assert_called_once()

            # 5) Multi-job auto_greet rotation includes only auto_greet=True jobs
            server._rpc_platform_job_configs_save(
                {
                    "items": [
                        {
                            "boss_published_title": "电子工程师",
                            "company_id": 1,
                            "cloud_job_id": 501,
                            "cloud_job_name": "云端电子工程师",
                            "auto_reply": True,
                            "auto_greet": True,
                            "greet_target": 2,
                        },
                        {
                            "boss_published_title": "测试工程师",
                            "company_id": 1,
                            "cloud_job_id": 502,
                            "cloud_job_name": "云端测试工程师",
                            "auto_reply": True,
                            "auto_greet": False,
                            "greet_target": 0,
                        },
                    ]
                }
            )
            fake_profile = Path(tmp) / "wordbook-501.md"
            fake_profile.write_text("# 电子工程师\n", encoding="utf-8")
            rot = server._quota_rotation_jobs(
                q_acc,
                {"project_id": "cloud:501", "profile": str(fake_profile)},
                "电子工程师",
            )
            self.assertEqual([entry[2]["boss_published_title"] for entry in rot], ["电子工程师"])


import contextlib  # noqa: E402


if __name__ == "__main__":
    unittest.main()
