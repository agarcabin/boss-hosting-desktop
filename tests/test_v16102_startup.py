"""Startup performance and identity guards. Synthetic observations, no desktop access."""
import threading
import unittest
from unittest.mock import Mock, patch

import platform_client
from hosting_sidecar.server import SidecarServer
from tests.test_v1690_job_read import full, empty, adapter_for


class FastJobTests(unittest.TestCase):
    def setUp(self):
        self.s = s = Mock(_use_job_worker=True, boss=adapter_for(), _boss_ui_lock=threading.RLock(),
                          _lock=threading.RLock())
        s.has_active_loop.return_value = False
        s._fetch_jobs_timing_stats.return_value = dict(sample_count=0, recommended_duration_ms=3000)
        s._open_job_history_items.side_effect = SidecarServer._open_job_history_items
        s._sync_mapped_job_metrics_batch.return_value = None
        self.owner = ("platform", 5)
        self.key = (platform_client._china_today_iso(), self.owner[0], "workbench:test")
        s.platform_client.operation_person_stamp.return_value = self.owner
        s._daily_check_key.return_value = self.key
        s.boss.job_window_hint = Mock(return_value=dict(pid=5, hwnd=7, birth=9, render=[11]))

    def fetch(self, replies, verified=True):
        with patch("job_paging.time.sleep"), patch("job_paging.isolated_fetch", side_effect=replies) as worker:
            value = SidecarServer._rpc_boss_fetch_published_jobs(
                self.s, {"_trigger_source": "self_check"}, check_probe=(self.key if verified else None, self.owner))
        return value, [call.kwargs for call in worker.call_args_list]

    def test_timeout_jumps_to_screenshot_with_same_bound_window(self):
        result, calls = self.fetch([TimeoutError(), dict(full(), paging=dict(direct=True))])
        self.assertEqual(len(calls), 2)
        self.assertTrue(result["ok"])
        self.assertFalse(calls[0].get("visual_fallback"))
        self.assertLessEqual(calls[0]["timeout"], 9)
        self.assertTrue(calls[1]["visual_fallback"])
        self.assertGreaterEqual(calls[1]["timeout"], 8)
        self.assertEqual(calls[0]["startup_window"], calls[1]["startup_window"])
        self.s.boss.job_window_hint.assert_called_once()
        self.s._daily_check_key.assert_called_once()
        self.s._daily_check_save.assert_called_once()

    def test_failed_probe_not_repeated_and_no_unsafe_cache_or_upload(self):
        result, calls = self.fetch([TimeoutError(), dict(full(), paging=dict(direct=True))], verified=False)
        self.assertTrue(result["scope_unverified"])
        self.assertEqual(len(calls), 2)
        self.s._daily_check_key.assert_not_called()
        self.s._daily_check_save.assert_not_called()
        self.s._sync_mapped_job_metrics_batch.assert_not_called()

    def test_timeout_in_both_readers_is_terminal(self):
        result, calls = self.fetch([TimeoutError(), TimeoutError()])
        self.assertEqual(result["code"], "fetch_timeout")
        self.assertEqual(len(calls), 2)

    def test_terminal_security_event_is_not_retried(self):
        result, calls = self.fetch([dict(ok=False, code="boss_operation_blocked")])
        self.assertEqual(len(calls), 1)
        self.assertFalse(result["ok"])

    def test_quick_empty_observation_still_allows_recheck(self):
        result, calls = self.fetch([empty(), full()])
        self.assertTrue(result["ok"])
        self.assertEqual(len(calls), 2)
        self.assertFalse(calls[1].get("visual_fallback"))

    def test_account_change_is_not_cached(self):
        self.s._daily_check_key.return_value = (*self.key[:2], "workbench:switched")
        result, _ = self.fetch([full()])
        self.assertEqual(result["code"], "boss_account_changed")
        self.s._daily_check_save.assert_not_called()
        self.s._sync_mapped_job_metrics_batch.assert_not_called()

    def test_person_change_aborts_before_worker(self):
        self.s.platform_client.operation_person_stamp.return_value = ("other", 6)
        result, calls = self.fetch([])
        self.assertFalse(calls)
        self.assertEqual(result["code"], "boss_account_changed")


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.s = SidecarServer.__new__(SidecarServer)
        self.client = self.s.platform_client = platform_client.PlatformClient(in_memory=True)
        self.client._user = {"id": 9, "role": "recruiter"}
        self.client._access_token = "fake"

    def test_catalog_and_mappings_overlap_and_have_distinct_metrics(self):
        barrier = threading.Barrier(2, timeout=2)
        def get(method, path, **kwargs):
            self.assertEqual(method, "GET")
            self.assertLessEqual(kwargs["timeout_seconds"], 4)
            if path != "/wordbooks/effective":
                barrier.wait()
            if path == "/selector/catalog":
                return {"items": [{"jobs": [{"status": x} for x in ("active", "paused", "closed")]}]}
            return {"items": []}
        self.client._request_json = Mock(side_effect=get)
        stamp, catalog, mappings, timings = self.s._start_check_cloud()
        self.assertEqual(catalog.result()["job_count"], 2)
        self.assertEqual(mappings.result()["source"], "cloud")
        self.assertEqual(self.client._request_json.call_count, 3)
        self.assertEqual(set(timings), {"mappings_ms", "catalog_ms", "wordbooks_ms"})
        self.assertEqual(stamp, self.client.reply_session_stamp())

    def test_slow_mapping_cannot_restore_a_deleted_or_edited_row(self):
        self.client._daily_mappings = {"first": {"job_id": 1}, "second": {"job_id": 2}}
        def get(*args, **kwargs):
            del self.client._daily_mappings["first"]
            self.client._daily_mappings["second"]["job_id"] = 4
            return {"items": [{"boss_published_title": name, "job_id": 3} for name in ("first", "second")]}
        self.client._request_json = get
        self.client.get_daily_mappings(startup_timings={})
        self.assertNotIn("first", self.client._daily_mappings)
        self.assertEqual(self.client._daily_mappings["second"]["job_id"], 4)

    def test_optional_wordbook_failure_keeps_catalog_and_reports_stage(self):
        self.client._request_json = Mock(side_effect=[{"items": []}, platform_client.PlatformClientError("offline")])
        timings = {}
        self.assertEqual(self.client.get_selector_catalog(startup_timings=timings)["items"], [])
        self.assertTrue(timings["wordbooks_failed"])
        self.assertIn("wordbooks_ms", timings)

    def test_timings_are_numeric_and_allowlisted(self):
        args = {"frontend_timing": {"dispatch_at_ms": 100, "mount_ms": -5, "login_rpc_ms": 400,
                                    "extra": "private", "prefs_ms": "ignored"},
                "_received_at": 0.5, "_received_wall_ms": 123}
        self.assertEqual(self.s._startup_dispatch_timings(args, 0.75),
                         {"pipe_ms": 23, "queue_ms": 250, "login_rpc_ms": 400})
