"""Regression coverage for same-page management reads and dashboard resumes."""
import os
import sqlite3
import tempfile
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.test_boss_scraper_and_performance import _FakeBackend, _FakeClock, _Node, _TreeWalker, be
import job_paging
import record_linking
from hosting_sidecar.server import SidecarServer


def adapter_for(*titles):
    clock, backend = _FakeClock(), _FakeBackend()
    root = _Node(be.CT_DOCUMENT, children=[])
    backend.walker = _TreeWalker(root)
    backend.docs_by_hwnd[0x6100] = [be.DocumentInfo(
        runtime_id=(88, 1), url="https://www.zhipin.com/web/client/job/list",
        source_hwnd=0x6100, element=root)]
    adapter = be.BossElectronAdapter(backend=backend, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)
    adapter._dispatch_left_nav_click = Mock()
    adapter._read_job_list_paged = Mock(side_effect=[
        [{"title": t, "status": "active"} for t in row] for row in titles
    ])
    return adapter


class SameVisitTests(unittest.TestCase):
    def test_timeout_preserves_last_worker_stage_without_raw_stderr(self):
        def hang(*a, stderr, **kw):
            stderr.write(b"unrelated sensitive output\nJOB_TRACE +55412ms scroll step=5 route=wheel\n")
            raise subprocess.TimeoutExpired("worker", 60)

        events = []
        with patch("job_paging.subprocess.run", side_effect=hang), self.assertRaises(subprocess.TimeoutExpired):
            job_paging.isolated_fetch(allow_navigation=True, include_closed=False, on_trace=events.append)
        self.assertEqual(events, ["+55412ms scroll step=5 route=wheel"])

    def test_slow_read_still_requires_matching_independent_visit(self):
        def visit():
            adapter = adapter_for(["装配"])
            def slow(*args, **kwargs):
                adapter._sleep(32)
                return [{"title": "装配", "status": "active"}]
            adapter._read_job_list_paged = slow
            return adapter.fetch_published_jobs(confirm_management=True)

        fetch = Mock(side_effect=visit)
        with patch("job_paging.time.sleep"):
            result = job_paging.fetch_with_retries(fetch, confirm=True)
        self.assertTrue(result["ok"])
        self.assertFalse(result["management_confirmed"])
        self.assertEqual(fetch.call_count, 2)

    def test_loading_cards_do_not_reclick_open_tab_or_reenter_jobs(self):
        adapter = adapter_for([], [], [], ["装配"], ["装配"])
        adapter._try_select_open_jobs_filter = Mock(side_effect=[False, True])
        result = adapter.fetch_published_jobs(confirm_management=True)
        self.assertTrue(result["management_confirmed"])
        self.assertEqual(adapter._try_select_open_jobs_filter.call_count, 2)
        self.assertEqual(adapter._read_job_list_paged.call_count, 5)
        adapter._dispatch_left_nav_click.assert_not_called()

    def test_loading_then_change_then_stable(self):
        adapter = adapter_for(["旧"], [], ["普工", "电工"], ["电工", "普工"])
        fetch = Mock(side_effect=lambda: adapter.fetch_published_jobs(confirm_management=True))
        result = job_paging.fetch_with_retries(fetch, confirm=True)
        self.assertTrue(result["management_confirmed"])
        self.assertEqual([j["title"] for j in result["jobs"]], ["电工", "普工"])
        self.assertEqual(adapter._read_job_list_paged.call_count, 4)
        adapter._dispatch_left_nav_click.assert_not_called()
        fetch.assert_called_once()

    def test_unstable_never_cross_confirms_previous_worker(self):
        adapter = adapter_for(["甲岗"], ["乙岗"], ["甲岗"], ["乙岗"])
        result = adapter.fetch_published_jobs(confirm_management=True)
        self.assertFalse(result["management_confirmed"])
        self.assertFalse(result["paging"]["complete"])
        self.assertIsNone(job_paging._confirmed_job_set(result))

    def test_changed_account_during_confirmation(self):
        adapter = adapter_for(["岗位"], ["岗位"])
        with patch.object(be, "_performance_account", side_effect=[("one", ""), ("two", "")]):
            result = adapter.fetch_published_jobs(confirm_management=True)
        self.assertEqual(result["code"], "boss_account_changed")
        self.assertEqual(result["jobs"], [])

    @patch("job_paging.time.sleep")
    def test_still_requires_full_management_records(self, _):
        for source, title, complete in [("job_management", "短期…", True),
                                        ("job_management", "短期", False),
                                        ("recommend_header", "其他", True)]:
            raw = dict(ok=True, source=source, source_counts={}, management_confirmed=True,
                       jobs=[{"title": title}], paging={"complete": complete})
            self.assertFalse(job_paging.fetch_with_retries(lambda: raw, confirm=True)["ok"])


