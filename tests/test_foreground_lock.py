import sqlite3
import unittest
from unittest.mock import patch

import foreground_lock


class ForegroundLockTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT)")
        self.db.execute("CREATE TABLE run_control(run_id TEXT PRIMARY KEY,state TEXT)")
        self.addCleanup(self.db.close)
        self.current = 0

    def fake_get(self):
        return self.current

    def fake_set(self, value):
        self.current = int(value)

    def apply(self, run_id="run"):
        with patch.object(foreground_lock, "_get_timeout", self.fake_get), \
                patch.object(foreground_lock, "_set_timeout", self.fake_set), \
                patch.object(foreground_lock, "_write_registry", lambda value: None):
            return foreground_lock.apply(self.db, run_id)

    def restore(self, run_id="run"):
        with patch.object(foreground_lock, "_get_timeout", self.fake_get), \
                patch.object(foreground_lock, "_set_timeout", self.fake_set), \
                patch.object(foreground_lock, "_write_registry", lambda value: None):
            return foreground_lock.restore(self.db, run_id)

    def test_apply_and_restore_round_trip(self):
        result = self.apply()
        self.assertEqual(result["state"], "applied")
        self.assertEqual(result["original"], 0)
        self.assertEqual(self.current, foreground_lock.TARGET_TIMEOUT_MS)
        self.assertEqual(
            self.db.execute(
                "SELECT value FROM settings WHERE key=?", (foreground_lock.KEY_ORIGINAL,)
            ).fetchone()[0],
            "0",
        )

        again = self.apply()
        self.assertEqual(again["state"], "already_target")
        self.assertFalse(again["changed"])

        restored = self.restore()
        self.assertEqual(restored["state"], "restored")
        self.assertEqual(self.current, 0)
        self.assertIsNone(
            self.db.execute(
                "SELECT 1 FROM settings WHERE key=?", (foreground_lock.KEY_ORIGINAL,)
            ).fetchone()
        )

    def test_restore_never_overrides_another_run(self):
        self.apply("first")
        result = self.restore("second")
        self.assertEqual(result["state"], "owned_by_other_run")
        self.assertEqual(self.current, foreground_lock.TARGET_TIMEOUT_MS)

    def test_already_target_records_original(self):
        self.current = foreground_lock.TARGET_TIMEOUT_MS
        result = self.apply()
        self.assertEqual(result["state"], "already_target")
        self.assertEqual(
            self.db.execute(
                "SELECT value FROM settings WHERE key=?", (foreground_lock.KEY_ORIGINAL,)
            ).fetchone()[0],
            str(foreground_lock.TARGET_TIMEOUT_MS),
        )

    def test_recover_restores_stale_owner(self):
        self.apply("old")
        self.db.execute("INSERT INTO run_control VALUES (?,?)", ("old", "stopped"))
        self.db.commit()
        with patch.object(foreground_lock, "_get_timeout", self.fake_get), \
                patch.object(foreground_lock, "_set_timeout", self.fake_set), \
                patch.object(foreground_lock, "_write_registry", lambda value: None):
            result = foreground_lock.recover(self.db)
        self.assertEqual(result["state"], "restored")
        self.assertEqual(self.current, 0)

    def test_recover_keeps_active_owner(self):
        self.apply("active")
        self.db.execute("INSERT INTO run_control VALUES (?,?)", ("active", "running"))
        self.db.commit()
        with patch.object(foreground_lock, "_get_timeout", self.fake_get), \
                patch.object(foreground_lock, "_set_timeout", self.fake_set), \
                patch.object(foreground_lock, "_write_registry", lambda value: None):
            result = foreground_lock.recover(self.db)
        self.assertEqual(result["state"], "active_run_owns")
        self.assertEqual(self.current, foreground_lock.TARGET_TIMEOUT_MS)


if __name__ == "__main__":
    unittest.main()
