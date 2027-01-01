"""Regression coverage for desktop startup, cloud bindings and async monthly receipts."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import platform_client as pc
from hosting_sidecar.server import SidecarServer


class StartupReceipts(unittest.TestCase):
    def setUp(self):
        s = self.s = SidecarServer.__new__(SidecarServer)
        s._lock = threading.RLock()
        self.person = ("user", "tenant")
        s.platform_client = Mock()
        s.platform_client.operation_person_stamp.return_value = self.person
        s._monthly_queue = Mock()
        s.emit_event = Mock()
        s._rpc_system_self_check_status = Mock(return_value={"complete": True})
        self.step = {"id": "monthly_data", "status": "passed", "monthly_outcome": "queued"}
        s._self_check_state = {"items": [self.step], "monthly_receipt": (12, False)}

    def queue(self):
        self.s._queue_monthly_batch(self.person, [{}])
        return self.s._monthly_queue.enqueue.call_args.kwargs["ticket"]

    def test_only_last_confirmed_batch_completes_check(self):
        s = self.s
        a, b = self.queue(), self.queue()
        s._monthly_batch_confirmed(("other", "tenant"), a)
        s._monthly_batch_confirmed(self.person, "stale")
        s._monthly_batch_confirmed(self.person, b)
        s._monthly_batch_confirmed(self.person, b)
        s.emit_event.assert_not_called()
        self.assertEqual(self.step["monthly_outcome"], "queued")
        s._monthly_batch_confirmed(self.person, a)
        self.assertEqual(self.step["monthly_outcome"], "complete")
        s.emit_event.assert_called_once()

    def test_early_receipt_does_not_hide_missing_jobs(self):
        s = self.s
        s._self_check_state.pop("monthly_receipt")
        s._monthly_batch_confirmed(self.person, self.queue())
        s.emit_event.assert_not_called()
        s._self_check_state["monthly_receipt"] = (11, True)
        self.assertTrue(s._finish_monthly_receipts(s._self_check_state))
        self.assertEqual(self.step["monthly_outcome"], "partial")

    @patch("adapters.boss_electron._process_birth", return_value=33)
    def test_window_recovered_only_on_same_instance(self, birth):
        s = self.s
        s._presence_stop = Mock()
        s._presence_stop.wait.return_value = False
        s._restart_cancelled = s.has_active_loop = Mock(return_value=False)
        s.boss = Mock()
        s.log = Mock()
        hint = dict(pid=11, hwnd=22, birth=33)
        win = SimpleNamespace(**hint, is_visible=True, is_iconic=True)
        s.boss.find_recoverable_boss_windows.return_value = [win]
        def restore(w):
            w.is_iconic = False
            return True
        s.boss.backend.restore_background.side_effect = restore
        self.assertTrue(s._recover_job_window(hint))
        birth.return_value = 34
        self.assertFalse(s._recover_job_window(hint))
        s.boss.backend.restore_background.assert_called_once()

    def test_compact_report_viewport_and_scaling(self):
        import monthly_sync
        for width, height in ((664, 456), (824, 576), (924, 696)):
            self.assertEqual(monthly_sync._report_size(width, height, 96), (1500, 1000))
        self.assertEqual(monthly_sync._report_size(1564, 1056, 96), (1564, 1056))
        self.assertEqual(monthly_sync._report_size(1919, 1540, 168), (1919, 1540))
        self.assertEqual(monthly_sync._report_size(1600, 900, 144), (2250, 1500))

    def test_mapping_upload_omits_unread_counters(self):
        s = self.s
        client = s.platform_client
        client.offline_mode = client.is_guest = False
        client.daily_mappings_list.return_value = [dict(boss_published_title="A", job_id=1, boss_account_label="test")]
        s._sync_mapped_job_metrics_batch([dict(title="A", chatted_count=2)], account_label="test")
        row = client.sync_daily_mappings_batch.call_args.args[0][0]
        self.assertNotIn("viewed_me_count", row)
        self.assertEqual(row["chatted_count"], 2)


class CloudBindings(unittest.TestCase):
    @patch.object(pc, "_china_today_iso", return_value="2028-03-01")
    def test_closed_month_uses_only_own_open_observations(self, today):
        c = pc.PlatformClient(in_memory=True)
        c._user = dict(id=12, username="synthetic", display_name="test", role="recruiter")
        c._access_token = "fixture"
        row = dict(recruiter_id=12, mapping_date="2028-02-29", boss_published_title="A",
                   company_id=1, job_id=13, boss_job_status="开放中")
        c._selector_get = Mock(return_value={"items": [
            dict(row, recruiter_id=23, boss_published_title="other"), row, row,
            dict(row, boss_published_title="B", mapping_date="2028-01-31"),
            dict(row, boss_published_title="C", boss_job_status="手动添加")]})
        owner = c.operation_person_stamp()
        c.get_daily_mappings()
        self.assertEqual(c.closed_month_titles(owner, "2028-02"), ("A",))
        self.assertEqual(c.closed_month_titles(owner, "2028-01"), ())
        self.assertEqual(c.closed_month_titles(("other", 8), "2028-02"), ())
        self.assertFalse(c.daily_mappings_list())

    def test_restore_latest_own_exact_job_without_enabling_actions(self):
        c = pc.PlatformClient(in_memory=True)
        c._user = dict(id=12, username="synthetic", display_name="test", role="recruiter")
        c._access_token = "fixture"
        row = dict(recruiter_id=12, mapping_date="2025-01-01", boss_published_title="A",
                   company_id=1, job_id=13, auto_reply=True, auto_greet=True, reply_enabled=True)
        c._selector_get = Mock(return_value={"items": [
            dict(row, recruiter_id=23, job_id=25), row, dict(row, job_id=14),
            dict(row, boss_published_title="B"), dict(row, boss_published_title="C")]})
        owner = c.operation_person_stamp()
        c.get_daily_mappings()
        self.assertEqual(c._selector_get.call_args.kwargs["query"], {"recruiter_id": 12})
        jobs = [dict(title=t) for t in ["A", "B", "B", "D"]]
        self.assertEqual(c.restore_cloud_bindings(jobs, "test", ("other",)), 0)
        self.assertEqual(c.restore_cloud_bindings(jobs, "test", owner), 1)
        item, = c.daily_mappings_list()
        self.assertEqual(item["job_id"], 13)
        self.assertFalse(item["auto_reply"] or item["auto_greet"])
        self.assertEqual(c.restore_cloud_bindings(jobs, "test", owner), 0)
        c.save_local_job_configs([dict(item, job_id=16, cloud_job_id=16)], preserve_order=True)
        self.assertEqual(c.restore_cloud_bindings(jobs, "test", owner), 0)
        self.assertEqual(c.daily_mappings_list()[0]["job_id"], 16)
