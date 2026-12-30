"""Temporary synthetic mappings only. No application state or network access."""
import copy
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import startup_cloud_cache as cache


class CloudPreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.today = datetime.now(cache._CHINA).date().isoformat()
        self.key = (self.today, "platform-person-1", "workbench:sample-1")
        self.catalog = {"items": [{
            "company_id": 7, "company_name": "示例企业", "jobs": [
                {"job_id": 10, "title": "示例岗位", "status": "paused",
                 "wordbook": {"sample": "omit-me"}, "rag_ready": True},
            ],
        }]}
        self.mappings = {"source": "cloud", "mapping_date": self.today, "items": [{
            "job_id": "10", "company_id": 7, "boss_published_title": "合成标题",
            "company_name": "旧企业", "cloud_job_name": "旧岗位", "auto_reply": True,
            "greet_target": 12, "boss_account_label": "omit-label",
        }]}
        self.dpapi = patch.multiple(cache.secrets_dpapi,
                                    dpapi_protect=lambda b: b[::-1], dpapi_unprotect=lambda b: b[::-1])
        self.dpapi.start()
        self.addCleanup(self.dpapi.stop)

    def save(self):
        return cache.save(self.root, self.key, self.catalog, self.mappings)

    def load(self):
        return cache.load(self.root, self.key)

    def test_only_current_catalog_labels_and_no_permissions(self):
        before = copy.deepcopy(self.mappings)
        self.assertTrue(self.save())
        self.assertEqual(before, self.mappings)
        data = self.load()
        self.assertEqual(set(data), {"read_only", "saved_at", "items"})
        self.assertIs(data["read_only"], True)
        self.assertEqual(data["items"], [{"boss_published_title": "合成标题",
                                         "company_name": "示例企业", "job_title": "示例岗位"}])
        plain = next(self.root.glob("*.bin")).read_bytes()[::-1]
        for excluded in [b"omit-", b"greet_target", b"wordbook", b"auto_reply", b"rag_ready",
                         b"platform-person", b"workbench:sample"]:
            self.assertNotIn(excluded, plain)

    def test_rejects_cross_account_previous_day_and_incomplete_scope(self):
        self.assertTrue(self.save())
        yesterday = (datetime.now(cache._CHINA).date() - timedelta(days=1)).isoformat()
        for k in [None, (), ("", "", ""), (self.today, "", "x"), (self.today, "x", "workbench:"),
                  (self.today, self.key[1], "workbench:sample-2"),
                  (self.today, self.key[1], "account:other"), (self.today, "other", self.key[2]),
                  (yesterday, *self.key[1:])]:
            self.assertIsNone(cache.load(self.root, k))
        self.assertFalse(cache.save(self.root, (yesterday, *self.key[1:]), self.catalog, self.mappings))
        self.assertTrue(self.load())
        other = (*self.key[:2], "workbench:sample-2")
        self.assertTrue(cache.save(self.root, other, self.catalog, self.mappings))
        self.assertIsNone(self.load())
        self.assertEqual(len(list(self.root.glob("*.bin"))), 1)

    def test_catalog_mismatch_and_stale_mapping_never_shown(self):
        row = self.mappings["items"][0]
        self.mappings["items"].extend([
            dict(row, company_id=8), dict(row, mapping_date="2000-01-01"),
            dict(row, cloud_job_id=11), dict(row, mapping_invalid=True),
            dict(row, job_id=99),
        ])
        self.assertTrue(self.save())
        self.assertEqual(len(self.load()["items"]), 1)
        self.mappings["items"].clear()
        self.assertTrue(self.save())
        self.assertFalse(self.load()["items"])

    def test_unconfirmed_or_failed_writes_keep_previous_snapshot(self):
        self.assertTrue(self.save())
        before = self.load()
        for bad in [dict(self.mappings, source="local_cache"), dict(self.mappings, ok=False),
                    dict(self.mappings, read_only=True), dict(self.mappings, mapping_date="2000-01-01"),
                    dict(self.mappings, items=None)]:
            self.assertFalse(cache.save(self.root, self.key, self.catalog, bad))
        with patch.object(cache.secrets_dpapi, "dpapi_protect", side_effect=OSError):
            self.assertFalse(self.save())
        with patch.object(cache.secrets_dpapi, "_atomic_write_bytes", side_effect=OSError):
            self.assertFalse(self.save())
        self.catalog["items"] *= 2
        self.assertFalse(self.save())
        self.assertEqual(self.load(), before)

    def test_corruption_version_and_expiry_are_cache_misses(self):
        self.assertIsNone(self.load())
        self.assertTrue(self.save())
        path = next(self.root.glob("*.bin"))
        data = json.loads(path.read_bytes()[::-1])
        for bad in [dict(data, version=999), dict(data, saved_at="2000-01-01T23:59:59+08:00"),
                    dict(data, items=[{}]), dict(data, key=["other"]), {}]:
            path.write_bytes(json.dumps(bad).encode()[::-1])
            self.assertIsNone(self.load())
        path.write_bytes(b"broken")
        self.assertIsNone(self.load())
        with patch.object(cache.secrets_dpapi, "dpapi_unprotect", side_effect=OSError):
            self.assertIsNone(self.load())

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_dpapi_round_trip_on_synthetic_data(self):
        self.dpapi.stop()
        self.key = (*self.key[:2], "account:synthetic")
        self.assertTrue(self.save())
        path = next(self.root.glob("*.bin"))
        self.assertNotIn("合成标题".encode(), path.read_bytes())
        self.assertEqual(self.load()["items"][0]["job_title"], "示例岗位")


if __name__ == "__main__":
    unittest.main()
