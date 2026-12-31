"""Manual management reads with synthetic page transitions, no BOSS or OCR."""
from dataclasses import replace
import unittest
from unittest.mock import Mock, patch

import job_paging
from tests.test_v1682_partial_jobs import be, real_adapter


def visit(*, frame=1, msaa=False, origin="recommend", birth=555, shell=8,
          before_restore=None, after_restore=None, final_account=None, query="", rebound=None):
    adapter = real_adapter([f"测试岗位{i}" for i in range(11)])
    hwnd = 0x6100
    job = adapter.backend.docs_by_hwnd[hwnd][0]
    job.url = "https://www.zhipin.com/web/frame/job_v2/list" + query
    job.runtime_id = (88, 100 + frame)
    job.element.children.pop()
    adapter.backend.walker.refresh(job.element)
    for node in job.element.children:
        node.CurrentClassName = ""
        node.CurrentControlType = be.CT_LIST_ITEM
    workbench = be.DocumentInfo((88, shell), "file:///app#/main/webview", hwnd)
    host = be.DocumentInfo((88, 20), "https://www.zhipin.com/web/client/" + origin, hwnd)
    initial = [workbench, host]
    adapter.backend.docs_by_hwnd[hwnd] = initial
    jobs = [workbench, replace(host, runtime_id=(88, 200 + frame),
                               url="https://www.zhipin.com/web/client/job/list"), job]
    back = "nav_data" if origin == "data-recruit" else "nav_" + origin
    adapter.extract_left_nav = Mock(return_value={"nav_jobs": object(), back: object()})
    events = []

    def dispatch(target, **kwargs):
        events.append(target)
        if target == "nav_jobs":
            adapter.backend.docs_by_hwnd[hwnd] = jobs
        else:
            if rebound:
                adapter.bound_window = replace(adapter.bound_window, **rebound)
            adapter.backend.docs_by_hwnd[hwnd] = after_restore(initial) if after_restore else initial

    def account(*args):
        if final_account is None:
            return "", ""
        return final_account if back in events else ("A", "甲")

    def selected(*args, evidence, **kwargs):
        evidence.update(selected=True, open_count=None, all_count=None)
        return True

    def trace(line):
        if "mounted_end" not in line:
            return
        events.append("read")
        if before_restore:
            adapter.backend.docs_by_hwnd[hwnd] = before_restore(jobs)

    def read_msaa(handles, url, parse, deadline, *, evidence):
        rows = [parse([field.CurrentName for field in card.children], read_metrics=False)
                for card in job.element.children]
        return rows, 0, len(rows)

    discover = adapter.discover_documents

    def observe(*args, **kwargs):
        if events:
            events.append("observe")
        return discover(*args, **kwargs)

    adapter.discover_documents = observe
    adapter._dispatch_left_nav_click.side_effect = dispatch
    adapter._try_select_open_jobs_filter.side_effect = selected
    with patch.object(be, "_process_birth", return_value=birth,
                      side_effect=birth if isinstance(birth, list) else None), \
            patch.object(be, "_performance_account", side_effect=account), \
            patch("job_msaa.read_mounted_jobs", side_effect=read_msaa):
        result = adapter.fetch_published_jobs(fast=True, mounted_only=True, msaa_fallback=msaa,
                                               confirm_management=True, trace=trace)
    # After the last scan only the existing pre-restore and final checks are needed.
    assert events[0] == "nav_jobs" and events[-4:] == ["read", "observe", back, "observe"], events
    return result


class ManualJobAgreement(unittest.TestCase):
    def test_restored_page_and_remounted_iframe_can_skip_ocr(self):
        for origin in ("recommend", "data-recruit"):
            with self.subTest(origin=origin):
                reads = [visit(frame=i, msaa=i == 3, origin=origin) for i in range(1, 4)]
                fetch = Mock(side_effect=reads)
                with patch("job_paging.time.sleep"):
                    result = job_paging.fetch_with_retries(fetch, confirm=True, fast=True)
                self.assertEqual(fetch.call_count, 3)
                self.assertEqual(result["total_count"], 11)
                self.assertEqual(result["paging"]["ocr_skipped"], "uia_msaa_agree")
                self.assertNotIn("_open_page", result["paging"])
                self.assertTrue(result["partial"])
                self.assertFalse(result["management_confirmed"])

    def test_only_the_verified_visible_management_frame_can_be_restored(self):
        for changes in (dict(runtime_id=(88, 89)), dict(source_hwnd=54321),
                        dict(is_offscreen=True), dict(url="https://www.zhipin.com/web/frame/job/list")):
            with self.subTest(changes=changes):
                result = visit(before_restore=lambda docs: [*docs[:2], replace(docs[2], **changes)])
                self.assertFalse(result["paging"].get("_open_page"))

    def test_missing_or_changed_workbench_cannot_skip(self):
        for change in (lambda docs: docs[1:], lambda docs: [replace(docs[0], runtime_id=(7,)), *docs[1:]]):
            for stage in ("before_restore", "after_restore"):
                with self.subTest(stage=stage):
                    self.assertFalse(visit(**{stage: change})["paging"].get("_open_page"))
        for changes in (dict(birth=0), dict(birth=[555, 556]), dict(rebound={"hwnd": 1234}),
                        dict(rebound={"pid": 1234})):
            with self.subTest(changes=changes):
                self.assertFalse(visit(**changes)["paging"].get("_open_page"))

    def test_scope_and_account_conflicts(self):
        reference = visit()["paging"]["_open_page"]
        for changes in (dict(shell=7), dict(birth=999), dict(query="?type=2")):
            self.assertNotEqual(visit(msaa=True, **changes)["paging"]["_open_page"], reference)
        result = visit(final_account=("B", "乙"))
        self.assertEqual(result["code"], "boss_account_changed")
        self.assertFalse(result["jobs"])
