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
        # Old alias left by a previous binding. Only the chat matcher sees two candidates.
        stale = dict(rows[0], boss_job_key="boss:old", boss_account_label="历史昵称",
                     boss_original_title=jobs[0]["title"], job_id=999, cloud_job_id=999)
        c._daily_mappings["old"] = stale
        self.assertEqual(self.resolve(jobs[0]["title"])["unmapped_reason"], "ambiguous_job_title")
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
