from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest

from greeting_quotas import GreetingQuotas, account_key


class GreetingQuotaTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "quota.sqlite3"
        self.day = date(2026, 12, 15)
        self.store = self.open_store()

    def open_store(self):
        return GreetingQuotas(self.path, lambda: self.day)

    def test_resume_and_restart_preserve_original_goal(self):
        self.assertEqual(self.store.snapshot("account-a", "job-a")["target"], 0)
        self.store.set_target("account-a", "job-a", 35)
        for index in range(10):
            token, reason = self.store.reserve("account-a", "job-a", f"fixture-{index}")
            self.assertIsNone(reason)
            self.assertTrue(self.store.resolve("account-a", token, "sent"))
            self.assertFalse(self.store.resolve("account-a", token, "sent"))
        restarted = self.open_store()
        for store in (self.store, restarted):
            quota = store.snapshot("account-a", "job-a")
            self.assertEqual((quota["target"], quota["completed"], quota["remaining"]), (35, 10, 25))
        for index in range(10, 35):
            token, _ = restarted.reserve("account-a", "job-a", f"fixture-{index}")
            restarted.resolve("account-a", token, "sent")
        self.assertEqual(restarted.reserve("account-a", "job-a", "extra"), (None, "job_quota_reached"))

    def test_account_job_day_and_failure_are_independent(self):
        self.store.set_target("account-a", "job-a", 3)
        self.store.set_target("account-a", "job-b", 2)
        token, _ = self.store.reserve("account-a", "job-a", "fixture")
        self.assertEqual(self.store.reserve("account-a", "job-b", "fixture"), (None, "greeting_receipt_pending"))
        self.assertIsNone(self.store.snapshot("account-b", "job-a")["pending"])
        self.day += timedelta(days=1)
        self.assertTrue(self.store.resolve("account-a", token, "sent"))
        self.assertEqual(self.store.snapshot("account-a", "job-a")["remaining"], 3)
        self.day -= timedelta(days=1)
        self.assertEqual(self.store.snapshot("account-a", "job-a")["remaining"], 2)
        self.assertEqual(self.store.reserve("account-a", "job-a", "fixture"), (None, "already_greeted"))
        token, _ = self.store.reserve("account-a", "job-b", "fixture")
        self.store.resolve("account-a", token, "not-sent")
        self.assertEqual(self.store.snapshot("account-a", "job-b")["remaining"], 2)
        with self.assertRaisesRegex(ValueError, "greeting_receipt_conflict"):
            self.store.resolve("account-a", token, "sent")

    def test_target_edit_is_absolute_and_invalid_input_does_not_mutate(self):
        self.store.set_target("account-a", "job-a", 3)
        token, _ = self.store.reserve("account-a", "job-a", "fixture")
        self.store.resolve("account-a", token, "sent")
        for value in (-1, 501, 1.5, "35", "", None, True):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "invalid_daily_target"):
                self.store.set_target("account-a", "job-a", value)
        self.assertEqual(self.store.snapshot("account-a", "job-a")["target"], 3)
        self.assertEqual(self.store.set_target("account-a", "job-a", 0)["remaining"], 0)
        self.assertEqual(self.store.reserve("account-a", "job-a", "other"), (None, "job_quota_reached"))
        self.assertEqual(self.store.set_target("account-a", "job-a", 4)["remaining"], 3)

    def test_native_publication_alias_survives_restart_and_remap(self):
        self.store.set_target("account-a", "original-alias", 3)
        self.assertEqual(self.store.job_key("account-a", "original-alias", "publication-a"), "original-alias")
        restart = self.open_store()
        self.assertEqual(restart.job_key("account-a", "original-alias", None), "original-alias")
        self.assertEqual(restart.job_key("account-a", "new-alias", "publication-a"), "original-alias")
        self.assertEqual(restart.job_key("account-a", "original-alias", "publication-b"), "publication-b")
        self.assertEqual(restart.snapshot("account-a", "publication-b")["target"], 0)
        self.assertNotEqual(account_key("https://example.invalid", {"id": 1}),
                            account_key("https://example.invalid", {"id": 2}))

    def test_dispatch_rechecks_goal_and_day_after_reservation(self):
        self.store.set_target("account-a", "job-a", 2)
        sent, _ = self.store.reserve("account-a", "job-a", "first", defer_dispatch=True)
        self.assertIsNone(self.store.authorize_dispatch("account-a", sent))
        self.store.resolve("account-a", sent, "sent")
        pending, _ = self.store.reserve("account-a", "job-a", "second", defer_dispatch=True)
        restarted = self.open_store()
        self.assertEqual(restarted.set_target("account-a", "job-a", 1)["remaining"], 0)
        self.assertEqual(self.store.authorize_dispatch("account-a", pending), "job_quota_reached")
        self.assertIsNone(restarted.snapshot("account-a", "job-a")["pending"])

        restarted.set_target("account-a", "job-a", 2)
        pending, _ = self.store.reserve("account-a", "job-a", "second", defer_dispatch=True)
        self.day += timedelta(days=1)
        self.assertEqual(self.store.authorize_dispatch("account-a", pending), "quota_day_changed")
        self.assertEqual(restarted.snapshot("account-a", "job-a")["remaining"], 2)
        self.assertIsNone(restarted.reserve("account-a", "job-a", "second")[1])

    def test_restart_releases_only_reservations_that_never_reached_dispatch(self):
        self.store.set_target("account-a", "job-a", 2)
        reserved, _ = self.store.reserve("account-a", "job-a", "fixture", defer_dispatch=True)
        restarted = self.open_store()
        self.assertIsNone(restarted.snapshot("account-a", "job-a")["pending"])
        self.assertEqual(restarted.reserve("account-a", "job-a", "other")[1], "greeting_dispatch_busy")
        restarted.recover_unsent_reservations()
        self.assertEqual(self.store.authorize_dispatch("account-a", reserved), "greeting_receipt_pending")

        next_token, _ = restarted.reserve("account-a", "job-a", "fixture", defer_dispatch=True)
        self.assertIsNone(restarted.authorize_dispatch("account-a", next_token))
        restarted.recover_unsent_reservations()
        self.assertEqual(restarted.snapshot("account-a", "job-a")["pending"]["token"], next_token)

    def test_pending_is_person_scoped_reserved_slot_and_reconciles_only_on_own_job(self):
        s = self.store
        for job in ("a", "b"):
            s.set_target("acc", job, 3)
        first, _ = s.reserve("acc", "a", "one")
        second, _ = s.reserve("acc", "a", "two")
        self.assertEqual(s.snapshot("acc", "a")["remaining"], 1)
        self.assertEqual(s.snapshot("acc", "b")["remaining"], 3)
        self.assertEqual(s.reserve("acc", "b", "one")[1], "greeting_receipt_pending")
        with self.assertRaisesRegex(ValueError, "token_required"):
            s.resolve_pending("acc", "sent")
        self.assertEqual(s.pending_candidates("acc", "b", ["one"])[1], 0)
        self.assertEqual(s.pending_candidates("acc", "a", ["one"])[1], 1)
        self.assertEqual(s.pending_candidates("acc", "a", ["one"])[1], 0)
        self.assertEqual(s.snapshot("acc", "a")["completed"], 1)
        self.assertEqual(s.snapshot("acc", "a")["remaining"], 1)
        s.resolve_pending("acc", "not-sent", token=second)
        self.assertEqual(s.snapshot("acc", "a")["remaining"], 2)

    def test_previous_day_pending_no_new_day_hold_no_duplicate_dispatch(self):
        s = self.store
        s.set_target("acc", "a", 2)
        s.reserve("acc", "a", "one")
        self.day += timedelta(days=1)
        self.assertEqual(s.snapshot("acc", "a")["remaining"], 2)
        self.assertEqual(s.reserve("acc", "a", "one")[1], "greeting_receipt_pending")
        self.assertIsNone(s.reserve("acc", "a", "two")[1])
