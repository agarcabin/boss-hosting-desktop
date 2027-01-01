"""Real queue, synthetic owners, local transport and Chromium trees only."""
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import monthly_sync as flow
import test_v16111_delta_flow as fx
import test_v16114_dpi_monthly_popup as popup
from test_boss_scraper_and_performance import _Node


class ClosedMonth(TestCase):
    def setUp(self):
        self.ft = fx.DeltaFlowTests()
        self.ft.setUp()
        self.addCleanup(self.ft.doCleanups)
        self.queue = Mock(return_value=True)
        self.ft.client.boss_monthly_missing.return_value = [[fx.YESTERDAY], [fx.YESTERDAY], [fx.YESTERDAY]]

    def test_full_deadline_no_network_write_or_early_confirmation(self):
        r = self.ft.run_delta(enqueue=self.queue)
        self.assertEqual((r["code"], r["queued"], r["job_success"]), ("queued", 3, 2))
        self.assertFalse(r["uploaded"] or r["history_complete"] or r["monthly_synced"])
        self.assertEqual(self.ft.collect.call_args.kwargs["jobs_deadline"], self.ft.deadline)
        self.ft.saved.assert_not_called()
        self.ft.yesterday.assert_called_once()
        self.ft.client.ingest_boss_monthly_missing.assert_not_called()

    def test_month_rollover_no_raw_workbench_id_on_network(self):
        f = self.ft
        f.today.return_value = f.server._published_jobs_date = "2027-01-01"
        key = (f.today.return_value, fx.PERSON[0], "workbench:private")
        f.server._daily_check_key.return_value = key
        f.server._published_jobs_meta.pop("boss_account_id")
        f.raw.pop("boss_account_id")
        f.client.boss_monthly_missing.return_value = [["2026-12-31"] for _ in range(3)]
        f.raw["scopes"] = [fx.scope(i, fx.D1, "2026-12-31") for i in range(3)]
        r = f.run_delta(today=key[0], yesterday="2026-12-31", key=key, enqueue=self.queue)
        self.assertEqual(r["history_days"], 1)
        self.assertEqual(f.client.boss_monthly_missing.call_args.args, ("2026-12-31", "2026-12-31"))
        self.assertNotIn("workbench:", str(self.queue.call_args))
        self.assertFalse(f.client.boss_monthly_missing.call_args.kwargs["account_id"])

    def test_failure_to_persist_does_not_confirm(self):
        self.queue.return_value = False
        r = self.ft.run_delta(enqueue=self.queue)
        self.assertEqual(r["code"], "queue_failed")
        self.assertFalse(r["uploaded"])
        self.ft.yesterday.assert_not_called()

    def test_changed_workbench_before_persistence(self):
        self.ft.server._daily_check_key.side_effect = [fx.KEY, (*fx.KEY[:2], "workbench:new")]
        self.assertEqual(self.ft.run_delta(enqueue=self.queue)["code"], "scope_changed")
        self.queue.assert_not_called()

    def test_retry_only_missing_details(self):
        self.ft.collect.side_effect = [dict(fx.ACCOUNT, scopes=[fx.scope(0, fx.YESTERDAY)]), self.ft.raw]
        r = self.ft.run_delta(enqueue=self.queue)
        self.assertEqual((r["queued"], r["job_recovered"]), (3, 2))
        self.assertEqual([len(c.args[1]) for c in self.queue.call_args_list], [1, 2])


