import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.test_boss_scraper_and_performance import _Node, _TreeWalker, be
import anomaly_monitor as am
import electron_greeting_loop as egl
import job_paging
from hosting_sidecar.server import SidecarServer


def text(name, **kwargs):
    return _Node(be.CT_TEXT, name=name, **kwargs)


def card(*fields):
    root = _Node(be.CT_GROUP, cls="job-item-container", children=[*fields, text("开放中")])
    _, tokens, candidates = be._is_job_card_candidate(root, walker=_TreeWalker(root))
    return be.parse_boss_published_job_card(tokens, title_candidates=candidates)


def result(*titles, account="a"):
    return dict(ok=True, source="job_management", source_counts={}, boss_account_id=account,
                jobs=[dict(title=t, status="active") for t in titles])


class JobTests(unittest.TestCase):
    def test_title_link_and_company_link(self):
        job = card(_Node(be.CT_HYPERLINK, name="装配工 25元", children=[text("装配"), text("工"), text("25元")]),
                   text("宁波"))
        self.assertEqual(job["title"], "装配工 25元")
        job = card(text("全职"), text("普工"), _Node(be.CT_HYPERLINK, name="浙江示例"), text("宁波"))
        self.assertEqual(job["title"], "普工")
        self.assertIsNone(card(text("全职"), text("XX测试有限公司"), text("宁波"), text("6-7K")))

    def test_title_class_and_help_text(self):
        title = text("短期临时工…", cls="job-name")
        title.CurrentHelpText = "短期临时工年底结清"
        self.assertEqual(card(text("浙江示例"), title)["title"], "短期临时工年底结清")
        self.assertEqual(card(text("浙江示例", bounds=dict(y=60, width=100, height=20)),
                              text("短期工", bounds=dict(y=10, width=80, height=20)))["title"], "短期工")

    def test_complete_only_matching_id(self):
        item = dict(title="短期临时工年底…", boss_job_id="a")
        full = dict(title="短期临时工年底结清", boss_job_id="a")
        other = dict(full, boss_job_id="b")
        self.assertEqual(be._verified_title_completions([item], [full, other]), [full])
        self.assertFalse(be._verified_title_completions([item], [other]))
        self.assertFalse(be._verified_title_completions([item], [full, dict(full, title="不同岗位")]))

    @patch("job_paging.time.sleep")
    def test_more_is_not_better_and_equal_counts_can_disagree(self, _):
        fetch = Mock(side_effect=[result("其他", "装配", "全职"), result("普工", "装配"),
                                  result("装配", "电工"), result("电工", "装配")])
        self.assertEqual(job_paging.fetch_with_retries(fetch, confirm=True), result("电工", "装配"))
        self.assertEqual(fetch.call_count, 4)

    @patch("job_paging.time.sleep")
    def test_snapshot_events_only_advance_on_valid_reads(self, _):
        fetch = Mock(side_effect=[dict(result("岗位"), paging={"complete": False}),
                                  TimeoutError(), result("岗位"), result("岗位")])
        events = []
        actual = job_paging.fetch_with_retries(fetch, confirm=True, on_retry=lambda n: events.append(("retry", n)),
                                               on_snapshot=lambda ok, ms: events.append(("snapshot", ok)))
        self.assertTrue(actual["ok"])
        self.assertEqual(events, [("snapshot", False), ("retry", 1), ("snapshot", True)])

    @patch("job_paging.time.sleep")
    def test_incomplete_or_wrong_account(self, _):
        for bad in (dict(result("岗位"), paging={"complete": False}), result("..."),
                    dict(result("岗位"), source="recommend_header")):
            self.assertFalse(job_paging.fetch_with_retries(lambda: bad, confirm=True)["ok"])
        fetch = Mock(side_effect=[result("岗位"), result("岗位", account="b")])
        self.assertEqual(job_paging.fetch_with_retries(fetch, confirm=True)["code"], "boss_account_changed")


