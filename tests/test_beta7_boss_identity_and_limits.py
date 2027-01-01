"""Regression fixtures with synthetic BOSS rows, dialogs, job cards and notices."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import anomaly_monitor as am
import electron_auto_reply as ear
import electron_greeting_loop as egl
from hosting_sidecar.server import SidecarServer
from test_beta5_coworker_display_reply_force import _MockUiaNode as Node, _MockWalker as Walker
from test_beta5_coworker_display_reply_force import _FakePlatformForReply, _make_test_provider
from test_beta6_codex_15_findings import _build_live_chat_adapter, cloud_mod


def text_node(label, *, x=0, y=0):
    return Node(be.CT_TEXT, name=label, bounds={"x": x, "y": y, "width": 80, "height": 18})


class PublishedJobsTests(unittest.TestCase):
    def test_duplicate_refresh_labels_with_same_published_id_produce_two_rows(self):
        def job(job_id, title):
            return {"boss_job_id": job_id, "title": title, "status": "active"}

        rows = be.merge_boss_published_jobs(
            [job("demoA", "合成操作岗"), job("demoB", "合成维护岗")],
            [job("demoA", "合成操作岗（长期）"), job("demoB", "合成维护岗（早班）")],
        )
        self.assertEqual([r["title"] for r in rows], ["合成操作岗", "合成维护岗"])

    def test_duplicate_id_across_groups_and_dropdown_preserves_distinct_same_name_jobs(self):
        def card(job_id, title):
            return Node(be.CT_GROUP, class_name="job-item-container", children=[
                Node(be.CT_HYPERLINK, name=title, value=f"https://www.zhipin.com/job_detail/{job_id}.html"),
                text_node("开放中"), text_node("示例甲公司"), text_node("示例市"),
            ])

        def option(job_id, title):
            return Node(be.CT_LIST_ITEM, name=title, class_name="ui-select-item", automation_id=f"jobId-{job_id}")

        title = "合成设备维护岗位"
        walker = Walker()
        doc = walker.link(Node(be.CT_DOCUMENT, children=[
            Node(be.CT_LIST, children=[card("demoA", title), card("demoB", title)]),
            Node(be.CT_LIST, children=[card("demoA", title + "（招聘中）"), card("demoB", title)]),
        ]))
        cards = be.extract_published_jobs_from_document(doc, walker=walker, doc_url="/job/list")
        options = walker.link(Node(be.CT_DOCUMENT, children=[
            option("demoA", title), option("demoB", title), option("demoA", title),
            Node(be.CT_LIST_ITEM, name=title, class_name="ui-select-item"),
        ]))
        dropdown = [job for job, _ in be._extract_data_recruit_dropdown_elements(options, walker=walker)]
        rows = be.merge_boss_published_jobs(cards + cards, dropdown + dropdown)
        self.assertEqual(len(cards), 2)
        self.assertEqual([(r["key"], r["title"]) for r in rows], [("boss-id:demoA", title), ("boss-id:demoB", title)])
        self.assertEqual(be.merge_boss_published_jobs(rows, rows), rows)

    def test_saved_alias_syncs_once_and_duplicate_names_are_not_sent_to_title_only_api(self):
        platform = Mock(is_authenticated=True, offline_mode=False, is_guest=False)
        platform.daily_mappings_list.return_value = [
            {"boss_published_title": "合成设备维护...", "company_id": 11, "job_id": 21, "boss_account_label": "合成账号"},
            {"boss_published_title": "合成同名岗", "company_id": 12, "job_id": 22, "boss_account_label": "合成账号"},
        ]
        service = SidecarServer.__new__(SidecarServer)
        service.platform_client = platform
        rows = be.merge_boss_published_jobs([
            {"title": "合成设备维护...", "boss_job_id": "demoA", "viewed_me_count": 4},
            {"title": "合成同名岗", "boss_job_id": "demoB"},
            {"title": "合成同名岗", "boss_job_id": "demoC"},
        ], [{"title": "合成设备维护技术岗", "boss_job_id": "demoA"}])
        service._sync_mapped_job_metrics_batch(rows, account_label="合成账号")
        partial = platform.sync_daily_mappings_batch.call_args.args[0]
        self.assertEqual([(r["job_id"], r["viewed_me_count"]) for r in partial], [(21, 4)])
        self.assertNotIn("chatted_count", partial[0])
        self.assertNotIn("interested_count", partial[0])
        platform.sync_daily_mappings_batch.reset_mock()
        for row in rows:
            row.update(viewed_me_count=row.get("viewed_me_count") or 1, chatted_count=1, interested_count=0)
        service._sync_mapped_job_metrics_batch(rows, account_label="合成账号")
        records = platform.sync_daily_mappings_batch.call_args.args[0]
        self.assertEqual([(r["boss_published_title"], r["job_id"], r["viewed_me_count"]) for r in records],
                         [("合成设备维护...", 21, 4)])


class CoworkerHistoryTests(unittest.TestCase):
    def test_late_first_record_requires_same_candidate_and_explicit_evidence(self):
        def panel(entries, identity="sample-A"):
            return be.ResumeOverlay(None, "合成浮层", {}, native_geek_id=identity,
                                    coworker_tab=Node(be.CT_TAB_ITEM, name="同事沟通进度"),
                                    coworker_records_raw=entries, coworker_texts=[], sidebar_texts=[])
        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.rules, loop.job_cfg, loop._coworker_reader = {}, {}, None
        loop._clock = lambda: datetime(2026, 12, 12, 3, tzinfo=timezone.utc)
        loop._monotonic = lambda: 0.
        loop._interruptible_sleep, loop._pre_action_gate = Mock(), Mock()
        loop.config = SimpleNamespace(strict_coworker_require_tab=False)
        loop.boss = Mock()
        old = [["向Ta发起沟通", "2026-12-01 09:02"]]
        empty = panel([])
        empty.coworker_texts = ["暂无同事沟通记录"]
        for fresh, expected in ((panel(old), "continue"), (panel(old, "sample-B"), "review"),
                                (panel([["向Ta发起沟通", "2026-12-11 08:00"]]), "skip"),
                                (empty, "review"), (None, "review")):
            loop.boss.extract_resume_overlay.return_value = fresh
            result = loop._evaluate_coworker(panel([["向Ta发起沟通"]]))
            self.assertEqual(result["action"], expected, result)
        loop.boss.dispatch_action.assert_not_called()

    def test_first_record_only_judges_without_clicking_more_or_requiring_full_scroll(self):
        now = datetime(2026, 12, 12, 3, tzinfo=timezone.utc)
        old, older, boundary = "2026-12-02 09:26", "2026-12-01 10:30", "2026-12-05 11:00"
        more = Node(be.CT_BUTTON, name="查看更多")
        tab = Node(be.CT_TAB_ITEM, name="同事沟通进度")

        def overlay(stamps, *, name="样例甲", control=None, scrollable=False):
            return be.ResumeOverlay(
                None, "合成浮层", {}, resume_anchor_id=f"fixture:{name}",
                candidate_name=name, coworker_tab=tab, coworker_more_control=control,
                coworker_texts=["查看更多"] if control else [], sidebar_texts=[],
                coworker_records_raw=[["向Ta发起沟通", stamp] for stamp in stamps],
                coworker_list_scrollable=scrollable, coworker_offscreen_records=scrollable,
            )

        for cur_ov, expected in (
            (overlay([old, older], control=more, scrollable=True), "continue"),
            (overlay([boundary, older], control=more, scrollable=True), "skip"),
            (overlay([old], control=more, scrollable=True), "continue"),
        ):
            with self.subTest(expected=expected, stamps=cur_ov.coworker_records_raw):
                loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
                clock = [0.0]
                loop.rules = {}
                loop.job_cfg = {"coworker_days": 7}
                loop._clock = lambda: now
                loop._monotonic = lambda: clock[0]
                loop._interruptible_sleep = lambda delay: clock.__setitem__(0, clock[0] + delay)
                loop._coworker_reader = None
                loop._pre_action_gate = Mock()
                loop.config = SimpleNamespace(strict_coworker_require_tab=True)
                loop.boss = SimpleNamespace(
                    dispatch_action=Mock(), detect_state=Mock(), extract_resume_overlay=lambda: cur_ov,
                )
                res = loop._evaluate_coworker(cur_ov)
                self.assertEqual(res["action"], expected)
                loop.boss.dispatch_action.assert_not_called()
                if expected == "continue":
                    self.assertIn("2026-12-02 09:26（10 天前，超过 7 天放行）", res["pass_note"])
                    reason = egl.format_decision_reason_zh(
                        f"overlay_button_flipped_to:继续沟通|coworker_pass={res['pass_note']}", "sent",
                    )
                    self.assertIn("已确认打招呼成功", reason)
                    self.assertIn(res["pass_note"], reason)
        complete = egl.parse_coworker_observation_from_overlay(overlay([old], control=more, scrollable=True), now_utc=now)
        self.assertTrue(complete["records_complete"])
        self.assertEqual(len(complete["records"]), 1)


class ChatLayoutTests(unittest.TestCase):
    def test_three_field_rows_keep_preview_out_of_job_mapping(self):
        def row(y, header, preview, labels=()):
            return Node(be.CT_LIST_ITEM, bounds={"x": 60, "y": y, "width": 300, "height": 60},
                        children=[text_node("21:06", x=316, y=y),
                                  text_node(header, x=140, y=y),
                                  text_node(preview, x=140, y=y+30),
                                  *(Node(be.CT_GROUP, class_name="job-name", name=j) for j in labels)])

        doc = Node(be.CT_DOCUMENT, children=[
            row(100, "样例甲 装配检验员", "设备维护"),
            row(180, "样例乙 设备维护", "装配检验员"),
            row(260, "样例丙", "装配检验员"),
            row(340, "样例丁", "设备维护", ["岗甲", "岗乙"]),
            row(420, "样例戊", "设备维护", ["岗丙"]),
        ])
        chip_row = row(500, "样例己", "设备维护")
        chip_row._children.append(Node(be.CT_GROUP, name="包装检验", bounds={"x": 223, "y": 500, "width": 68, "height": 16}))
        doc._children.append(chip_row)
        walker = Walker()
        walker.link(doc)
        rows = be.extract_chat_conversations(doc, walker=walker)
        self.assertEqual([(r["candidate_name"], r["job_title"]) for r in rows], [
            ("样例甲", "装配检验员"), ("样例乙", "设备维护"), ("样例丙", "装配检验员"),
            ("样例丁", ""), ("样例戊", "岗丙"), ("样例己", "包装检验"),
        ])
        self.assertTrue(rows[3]["title_conflict"])
        self.assertFalse(rows[3].get("identity_ambiguous"))
        self.assertEqual(rows[0]["chat_diagnostics"]["token_count"], 3)

    def test_combined_header_enters_exact_row_mapping(self):
        adapter, _, _, job_node, row = _build_live_chat_adapter(
            active_candidate="样例甲", active_job="装配检验员", initial_question="请问在哪里上班？",
        )
        job_node.CurrentName = ""
        row._children = [
            text_node("21:06", x=316, y=168),
            text_node("样例甲 装配检验员", x=140, y=168),
            text_node("请问在哪里上班？", x=140, y=206),
            Node(be.CT_TEXT, class_name="unread-dot"),
        ]
        adapter._resolve_walker().link(adapter._find_chat_document().element)
        adapter.ensure_chat_page = lambda: {"ok": True, "previous_module": "chat"}
        adapter.read_unread_chat_badge = lambda **_kw: 0
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            platform = _FakePlatformForReply()
            platform.candidate_name_scope = lambda: "synthetic-platform-owner"
            controller = ear.ElectronAutoReplyController(
                boss_adapter=adapter, anomaly_monitor=am.AnomalyMonitor(boss_adapter=adapter),
                platform_client=platform, config_provider=_make_test_provider(root),
                reply_db_path=root / "reply.sqlite3", reply_prefs_root=root,
            )
            result = controller.process_unread_round()
            self.assertEqual(result["replied_count"], 1, result)
            self.assertEqual({q["job_id"] for q in platform.kb_queries}, {223})
            self.assertFalse(controller._resolve_job_mapping("装配检…")["mapped"])

    def test_poll_and_force_bind_row_job_and_reject_an_unmapped_current_dialog(self):
        for preview in ("我刚看到这个岗位", "现在还在招聘吗？"):
            with self.subTest(preview=preview), tempfile.TemporaryDirectory() as tmp:
                adapter, state, _, job_node, row = _build_live_chat_adapter(
                    active_candidate="样例甲", active_job="装配检验员", initial_question=preview,
                )
                walker = adapter._resolve_walker()
                doc = adapter._find_chat_document().element
                job_node.CurrentName = ""
                row._children = [
                    text_node(preview, x=140, y=206), text_node("21:06", x=316, y=166),
                    text_node("样例甲", x=140, y=166), text_node("装配检验员", x=218, y=166),
                ]
                row.CurrentClassName += " unread"
                row._children.append(Node(be.CT_TEXT, class_name="unread-dot"))
                walker.link(doc)
                adapter.ensure_chat_page = lambda: {"ok": True, "previous_module": "chat"}
                adapter.read_unread_chat_badge = lambda **_kw: 0
                platform = _FakePlatformForReply()
                # The desktop adapter only journals submissions for an authenticated owner.
                platform.candidate_name_scope = lambda: "synthetic-platform-owner"
                logs = []
                root = Path(tmp)
                controller = ear.ElectronAutoReplyController(
                    boss_adapter=adapter, anomaly_monitor=am.AnomalyMonitor(boss_adapter=adapter),
                    platform_client=platform, config_provider=_make_test_provider(root),
                    reply_db_path=root / "reply.sqlite3", reply_prefs_root=root,
                    on_log=lambda _level, message: logs.append(message),
                )
                controller.boss_job_recruiting_status = lambda title: title == "装配检验员"
                if preview == "现在还在招聘吗？":
                    controller.boss_job_recruiting_status = lambda _title: None
                    before = state["submit_clicks"]
                    rejected = controller.force_reply_current_dialog(preview_only=True)
                    self.assertEqual((rejected["action"], rejected["reason"]), ("skipped", "reply_policy_blocked"))
                    self.assertEqual(state["submit_clicks"], before)
                    controller.boss_job_recruiting_status = lambda title: title == "装配检验员"
                self.assertEqual(adapter.scan_chat_conversations()[0]["candidate_name"], "样例甲")
                logs.clear()
                with patch.object(cloud_mod.Cloud, "generate", autospec=True, side_effect=cloud_mod.Cloud.generate) as generate:
                    forced = controller.force_reply_current_dialog(preview_only=True)
                request = generate.call_args.args[1]
                self.assertEqual(request["platform_job_id"], 223)
                self.assertEqual(request["snapshot"]["platform_job_id"], request["platform_job_id"])
                self.assertEqual(request["snapshot"]["platform_company_id"], request["platform_company_id"])
                self.assertEqual(request["snapshot"]["job_title"], "装配检验员")
                diagnostics = [
                    json.loads(message.split(" ", 1)[1])
                    for message in logs if message.startswith("reply_job_diagnostic ")
                ]
                dialog_read, mapping, request_log, generated = diagnostics
                self.assertTrue(all(d["app_version"] == ear.updater.APP_VERSION for d in diagnostics))
                self.assertEqual(dialog_read["stage"], "force_dialog_read")
                self.assertEqual(dialog_read["parser"]["title_source"], "selected_row")
                self.assertEqual(mapping["match_count"], 1)
                self.assertTrue(mapping["has_job_id"])
                self.assertTrue(request_log["scope_matches_snapshot"])
                self.assertTrue(request_log["snapshot_has_job_id"])
                self.assertFalse(request_log["allow_active_fallback"])
                self.assertEqual(generated["outcome"], "reply")
                self.assertEqual(len({d["trace_id"] for d in diagnostics}), 1)
                self.assertNotIn("装配检验员", str(diagnostics))
                self.assertEqual(dialog_read["parser"]["header_name"], "样例甲")
                self.assertNotIn(preview, str(diagnostics))
                self.assertTrue(forced["ok"], forced)
                self.assertEqual(state["submit_clicks"], 0)
                result = controller.process_unread_round()
                self.assertEqual(result["replied_count"], 1, result)
                if preview == "现在还在招聘吗？":
                    self.assertEqual(platform.kb_queries, [])
                    self.assertIn("还在招", adapter.read_current_chat_dialog()["messages"][-1]["text"])
                else:
                    self.assertEqual({q["job_id"] for q in platform.kb_queries}, {223})
                row._children[3].CurrentName = "装配检验员主管"
                count = len(platform.kb_queries)
                before = state["submit_clicks"]
                rejected = controller.force_reply_current_dialog(preview_only=True)
                self.assertEqual((rejected["action"], rejected["reason"]), ("skipped", "job_closed"))
                self.assertEqual(state["submit_clicks"], before)
                self.assertEqual(len(platform.kb_queries), count)

    def test_selected_row_without_title_hands_off_and_records_parser_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter, state, _, job_node, row = _build_live_chat_adapter(
                active_candidate="样例乙", active_job="装配检验员", initial_question="请问在哪里上班？",
            )
            doc = adapter._find_chat_document().element
            job_node.CurrentName = ""
            row._children = [
                text_node("样例乙", x=140, y=166), text_node("21:06", x=316, y=166),
                text_node("请问在哪里上班？", x=140, y=206),
                Node(be.CT_TEXT, class_name="unread-dot"),
            ]
            adapter._resolve_walker().link(doc)
            adapter.ensure_chat_page = lambda: {"ok": True, "previous_module": "chat"}
            adapter.read_unread_chat_badge = lambda **_kw: 0
            platform = _FakePlatformForReply()
            root = Path(tmp)
            logs = []
            controller = ear.ElectronAutoReplyController(
                boss_adapter=adapter, anomaly_monitor=am.AnomalyMonitor(boss_adapter=adapter),
                platform_client=platform, config_provider=_make_test_provider(root),
                reply_db_path=root / "reply.sqlite3", reply_prefs_root=root,
                on_log=lambda _level, message: logs.append(message),
            )
            result = controller.process_unread_round()
            self.assertEqual([(r["action"], r["reason"]) for r in result["outcomes"]], [("skipped", "missing_job_title")])
            self.assertTrue(result["outcomes"][0]["technical_skip"])
            self.assertEqual(platform.kb_queries, [])
            self.assertEqual(state["submit_clicks"], 0)
            diagnostics = [
                json.loads(message.split(" ", 1)[1])
                for message in logs if message.startswith("reply_job_diagnostic ")
            ]
            row_log, selected, handoff = diagnostics
            self.assertTrue(row_log["parser"]["title_looks_like_preview"])
            self.assertEqual(selected["stage"], "selected_dialog_read")
            self.assertEqual(selected["reason"], "missing_job_identity")
            self.assertEqual(selected["parser"]["title_source"], "none")
            self.assertEqual(handoff["stage"], "job_handoff")
            self.assertEqual(len({d["trace_id"] for d in diagnostics}), 1)

    def test_ambiguous_mapping_reports_counts_and_blocks_force_reply(self):
        with tempfile.TemporaryDirectory() as tmp:
            title = "装配检验员"
            adapter, state, _, _, _ = _build_live_chat_adapter(active_candidate="样例丙", active_job=title)
            platform = _FakePlatformForReply()
            platform.daily_mappings_list = lambda: [
                {"boss_published_title": title, "job_id": 224},
                {"boss_published_title": title, "job_id": 225},
                {"boss_published_title": title, "job_id": None},
            ]
            root = Path(tmp)
            logs = []
            controller = ear.ElectronAutoReplyController(
                boss_adapter=adapter, anomaly_monitor=am.AnomalyMonitor(boss_adapter=adapter),
                platform_client=platform, config_provider=_make_test_provider(root),
                reply_db_path=root / "reply.sqlite3", reply_prefs_root=root,
                on_log=lambda _level, message: logs.append(message),
            )
            result = controller.force_reply_current_dialog()
            self.assertEqual((result["action"], result["reason"]), ("skipped", "ambiguous_job_title"))
            self.assertFalse(result["ok"])
            self.assertEqual(platform.kb_queries, [])
            self.assertEqual(state["submit_clicks"], 0)
            dialog_log, mapping = [
                json.loads(message.split(" ", 1)[1])
                for message in logs if message.startswith("reply_job_diagnostic ")
            ]
            self.assertEqual(dialog_log["trace_id"], mapping["trace_id"])
            self.assertEqual(mapping["reason"], "ambiguous_mapping")
            self.assertGreaterEqual(mapping["match_count"], 2)
            self.assertEqual(mapping["match_count"], mapping["exact_count"])
            self.assertEqual(mapping["candidates"]["matching_without_job_id"], 1)
            self.assertFalse(mapping["has_job_id"])


class RateNoticeTests(unittest.TestCase):
    def test_visible_platform_notice_only_and_never_copy_the_rest_of_the_prompt(self):
        collector = am.BossElectronSignalCollector(Mock())
        walker = Walker()
        phrase = "限制沟通"
        notice = Node(be.CT_GROUP, class_name="ui-toast", is_offscreen=True, children=[text_node(phrase)])
        content = Node(be.CT_LIST_ITEM, children=[Node(be.CT_GROUP, class_name="ui-toast", children=[text_node(phrase)])])
        doc = walker.link(Node(be.CT_DOCUMENT, children=[content, notice, text_node(phrase)]))
        self.assertEqual(collector._sample_platform_notices(doc, walker), [])
        self.assertIsNone(am.detect_anomaly_from_snapshot(am.BossSignalSnapshot(webview_texts=[phrase])))
        notice.CurrentIsOffscreen = False
        notice._children[0].CurrentName = "今日沟通次数已达上限，请重新核对样例甲的信息"
        snap = am.BossSignalSnapshot(platform_notice_texts=collector._sample_platform_notices(doc, walker))
        alert = am.detect_anomaly_from_snapshot(snap)
        self.assertEqual(alert.code, am.AnomalyCode.RATE_LIMITED)
        self.assertEqual(alert.matched_signal, "今日沟通次数已达上限")
        self.assertNotIn("样例甲", alert.detail)

    def test_paused_and_restarted_host_discards_inflight_results_and_duplicates(self):
        active = [True]
        notify = Mock()
        freeze = Mock()
        collector = Mock()
        monitor = am.AnomalyMonitor(collector=collector, is_hosting_active=lambda: active[0], on_alert=notify, on_freeze=freeze)
        rate = am.BossSignalSnapshot(platform_notice_texts=["操作过于频繁，请稍后再试"])

        def pause_during_collection(**_kwargs):
            with monitor.hosting_transition():
                active[0] = False
            return rate

        collector.collect.side_effect = pause_during_collection
        self.assertFalse(monitor.inspect_once().anomaly_detected)
        self.assertIsNone(monitor.active_alert)
        collector.collect.side_effect = None
        collector.collect.return_value = rate
        self.assertFalse(monitor.inspect_once().anomaly_detected)
        self.assertFalse(monitor.check_before_resume()["can_resume"])
        notify.assert_not_called()
        freeze.assert_not_called()

        def restart_during_collection(**_kwargs):
            with monitor.hosting_transition():
                active[0] = True
            return rate

        active[0] = True
        collector.collect.side_effect = restart_during_collection
        self.assertFalse(monitor.inspect_once().anomaly_detected)
        collector.collect.side_effect = None
        self.assertTrue(monitor.inspect_once().emitted)
        self.assertTrue(monitor.inspect_once().deduplicated)
        notify.assert_called_once()
        freeze.assert_called_once()
