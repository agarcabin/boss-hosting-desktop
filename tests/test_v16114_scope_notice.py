"""Offline self-check scope and WebSocket banner regressions."""
from copy import deepcopy
import time
import unittest
from unittest.mock import Mock, patch

import anomaly_monitor as am
import monthly_sync
from test_anomaly_monitor import _NoActionElement, be
import test_v16110_monthly as monthly
from test_v16113_job_agreement import mounted, run_plan


class MonthlyScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        uia = mounted()
        cls.snapshot, _ = run_plan([uia, uia, mounted(msaa=True)])
        cls.snapshot.pop("timing_baseline", None)  # mock from the first RPC, not page evidence

    def setUp(self):
        day = patch("platform_client._china_today_iso", return_value="2026-12-30")
        day.start()
        self.addCleanup(day.stop)
        fixture = self.fixture = monthly.MonthlyCheckTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.server = fixture.s
        self.server._sync_self_check_history.return_value.update(incremental=True, inserted=1)
        self.partial = deepcopy(self.snapshot)

    def check(self):
        with patch("job_paging.fetch_with_retries", return_value=self.partial):
            return self.fixture.check()

    def test_verified_subset_can_sync_delta_without_claiming_complete_job_list(self):
        result = self.check()
        meta = result["published_jobs_meta"]
        self.assertTrue(meta["partial"] and meta["account_rechecked"])
        self.assertEqual(meta["paging"]["ocr_skipped"], "uia_msaa_agree")
        self.assertTrue(monthly_sync.usable_scope(meta))
        self.assertEqual(result["monthly_outcome"], "complete")
        self.server._sync_self_check_history.assert_called_once()
        self.assertEqual(self.server._sync_self_check_history.call_args.args[1], self.fixture.key)
        self.server._sync_mapped_job_metrics_batch.assert_not_called()
        self.assertFalse(result["complete"])
        self.assertFalse(self.fixture.metrics()["jobs_complete"])
        job_writes = [c.args[2] for c in self.server._daily_check_save.call_args_list if c.args[1] == "jobs"]
        self.assertEqual(job_writes, [None])

    def test_unverified_or_incomplete_evidence_fails_closed(self):
        meta = dict(self.partial, account_rechecked=True, scope_unverified=False)
        self.assertTrue(monthly_sync.usable_scope(meta))
        for update in (dict(ok=False), dict(scope_unverified=True), dict(account_rechecked=False),
                       dict(rows_verified=False), dict(source="recommend"), dict(paging={}),
                       *(dict(paging={**meta["paging"], key: value}) for key, value in (
                           ("reason", "time"), ("ocr_skipped", ""), ("filter_mismatch", True)))):
            with self.subTest(update=update):
                self.assertFalse(monthly_sync.usable_scope({**meta, **update}))
        self.partial["rows_verified"] = False
        self.assertEqual(self.check()["monthly_outcome"], "skipped")
        self.server._sync_self_check_history.assert_not_called()

    def test_missing_second_account_probe_cannot_release_partial_data(self):
        self.server._daily_check_key.side_effect = [self.fixture.key, None]
        result = self.check()
        self.assertTrue(result["published_jobs_meta"]["scope_unverified"])
        self.assertEqual(result["performance_sync"]["code"], "account_unverified")
        self.server._sync_self_check_history.assert_not_called()

    def test_changed_workbench_rejects_jobs(self):
        self.server._daily_check_key.side_effect = [self.fixture.key, (*self.fixture.key[:2], "different")]
        self.assert_rejected()

    def test_contradictory_account_id_rejects_jobs_even_if_second_probe_matches(self):
        self.partial["boss_account_id"] = "different"
        self.assert_rejected()

    def assert_rejected(self):
        result = self.check()
        self.assertEqual(result["published_jobs_meta"]["code"], "boss_account_changed")
        self.assertEqual(result["published_jobs"], [])
        self.assertEqual(result["monthly_outcome"], "skipped")
        self.server._sync_self_check_history.assert_not_called()
        self.server._sync_mapped_job_metrics_batch.assert_not_called()

    def reconcile(self, *, in_check=True):
        return monthly_sync.reconcile(
            self.server, person=self.fixture.person, today=self.fixture.key[0], yesterday="2026-12-29",
            key=self.fixture.key, deadline=time.monotonic() + 20, in_check=in_check, collect_jobs=True,
            non_blocking=True, current=lambda: True, cancelled=lambda **kw: False,
            progress=None, on_yesterday=Mock())

    def test_partial_scope_only_inside_check_with_exact_nonempty_rows(self):
        self.check()
        jobs = self.server._published_jobs
        with patch.object(monthly_sync, "_lookup") as lookup:
            self.assertEqual(self.reconcile(in_check=False)["code"], "jobs_unverified")
            for subset in (jobs[:-1], [], [jobs[1], *jobs[1:]]):
                self.server._published_jobs = subset
                self.assertEqual(self.reconcile()["code"], "jobs_unverified")
            self.server._published_jobs = jobs
            self.server._published_jobs_meta["boss_account_id"] = "other"
            self.assertEqual(self.reconcile()["code"], "account_unverified")
            lookup.assert_not_called()

    def test_only_missing_job_day_uploaded_and_mismatched_read_rejected(self):
        self.check()
        jobs = self.server._published_jobs
        gaps = [[], ["2026-12-29"]] + [[] for _ in jobs[1:]]
        fields = dict.fromkeys(monthly_sync.MONTHLY_METRIC_COLUMNS.values(), 0)
        due = dict(fields, stat_date="2026-12-29")
        scope = monthly_sync._scope(jobs[0])
        raw = dict(boss_account_id="other", scopes=[
            dict(scope, scope_index=1, items=[dict(fields, stat_date="2026-12-28"), due])])
        self.server.boss.collect_monthly_performance = Mock(return_value=raw)

        def receipt(*args, monthly_receipt, **kwargs):
            monthly_receipt.update(attempted=True, saved_count=1, existing_count=0)
            return True

        save = self.server._save_boss_history = Mock(side_effect=receipt)
        with patch.object(monthly_sync, "_lookup", return_value=gaps):
            self.assertEqual(self.reconcile()["code"], "scope_changed")
            save.assert_not_called()
            raw["boss_account_id"] = self.fixture.key[2]
            synced = self.reconcile()
        self.assertTrue(synced["verified_subset"] and synced["uploaded"])
        self.assertEqual(synced["code"], "monthly_inserted")
        save.assert_called_once()
        kind, body = save.call_args.args[:2]
        self.assertEqual(kind, "monthly")
        self.assertEqual(body["boss_job_title"], scope["boss_job_title"])
        self.assertEqual(body["items"], [due])


