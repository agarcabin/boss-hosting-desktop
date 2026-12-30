"""Only synthetic conversations and temporary settings. No live BOSS or cloud."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest

import test_reply_followup_engine as fixtures


class Followup107(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.now = datetime(2026, 12, 18, 16, 0, tzinfo=fixtures.CN_TZ)
        self.platform = fixtures._FakePlatform()
        self.job = self.platform._daily_mappings[0]
        self.title = self.job["boss_published_title"]
        self.boss = fixtures._ScriptedBossAdapter([[{
            "conversation_id": "fake-001", "native_conversation_id": "fake-001",
            "candidate_name": "甲示例", "job_title": self.title, "date": "15:45",
            "preview": "请问工资怎么算？", "followup_state": "we_unreplied",
        }]], {"fake-001": fixtures._make_dialog("fake-001", "甲示例", self.title, [
            {"id": "w1", "role": "candidate", "text": "请问工资怎么算？", "kind": "text"},
        ])})
        self.server = fixtures.Task4SchedulingAndIPCTests()._make_server(
            self.root, boss=self.boss, platform=self.platform)
        self.addCleanup(self.server.shutdown, timeout_seconds=.3)
        self.ctrl = self.server.followup_controller
        self.ctrl._clock = lambda: self.now
        self.ctrl._sleep = lambda _: None
        self.ctrl.auto_reply._sleep = lambda _: None

    def test_permission_independent_and_persisted(self):
        for reply, follow in ((True, False), (False, True)):
            self.server._rpc_platform_job_configs_save({"items": [
                dict(self.job, auto_reply=reply, auto_followup=follow),
            ]})
            saved = self.platform._local_job_configs[0]
            self.assertEqual((saved["auto_reply"], saved["auto_followup"]), (reply, follow))
            self.job.update(saved)
            row = self.server._rpc_platform_job_configs_get({})["items"][0]
            self.assertEqual((row["auto_reply"], row["auto_followup"]), (reply, follow))

    def test_optout_before_open_and_legacy_default(self):
        self.assertTrue(self.ctrl.auto_reply._resolve_job_mapping(self.title)["auto_followup"])
        self.job.update(auto_reply=False)
        self.assertFalse(self.ctrl.auto_reply._resolve_job_mapping(self.title)["auto_followup"])
        self.job.update(auto_reply=True, auto_followup=False)
        self.ctrl.run_once()
        self.assertEqual(self.boss.opened_conv_ids, [])
        self.assertEqual(self.boss.sent_batches, [])

    def test_followup_without_automatic_reply(self):
        self.job.update(auto_reply=False, reply_enabled=False, auto_followup=True)
        self.ctrl.run_once()
        self.assertEqual(self.boss.opened_conv_ids, ["fake-001"])
        self.assertEqual(len(self.boss.sent_batches), 1)
        self.assertFalse(self.ctrl.auto_reply._resolve_job_mapping(self.title)["reply_enabled"])

    def test_recheck_after_open(self):
        self.boss.on_open_hook = lambda _: self.job.update(auto_followup=False)
        self.ctrl.run_once()
        self.assertEqual(self.boss.opened_conv_ids, ["fake-001"])
        self.assertEqual(self.boss.sent_batches, [])

    def test_settings_default_range_and_reload(self):
        cfg = self.ctrl.get_config()
        self.assertFalse(cfg["followup_interval_enabled"])
        self.assertEqual(cfg["followup_interval_hours"], 2)
        self.server._rpc_followup_config_save({"followup_interval_enabled": True, "followup_interval_hours": 4})
        restored = fixtures.fr.read_followup_config(fixtures._make_provider(self.root))
        self.assertTrue(restored["followup_interval_enabled"])
        self.assertEqual(restored["followup_interval_hours"], 4)
        for invalid in (True, 1.5, "3", 0, -1, 169):
            with self.assertRaises(ValueError):
                self.ctrl.save_config({"followup_interval_hours": invalid})

    def tick(self, minutes, boundary=False):
        return self.ctrl.check_scheduled_trigger(
            now_dt=self.now + timedelta(minutes=minutes), greeting_boundary=boundary)

    def fake_rounds(self):
        self.ctrl.save_config({"followup_interval_enabled": True})
        self.rounds = []
        self.ctrl.start = lambda *, trigger: self.rounds.append(trigger) or {"ok": True}
        self.ctrl.interval_session_fn = lambda: "test-run"
        self.assertFalse(self.tick(0)["triggered"])

    def test_hosting_required_busy_and_no_catchup_burst(self):
        self.fake_rounds()
        self.assertFalse(self.tick(119)["triggered"])
        self.ctrl._is_busy_fn = lambda: True
        self.assertTrue(self.tick(120)["queued"])
        self.assertTrue(self.tick(121, True)["triggered"])
        self.assertFalse(self.tick(122, True)["triggered"])
        self.ctrl._is_busy_fn = lambda: False
        self.assertTrue(self.tick(800)["triggered"])
        self.assertFalse(self.tick(801)["triggered"])
        self.ctrl.interval_session_fn = lambda: ""
        self.assertFalse(self.tick(1000)["triggered"])
        self.ctrl.interval_session_fn = lambda: "new-run"
        self.assertFalse(self.tick(1100)["triggered"])
        self.assertEqual(self.rounds, ["interval", "interval"])

    def test_daily_interval_collision_thread_safe(self):
        self.fake_rounds()
        self.ctrl.save_config({"followup_at_time_enabled": True, "followup_at_time": "18:00"})
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.tick, [120] * 6))
        self.assertEqual(sum(r["triggered"] for r in results), 1)
        self.assertEqual(self.rounds, ["scheduled"])
        self.assertTrue(self.tick(240)["triggered"])
        self.assertEqual(self.rounds, ["scheduled", "interval"])

    def test_disable_clears_pending_and_guest_blocked(self):
        self.fake_rounds()
        self.platform.is_guest = True
        self.assertFalse(self.tick(120)["triggered"])
        self.platform.is_guest = False
        self.ctrl.save_config({"followup_interval_enabled": False})
        self.assertFalse(self.tick(122, True)["triggered"])
        self.assertFalse(self.ctrl.interval_pending)
        self.assertEqual(self.rounds, [])
