"""Optional cross-workspace D01/D02 check against an isolated platform SQLite fixture."""
from contextlib import contextmanager
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

import platform_client as pc


class DesktopPerformancePlatformContractTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("D01_PLATFORM_TEST_ROOT"), "requires local platform checkout")
    def test_actual_desktop_json_against_platform_database(self):
        root = Path(os.environ["D01_PLATFORM_TEST_ROOT"]).resolve()
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
            "PLATFORM_DATA_DIR": temp, "DATABASE_URL": "", "PLATFORM_DATABASE_URL": "",
        }), patch.object(sys, "path", [str(root), *sys.path]):
            spec = importlib.util.spec_from_file_location("d01_platform_fixture", root / "tests/conftest.py")
            fixture = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fixture)
            with contextmanager(fixture.app_and_users.__wrapped__)(Path(temp)) as test:
                self._verify_contract(test, Path(temp))

    def _verify_contract(self, fixture, path):
        platform = fixture["client"]
        auth = fixture["desktop_headers"]("recruiter_a")
        posted = []
        fail_next = False
        legacy = False

        def urlopen(request, **_kwargs):
            nonlocal fail_next
            url = urlsplit(request.full_url)
            self.assertEqual(url.hostname, "127.0.0.1")
            target = url.path + ("?" + url.query if url.query else "")
            if target == "/openapi.json" and legacy:
                raise HTTPError(request.full_url, 404, "legacy", {}, io.BytesIO(b"{}"))
            if request.method == "POST":
                posted.append(json.loads(request.data))
                if fail_next:
                    fail_next = False
                    raise HTTPError(request.full_url, 503, "retry", {}, io.BytesIO(b"{}"))
            response = platform.request(request.method, target, content=request.data, headers=dict(request.headers))
            if response.status_code >= 400:
                raise HTTPError(request.full_url, response.status_code, "", {}, io.BytesIO(response.content))
            return io.BytesIO(response.content)

        def desktop(retry_path=None):
            client = pc.PlatformClient("http://127.0.0.1:8090", in_memory=True, retry_queue_path=retry_path)
            client._access_token = auth["Authorization"].split()[1]
            client._user = {"username": "recruiter_a"}
            return client

        counts = dict.fromkeys(pc._PERFORMANCE_COUNTS, 0)
        day = "2026-12-13"
        queue_path = path / "performance-retry.json"
        first = desktop(queue_path)
        second = desktop()

        def send(client, row, *, date=day, captured=day, label="Sample recruiter"):
            return client.ingest_daily_performance(
                stat_date=date, captured_stat_date=captured, boss_account_label=label,
                boss_account_id="sample-account", records=[{"scope_type": "all_jobs", **row}],
            )

        with patch("platform_client.urllib.request.urlopen", side_effect=urlopen):
            partial = {"collection_status": "partial", "viewed_me": 0, "chatted_by_me": 9,
                       "resumes_received": 100, "metric_status": {"resumes_received": "unreadable"}}
            legacy = True
            self.assertEqual(send(first, partial)["code"], "performance_extended_protocol_unavailable")
            self.assertEqual(posted, [])
            legacy = False
            result = send(first, partial)
            self.assertEqual(set(result["results"][0]["metric_coverage"]), {"viewed_me", "chatted_by_me"})
            self.assertNotIn("resumes_received", posted[-1]["records"][0])
            self.assertEqual(send(first, partial, captured="2026-12-12")["code"], "performance_date_mismatch")
            self.assertEqual(len(posted), 1)
            wrong = platform.post("/api/v1/performance/daily/ingest", headers=auth,
                                  json={**posted[-1], "captured_stat_date": "2026-12-12"})
            self.assertEqual(wrong.status_code, 422)

            complete = {"collection_status": "success", **counts, "viewed_me": 777, "resumes_received": 6}
            fail_next = True
            self.assertTrue(send(first, complete)["queued"])
            pending_snapshot = posted[-1]
            restarted = desktop(queue_path)
            self.assertEqual(restarted.flush_retry_queue()["succeeded"], 1)
            self.assertEqual(posted[-1], pending_snapshot)
            self.assertEqual(restarted.flush_retry_queue()["succeeded"], 0)

            replay = send(second, complete, label="Renamed recruiter")
            retained = replay["items"][0]
            self.assertEqual(replay["created_count"], 0)
            self.assertEqual((retained["viewed_me"], retained["chatted_by_me"], retained["resumes_received"]), (0, 9, 6))
            self.assertEqual(len(replay["results"][0]["metric_coverage"]), len(counts))
            failed = send(second, {"collection_status": "failed", **counts}, captured=None)["items"][0]
            self.assertEqual(failed["last_successful_sync_at"], retained["last_successful_sync_at"])
            self.assertEqual(failed["chatted_by_me"], 9)
            self.assertIsNone(posted[-1]["captured_stat_date"])
            self.assertTrue(set(counts).isdisjoint(posted[-1]["records"][0]))
            zero = send(second, {"collection_status": "success", **counts},
                        date="2026-12-12", captured="2026-12-12")["items"][0]
            self.assertEqual(set(zero["metric_coverage"]), set(counts))
            self.assertTrue(all(zero[key] == 0 for key in counts))

            job = {**complete, "scope_type": "per_job", "boss_job_id": "sample-job", "boss_job_title": "Example job"}
            first_job = send(first, job)
            renamed = send(second, {**job, "boss_job_title": "Renamed job"}, label="Renamed recruiter")
            self.assertEqual(renamed["items"][0]["id"], first_job["items"][0]["id"])
            self.assertEqual(renamed["results"][0]["boss_job_id"], "sample-job")
