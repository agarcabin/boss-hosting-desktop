"""Synthetic open-list snapshots. No real BOSS input, screenshots or network."""
import copy
import threading
import unittest
from unittest.mock import Mock, patch

from hosting_sidecar.server import SidecarServer
from tests import test_v16102_startup as startup
from tests.test_v1682_partial_jobs import be, real_adapter
from tests.test_v1690_job_read import run_plan
from tests.test_v1692_mounted import snapshot


def mounted(*, msaa=False, birth=8, frame=13, footer=None):
    """A shell, a client host and a job iframe with no account controls."""
    titles = [f"测试岗位{i}" for i in range(11)]
    adapter = real_adapter(titles, footer or 11)
    docs = adapter.backend.docs_by_hwnd[0x6100]
    job = docs[0]
    job.url = "https://www.zhipin.com/web/frame/job/list"
    job.runtime_id = (88, frame)
    docs.extend([be.DocumentInfo((88, 2), "file:///app#/main/webview", 0x6100),
                 be.DocumentInfo((88, 3), "https://www.zhipin.com/web/client/job/list", 0x6100)])
    if footer is None:
        job.element.children.pop()
        adapter.backend.walker.refresh(job.element)
    else:
        job.element.children[-1].CurrentIsOffscreen = True
    for node in job.element.children[:11]:
        node.CurrentClassName = ""
        node.CurrentControlType = be.CT_LIST_ITEM

    def selected(*args, evidence, **kwargs):
        evidence.update(selected=True, open_count=None, all_count=None)
        return True

    def read_msaa(handles, url, parse, deadline, *, evidence):
        rows = [parse([field.CurrentName for field in card.children], read_metrics=False)
                for card in job.element.children[:11]]
        return rows, 0, len(rows)

    adapter._try_select_open_jobs_filter.side_effect = selected
    with patch.object(be, "_process_birth", return_value=birth), \
            patch("job_msaa.read_mounted_jobs", side_effect=read_msaa), \
            patch.object(adapter, "_read_job_list_paged", side_effect=AssertionError("unexpected scroll")):
        result = adapter.fetch_published_jobs(fast=True, mounted_only=True, msaa_fallback=msaa)
    return result