class UploadQueue(TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch("platform_client._china_today_iso", return_value="2026-12-02"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, {"BOSS_HOSTING_DESKTOP_STATE_DIR": tmp.name}))
        self.client = SimpleNamespace(
            operation_person_stamp=Mock(return_value=fx.PERSON), is_authenticated=True,
            offline_mode=False, is_guest=False, boss_monthly_missing=Mock(return_value=[[fx.D1]]),
            ingest_boss_monthly_missing=Mock(return_value={"ok": True, "saved_count": 1}))
        self.q = flow.MonthlyOutbox(self.client, Mock())
        self.body = dict(fx.ACCOUNT, items=[fx.row(fx.D1)])
        self.files = lambda: list(Path(tmp.name).rglob("*.bin"))

    def test_old_file_is_archived_without_confirmation_or_cloud_writes(self):
        self.clock.return_value = fx.TODAY
        self.q.on_confirm = Mock()
        self.assertTrue(self.q.enqueue(fx.PERSON, [self.body], ticket="old"))
        self.assertTrue(self.q.idle.wait(5))
        self.assertFalse(self.files())
        self.assertEqual(len(list(self.q._folder(fx.PERSON).glob("*.expired"))), 1)
        self.q.on_confirm.assert_not_called()
        self.client.boss_monthly_missing.assert_not_called()
        self.client.ingest_boss_monthly_missing.assert_not_called()

    def test_upload_waits_without_holding_foreground_and_queue_is_encrypted(self):
        block, entered = threading.Event(), threading.Event()

        def slow(*args, **kwargs):
            entered.set()
            return {"ok": block.wait(5), "saved_count": 1}

        self.client.ingest_boss_monthly_missing.side_effect = slow
        try:
            self.assertTrue(self.q.enqueue(fx.PERSON, [self.body]))
            self.assertTrue(entered.wait(3))
            self.assertFalse(self.q.idle.is_set())
            self.assertNotIn(b"account-A", self.files()[0].read_bytes())
            self.assertTrue(self.q.enqueue(fx.PERSON, [self.body]))
        finally:
            block.set()
        self.assertTrue(self.q.idle.wait(4))
        self.assertFalse(self.files())

    def test_unconfirmed_survives_restart_other_user_and_rechecks_before_write(self):
        self.client.ingest_boss_monthly_missing.return_value = {"ok": False}
        self.assertTrue(self.q.enqueue(fx.PERSON, [self.body]))
        self.assertTrue(self.q.idle.wait(5))
        self.assertEqual(len(self.files()), 1)
        new = flow.MonthlyOutbox(self.client, Mock())
        self.client.operation_person_stamp.return_value = ("other", 2)
        new.start()
        self.assertTrue(new.idle.wait(5))
        self.assertEqual(len(self.files()), 1)
        self.client.operation_person_stamp.return_value = (fx.PERSON[0], 3)
        self.client.boss_monthly_missing.return_value = [[]]
        new.start()
        self.assertTrue(new.idle.wait(5))
        self.assertFalse(self.files())
        self.client.ingest_boss_monthly_missing.assert_called_once()


class Frame(TestCase):
    def setUp(self):
        f = self.fixture = popup.ClasslessMonthlyMenuTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        ui = f.ui
        ui.trigger.children.clear()
        outer = dict(ui.trigger.CurrentBoundingRectangle)
        ui.trigger.CurrentBoundingRectangle.update(x=1418, y=88, width=457, height=63)
        self.frame = _Node(be.CT_GROUP, name="selector", bounds=outer.copy(), children=[ui.trigger])
        ui.root.children[ui.root.children.index(ui.trigger)] = _Node(
            be.CT_GROUP, bounds=outer, children=[self.frame, ui.menu])

    def test_verified_nested_selector(self):
        self.assertEqual(len(self.fixture.collect()["scopes"]), 2)

    def test_different_frame_rejected(self):
        self.frame.CurrentBoundingRectangle["x"] -= 12
        self.assertIn("option_scroll_unverified", self.fixture.collect()["skip_reasons"])
        self.fixture.wheel.assert_not_called()