class DashboardResumeTests(unittest.TestCase):
    def setUp(self):
        self.a = dict(candidate_uid="uid-01", conversation_key="key-01", candidate_name="王先生",
                      job_title="普工", resume_image_path="a.webp")
        self.b = dict(self.a, candidate_uid="uid-02", conversation_key="key-02", resume_image_path="b.webp")

    def test_rpc_does_not_reuse_name_based_link(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "BOSS_HOSTING_DESKTOP_STATE_DIR": tmp, "BOSS_HOSTING_REPLY_STATE_DIR": tmp,
        }):
            server = SidecarServer(bearer_token="a" * 64, auto_start_monitor=False)
            server.boss.read_bound_native_account_id = lambda: "boss-acc-1"
            server.boss.read_current_native_account_id = lambda: "boss-acc-1"
            server.platform_client._user = {"id": 101, "username": "hr_demo", "role": "recruiter"}
            server.platform_client._access_token = "tok_synthetic"
            server.platform_client._base_url = "https://platform.example.invalid/platform"
            _, _, owner = server._business_record_access()
            prefs = server._open_reply_preferences()
            base = dict(record_owner=owner, candidate_name="王先生", job_title="普工",
                        timestamp="2026-12-22T10:00:00+08:00", run_id="demo")
            prefs.data["sent_replies"] = [
                dict(base, id="r1", candidate_uid="uid-02"),
                dict(base, id="r2"),
            ]
            prefs._save(prefs.data)
            server._read_reply_takeovers = Mock(return_value={"handoffs": [
                dict(conversation="chat:key-01", candidate_name="王先生", updated=1),
            ]})
            server._query_greeting_records = Mock(return_value=[
                dict(self.a, id="id1", decision="sent"), dict(self.b, id="id2", decision="sent"),
            ])
            req = dict(scope="all", records_account=owner)
            records = server._rpc_reply_records_list(dict(req, dashboard_metric="replied"))
            by_id = {r["id"]: r.get("resume_record") for r in records["sent_records"]}
            self.assertEqual(by_id["r1"]["resume_image_path"], "b.webp")
            self.assertIsNone(by_id["r2"])
            takeovers = server._rpc_reply_records_list(dict(req, dashboard_metric="pending_takeover"))
            self.assertEqual(takeovers["takeovers"][0]["resume_record"]["resume_image_path"], "a.webp")

    def test_chat_cache_uses_owner_and_exact_id_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "reply.sqlite3"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE resume_backfill_cache (record_owner, candidate_uid, resume_image_url, job_title, updated_at)")
            db.executemany("INSERT INTO resume_backfill_cache VALUES(?,?,?,?,?)", [
                ("owner", "conv-abc", "local.webp", "普工", 1),
                ("other", "conv-abc", "wrong.webp", "普工", 2),
                ("owner", "uid-321", "https://example.invalid/resume", "普工", 3),
            ])
            db.commit()
            db.close()
            server = SidecarServer.__new__(SidecarServer)
            server.auto_reply_controller = SimpleNamespace(reply_db_path=path)
            rows = [dict(id="1", conversation_id="conv-abc"),
                    dict(id="2", conversation_id="conv-abc", candidate_uid="uid-321"),
                    dict(id="3", conversation_id="conv-abc", candidate_uid="uid-999")]
            server._attach_dashboard_cached_resumes(rows, "owner")
            self.assertEqual(rows[0]["resume_record"]["resume_image_path"], "local.webp")
            self.assertEqual(rows[1]["resume_record"]["resume_image_url"], "https://example.invalid/resume")
            self.assertNotIn("resume_record", rows[2])

    def test_no_name_or_conflicting_uid(self):
        for row in [dict(candidate_name="王先生", job_title="普工"),
                    dict(candidate_uid="uid-03", conversation_key="key-01"),
                    dict(conversation_id="chat:key-03")]:
            self.assertIsNone(record_linking.dashboard_resume(row, [self.a, self.b]))
        self.assertIsNone(record_linking.dashboard_resume(
            dict(conversation_key="key-01"), [self.a, dict(self.b, conversation_key="key-01")]))

    def test_chat_and_native_id_resolve_matching_resume(self):
        self.assertEqual(record_linking.dashboard_resume(
            dict(conversation_id="chat:key-02"), [self.a, self.b]), self.b)
        self.assertEqual(record_linking.dashboard_resume(
            dict(candidate_uid="uid-01"), [self.b, self.a]), self.a)
        self.assertIsNone(record_linking.dashboard_resume(
            dict(candidate_uid="uid-01"), [dict(self.a, resume_image_path=None)]))