class RotationTests(unittest.TestCase):
    def setUp(self):
        self.srv = srv = SidecarServer.__new__(SidecarServer)
        srv._lock = threading.RLock()
        srv.log = Mock()
        srv._published_jobs_date = None
        srv._published_jobs_meta = {"account_label": "测试账号"}
        self.rows = [dict(boss_published_title=title, job_id=i, cloud_job_id=i, boss_account_label="测试账号",
                          auto_greet=True, auto_reply=True, greet_target=5, boss_job_key=f"boss:{i}")
                     for i, title in enumerate(("装配普工", "望春操作普工", "短期临时工年底结清"), 1)]
        srv._published_jobs = [dict(title=r["boss_published_title"], key=r["boss_job_key"], status="active")
                               for r in self.rows[:2]]
        srv._build_job_configs_snapshot = Mock(return_value={"items": self.rows})
        srv.platform_client = Mock(user={"display_name": "测试账号"})
        srv.platform_client.saved_job_lists.return_value = []
        srv._quota_job = lambda account, ref, title, card=None: title
        srv._quota_mapping = lambda ref, title, card=None: next(r for r in self.rows if r["boss_published_title"] == title)
        srv.greeting_quotas = Mock()
        srv.greeting_quotas.snapshot.return_value = {"remaining": 5}
        srv._load_quota_profile = Mock(return_value="profile")
        self.start = dict(project_id="cloud:1", profile="profile")

    def test_schedule_ignores_display_label_changes(self):
        self.srv._published_jobs_meta = {"account_label": "当前BOSS账号"}
        self.assertEqual(self.srv._selected_hosting_jobs(), self.rows[:2])
        self.srv._published_jobs_meta = {"account_label": "另一个账号"}
        self.assertEqual(self.srv._selected_hosting_jobs(), self.rows[:2])

    def test_account_changed_before_start(self):
        from hosting_sidecar import protocol
        self.srv._published_jobs_meta["boss_account_id"] = "original"
        self.srv._native_record_account = lambda: "changed"
        with self.assertRaises(protocol.ProtocolError):
            self.srv._selected_hosting_jobs(self.rows)

    def test_finished_rotation_keeps_stop_button_connected_to_reply_worker(self):
        srv = self.srv
        srv._stopping_run_ids = set()
        srv._terminating = threading.Event()
        srv._active_run_id = "rotation"
        srv._loop_thread = threading.current_thread()
        srv._reply_only_hosting_active = False
        srv._open_ledger = Mock(return_value=Mock())
        srv._run_summary = Mock(return_value={"state": "stopped"})
        srv._idle_run_status = Mock(return_value={"state": "running", "hosting_mode": "reply_only"})
        srv.emit_event = Mock()
        srv._prune_resume_cache_once_today = Mock()
        srv.anomaly_monitor = am.AnomalyMonitor(collector=Mock())
        srv.platform_client = SimpleNamespace(is_authenticated=False)
        srv.followup_controller = Mock()
        srv.followup_controller.get_config.return_value = {}
        srv.followup_controller.is_running.return_value = False
        ctrl = srv.auto_reply_controller = Mock()
        ctrl.is_standalone_active_or_stopping.return_value = False
        ctrl.start_standalone.return_value = {"standalone_state": "running"}
        loop = SimpleNamespace(config=SimpleNamespace(auto_reply_enabled=True),
                               _stop_event=threading.Event(), _pause_event=threading.Event(),
                               run=lambda: dict(state="completed", stop_reason="job_quotas_finished",
                                                stats={"sent": 33}))
        with patch("run_safety.request_stop"), patch("hosting_sidecar.server.ledger.run_row", return_value={"target": 91}):
            srv._run_loop_worker("rotation", loop)
        ctrl.start_standalone.assert_called_once()
        self.assertTrue(srv._reply_only_hosting_active)
        self.assertEqual(srv.emit_event.call_args.args[1]["hosting_mode"], "reply_only")
        srv._control_run({}, "stop")
        ctrl.stop_standalone.assert_called_once()
        self.assertFalse(srv._reply_only_hosting_active)

    def test_old_daily_mapping_does_not_extend_rotation(self):
        jobs = self.srv._quota_rotation_jobs("a", self.start, "装配普工")
        self.assertEqual([j[0] for j in jobs], ["装配普工", "望春操作普工"])
        self.srv._load_quota_profile.assert_called_once_with(self.rows[1])
        self.srv._published_jobs = []
        self.assertEqual(self.srv._selected_hosting_jobs(), [])

    def test_unchecked_foreign_and_manual_rows(self):
        self.rows[1]["auto_greet"] = False
        self.rows[2]["boss_job_key"] = "manual:3"
        selected = self.srv._selected_hosting_jobs(self.rows)
        jobs = self.srv._quota_rotation_jobs("a", self.start, "装配普工", selected=selected)
        self.assertEqual([j[0] for j in jobs], ["装配普工", "短期临时工年底结清"])
        self.assertTrue(self.srv._selected_hosting_jobs([dict(self.rows[0], boss_account_label="其他账号")]))
        self.srv._published_jobs_meta["boss_account_id"] = "current"
        self.srv._native_record_account = lambda: "current"
        self.assertFalse(self.srv._selected_hosting_jobs([dict(self.rows[0], boss_account_id="other")]))
        self.assertFalse(self.srv._selected_hosting_jobs([dict(self.rows[0], boss_job_id="other")]))
        renamed = dict(self.rows[0], boss_published_title="已手动改名")
        self.assertEqual(self.srv._selected_hosting_jobs([renamed]), [self.rows[0]])
        self.srv._published_jobs = []
        self.assertEqual(self.srv._selected_hosting_jobs(self.rows), [self.rows[2]])


