"""Check real publication filtering with local fake BOSS and platform objects."""
import threading
import unittest

import test_reply_followup_engine as replies
import test_electron_greeting_loop as greetings
from hosting_sidecar.server import SidecarServer, platform_mod


class PublishedReplyScopeTests(unittest.TestCase):
    def setUp(self):
        self.r = replies.ManualCooldownTests()
        self.r.setUp()
        self.addCleanup(self.r.doCleanups)
        self.ctrl = self.r.ctrl
        s = self.s = SidecarServer.__new__(SidecarServer)
        s._lock = threading.RLock()
        s.platform_client = self.ctrl.platform_client
        self.item = s.platform_client._daily_mappings[0]
        self.title = self.item["boss_published_title"]
        s._published_jobs_date = platform_mod._china_today_iso()
        s._published_jobs_meta = dict(ok=True, source="job_management", management_confirmed=True,
                                      account_label="示例账号", boss_account_id="acct")
        s._published_jobs = [dict(status="active", title="示例在招岗", boss_job_id="new")]
        self.ctrl.boss_job_recruiting_status = s._boss_job_recruiting_status
        self.ctrl.reply_mapping_current = s._reply_mapping_current
        self.ctrl.project_reply_mapping = s._project_reply_mapping
        self.ctrl.reply_title_cards = s._reply_title_cards
        self.ctrl.boss_job_title_is_ambiguous = s._boss_job_title_is_ambiguous

    def resolve(self):
        return self.ctrl._resolve_job_mapping(self.title)

    def test_absent_daily_and_active_mapping_cannot_open_dialog(self):
        self.assertEqual(self.resolve()["unmapped_reason"], "job_closed")
        result = self.ctrl.process_unread_round(trigger="after_candidate")
        self.assertTrue(result["outcomes"])
        self.assertFalse(self.r.boss.opened_conv_ids)
        self.s.platform_client._daily_mappings.clear()
        self.assertEqual(self.resolve()["unmapped_reason"], "job_closed")

    def test_absence_requires_verified_today_inventory(self):
        for change in [dict(partial=True), dict(paging=dict(complete=False)), dict(ok=False),
                       dict(management_confirmed=False), dict(source="recommend_dropdown")]:
            with self.subTest(change=change):
                old = self.s._published_jobs_meta
                self.s._published_jobs_meta = {**old, **change}
                self.assertTrue(self.resolve()["mapped"])
                self.s._published_jobs_meta = old
        self.s._published_jobs_date = "2000-01-01"
        self.assertTrue(self.resolve()["mapped"])

    def test_manual_mapping_alias_and_native_id(self):
        self.item["boss_job_key"] = "manual:1"
        self.assertTrue(self.resolve()["mapped"])
        self.item["boss_job_key"] = "title:" + self.title
        self.s._published_jobs[0]["title_aliases"] = [self.title]
        self.assertTrue(self.resolve()["mapped"])
        self.item["boss_job_id"] = "old"
        self.assertEqual(self.resolve()["unmapped_reason"], "job_closed")
        self.item["boss_job_id"] = "new"
        self.assertTrue(self.resolve()["mapped"])
        self.s._published_jobs[0]["status"] = "closed"
        self.assertEqual(self.resolve()["unmapped_reason"], "job_closed")

    def test_daily_cache_and_reopening_invalidate_retained_badge(self):
        self.s._restore_daily_jobs(dict(jobs=dict(ok=True, source="job_management", jobs=[])))
        self.assertEqual(self.resolve()["unmapped_reason"], "job_closed")
        g = greetings.ElectronGreetingLoopTests()
        g.setUp()
        self.addCleanup(g.tearDown)
        loop, _ = g._loop_with_job_badge(1)
        loop._reply_publications_scope = self.s._reply_publications_scope
        loop._retained_job_badge = 1
        loop._retained_job_scope = loop._reply_badge_scope()
        self.assertIsNotNone(loop._retained_job_scope)
        self.assertIsNone(loop._pending_reply_badge("after_candidate"))
        self.s._published_jobs.append(dict(title=self.title, status="active"))
        self.assertEqual(loop._pending_reply_badge("after_candidate"), 1)
        self.assertTrue(self.resolve()["reply_enabled"])