class DisconnectNoticeTests(unittest.TestCase):
    message = "当前WebSocket连接已断开，无法收到牛人消息，请刷新重试"

    def collect(self, text, *, parent_class="", control=be.CT_GROUP, hidden=False):
        line = _NoActionElement(control_type=be.CT_TEXT, name=text)
        parent = _NoActionElement(control_type=control, children=[line])
        parent.CurrentClassName = parent_class
        parent.CurrentIsOffscreen = hidden
        doc = _NoActionElement(control_type=be.CT_DOCUMENT, children=[parent])
        notices = am.BossElectronSignalCollector(None)._sample_platform_notices(doc, None)
        return am.BossSignalSnapshot(webview_texts=[text], platform_notice_texts=notices)

    def test_visible_plain_strip_and_alert_recognized(self):
        for cls, msg in (("", self.message), ("toast", "web socket 连接断开,无法收取新消息！刷新")):
            with self.subTest(cls=cls):
                alert = am.detect_anomaly_from_snapshot(self.collect(msg, parent_class=cls))
                self.assertEqual(alert.code, am.AnomalyCode.MESSAGE_DISCONNECTED)
                self.assertEqual(alert.source, "platform_notice")
                self.assertEqual(alert.matched_signal, "websocket_disconnected")

    def test_chat_quoted_or_hidden_notices_do_not_pause(self):
        for options in (dict(parent_class="chat-message-list"), dict(parent_class="item-friend"),
                        dict(parent_class="message-item"), dict(control=be.CT_LIST_ITEM),
                        dict(control=be.CT_EDIT), dict(hidden=True)):
            with self.subTest(options=options):
                snapshot = self.collect(self.message, **options)
                self.assertFalse(snapshot.platform_notice_texts)
                self.assertIsNone(am.detect_anomaly_from_snapshot(snapshot))
        for text in ("我刚才看到" + self.message, self.message + "是怎么回事", "WebSocket连接已断开"):
            with self.subTest(text=text):
                snapshot = am.BossSignalSnapshot(platform_notice_texts=[text])
                self.assertIsNone(am.detect_anomaly_from_snapshot(snapshot))

    def test_human_verification_then_visible_login_take_priority_over_strip(self):
        snapshot = self.collect(self.message)
        snapshot.document_urls = ["file:///fixture/index.html#/login", "https://www.zhipin.com/web/user/safe/verify"]
        self.assertEqual(am.detect_anomaly_from_snapshot(snapshot).code, am.AnomalyCode.HUMAN_VERIFICATION_REQUIRED)
        snapshot.document_urls.pop()
        self.assertEqual(am.detect_anomaly_from_snapshot(snapshot).code, am.AnomalyCode.LOGIN_EXPIRED)
        snapshot.login_document_urls = []
        self.assertEqual(am.detect_anomaly_from_snapshot(snapshot).code, am.AnomalyCode.MESSAGE_DISCONNECTED)
