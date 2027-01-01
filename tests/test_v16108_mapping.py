"""Publication identity, display edits and reverse lookup, using local fixtures only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import json

from hosting_sidecar.server import platform_mod, protocol
from test_beta23_desktop_upgrades import _make_server


def card(title, native):
    return dict(key="boss-id:" + native, title=title, boss_job_id=native, status="active")


def config(job, **changes):
    return dict(dict(boss_job_key=job["key"], boss_published_title=job["title"],
                     boss_job_id=job["boss_job_id"], company_id=11, job_id=22,
                     cloud_job_id=22, auto_reply=True, auto_followup=False,
                     auto_greet=False, greet_target=0), **changes)


class Mapping108(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.srv = srv = _make_server(Path(tmp.name))
        self.addCleanup(srv.shutdown, timeout_seconds=.3)
        self.client = srv.platform_client
        self.ctrl = srv.auto_reply_controller
        self.ctrl.on_job_mappings_changed = Mock()
        self.client.sync_daily_mappings_batch = Mock(return_value={"ok": True})
        self.client._request_json = Mock(side_effect=AssertionError("unexpected network access"))
        self.job = card("半导体检验员", "j1")
        srv._published_jobs = [self.job]
        srv._published_jobs_date = platform_mod._china_today_iso()
        srv._published_jobs_meta = dict(ok=True, source="job_management", management_confirmed=True,
                                        boss_account_id="native-boss-acc-01", account_label="演示甲")
        self.resolve = self.ctrl._resolve_job_mapping

    def save(self, *items):
        return self.srv._rpc_platform_job_configs_save({"items": list(items)})

    def _hosting_inventory(self):
        jobs = [card("合成岗" + str(i), "open" + str(i)) for i in range(11)]
        self.srv._published_jobs = jobs
        saved = {j["key"]: config(j, auto_reply=i >= 2) for i, j in enumerate(jobs)}
        for i in range(142):
            old = card(jobs[i]["title"] if i < 3 else "历史岗" + str(i), "archive" + str(i))
            saved[old["key"]] = config(old, job_id=300, cloud_job_id=300)
        self.client._daily_mappings = saved
        self.client._active_mapping = config(card("之前的绑定", "prior"))
        self.srv._published_jobs_meta.update(partial=True)
        return jobs

    def test_142_only_nine_checked_cards_from_153_even_with_partial_inventory(self):
        jobs = self._hosting_inventory()
        for partial in (True, False):
            self.srv._published_jobs_meta.update(partial=partial)
            scope = self.srv._checked_reply_scope("schedule")
            self.assertEqual(len(scope), 9)
            pool = self.ctrl._reply_mapping_candidates()
            with self.ctrl._using_reply_scope(scope), patch.object(
                    self.client, "daily_mappings_list", side_effect=AssertionError("full list during polling")):
                self.assertEqual(set(self.ctrl._known_boss_job_titles()), {j["title"] for j in jobs[2:]})
                for title in ("合成岗0", "合成岗1", "历史岗55", "之前的绑定", "未登记岗"):
                    self.assertEqual(self.resolve(title, allow_active_fallback=True, mapping_pool=pool)
                                     ["unmapped_reason"], "reply_disabled")
                self.assertEqual(self.resolve("合成岗2")["boss_job_id"], "open2")
                self.assertEqual(self.resolve("合成岗2")["job_id"], 22)
            self.assertEqual(len(self.client.daily_mappings_list()), 153)

    def test_142_submission_is_the_ceiling_even_if_all_saved_switches_are_on(self):
        jobs = self._hosting_inventory()
        checked = config(jobs[2], boss_title_aliases=["历史岗55"])
        rows = [checked, config(jobs[3], auto_reply=False)]
        self.client._daily_mappings[jobs[2]["key"]]["boss_title_aliases"] = ["历史岗55"]
        scope = self.srv._make_reply_scope(rows)
        rows[1]["auto_reply"] = True
        checked["boss_published_title"] = "历史岗55"
        with self.ctrl._using_reply_scope(scope):
            self.assertEqual(self.ctrl._known_boss_job_titles(), ("合成岗2",))
            self.assertFalse(self.resolve("合成岗3")["mapped"])
            self.assertFalse(self.resolve("合成岗4")["mapped"])
            self.assertFalse(self.resolve("历史岗55")["mapped"])
        with self.ctrl._using_reply_scope(self.srv._make_reply_scope([rows[1]])):
            self.assertFalse(self.resolve("合成岗2")["mapped"])
            self.assertTrue(self.resolve("合成岗3")["mapped"])
        self.assertIsNone(self.ctrl._reply_scope.get())

    def test_142_changed_binding_account_switch_or_inventory_revokes_permission(self):
        job = self._hosting_inventory()[2]
        scope = self.srv._make_reply_scope([config(job)])
        row = self.client._daily_mappings[job["key"]]
        with self.ctrl._using_reply_scope(scope):
            guard = self.ctrl._mapping_recheck_guard(self.ctrl._platform_reply_session(), job["title"],
                                                      self.resolve(job["title"]), None)
            self.assertIsNone(guard())
            for target, change in ((row, dict(auto_reply=False)), (row, dict(job_id=80)),
                                   (row, dict(company_id=42)), (job, dict(status="closed")),
                                   (job, dict(source="retained")), (job, dict(title="改名后")),
                                   (self.srv._published_jobs_meta, dict(boss_account_id="changed"))):
                with patch.dict(target, change):
                    self.assertEqual(guard(), "mapping_changed")
            with patch.object(self.client, "reply_session_stamp", return_value=("another", 2)):
                self.assertFalse(self.resolve(job["title"])["mapped"])
            self.srv._published_jobs.remove(job)
            self.assertFalse(self.resolve(job["title"])["mapped"])

    def test_142_live_duplicate_cannot_be_disambiguated_by_switch(self):
        job = self._hosting_inventory()[2]
        self.srv._published_jobs.append(card(job["title"], "different"))
        with self.ctrl._using_reply_scope(self.srv._make_reply_scope([config(job)])):
            self.assertEqual(self.resolve(job["title"])["unmapped_reason"], "ambiguous_job_title")
        with self.ctrl._using_reply_scope(()):
            self.assertEqual(self.resolve(job["title"])["unmapped_reason"], "reply_disabled")

    def test_142_no_scope_no_navigation_no_restart_from_history(self):
        self._hosting_inventory()
        for scope in (None, ()):
            result = self.ctrl.process_unread_round(reply_scope=scope)
            self.assertFalse(result["navigated_chat"])
            self.assertEqual(result["reason"], "no_reply_mapping")
        with self.assertRaises(protocol.ProtocolError):
            self.ctrl.resume_standalone()
        self.srv._published_jobs = []
        with self.assertRaises(protocol.ProtocolError):
            self.srv._checked_reply_scope("reply_start")

    def test_142_scan_skips_old_and_unchecked_before_opening_and_never_queues_them(self):
        import test_reply_followup_engine as fixture
        case = fixture.ManualCooldownTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        jobs = self._hosting_inventory()
        actual = case.rows[1]["job_title"]
        jobs[2]["title"] = actual
        self.client._daily_mappings[jobs[2]["key"]] = config(jobs[2])
        scope = self.srv._make_reply_scope([config(jobs[2])])
        ctrl = case.ctrl
        ctrl.live_reply_bindings = self.srv._live_reply_bindings
        ctrl.reply_title_cards = self.srv._reply_title_cards
        ctrl.boss_job_recruiting_status = self.srv._boss_job_recruiting_status
        ctrl._queue_skipped_handoff = Mock()
        ctrl.platform_client.daily_mappings_list = Mock(side_effect=AssertionError("history scanned"))
        case.rows[0]["job_title"] = "历史岗55"
        case.rows[1]["job_title"] = "合成岗3"
        for _ in range(2):
            case.now += 180
            ctrl.process_unread_round(trigger="standalone_poll", reply_scope=scope)
        self.assertFalse(case.boss.opened_conv_ids)
        self.assertFalse(case.boss.sent_batches)
        ctrl._queue_skipped_handoff.assert_not_called()
        case.rows[1]["job_title"] = actual
        case.now += 180
        ctrl.process_unread_round(trigger="after_candidate", reply_scope=scope)
        self.assertEqual(case.boss.opened_conv_ids, [case.b])
        ctrl.platform_client.daily_mappings_list.assert_not_called()

    def test_142_explicit_start_never_reloads_unsubmitted_cards(self):
        jobs = self._hosting_inventory()
        s = self.srv
        s._prepare_hosting_display = Mock()
        self.ctrl.start_standalone = Mock()
        result = s._rpc_run_start({"job_configs": [config(jobs[2]), config(jobs[3], auto_reply=False)]})
        self.assertEqual(result["detail"], "reply_only_hosting_started")
        scope = self.ctrl.start_standalone.call_args.kwargs["reply_scope"]
        self.assertEqual([g.title for g in scope], [jobs[2]["title"]])
        self.assertTrue(self.client._daily_mappings[jobs[4]["key"]]["auto_reply"])
        self.assertEqual(len(self.client.daily_mappings_list()), 153)

    def test_142_schedule_and_reply_start_revalidate_saved_settings(self):
        self._hosting_inventory()
        s = self.srv
        self.client.verify_schedule_session = Mock()
        s._schedule_can_operate_account = Mock(return_value=True)
        s._prepare_hosting_display = Mock()
        self.ctrl.start_standalone = Mock()
        s._schedule_start_mode("reply_only", window_label="test", mode_label="test")
        scheduled = self.ctrl.start_standalone.call_args.kwargs["reply_scope"]
        self.assertEqual(len(scheduled), 9)
        s._rpc_reply_start({})
        self.assertEqual(self.ctrl.start_standalone.call_args.kwargs["reply_scope"], scheduled)

    def test_142_combined_and_handoff_pass_same_frozen_scope(self):
        import threading
        from types import SimpleNamespace
        jobs = self._hosting_inventory()
        s = self.srv
        scope = s._make_reply_scope([config(jobs[2])])
        cfg = SimpleNamespace(reply_scope=scope, auto_reply_enabled=True, reply_jobs_enabled=True,
                              platform_record_owner="", dry_run=False)
        s._build_llm_client = Mock()
        s._loop_factory = lambda **kw: SimpleNamespace(**kw, _stop_event=threading.Event(),
                                                       _pause_event=threading.Event())
        loop = s._build_greeting_loop(cfg, run_id="simulated")
        self.ctrl.process_unread_round = Mock()
        loop.auto_reply_handler("after_candidate")
        self.assertIs(self.ctrl.process_unread_round.call_args.kwargs["reply_scope"], scope)
        self.ctrl.start_standalone = Mock(return_value={"standalone_state": "running",
                                                       "latest_run_id": "handoff"})
        self.assertTrue(s._start_reply_after_greeting("simulated", loop, "target_reached"))
        self.assertIs(self.ctrl.start_standalone.call_args.kwargs["reply_scope"], scope)

    def test_142_no_implicit_reply_for_retained_or_manual_jobs(self):
        job = self._hosting_inventory()[2]
        self.srv._published_jobs.remove(job)
        manual = dict(config(job), boss_job_key="manual:demo", boss_job_id=None)
        self.client._daily_mappings["manual:demo"] = manual
        self.assertEqual(self.srv._make_reply_scope([config(job), manual]), ())
        self.assertEqual(self.srv._make_reply_scope([config(self.srv._published_jobs[3], auto_reply=False)]), ())

    def test_142_worker_keeps_original_scope_across_pause_and_resume(self):
        import threading
        jobs = self._hosting_inventory()
        scope = self.srv._make_reply_scope([config(jobs[2])])
        other = self.srv._make_reply_scope([config(jobs[3])])
        seen = threading.Event()
        def poll(**kw):
            self.assertEqual(kw["reply_scope"], scope)
            seen.set()
            return {"ok": True}
        self.ctrl.process_unread_round = Mock(side_effect=poll)
        self.addCleanup(self.ctrl.stop_standalone)
        self.ctrl.start_standalone(reply_scope=scope)
        self.assertTrue(seen.wait(2))
        self.ctrl.pause_standalone()
        with self.assertRaises(protocol.ProtocolError):
            self.ctrl.start_standalone(reply_scope=other)
        seen.clear()
        self.ctrl.resume_standalone()
        self.assertTrue(seen.wait(2))
        self.assertGreaterEqual(self.ctrl.process_unread_round.call_count, 2)

    def test_142_followup_worker_sees_only_current_followup_cards(self):
        import threading
        jobs = self._hosting_inventory()
        saved = self.client._daily_mappings
        saved[jobs[0]["key"]]["auto_followup"] = True
        saved["boss-id:archive55"]["auto_followup"] = True
        ctrl = self.srv.followup_controller
        seen = []
        done = threading.Event()
        def scan(**kwargs):
            seen.extend(self.ctrl._known_boss_job_titles())
            return {"state": "completed"}
        ctrl.run_once = Mock(side_effect=scan)
        ctrl.start(trigger="after_greeting", on_finished=lambda result: done.set())
        self.assertTrue(done.wait(2))
        self.assertEqual(seen, [jobs[0]["title"]])
        scope = self.srv._followup_scope()
        with self.ctrl._using_reply_scope(scope):
            self.assertTrue(self.resolve(jobs[0]["title"])["auto_followup"])
            self.assertFalse(self.resolve(jobs[0]["title"])["reply_enabled"])
            saved[jobs[0]["key"]]["auto_followup"] = False
            self.assertFalse(self.resolve(jobs[0]["title"])["mapped"])

    def test_platform_label_upgrade_allows_quota_save_and_keeps_receipts(self):
        c, s = self.client, self.srv
        c._user.update(display_name="示例用户")
        s._published_jobs_meta.update(account_label="示例用户", boss_account_id=None, partial=True)
        row = config(self.job, auto_greet=True, greet_target=20)
        title = self.job["title"]
        legacy = dict(row, boss_account_label="当前BOSS账号", boss_original_title=title)
        c._daily_mappings = {title: legacy}
        account = s._quota_account()
        key = s._quota_job(account, "cloud:22", title)
        s.greeting_quotas.set_target(account, key, 20)
        token, reason = s.greeting_quotas.reserve(account, key, "synthetic")
        self.assertIsNone(reason)
        s.greeting_quotas.resolve(account, token, "sent")
        c._daily_mappings["account:duplicate"] = dict(legacy, boss_account_label="示例用户")
        snap = self.save(row)
        self.assertTrue(snap["mapping_check"]["ok"])
        self.assertEqual(len(c.daily_mappings_list()), 1)
        self.assertEqual(s._quota_job(account, "cloud:22", title), key)
        self.assertEqual(s.greeting_quotas.snapshot(account, key)["completed"], 1)
        self.assertEqual(len(s._selected_hosting_jobs([row])), 1)
        self.assertTrue(s._save_job_configs_internal([row])["mapping_check"]["ok"])

    def test_legacy_title_only_and_other_owner_are_isolated(self):
        c, s = self.client, self.srv
        c._user.update(display_name="示例用户")
        s._published_jobs_meta.update(account_label="示例用户", boss_account_id=None)
        self.job.update(key="boss:one", boss_job_id=None)
        row = config(self.job, auto_greet=True, greet_target=8)
        title = self.job["title"]
        c._daily_mappings = {title: dict(row, boss_account_label="当前BOSS账号"),
                              "other": dict(row, boss_account_label="其他用户", boss_account_id="other")}
        self.assertTrue(self.save(row)["mapping_check"]["ok"])
        self.assertEqual({r["boss_account_label"] for r in c.daily_mappings_list()}, {"示例用户", "其他用户"})
        self.assertEqual(s._quota_mapping("cloud:22", title)["boss_account_label"], "示例用户")
        with self.assertRaisesRegex(protocol.ProtocolError, "quota_job_mapping_unavailable"):
            s._quota_mapping("cloud:99", title)

    def test_partial_month_with_eleven_upgraded_bindings_starts_dry_run(self):
        c, s = self.client, self.srv
        self.assertFalse(s._should_run_loop)
        s._published_jobs_meta.update(account_label=c.user["display_name"], boss_account_id=None,
                                      partial=True, platform_scoped=True)
        s._published_jobs = [card(f"模拟岗位{i}", f"pub{i}") for i in range(12)]
        rows = [config(j, auto_greet=True, greet_target=3, job_id=100+i, cloud_job_id=100+i)
                for i, j in enumerate(s._published_jobs)]
        for i, row in enumerate(rows[:11]):
            title = row["boss_published_title"]
            c._daily_mappings[title] = dict(row, boss_account_label="当前BOSS账号", boss_original_title=title)
            c._daily_mappings[f"account:{i}"] = dict(row, boss_account_label=c.user["display_name"])
        s._self_check_state.update(ok=True, complete=False, running=False,
            items=[dict(id="monthly_data", status="passed", monthly_outcome="partial")])
        s.boss.read_current_recommend_job_title = Mock(return_value="")
        s._startup_wordbook = Mock(return_value={"job_id": 100, "job_title": "模拟岗位0",
            "cache_path": str(next(s.provider.configs_root.rglob("*.md")))})
        snap = self.save(*rows)
        self.assertEqual(len(c.daily_mappings_list()), 12)
        self.assertEqual(snap["mapping_check"]["checked"], 12)
        self.assertTrue(snap["mapping_check"]["ok"])
        result = s._rpc_run_start({"job_configs": rows, "dry_run": True})
        self.assertEqual(result["phase"], "running")
        self.assertEqual(result["target_count"], 36)
        c._request_json.assert_not_called()

    def test_four_greetings_and_twelve_replies_with_shared_cloud_job(self):
        c, s = self.client, self.srv
        self.assertFalse(s._should_run_loop)
        s._published_jobs_meta.update(account_label=c.user["display_name"], boss_account_id=None,
                                      partial=True, platform_scoped=True)
        s._published_jobs = [dict(title=f"模拟岗位{i}", key=f"boss:{i}", boss_job_id=None, status="active")
                             for i in range(12)]
        rows = [config(j, auto_greet=i < 4, auto_reply=True, auto_followup=True,
                       greet_target=75 if i < 4 else 0, job_id=100+(i%11), cloud_job_id=100+(i%11))
                for i, j in enumerate(s._published_jobs)]
        s._self_check_state.update(ok=True, complete=True, running=False,
            items=[dict(id="monthly_data", status="passed", monthly_outcome="cached")])
        s.boss.read_current_recommend_job_title = Mock(return_value="")
        s._startup_wordbook = Mock(return_value={"job_id": 100, "job_title": "模拟岗位0",
            "cache_path": str(next(s.provider.configs_root.rglob("*.md")))})
        snap = self.save(*rows)
        self.assertEqual(len(c.daily_mappings_list()), 12)
        self.assertEqual(snap["mapping_check"]["checked"], 12)
        self.assertTrue(snap["mapping_check"]["ok"])
        result = s.dispatch("run.start", {"job_configs": rows, "dry_run": True})
        self.assertEqual(result["phase"], "running")
        self.assertEqual(result["target_count"], 300)
        c._request_json.assert_not_called()


    def test_partial_twelve_plus_three_saved_cards_with_ambiguous_chat_title(self):
        c, s = self.client, self.srv
        c._bind_mapping_owner(c.base_url, c._user, "demo")
        self.assertFalse(s._should_run_loop)
        s._published_jobs_meta.update(account_label=c.user["display_name"], boss_account_id=None,
                                      platform_scoped=True)
        jobs = [dict(key=f"boss:{i}", title=f"模拟岗位{i}", status="active", boss_job_id=None)
                for i in range(15)]
        jobs[0]["title"] = "白班+半导体封测操作+7-8K"
        s._published_jobs = jobs
        rows = [config(j, auto_greet=i < 8, auto_reply=True, auto_followup=True,
                       greet_target=(40 if i < 7 else 20) if i < 8 else 0,
                       job_id=100+i, cloud_job_id=100+i) for i, j in enumerate(jobs)]
        self.assertTrue(self.save(*rows)["mapping_check"]["ok"])
        s._published_jobs = jobs[:12]
        s._published_jobs_meta.update(partial=True)
        # A superseded binding must not shadow the exact current card.
        stale = dict(rows[0], boss_job_key="boss:old", boss_account_label="历史昵称",
                     boss_original_title=jobs[0]["title"], job_id=999, cloud_job_id=999)
        c._daily_mappings["old"] = stale
        self.assertEqual(self.resolve(jobs[0]["title"])["job_id"], 100)
        s._self_check_state.update(ok=True, complete=True, running=False,
            items=[dict(id="monthly_data", status="passed", monthly_outcome="cached")])
        s.boss.read_current_recommend_job_title = Mock(return_value="")
        s._startup_wordbook = Mock(return_value={"job_id": 100, "job_title": jobs[0]["title"],
            "cache_path": str(next(s.provider.configs_root.rglob("*.md")))})
        with patch.object(self.ctrl, "_resolve_job_mapping", side_effect=AssertionError("chat lookup on start")):
            snap = self.save(*rows)
            self.assertTrue(snap["mapping_check"]["ok"])
            self.assertEqual(snap["auto_reply_job_count"], 15)
            self.assertEqual(snap["auto_greet_job_count"], 8)
            self.assertEqual(snap["total_greet_target"], 300)
            result = s.dispatch("run.start", {"job_configs": rows, "dry_run": True, "max_views": 300})
            self.assertEqual(result["phase"], "running")
            self.assertEqual(result["max_views"], 0)
            self.assertEqual(result["target_count"], 300)
        c._request_json.assert_not_called()

    def test_current_card_beats_alias_closed_row_and_repeated_capture(self):
        title = self.job["title"]
        other = dict(card("白班测试岗", "j2"), title_aliases=[title])
        self.srv._published_jobs.extend([other, dict(self.job), dict(card(title, "j3"), status="closed")])
        self.client._daily_mappings = {"a": config(self.job), "b": config(other, job_id=99)}
        self.assertFalse(self.srv._boss_job_title_is_ambiguous(title))
        self.assertEqual(self.resolve(title)["job_id"], 22)
        self.assertEqual(self.resolve(other["title"])["job_id"], 99)

    def test_saved_switch_wins_over_old_binding_and_cloud_duplicate(self):
        title = self.job["title"]
        self.srv._published_jobs_meta.update(partial=True)
        self.client._daily_mappings = {
            "old": config(self.job, boss_job_key="boss:old", boss_job_id=None, job_id=99),
            "cloud": dict(boss_published_title=title, job_id=99, reply_enabled=True),
            "same": config(self.job, boss_original_title="旧标题", job_id=66),
            "live": config(self.job, auto_reply=False),
        }
        result = self.resolve(title)
        self.assertTrue(result["mapped"])
        self.assertFalse(result["reply_enabled"])
        self.assertEqual(result["job_id"], 22)

    def test_duplicate_cloud_rows_only_coalesce_for_same_permissions(self):
        self.client._daily_mappings = {"x": config(self.job), "y": config(self.job)}
        self.assertEqual(self.resolve(self.job["title"])["job_id"], 22)
        self.client._daily_mappings["y"]["auto_reply"] = False
        conflict = self.resolve(self.job["title"])
        self.assertFalse(conflict["mapped"])
        self.assertIn("映射不一致", conflict["conflict_detail"])
        self.assertNotIn("同名岗位", conflict["conflict_detail"])

    def test_two_real_cards_disabled_or_mixed_never_send(self):
        title = self.job["title"]
        second = dict(card(title, "j2"), city="乙区")
        self.srv._published_jobs.append(second)
        self.client._daily_mappings = {
            "first": config(self.job, auto_reply=False, boss_display_title="甲班"),
            "second": config(second, auto_reply=False, company_name="示例乙", job_id=77)}
        self.assertEqual(self.resolve(title)["unmapped_reason"], "reply_disabled")
        self.client._daily_mappings["second"]["auto_reply"] = True
        conflict = self.resolve(title)
        self.assertFalse(conflict["mapped"] or conflict["reply_enabled"])
        self.assertEqual(conflict["unmapped_reason"], "ambiguous_job_title")
        for detail in ["甲班", "示例乙", "乙区", "回复已关", "回复已开"]:
            self.assertIn(detail, conflict["conflict_detail"])
        self.assertNotIn("boss-id:", conflict["conflict_detail"])

    def test_same_title_cards_have_separate_targets_and_switches(self):
        second = card(self.job["title"], "j2")
        self.srv._published_jobs.append(second)
        rows = [config(self.job, auto_greet=True, greet_target=40),
                config(second, auto_greet=True, greet_target=50, auto_reply=False)]
        snap = self.save(*rows)
        self.assertTrue(snap["mapping_check"]["ok"])
        self.assertEqual([(r["boss_job_id"], r["auto_reply"], r["greet_target"]) for r in snap["items"]],
                         [("j1", True, 40), ("j2", False, 50)])
        self.assertEqual(len(self.srv._selected_hosting_jobs()), 2)
        self.assertFalse(self.resolve(self.job["title"])["mapped"])

    def test_start_failure_logged_without_private_payload(self):
        s = self.srv
        err = protocol.ProtocolError(protocol.CONFLICT, "ambiguous_boss_job_title", {"message": "private-title"})
        with patch.object(s, "_dispatch_for_client", side_effect=[err, ValueError("private-value")]):
            for method in ("platform.job_configs.save", "run.start"):
                s._execute_and_write_rpc(Mock(), 7, method, {}, desktop_wire=True)
        text = s._feedback_snapshot()[1]
        self.assertIn("method=platform.job_configs.save reason=ambiguous_boss_job_title", text)
        self.assertIn("method=run.start reason=ValueError", text)
        self.assertNotIn("private-", text)

    def test_last_verified_inventory_is_not_a_runnable_snapshot(self):
        c = self.client
        c._bind_mapping_owner(c.base_url, c._user, "demo")
        second = card("合成岗位乙", "j2")
        self.srv._published_jobs.append(second)
        rows = [config(self.job), config(second, auto_reply=False, boss_display_title="备注乙")]
        history = self.save(*rows)["saved_job_lists"]
        self.assertEqual([x["id"] for x in history[0]["items"]], ["j1", "j2"])
        self.assertEqual(history[0]["items"][1]["display"], "备注乙")
        self.assertNotIn("auto_reply", history[0]["items"][0])
        self.srv._save_job_configs_internal(rows[:1])
        self.srv._rpc_platform_job_configs_save(dict(items=rows[:1], order_only=True))
        self.assertEqual(c.status()["saved_job_lists"], history)
        self.srv._published_jobs = [self.job]
        self.srv._published_jobs_meta["partial"] = True
        self.save(rows[0])
        self.assertEqual(len(c.saved_job_lists()[0]["items"]), 2)
        self.assertEqual(len(self.srv._build_job_configs_snapshot()["items"]), 2)
        self.assertEqual(len(self.srv._cached_open_jobs_list()), 1)
        with patch.object(self.srv, "_verify_job_bindings", return_value={"ok": False}):
            self.srv._published_jobs_meta["partial"] = False
            self.save(rows[0])
        self.assertEqual(len(c.saved_job_lists()[0]["items"]), 2)
        c._load_persisted_session()
        self.assertEqual(len(c.saved_job_lists()[0]["items"]), 2)
        self.save(rows[0])
        self.assertEqual(len(c.saved_job_lists()[0]["items"]), 1)

    def test_failed_refresh_keeps_manual_and_recognized_cards_for_explicit_start(self):
        c, srv = self.client, self.srv
        c._bind_mapping_owner(c.base_url, c._user, "demo")
        manual = config(dict(key="manual:solo", title="手动质检岗", boss_job_id=None))
        rows = [config(self.job), manual]
        self.save(*rows)
        srv._remember_scanned_cards([self.job], srv._published_jobs_meta, c.operation_person_stamp())
        c._load_persisted_session()
        srv._published_jobs = []
        srv._published_jobs_meta["ok"] = False
        srv._published_jobs_date = None
        items = srv._build_job_configs_snapshot()["items"]
        self.assertEqual({r["boss_job_key"] for r in items}, {self.job["key"], "manual:solo"})
        with patch.object(srv, "_native_record_account", return_value="native-boss-acc-01"):
            self.assertTrue(self.save(*items)["mapping_check"]["ok"])
            self.assertEqual(len(srv._selected_hosting_jobs(items)), 2)
            self.assertEqual(srv._selected_hosting_jobs(), [])
            selected = srv._selected_hosting_jobs([dict(rows[0], boss_published_title="其他岗位")])
            self.assertEqual(selected[0]["boss_published_title"], self.job["title"])
        with patch.object(srv, "_native_record_account", return_value="other"):
            with self.assertRaises(protocol.ProtocolError):
                srv._selected_hosting_jobs(items)
        with patch.object(srv, "_daily_check_key", return_value=None):
            srv._rpc_platform_job_configs_save(dict(delete_card_key=self.job["key"], boss_account_label="演示甲"))
        self.assertEqual([i["key"] for i in c.saved_job_lists()[0]["items"]], ["manual:solo"])

    def test_scan_without_save_then_partial_refresh_and_account_change(self):
        c, srv = self.client, self.srv
        c._bind_mapping_owner(c.base_url, c._user, "demo")
        c._persist_session()
        srv._remember_scanned_cards([self.job], srv._published_jobs_meta, c.operation_person_stamp())
        c._load_persisted_session()
        other = card("新增检测员", "j2")
        srv._published_jobs = [other]
        srv._published_jobs_meta["partial"] = True
        srv._remember_scanned_cards([other], srv._published_jobs_meta, c.operation_person_stamp())
        self.assertEqual(len(c.saved_job_lists()[0]["items"]), 2)
        self.assertTrue(self.save(config(self.job), config(other))["mapping_check"]["ok"])
        self.assertEqual(len(srv._selected_hosting_jobs([config(self.job)])), 1)
        srv._published_jobs_meta["partial"] = False
        self.assertEqual(srv._selected_hosting_jobs([config(self.job)]), [])
        srv._published_jobs_meta.update(ok=False, boss_account_id="other")
        self.assertEqual(srv._selected_hosting_jobs([config(self.job)]), [])

    def test_previous_scan_freezes_mapped_status_before_refresh(self):
        c = self.client
        c._bind_mapping_owner(c.base_url, c._user, "demo")
        self.save(config(self.job))
        meta = self.srv._published_jobs_meta
        previous = c.previous_job_list(meta, c.operation_person_stamp())
        self.assertTrue(previous["items"][0]["mapped"])
        self.assertIsNone(c.previous_job_list(meta, ("other", 5)))
        self.assertIsNone(c.previous_job_list(dict(meta, boss_account_id="other"), c.operation_person_stamp()))
        self.srv._remember_scanned_cards([card("新增检测员", "j2")], meta, c.operation_person_stamp())
        self.assertNotEqual(previous["items"][0]["title"], "新增检测员")

    def test_inventory_owner_scope_deletion_and_legacy_import(self):
        c = self.client
        self.save(config(self.job))
        c._bind_mapping_owner(c.base_url, c._user, "demo")
        c._daily_mappings = {self.job["title"]: config(self.job, boss_original_title=self.job["title"],
                            boss_account_id="native-boss-acc-01", boss_account_label="演示甲")}
        c._bind_mapping_owner(c.base_url, c._user, "demo")
        self.assertEqual(c.saved_job_lists()[0]["items"][0]["id"], "j1")
        self.save(config(self.job))
        person = c.operation_person_stamp()
        c.remember_job_list([config(card("合成乙", "j2"))], dict(ok=True, boss_account_id="other"), person)
        self.assertEqual(len(c.saved_job_lists()), 2)
        c.remember_job_list([config(card("合成丙", "j3"))], dict(ok=True, boss_account_id="third"),
                            (person[0], person[1]+1))
        self.assertEqual(len(c.saved_job_lists()), 2)
        c.remember_job_list([], self.srv._published_jobs_meta, person, delete_key=self.job["key"])
        self.assertEqual([entry["account_id"] for entry in c.saved_job_lists()], ["other"])
        c._bind_mapping_owner(c.base_url, {"id": 105}, "other")
        self.assertEqual(c.saved_job_lists(), [])
        c._bind_mapping_owner(c.base_url, c._user, "demo")
        self.assertEqual(len(c.saved_job_lists()), 1)

    def test_restore_manual_card_beside_native_jobs_without_ui_storage(self):
        job = dict(key="manual:test", title="人工录入质检员", boss_job_id=None)
        self.srv._published_jobs_meta.update(boss_account_id=None, account_label="当前BOSS账号")
        self.save(config(job, boss_display_title="本地备注"))
        items = self.srv._build_job_configs_snapshot()["items"]
        saved = [i for i in items if i.get("boss_job_key") == job["key"]]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["boss_display_title"], "本地备注")
        self.assertTrue(saved[0]["auto_reply"])
        self.assertTrue(self.resolve(job["title"])["mapped"])
        self.assertFalse(self.resolve("本地备注")["mapped"])

    def test_display_only_rename_keeps_switches_and_cloud_uses_publication(self):
        updated = self.save(config(self.job, boss_display_title="自定义显示名",
                                   boss_title_aliases=["伪造别名"], auto_followup=True))
        self.assertTrue(updated["mapping_check"]["ok"])
        self.assertEqual(updated["mapping_check"]["checked"], 1)
        self.assertEqual(updated["items"][0]["boss_display_title"], "自定义显示名")
        saved = self.client.sync_daily_mappings_batch.call_args.args[0][0]
        self.assertEqual(saved["boss_published_title"], self.job["title"])
        actual = self.resolve(self.job["title"])
        self.assertTrue(actual["reply_enabled"] and actual["auto_followup"])
        self.assertFalse(self.resolve("自定义显示名")["mapped"])
        self.assertFalse(self.resolve("伪造别名")["mapped"])
        self.ctrl.on_job_mappings_changed.assert_called_once()
        self.assertFalse(self.ctrl.is_standalone_active_or_stopping())

    def test_legacy_local_rename_uses_same_id_not_display_name(self):
        old = config(self.job, boss_published_title="本地备注", boss_account_label="演示甲")
        self.client.save_local_job_configs([old], active_title="本地备注")
        self.assertTrue(self.resolve(self.job["title"])["mapped"])
        self.assertFalse(self.resolve("本地备注")["mapped"])
        snapshot = self.srv._build_job_configs_snapshot()["items"][0]
        self.assertEqual(snapshot["boss_display_title"], "本地备注")
        self.assertEqual(snapshot["cloud_job_id"], 22)
        self.assertTrue(self.save(snapshot)["mapping_check"]["ok"])
        self.assertEqual(len(self.client.daily_mappings_list()), 1)
        self.assertNotIn("本地备注", self.ctrl._known_boss_job_titles())

    def test_official_rename_preserves_verified_history_but_not_reused_title(self):
        old = self.job["title"]
        self.save(config(self.job))
        self.job["title"] = "半导体质检员"
        snapshot = self.srv._build_job_configs_snapshot()["items"][0]
        self.assertIn(old, snapshot["boss_title_aliases"])
        self.assertTrue(self.save(snapshot)["mapping_check"]["ok"])
        self.assertEqual(self.resolve(old)["job_id"], 22)
        self.assertEqual(self.resolve(self.job["title"])["job_id"], 22)
        self.srv._published_jobs.append(card(old, "other-listing"))
        self.assertFalse(self.resolve(old)["mapped"])

    def test_disabled_listing_and_missing_binding_cannot_be_revived_by_active_row(self):
        self.save(config(self.job))
        prev = self.client.active_mapping
        self.save(config(self.job, auto_reply=False))
        self.client._active_mapping = prev
        self.assertFalse(self.resolve(self.job["title"])["reply_enabled"])
        self.save(config(self.job, job_id=None, cloud_job_id=None, auto_reply=False))
        self.client._active_mapping = prev
        self.assertFalse(self.resolve(self.job["title"])["mapped"])

    def test_account_change_does_not_reuse_identical_title_and_native_id(self):
        self.save(config(self.job))
        self.srv._published_jobs_meta.update(boss_account_id="other")
        self.assertFalse(self.resolve(self.job["title"])["mapped"])
        self.assertIsNone(self.srv._build_job_configs_snapshot()["items"][0]["job_id"])
        self.save(config(self.job, job_id=23, cloud_job_id=23))
        self.assertEqual(self.resolve(self.job["title"])["job_id"], 23)
        self.srv._published_jobs_meta.update(boss_account_id="native-boss-acc-01")
        self.assertEqual(self.resolve(self.job["title"])["job_id"], 22)
        with self.assertRaises(protocol.ProtocolError):
            self.save(config(self.job, boss_account_id="other"))

    def test_legacy_key_without_account_or_native_id(self):
        self.srv._published_jobs_meta.pop("boss_account_id")
        self.srv._published_jobs_meta["account_label"] = "当前BOSS账号"
        key = "boss:半导体检验员:fixture"
        self.srv._published_jobs = [dict(key=key, title=self.job["title"], status="active")]
        legacy = dict(boss_job_key=key, boss_published_title="显示备注", boss_account_label="当前BOSS账号",
                      company_id=11, job_id=22, cloud_job_id=22, auto_reply=True, auto_followup=False,
                      auto_greet=False, greet_target=0)
        self.client.save_local_job_configs([legacy], active_title="显示备注")
        snap = self.srv._build_job_configs_snapshot()["items"][0]
        self.assertEqual(snap["boss_display_title"], "显示备注")
        self.assertTrue(self.save(snap)["mapping_check"]["ok"])
        self.assertTrue(self.resolve(self.job["title"])["reply_enabled"])
        self.assertFalse(self.resolve("显示备注")["mapped"])
        self.assertEqual(len(self.client.daily_mappings_list()), 1)

    def test_missing_native_account_id_does_not_require_boss_label(self):
        self.save(config(self.job))
        meta = self.srv._published_jobs_meta
        meta.pop("boss_account_id")
        self.assertEqual(self.resolve(self.job["title"])["job_id"], 22)
        meta["account_label"] = "演示乙"
        self.assertEqual(self.resolve(self.job["title"])["job_id"], 22)
        meta["account_label"] = "演示甲"
        snapshot = self.srv._build_job_configs_snapshot()["items"][0]
        self.assertTrue(self.save(snapshot)["mapping_check"]["ok"])
        self.assertEqual(self.resolve(self.job["title"])["job_id"], 22)
        meta["boss_account_id"] = "other-native-acc"
        self.assertFalse(self.resolve(self.job["title"])["mapped"])

    def test_reorder_does_not_enable_or_save_pending_mapping(self):
        self.srv._rpc_platform_job_configs_save({"order_only": True, "items": [config(self.job)]})
        self.assertFalse(self.resolve(self.job["title"])["mapped"])
        self.ctrl.on_job_mappings_changed.assert_not_called()
        self.client.sync_daily_mappings_batch.assert_not_called()

    def test_legacy_published_shape_supports_reverse_check(self):
        self.srv._published_jobs = [dict(boss_job_key=self.job["key"], boss_job_id=self.job["boss_job_id"],
                                          boss_published_title=self.job["title"], status_label="开放中")]
        self.assertTrue(self.save(config(self.job))["mapping_check"]["ok"])
        self.assertTrue(self.resolve(self.job["title"])["reply_enabled"])

    def test_late_cloud_row_cannot_reenable_or_duplicate_local_binding(self):
        title = self.job["title"]
        stale = dict(boss_published_title=title, job_id=22, company_id=11,
                     boss_account_label="演示甲", reply_enabled=True)
        self.client._request_json = Mock(return_value={"items": [stale]})
        self.save(config(self.job, auto_reply=False))
        self.assertEqual(self.client.get_daily_mappings()["source"], "cloud")
        self.assertFalse(self.resolve(title)["reply_enabled"])
        self.save(config(self.job, job_id=None, cloud_job_id=None, auto_reply=False))
        self.client.get_daily_mappings()
        self.assertFalse(self.resolve(title)["mapped"])
        self.save(config(self.job))
        self.job["title"] = "质检工程师"
        self.save(self.srv._build_job_configs_snapshot()["items"][0])
        self.assertEqual(len(self.client.get_daily_mappings()["items"]), 1)
        self.assertTrue(self.resolve(title)["mapped"])

    def test_unique_boss_titles_can_share_cloud_job(self):
        second = card("半导体操作工", "j2")
        self.srv._published_jobs.append(second)
        self.client._daily_mappings = {second["title"]: config(second)}
        self.client._active_mapping = config(self.job)
        self.assertEqual(self.resolve(self.job["title"])["job_id"], 22)
        self.assertEqual(self.resolve(second["title"])["job_id"], 22)
        self.assertEqual(self.save(config(self.job), config(second))["mapping_check"]["checked"], 2)

    def test_binding_mismatch_still_detected_but_chat_ambiguity_is_not_a_start_gate(self):
        row = config(self.job)
        self.save(row)
        for bad in (dict(company_id=55), dict(cloud_job_id=33), dict(auto_reply=False, auto_followup=True)):
            with self.subTest(bad=bad), self.assertRaises(protocol.ProtocolError) as err:
                self.srv._verify_job_bindings([{**row, **bad}], "start", strict=True)
            self.assertEqual(err.exception.message, "job_mapping_check_failed")
        self.srv._published_jobs.append(card(self.job["title"], "j2"))
        self.assertEqual(self.resolve(self.job["title"])["unmapped_reason"], "ambiguous_job_title")
        self.assertTrue(self.save(row)["mapping_check"]["ok"])
        self.assertFalse(self.resolve(self.job["title"])["mapped"])

    def test_same_title_different_native_id_does_not_inherit_switches(self):
        self.save(config(self.job))
        self.srv._published_jobs = [card(self.job["title"], "j-repost")]
        self.assertFalse(self.resolve(self.job["title"])["mapped"])
        self.assertFalse(self.srv._build_job_configs_snapshot()["items"][0]["auto_reply"])
        with self.assertRaises(protocol.ProtocolError):
            self.save(config(self.job))

    def test_diagnostic_counts_scoped_rejections_without_titles_or_ids(self):
        title = self.job["title"]
        self.client._daily_mappings = {title: config(self.job, boss_account_id="other")}
        with patch.object(self.ctrl, "_log") as log:
            result = self.resolve(title, trace_id="fixture")
        self.assertFalse(result["mapped"])
        raw = log.call_args.args[1]
        self.assertNotIn(title, raw)
        self.assertNotIn("other", raw)
        data = json.loads(raw.split(" ", 1)[1])
        self.assertEqual(data["candidates"]["matching_account_excluded"], 1)
        self.assertEqual(data["match_count"], 0)
