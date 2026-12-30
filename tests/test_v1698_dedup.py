"""Cross-job resume visits. Only in-memory BOSS fixtures and temporary databases."""
import dataclasses
import re
import unittest
from unittest.mock import Mock

import electron_greeting_loop as egl
import test_electron_greeting_loop as fixture


class CrossJobResumeTests(unittest.TestCase):
    def setUp(self):
        base = fixture.ElectronGreetingLoopTests()
        base.setUp()
        self.addCleanup(base.tearDown)
        self.store = egl.GreetingQuotas(base.tmp_dir / "quota.sqlite3")
        for job in ("job-a", "job-b"):
            self.store.set_target("account-a", job, 1)
        profile = fixture._write_job_md(base.tmp_dir, min_view_s=0)
        self.boss = fixture._MockBossHarness([
            fixture._CandidateFixture(
                label, ["电子测试 3年"], "五年电子测试与产线检验经验，熟练操作万用表、示波器执行检验标准。"
            ) for label in ("first", "next")
        ])
        self.loop = base._quota_loop(profile, self.boss, self.store, ["job-a", "job-b"])
        self.first, self.other = self.boss._cards
        self.first.native_geek_id = "geek-private-first"
        self.other.native_geek_id = "geek-private-next"
        self.first.native_account_id = self.other.native_account_id = "private-account"
        self.boss.read_bound_native_account_id = lambda: "private-account"
        self.boss.extract_recommend_cards = lambda: (
            [self.first] if self.loop.boss_job_title == "job-a" else [self.first, self.other]
        )
        original = self.boss._build_overlay

        def identified(cand):
            ov = original(cand)
            ov.native_account_id = "private-account"
            ov.native_geek_id = "geek-private-" + cand.label
            return ov

        self.boss._build_overlay = identified
        self.messages = []
        self.loop._on_log = lambda entry: self.messages.append(entry["message"])

    def test_two_real_quota_jobs_open_same_name_different_people_once_each(self):
        result = self.loop.run()
        self.assertEqual(result.stop_reason, "job_quotas_finished", self.messages[-4:])
        self.assertEqual([x for x in self.boss.events_log if x.startswith("open:")], ["open:first", "open:next"])
        self.assertEqual((result.sent, result.electronic_opened), (2, 2))
        for job in ("job-a", "job-b"):
            self.assertEqual(self.store.snapshot("account-a", job)["completed"], 1)
        rows = [x for x in self.messages if "resume_visit " in x]
        self.assertEqual(len(rows), 3)
        self.assertIn("event=skip_open", rows[1])
        tags = [re.search(r"ref=(\w+)", s)[1] for s in rows]
        self.assertEqual(tags[0], tags[1])
        self.assertNotEqual(tags[0], tags[2])
        self.assertNotRegex(" ".join(rows), r"private|样例甲|合成工厂")

    def test_unopened_failed_attempt_does_not_block_other_job(self):
        self.boss.extract_recommend_cards = lambda: [self.first]
        self.loop._open_resume_overlay = Mock(return_value=None)
        self.loop._last_open_failure_reason = "resume_open_target_unavailable"
        self.boss.scroll_into_view = Mock(return_value={"ok": True})
        result = self.loop.run()
        self.assertEqual(result.sent, 0)
        self.assertEqual(self.loop._open_resume_overlay.call_count, 4)
        self.assertFalse(self.loop._opened_resumes)

    def test_only_same_identity_and_account_reused(self):
        self.loop._remember_open_resume(self.first, self.boss._build_overlay(self.boss.candidates[0]))
        self.assertTrue(self.loop._skip_opened_resume(dataclasses.replace(self.first, texts=["更新后"])))
        for changed in ({"native_identity_conflict": True}, {"native_geek_id": "other"},
                        {"native_account_id": "other"}, {"native_account_id": ""}, {"native_geek_id": ""}):
            self.assertFalse(self.loop._skip_opened_resume(dataclasses.replace(self.first, **changed)))

    def test_no_identity_collisions_for_name_and_demographics(self):
        plain = dataclasses.replace(self.first, native_geek_id="", texts=["样例甲", "27岁 本科 3年经验"])
        self.assertIsNone(egl._opened_resume_key(plain))
        rich = dataclasses.replace(plain, texts=plain.texts + ["2020-01至2022-02", "虚构甲电子科技公司"])
        ov = self.boss._build_overlay(self.boss.candidates[0])
        ov.native_geek_id = ""
        self.loop._remember_open_resume(rich, ov)
        self.assertTrue(self.loop._skip_opened_resume(dataclasses.replace(rich, texts=rich.texts + ["今日活跃"])))
        self.assertFalse(self.loop._skip_opened_resume(dataclasses.replace(rich, texts=rich.texts[:-1]+["虚构乙电子科技公司"])))
        self.assertFalse(self.loop._skip_opened_resume(plain))
        self.assertFalse(self.loop._skip_opened_resume(dataclasses.replace(rich, native_geek_id="other")))

    def test_old_run_cache_cleared_before_processing(self):
        self.loop._remember_open_resume(self.first, self.boss._build_overlay(self.boss.candidates[0]))
        self.loop.run()
        self.assertEqual([x for x in self.boss.events_log if x.startswith("open:")], ["open:first", "open:next"])
        logs = [s for s in self.messages if "event=opened" in s]
        self.assertEqual(len(logs), 3)
        self.assertNotEqual(logs[0], logs[1])

    def test_pending_receipt_is_not_reclassified_as_an_opened_resume(self):
        token, _ = self.store.reserve("account-a", "job-a", egl.candidate_fingerprint(self.first))
        self.assertTrue(token)
        result = self.loop.run()
        self.assertEqual(result.sent, 1)
        self.assertEqual(self.boss.open_clicks, 1)
        self.assertIn("open:next", self.boss.events_log)
        self.assertEqual(self.store.snapshot("account-a", "job-a")["held"], 1)
        self.assertFalse(any("event=skip_open" in row for row in self.messages))

    def test_weak_card_native_id_revealed_in_modal_never_double_sends(self):
        self.first.native_geek_id = ""
        result = self.loop.run()
        self.assertEqual(result.sent, 2, self.messages[-6:])
        self.assertEqual(self.boss.events_log.count("greet:first"), 1)
        self.assertEqual(self.boss.events_log.count("greet:next"), 1)
        self.assertTrue(any("event=skip_capture" in row for row in self.messages))

    def test_account_change_or_identity_conflict_cannot_enter_index(self):
        orig = self.boss._build_overlay(self.boss.candidates[0])
        for altered in ({"native_identity_conflict": True}, {"native_geek_id": "different"},
                        {"native_account_id": "other"}):
            self.loop._remember_open_resume(self.first, dataclasses.replace(orig, **altered))
        self.assertFalse(self.loop._opened_resumes)
