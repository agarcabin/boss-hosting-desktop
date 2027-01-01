"""Recovery uses only a newly resolved jobs link and never promotes a mixed page."""
import json
import unittest
from unittest.mock import Mock, patch

import job_paging
from tests.test_v16102_startup import FastJobTests as _Base
from tests.test_v1682_partial_jobs import real_adapter, be
from tests.test_v1690_job_read import full
from tests.test_v1692_mounted import snapshot


def mixed(repeated=False):
    return dict(ok=True, jobs=[], paging=dict(filter_mismatch=True, repeated_mismatch=repeated,
                                              reason="count_mismatch", complete=False))


class RecoveryTests(unittest.TestCase):
    setUp = _Base.setUp
    fetch = _Base.fetch

    def test_blank_job_frame_reenters_once_then_uses_independent_reader(self):
        empty = dict(ok=True, code="no_published_jobs_found", jobs=[], management_confirmed=False,
                     source="none", source_counts={"job_management": 0})
        self.key = (*self.key[:2], "platform-session:fixture")
        self.s._daily_check_key.return_value = self.key
        result, calls = self.fetch([empty, empty, full()])
        self.assertEqual(result["job_readers"], ["uia_initial", "uia_reopen", "msaa"])
        self.assertEqual([bool(c.get("reopen_jobs")) for c in calls], [False, True, False])
        self.assertTrue(result["ok"])

    def test_manual_timeout_reopens_before_ocr(self):
        from hosting_sidecar.server import SidecarServer
        with patch("job_paging.time.sleep"), patch("job_paging.isolated_fetch",
                side_effect=[TimeoutError(), full()]) as worker:
            result = SidecarServer._rpc_boss_fetch_published_jobs(self.s, {})
        self.assertTrue(result["ok"])
        self.assertTrue(worker.call_args_list[1].kwargs["reopen_jobs"])
        self.assertEqual(result["job_readers"], ["uia_initial", "uia_reopen"])

    def test_two_mixed_observations_reopen_once(self):
        result, calls = self.fetch([mixed(), mixed(), full()])
        self.assertEqual([bool(c.get("reopen_jobs")) for c in calls], [False, False, True])
        self.assertFalse(calls[-1].get("msaa_fallback"))
        self.assertEqual(result["job_readers"], ["uia_initial", "uia_recheck", "uia_reopen"])
        self.assertEqual(calls[0]["startup_window"], calls[-1]["startup_window"])
        self.assertTrue(result["ok"] and not result.get("partial"))

    def test_second_mixed_snapshot_inside_same_worker(self):
        result, calls = self.fetch([mixed(True), mixed(True), mixed(), full()])
        self.assertEqual(sum(bool(c.get("reopen_jobs")) for c in calls), 1)
        self.assertTrue(calls[1]["reopen_jobs"])
        self.assertTrue(calls[3]["visual_fallback"])
        self.assertEqual(len(calls), 4)

    def test_complete_multi_page_evidence_keeps_normal_plan(self):
        partial = snapshot(20, 92, "uia3")
        partial["paging"]["reason"] = "count_mismatch"
        result, calls = self.fetch([partial, partial, partial, snapshot(92, 92, "visual_ocr")])
        self.assertFalse(any(c.get("reopen_jobs") for c in calls))
        self.assertTrue(calls[2]["msaa_fallback"])
        self.assertEqual(result["total_count"], 92)

    def test_reentry_blocks_changed_account_and_does_not_save(self):
        result, calls = self.fetch([mixed(True), dict(ok=False, code="boss_account_changed", jobs=[])])
        self.assertFalse(result["ok"])
        self.assertEqual(len(calls), 2)
        self.s._daily_check_save.assert_not_called()

    def test_reopen_not_run_if_bound_window_missing(self):
        self.s.boss.job_window_hint.return_value = None
        _, calls = self.fetch([mixed(True), full()])
        self.assertFalse(calls[-1].get("reopen_jobs"))

    def test_reopen_not_permitted_on_visual_reader(self):
        with patch("job_paging.subprocess.run", return_value=Mock(returncode=0, stdout=b"{}")) as run:
            for visual in (False, True):
                job_paging.isolated_fetch(allow_navigation=True, include_closed=False, fast=True, startup=True,
                                          visual_fallback=visual, timeout=8, reopen_jobs=True)
                opts = json.loads(run.call_args.args[0][-1])
                self.assertEqual(bool(opts.get("reopen_jobs")), not visual)

    def test_mixed_msaa_footer_cannot_poison_subsequent_ocr(self):
        a = real_adapter(["岗位甲"], 1)
        a.backend.list_render_child_hwnds = Mock(return_value=[1])
        def mounted(*args, evidence):
            evidence.update(mixed=True, visible_totals={89})
            return full()["jobs"], 89, 20
        with patch("job_msaa.read_mounted_jobs", side_effect=mounted):
            r = a.fetch_published_jobs(fast=True, startup=True, mounted_only=True, msaa_fallback=True)
        self.assertFalse(r["jobs"])
        self.assertTrue(r["paging"]["filter_mismatch"])
        self.assertEqual(r["paging"]["footer_total"], 0)

    def test_click_live_jobs_link_and_refetch_unchanged_workbench(self):
        a = real_adapter(["岗位甲"], 1)
        nav = object()
        a.extract_left_nav = Mock(return_value={"nav_jobs":nav})
        a.dispatch_action = Mock(return_value={"ok":True})
        trace = []
        res = a.fetch_published_jobs(fast=True, startup=True, mounted_only=True,
                                     reopen_jobs=True, trace=trace.append)
        a.dispatch_action.assert_called_once_with(nav)
        a._dispatch_left_nav_click.assert_not_called()
        self.assertTrue(res["management_confirmed"], trace)
        self.assertTrue(any("reopen_jobs action=enter" in line for line in trace), trace)


del _Base
