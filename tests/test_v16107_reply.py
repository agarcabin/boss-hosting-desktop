"""Offline 1.6.111 receipt, notice, history and owner boundary regression tests."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from test_beta12_eight_improvements import _DummyPlatform, _make_provider, am, ear
from test_beta23_desktop_upgrades import _make_server
import reply_guard

NOW = datetime(2026, 12, 30, 9, 1, 5, tzinfo=timezone(timedelta(hours=8)))


def card(seconds=1):
    return {"kind": "contact_exchange", "role": "system", "card_type": "wechat_exchange",
            "exchange_state": "exchanged", "sent_at": (NOW - timedelta(seconds=seconds)).isoformat(),
            "sent_time_state": "source_separator", "sent_at_precision": "minute"}


class ReplyCases(TestCase):
    def test_under_hour_and_last_event(self):
        def valid(*items, sent=False):
            return ear.has_unacknowledged_wechat_exchange(
                {"all_messages": list(items), "just_accepted_wechat_exchange": True},
                now=NOW, ack_already_sent=sent)
        self.assertTrue(valid(card(3599)))
        self.assertTrue(valid(card(0)))
        self.assertFalse(valid(card(3600)))
        self.assertFalse(valid(card(-1)))
        self.assertFalse(valid(card(), sent=True))
        self.assertFalse(valid())
        self.assertFalse(valid(dict(card(), sent_at=None, observed_at=NOW.isoformat())))
        self.assertFalse(valid(dict(card(), sent_time_state="observed_only")))
        self.assertFalse(valid(dict(card(), sent_at_precision="day")))
        self.assertFalse(valid(dict(card(), exchange_state="request")))
        self.assertFalse(valid(dict(card(), card_type="phone_exchange")))
        for role in ("candidate", "recruiter", "system"):
            self.assertFalse(valid(card(), {"role": role, "kind": "text", "text": "后续内容"}))
        self.assertEqual(ear.be.classify_exchange_card_text("已完成交换微信"),
                         (True, "wechat_exchange", "exchanged"))

    def test_notices_cannot_trigger_fallback_or_replay_old_question(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            boss = Mock()
            platform = _DummyPlatform()
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss, anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
                platform_client=platform, config_provider=_make_provider(root),
                reply_prefs_root=root / "prefs", reply_db_path=root / "test.db")
            ctrl._clock = lambda: NOW
            messages = [{"role": "candidate", "kind": "text", "text": "岗位在招吗", "id": "old"}]
            dialog = dict(ok=True, conversation_id="fixture", selected_row_id="fixture",
                          native_conversation_id="native", native_account_id="acc-1",
                          candidate_name="候选人甲", job_title="装配普工", messages=messages)

            for text in ("对方刚收藏了您的职位", "可以周末来吗？\n对方刚收藏了您的职位。",
                         "对方请求交换联系方式", "我想要和您交换微信，您是否同意\n拒绝\n同意"):
                notice = dict(role="candidate", text=text, kind="text", id="n")
                result = ctrl._execute_dialog_reply(dict(dialog, messages=messages + [notice]),
                                                    platform.active_mapping)
                self.assertEqual(result["reason"], "system_notice")
            for options in ({"force": True}, {"preview_only": True}, {"followup": True}, {}):
                result = ctrl._execute_dialog_reply(
                    dict(dialog, all_messages=messages + [card()]),
                    dict(platform.active_mapping, reply_enabled=bool(options)), **options)
                self.assertEqual(result["action"], "skipped")
            self.assertFalse(platform.kb_calls)
            boss.send_chat_reply_segments.assert_not_called()
            self.assertFalse(ear._notice_at_end(dict(messages=[notice] + messages)))

    def test_empty_preferences_falls_back_to_owned_full_receipts_only(self):
        with TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            _, _, owner = srv._business_record_access(strict=True, require_native=True)
            for user in (owner, "other"):
                srv.auto_reply_controller.record_auto_sent_ledger(
                    dialog={}, conv_id="fixture", segments=["在招", "欢迎了解"],
                    full_text="在招，欢迎了解", reply_source="auto_rag", record_owner=user)
            page = srv._rpc_reply_records_list(dict(records_account=owner,
                                                    dashboard_metric="replied", scope="all"))
            self.assertEqual(page["total"], 1)
            self.assertEqual(page["sent_records"][0]["reply_text"], "在招，欢迎了解")
            self.assertEqual(len(srv._iter_deduped_sent_replies(owner)), 1)

    def test_only_owned_exchange_detail_exposes_confirmed_wechat(self):
        with TemporaryDirectory() as td:
            srv = _make_server(Path(td))
            _, _, owner = srv._business_record_access(strict=True, require_native=True)
            for user, wx in [(owner, "test_wx1"), ("other", "test_wx2")]:
                srv.auto_reply_controller._update_conversation_exchange_flags(
                    record_owner=user, keys=["test-conv"], candidate_uid="uid-test",
                    candidate_name="候选人甲", job_title="装配普工",
                    flags={"wechat_exchanged": True, "exchanged_wechat": wx})
            stats = srv._dashboard_exchange_rows(owner, [], set(), srv._records_today())
            self.assertNotIn("test_wx", str(stats))
            records = srv._rpc_reply_records_list(dict(records_account=owner,
                                                       dashboard_metric="exchanged", scope="all"))
            self.assertEqual(records["sent_records"][0]["exchanged_wechat"], "test_wx1")
            self.assertNotIn("test_wx2", str(records))
            for invalid in (True, False, None, "已交换", "ab***123", "微信号：id", "unknown"):
                self.assertIsNone(reply_guard.safe_wechat(invalid))


def bubble(text, sec, src="local_messages", role="recruiter"):
    return dict(content=text, direction=role, sent_at=(NOW + timedelta(seconds=sec)).isoformat(),
                source_kind=src, reply_source="hosting" if role == "recruiter" else role)


class ChatMerge(TestCase):
    def test_suffix_and_combined_notice(self):
        text = "我问一下现场，确认后第一时间告诉您。"
        note = "对方刚收藏了您的职位"
        items = [bubble(text, 0, "auto_sent_ledger"), bubble(text[7:], 4), bubble(text, 4),
                 bubble("地址呢", 5, role="candidate"), bubble(note, 6, role="system"),
                 bubble("地址呢\n" + note, 7, role="candidate")]
        self.assertEqual([m["content"] for m in reply_guard.merge_chat(items)], [text, "地址呢", note])
        one_source = [dict(m, source_kind="local_messages") for m in items]
        self.assertEqual([m["content"] for m in reply_guard.merge_chat(one_source)], [text, "地址呢", note])
        combined_first = [items[-1], items[3], items[4]]
        self.assertEqual([m["content"] for m in reply_guard.merge_chat(combined_first)], ["地址呢", note])

    def test_interleaved_snapshot_with_exchange_card(self):
        full = "您好，这里是岗位介绍，您想先了解哪方面？方便加微信吗？"
        note = "对方刚收藏了您的职位"
        incoming = "您好，想和您聊聊"
        exchange = "[交换微信] 请求交换微信已发送"
        for first in ("local_messages", "auto_sent_ledger"):
            items = [bubble(full, 0, first), bubble(incoming, 4, role="candidate"),
                     bubble(note, 4, role="candidate"), bubble(full[10:], 4),
                     bubble(exchange, 4, role="system"),
                     bubble(incoming+"\n"+note, 5, role="candidate"), bubble(full, 5)]
            merged = reply_guard.merge_chat(items)
            self.assertEqual([m["content"] for m in merged], [full, incoming, note, exchange])
            self.assertEqual(merged[2]["direction"], "system")

    def test_real_repeats_preserved_per_source_and_over_time(self):
        repeated = [bubble("好的", i, role="candidate") for i in (0, 1)]
        mirrors = [dict(m, source_kind="cloud") for m in repeated]
        later = bubble("好的", 90, "cloud", "candidate")
        self.assertEqual(reply_guard.merge_chat(repeated + mirrors + [later]), repeated + [later])
        unique = [bubble("好的，确认后联系您", 1), bubble("确认后联系您", 60)]
        self.assertEqual(reply_guard.merge_chat(unique), unique)