class JobAgreement(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.uia = mounted()
        cls.msaa = mounted(msaa=True)

    def test_no_footer_and_unknown_account_stop_after_msaa(self):
        self.assertEqual(self.uia["paging"]["expected_rows"], 0)
        self.assertEqual(self.msaa["paging"]["expected_rows"], 11)
        self.assertTrue(self.uia["paging"]["_open_page"])
        server = Mock(_use_job_worker=True, boss=real_adapter(["合成岗位"]),
                      _boss_ui_lock=threading.Lock(), _lock=threading.Lock())
        server.has_active_loop.return_value = False
        server._fetch_jobs_timing_stats.return_value = dict(sample_count=0, recommended_duration_ms=3000)
        server._daily_check_key.return_value = ("day", "user", "workbench:synthetic")
        with patch("job_paging.time.sleep"), patch("job_paging.isolated_fetch",
                                                  side_effect=[self.uia, self.uia, self.msaa]) as worker:
            result = SidecarServer._rpc_boss_fetch_published_jobs(server, {})
        self.assertEqual(worker.call_count, 3)
        self.assertEqual(result["job_readers"], ["uia_initial", "uia_recheck", "msaa"])
        self.assertEqual(result["paging"]["ocr_skipped"], "uia_msaa_agree")
        self.assertIn("ocr_skipped=uia_msaa_agree", str(server.log.call_args_list))
        self.assertTrue(result["partial"] and result["scope_unverified"])
        self.assertFalse(result["management_confirmed"] or result["paging"]["complete"])
        self.assertNotIn("_open_page", result["paging"])
        self.assertEqual((result["paging"]["method"], result["total_count"]), ("uia3", 11))
        self.assertEqual(result["jobs"], self.uia["jobs"])
        server._daily_check_save.assert_called_once_with(server._daily_check_key.return_value, "jobs", None)
        server._save_boss_history.assert_not_called()
        server._sync_mapped_job_metrics_batch.assert_not_called()

    def test_order_and_live_counters_may_change_and_msaa_has_no_ids(self):
        uia = copy.deepcopy(self.uia)
        uia["jobs"].reverse()
        uia["jobs"][0].update(boss_job_id="example-A", viewed_me_count=9)
        result, modes = run_plan([uia, uia, self.msaa])
        self.assertEqual(modes, [False] * 3)
        self.assertEqual(result["jobs"][0]["boss_job_id"], "example-A")

    def needs_visual(self, first, second, third):
        result, modes = run_plan([first, second, third, snapshot(14, 14, "visual_ocr")])
        self.assertEqual(modes, [False, False, False, True])
        self.assertEqual(result["total_count"], 14)

    def test_page_changed_legacy_reader_and_hidden_higher_total(self):
        for first in (mounted(birth=11), mounted(frame=15), mounted(footer=17),
                      dict(self.uia, paging={"method": "uia3", "complete": False, "reason": "no_footer"})):
            with self.subTest(paging=first["paging"]):
                self.needs_visual(first, self.uia, self.msaa)

    def test_equal_hidden_total_is_not_promoted_to_full_and_conflicts_need_visual(self):
        uia = mounted(footer=11)
        result, modes = run_plan([uia, uia, self.msaa])
        self.assertEqual(modes, [False] * 3)
        self.assertTrue(result["partial"])
        self.needs_visual(uia, dict(uia, jobs=[]), self.msaa)
        self.needs_visual(uia, uia, dict(self.msaa, paging=dict(self.msaa["paging"], footer_total=8)))

    def test_no_bare_or_clipped_title_only_agreement(self):
        for title, company in (("测试工种", ""), ("测试工种…", "示例公司")):
            left, right = copy.deepcopy(self.uia), copy.deepcopy(self.msaa)
            for result in (left, right):
                result["jobs"][0] = dict(title=title, raw_title=title, company=company, status="active")
            self.needs_visual(left, left, right)

    def test_changed_evidence_does_not_skip(self):
        for key in ("title", "raw_title", "salary", "city", "company", "experience", "status"):
            with self.subTest(field=key):
                msaa = copy.deepcopy(self.msaa)
                msaa["jobs"][3][key] = "其他"
                self.needs_visual(self.uia, self.uia, msaa)
        self.needs_visual(self.uia, self.uia, dict(self.msaa, jobs=self.msaa["jobs"][:-1]))
        self.needs_visual(self.uia, self.uia, dict(self.msaa, jobs=[]))
        self.needs_visual(self.uia, self.uia, dict(self.msaa, boss_account_id="new"))
        self.needs_visual(self.uia, self.uia, dict(self.msaa, source="recommend_dropdown"))
        self.needs_visual(self.uia, self.uia, self.uia)

    def test_empty_initial_tab_transition_requires_clean_recheck_and_msaa(self):
        changing = dict(ok=True, jobs=[], paging=dict(method="uia3", complete=False,
                                                      filter_transition=True, filter_mismatch=True))
        result, modes = run_plan([changing, self.uia, self.msaa])
        self.assertEqual(modes, [False] * 3)
        self.assertTrue(result["partial"] and result["scope_unverified"])
        changing["paging"]["open_filter_count"] = 15
        self.needs_visual(changing, self.uia, self.msaa)
        changing["paging"].update(open_filter_count=0, filter_transition=False)
        self.needs_visual(changing, self.uia, self.msaa)

    def test_conflicting_ids_and_ambiguous_duplicates(self):
        uia, msaa = copy.deepcopy(self.uia), copy.deepcopy(self.msaa)
        uia["jobs"][0]["boss_job_id"] = "one"
        msaa["jobs"][0]["boss_job_id"] = "two"
        self.needs_visual(uia, uia, msaa)
        for result in (uia, msaa):
            result["jobs"][0] = dict(result["jobs"][1])
        self.needs_visual(uia, uia, msaa)

    def test_account_change_is_terminal_and_never_starts_ocr(self):
        first = dict(self.uia, boss_account_id="account-a")
        result, modes = run_plan([first, first, dict(self.msaa, boss_account_id="account-b")])
        self.assertEqual(result["code"], "boss_account_changed")
        self.assertEqual(result["jobs"], [])
        self.assertEqual(modes, [False] * 3)

    def startup_plan(self, *steps, limit=18):
        harness = startup.FastJobTests()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        clock = 0.0
        actions = iter(steps)

        def worker(**options):
            nonlocal clock
            duration, outcome = next(actions)
            self.assertTrue(options["startup"])
            if outcome == "filter_timeout":
                options["on_trace"]("+7812ms filter ready=True changed=True selected=False open_count=None")
                outcome = TimeoutError
            self.assertLessEqual(clock + options["timeout"], limit)
            if outcome is TimeoutError:
                clock += options["timeout"]
                raise TimeoutError()
            self.assertLessEqual(duration, options["timeout"])
            clock += duration
            return outcome

        with patch("hosting_sidecar.server.time.monotonic", side_effect=lambda: clock):
            result, calls = harness.fetch(worker)
        return result, calls, harness.s

    def test_timeout_just_after_filter_change_rechecks_same_window(self):
        data = startup.full()
        result, calls, _ = self.startup_plan((9, "filter_timeout"), (4, data))
        self.assertEqual(result["job_readers"], ["uia_initial", "uia_recheck"])
        self.assertTrue(result["ok"])
        self.assertEqual(calls[0]["startup_window"], calls[1]["startup_window"])

    def test_startup_slow_comparable_uia_uses_msaa_instead_of_ocr(self):
        result, calls, server = self.startup_plan((6.8, self.uia), (4, self.msaa))
        self.assertEqual(result["job_readers"], ["uia_initial", "msaa"])
        self.assertTrue(calls[1]["msaa_fallback"])
        self.assertEqual(calls[0]["startup_window"], calls[1]["startup_window"])
        self.assertIn("ocr_skipped=uia_msaa_agree", str(server.log.call_args_list))
        self.assertTrue(result["partial"] and result["account_rechecked"])
        self.assertFalse(result.get("scope_unverified"))
        server._daily_check_key.assert_called_once()
        server._sync_mapped_job_metrics_batch.assert_not_called()
        server._save_boss_history.assert_not_called()

    def test_startup_recheck_can_use_msaa_with_under_eleven_seconds_left(self):
        result, calls, _ = self.startup_plan((3.5, startup.empty()), (4.6, self.uia), (3, self.msaa))
        self.assertEqual(result["job_readers"], ["uia_initial", "uia_recheck", "msaa"])
        self.assertLessEqual(calls[-1]["timeout"], 5)
        self.assertTrue(result["partial"])

    def test_startup_msaa_conflict_or_timeout_allows_only_one_screenshot(self):
        changed = copy.deepcopy(self.msaa)
        changed["jobs"][0]["company"] = "不同公司"
        for outcome in (changed, TimeoutError):
            result, calls, _ = self.startup_plan(
                (8.9, self.uia), (3, outcome), (3, snapshot(14, 14, "visual_ocr")))
            self.assertEqual(result["job_readers"], ["uia_initial", "msaa", "ocr"])
            self.assertTrue(calls[2]["visual_fallback"])
            self.assertGreaterEqual(calls[2]["timeout"], 5)
            self.assertEqual(result["total_count"], 14)

    def test_startup_slow_without_open_page_keeps_direct_screenshot(self):
        # The existing timeout/empty fast path retains the v1.6.111 OCR grace.
        result, calls, _ = self.startup_plan(
            (6.4, startup.empty()), (5, snapshot(11, 11, "visual_ocr")), limit=22)
        self.assertEqual(result["job_readers"], ["uia_initial", "ocr"])
        self.assertEqual(calls[-1]["timeout"], 14)
        self.assertTrue(calls[-1]["visual_fallback"])

    def test_startup_msaa_safety_block_does_not_start_ocr(self):
        result, calls, _ = self.startup_plan(
            (2, self.uia), (2, dict(ok=False, jobs=[], code="boss_operation_blocked")))
        self.assertEqual(result["job_readers"], ["uia_initial", "msaa"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["jobs"], [])