class ForegroundBudget(TestCase):
    def test_hundred_seconds_for_one_job_and_twenty_jobs(self):
        from hosting_sidecar.server import SidecarServer
        for count in (1, 20):
            with self.subTest(count=count):
                s = SidecarServer.__new__(SidecarServer)
                s._published_jobs = [{"title": str(n)} for n in range(count)]
                s._lock = threading.RLock()
                s._last_performance = None
                s._bg_perf_stop = threading.Event()
                s.anomaly_monitor = SimpleNamespace(active_alert=None)
                s.has_active_loop = s.is_hosting_active = lambda: False
                s.is_self_check_running = lambda: True
                s.platform_client = SimpleNamespace(operation_person_stamp=lambda: fx.PERSON)
                s.boss = SimpleNamespace(collect_daily_performance=Mock(side_effect=AssertionError))
                s.log = Mock()
                s.current_performance = Mock()
                s.current_performance.start_snapshot.return_value = None
                s.current_performance.awaiting_activation.return_value = False
                clock = [50.]

                def measure(server, **kw):
                    self.assertEqual(kw["deadline"], 150.)
                    self.assertTrue(callable(kw["enqueue"]))
                    clock[0] = 149.99
                    self.assertFalse(kw["cancelled"]())
                    clock[0] = 150.
                    self.assertTrue(kw["cancelled"]())
                    return dict(ok=False, code="monthly_timeout")

                with patch.object(flow.platform_client, "_china_today_iso", return_value=fx.TODAY), \
                        patch.object(flow.time, "monotonic", lambda: clock[0]), \
                        patch.object(flow, "reconcile", side_effect=measure) as reconcile:
                    result = s._collect_and_sync_performance(
                        force=True, stat_date=fx.YESTERDAY, collect_per_job=True,
                        allow_navigation=True, origin=SimpleNamespace(person=fx.PERSON),
                        current=lambda: True, backfill_monthly=True, check_key=fx.KEY)
                reconcile.assert_called_once()
                self.assertEqual(result["code"], "monthly_timeout")

    def test_queued_is_not_a_receipt_and_workbench_is_not_an_account(self):
        import test_v16110_monthly as check
        f = check.MonthlyCheckTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        s = f.s
        s._daily_check_key.return_value = (*f.key[:2], "workbench:synthetic")
        s._sync_self_check_history.return_value = dict(
            code="queued_partial", queued=31, submitted=0, monthly_jobs_skipped=2, remaining=7,
            summary_collected=True, incremental=True, uploaded=False)
        report = f.check()
        self.assertEqual(report["monthly_outcome"], "queued")
        self.assertFalse(report["complete"])
        self.assertFalse(f.metrics()["account_verified"])
        self.assertEqual(f.metrics()["account_reason"], "workbench_only")
        self.assertEqual(f.metrics()["monthly_delta"]["queued"], 31)
        s._self_check_state["monthly_pending"] = set()
        self.assertTrue(s._finish_monthly_receipts(s._self_check_state))
        step = next(i for i in s._self_check_state["items"] if i["id"] == "monthly_data")
        self.assertEqual(step["monthly_outcome"], "partial")
        self.assertIn("2 个岗位还缺 7 条", step["detail"])
        s._has_yesterday_monthly.assert_not_called()


class MountedJobs(TestCase):
    def test_disappearing_accessible_does_not_report_partial_rows(self):
        import ctypes
        import sys
        import time
        import job_msaa
        from types import ModuleType
        fake = {k: ModuleType(k) for k in ("comtypes", "comtypes.client", "comtypes.automation")}
        fake["comtypes"].client = fake["comtypes.client"]
        fake["comtypes"].COMError = type("COMError", (Exception,), {})
        fake["comtypes.automation"].VARIANT = ctypes.c_int

        class Accessible(ctypes.Structure):
            _iid_ = ctypes.c_int(0)

        fake["comtypes.client"].GetModule = lambda name: SimpleNamespace(IAccessible=Accessible)
        ole = Mock()
        ole.AccessibleObjectFromWindow.side_effect = fake["comtypes"].COMError("gone")
        with patch.dict(sys.modules, fake), patch.object(ctypes, "OleDLL", return_value=ole, create=True):
            result = job_msaa.read_mounted_jobs(
                [1, 2], "https://www.zhipin.com/web/frame/job", Mock(), time.monotonic() + 5)
        self.assertEqual(result, ([], 0, 0))
        self.assertEqual(ole.AccessibleObjectFromWindow.call_count, 2)