class CapTests(unittest.TestCase):
    def setUp(self):
        self.close = _Node(be.CT_BUTTON, name="暂不购买", children=[text("暂不购买")])
        self.popup = _Node(be.CT_GROUP, cls="boss-dialog", children=[
            text("今日打招呼次数已达上限"), _Node(be.CT_BUTTON, name="立即充值"), self.close])

    def test_scoped_to_modal(self):
        root = _Node(be.CT_DOCUMENT, children=[_Node(be.CT_BUTTON, name="关闭"), self.popup])
        caps = []
        am.BossElectronSignalCollector(Mock())._sample_platform_notices(root, _TreeWalker(root), caps)
        self.assertEqual(caps, [self.close])
        self.popup.children.append(text("操作过于频繁"))
        self.assertIs(am._greeting_cap_dialog(self.popup, _TreeWalker(root)), False)
        self.popup.children = [text("立即充值"), self.close]
        self.assertIsNone(am._greeting_cap_dialog(self.popup, _TreeWalker(root)))

    def test_background_monitor_and_precedence(self):
        collector = Mock()
        collector.collect.return_value = am.BossSignalSnapshot(cap_controls=[self.close])
        monitor = am.AnomalyMonitor(collector=collector, get_active_run_id=lambda: "run")
        self.assertIs(monitor.inspect_once().cap_close, self.close)
        self.assertIsNone(monitor.active_alert)
        collector.collect.return_value.platform_notice_texts = ["操作过于频繁"]
        check = monitor.inspect_once()
        self.assertTrue(check.anomaly_detected)
        self.assertIsNone(check.cap_close)

    def test_close_once_and_verify(self):
        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop._pause_event, loop._stop_event = threading.Event(), threading.Event()
        loop._ledger_control_state = lambda: "running"
        loop._sleep = loop._emit_log = loop._freeze_run_with_reason = Mock()
        loop._run_id = "r"
        loop.boss, loop.anomaly_monitor = Mock(), Mock()
        loop.anomaly_monitor.active_alert_dict.return_value = None
        loop.anomaly_monitor.inspect_once.return_value = am.InspectionResult(False, None, screen_clear=True)
        with self.assertRaises(egl._LoopHalt) as ctx:
            loop._finish_at_greeting_cap(self.close)
        self.assertEqual(ctx.exception.state, "completed")
        loop.boss.dispatch_action_once.assert_called_once_with(self.close)
        loop.anomaly_monitor.inspect_once.return_value = am.InspectionResult(False, None, cap_close=self.close)
        with self.assertRaises(egl._LoopHalt) as ctx:
            loop._finish_at_greeting_cap(self.close)
        self.assertEqual(ctx.exception.state, "paused")
        self.assertEqual(loop.boss.dispatch_action_once.call_count, 2)

    def test_cap_at_receipt_uses_only_dismiss_button(self):
        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.config = SimpleNamespace(receipt_timeout_s=18)
        loop._monotonic = lambda: 1
        loop._run_id = "run"
        loop._stop_event, loop._pause_event = threading.Event(), threading.Event()
        loop._ledger_control_state = lambda: "running"
        loop._is_zero_focus_background_mode = lambda: True
        loop._sleep = loop._emit_log = Mock()
        loop.boss = Mock()
        loop.boss.has_resume_rejection_prompt.return_value = False
        collector = Mock()
        collector.collect.side_effect = [am.BossSignalSnapshot(cap_controls=[self.close]),
                                         am.BossSignalSnapshot()]
        loop.anomaly_monitor = am.AnomalyMonitor(collector=collector, get_active_run_id=lambda: "run")
        self.assertEqual(loop._verify_greeting_receipt(Mock()), ("unknown", "greeting_cap_reached"))
        loop.boss.dispatch_action_once.assert_called_once_with(self.close)
        loop.boss.dispatch_action.assert_not_called()

    def test_handoff_respects_reply_and_stop(self):
        ctrl = Mock()
        ctrl.start_standalone.return_value = {"standalone_state": "running", "latest_run_id": "demo"}
        srv = SimpleNamespace(anomaly_monitor=am.AnomalyMonitor(collector=Mock()), _lock=threading.RLock(),
                              _greeting_average=SidecarServer._greeting_average,
                              _stopping_run_ids=set(), _active_run_id=None, _terminating=threading.Event(),
                              auto_reply_controller=ctrl,
                              _idle_run_status=lambda: {}, log=Mock(), emit_event=Mock())
        loop = SimpleNamespace(config=SimpleNamespace(auto_reply_enabled=False),
                               _stop_event=threading.Event(), _pause_event=threading.Event())
        self.assertFalse(SidecarServer._start_reply_after_greeting(srv, "r", loop, "greeting_cap_reached"))
        loop.config.auto_reply_enabled = True
        loop.greeting_average = lambda: 43.5
        loop._stop_event.set()
        self.assertFalse(SidecarServer._start_reply_after_greeting(srv, "r", loop, "greeting_cap_reached"))
        loop._stop_event.clear()
        self.assertTrue(SidecarServer._start_reply_after_greeting(srv, "r", loop, "greeting_cap_reached"))
        self.assertTrue(srv._reply_only_hosting_active)
        self.assertEqual(srv._reply_greet_average, ("demo", 43.5))
        ctrl.start_standalone.assert_called_once()
