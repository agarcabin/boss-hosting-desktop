"""Offline protocol checks for greeting and reply handoffs."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import combined_run as scheduler
import ledger
import run_admission
import run_safety


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = ledger.connect(self.root / "ledger.sqlite3")
        self.addCleanup(self.db.close)
        self.db.execute(
            "INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, admission_build_id) "
            "VALUES('run-test', '2026-12-08T00:00:00Z', '2026-12-09T00:00:00Z', 3, 'sample.md', 'hash', ?)",
            (run_admission.BUILD_ID,)
        )
        self.db.execute(
            "INSERT INTO run_control(run_id,state,updated_at) VALUES('run-test','running','2026-12-08T00:00:00Z')"
        )
        paths = patch.object(scheduler, "workflow_dir", return_value=self.root)
        paths.start()
        self.addCleanup(paths.stop)
        scheduler.enable(self.db, "run-test", "示例公司", "示例岗位")
        self.adapter = Mock()
        self.run = scheduler.CombinedRun.create(self.db, "run-test", self.adapter)
        self.run.reply_dir = self.root / "reply"
        self.run.process = Mock()
        self.run.process.poll.return_value = None
        self.run.launched_at = time.time()

    def state(self, mode, **extras):
        value = {"mode": mode, "updated_at": time.time(), **extras}
        scheduler.write_json(self.run.reply_dir / "state.json", value)

    def park(self, **extras):
        self.state("parked", can_yield=True, account="account-1", date=scheduler.today(),
                   mapping_version="verified", **extras)

    def action(self):
        return scheduler.read_json(self.run.reply_dir / "command.json")

    def test_mapping_precedes_greeting_and_parked_reply_restores_list(self):
        self.run.resume_list = True
        self.state("mapping", detail="waiting")
        self.assertEqual(self.run.tick()["state"], "combined_mapping")
        self.adapter.restore_recommendations.assert_not_called()
        self.park()
        self.assertIsNone(self.run.tick())
        self.adapter.restore_recommendations.assert_called_once_with()
        self.assertTrue(self.run.watching.is_set())

    def test_signal_requires_boundary_and_a_fresh_parked_ack(self):
        self.park()
        self.run.scan_due = time.monotonic() + 20
        self.assertIsNone(self.run.tick())
        scheduler.write_json(self.run.signals_path, {"generation": 1, "healthy": True})
        self.assertIsNone(self.run.guard_candidate())
        self.assertEqual(self.action(), {})
        self.assertEqual(self.run.tick()["state"], "combined_switching")
        action = self.action()
        self.assertEqual(action["action"], "reply")
        self.assertEqual(self.run.tick()["state"], "combined_switching")
        self.adapter.restore_recommendations.assert_not_called()
        self.state("quiet", command_id=action["id"], quiet_seconds=1)
        self.assertEqual(self.run.tick()["state"], "combined_quiet")
        self.park(command_id=action["id"])
        self.assertIsNone(self.run.tick())
        self.adapter.restore_recommendations.assert_called_once_with()

    def test_pause_and_stop_do_not_return_page_during_active_reply(self):
        self.state("reply")
        scheduler.submit_command("run-test", "pause", self.db)
        self.assertEqual(self.run.tick()["state"], "paused")
        self.assertEqual(self.action()["action"], "pause")
        scheduler.submit_command("run-test", "stop", self.db)
        self.assertEqual(self.run.tick()["state"], "combined_stopping")
        self.assertEqual(self.action()["action"], "stop")
        self.adapter.restore_recommendations.assert_not_called()
        self.run.process.poll.return_value = 0
        self.assertEqual(self.run.tick()["state"], "stopped")

    def test_finished_greetings_stay_in_listening_mode(self):
        self.park()
        self.assertEqual(self.run.tick(greeting_finished=True)["state"], "combined_listening")
        self.run.scan_due = time.monotonic() - 1
        self.assertEqual(self.run.tick(greeting_finished=True)["state"], "combined_listening")
        self.assertEqual(self.action()["action"], "reply")
        self.adapter.restore_recommendations.assert_not_called()

    def test_expired_mapping_does_not_grant_another_candidate(self):
        self.state("parked", can_yield=True, account="account-1", date="2000-01-01")
        self.assertEqual(self.run.tick()["state"], "combined_switching")
        self.assertEqual(self.action()["action"], "settings")
        self.adapter.restore_recommendations.assert_not_called()

    def test_recovery_rejects_different_account_before_candidate_actions(self):
        self.run.mapping = {"target": self.run.target, "date": scheduler.today(),
                            "version": "verified", "account": "other-account"}
        self.park()
        self.assertEqual(self.run.guard_candidate()["state"], "combined_blocked")
        self.assertFalse(self.run.greeting_leased)

    def test_stop_finalizes_only_after_reply_worker_closes(self):
        import stop_controller
        import workflow_runner

        run_safety.request_stop(self.db, "run-test", "manual_stop")
        with patch.object(stop_controller, "finalize", return_value=self.root / "report.xlsx") as finalize:
            self.assertIsNone(
                workflow_runner.finalize_combined_stop(
                    self.db, "run-test", self.root, worker_closed=False))
            finalize.assert_not_called()
            workflow_runner.finalize_combined_stop(
                self.db, "run-test", self.root, worker_closed=True)
        finalize.assert_called_once()


if __name__ == "__main__":
    unittest.main()
