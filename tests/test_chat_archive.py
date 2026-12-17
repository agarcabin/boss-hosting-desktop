"""D06 offline comparisons from synthetic UIA source to acknowledged archive."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from adapters import boss_electron as be
import anomaly_monitor as am
from chat_archive import ChatArchive
from electron_auto_reply import ElectronAutoReplyController
from platform_client import PlatformClient, PlatformClientError
from secrets_dpapi import InMemoryMockCipher
from test_beta11_auto_reply_identity import (
    Node, Walker, _FakePlatformForReply, _IdentityReplyBoss, _make_test_provider, _row_item,
)


def read_window(bubbles, *, account="sample-account", thread="sample-thread", name="甲**", job="合成岗位"):
    nodes = [
        Node(
            be.CT_GROUP, class_name="ui-dropmenu-label",
            automation_id=f"bossAccountId={account}" if account else "",
        ),
        Node(
            be.CT_TEXT, name=name, class_name="name-box",
            bounds={"x": 520, "y": 40, "width": 220, "height": 34},
        ),
        Node(
            be.CT_TEXT, name=job, class_name="position-name",
            bounds={"x": 520, "y": 80, "width": 220, "height": 34},
        ),
        Node(be.CT_EDIT, class_name="boss-chat-editor-input"),
    ]
    for native_id, sequence, side, content, extra_class in bubbles:
        aid = f"messageId={native_id};msgSeq={sequence}" if native_id else "generic-message"
        nodes.append(Node(be.CT_GROUP, class_name=f"message-item {side} {extra_class}", automation_id=aid, name=content))
    walker = Walker()
    doc = walker.link(Node(be.CT_DOCUMENT, children=nodes, bounds={"x": 0, "y": 0, "width": 1100, "height": 800}))
    selected = [{
        "is_selected": True, "native_conversation_id": thread, "conversation_id": thread,
        "candidate_name": name, "job_title": job,
    }]
    with patch.object(be, "extract_chat_conversations", return_value=selected):
        return be.extract_current_chat_dialog(doc, walker=walker)


class ChatArchiveTests(unittest.TestCase):
    def test_synthetic_rounds_source_capture_and_confirmed_upload(self):
        first = ("sample-01", 10, "item-friend", "样本提问", "")
        repeat = ("sample-02", 20, "item-friend", "样本提问", "")
        human = ("sample-03", 30, "item-myself", "样本已处理", "")
        earlier = ("sample-00", 5, "item-friend", "较早样本", "")
        attachment = ("sample-04", 40, "item-system", "合成附件文件名", "attachment-card")
        exchange = ("sample-05", 50, "item-system", "合成交互详情", "exchange-contact-card")
        auto = ("sample-06", 60, "item-myself", "合成自动确认", "")
        unstable = ("", 70, "item-friend", "缺少稳定标识", "")
        rounds = [
            ([first, repeat], {}, (), [10, 20]),
            ([first, repeat], {}, (), []),
            ([repeat, human], {}, (), [30]),
            ([human], {"name": "乙**", "job": "改名岗位"}, (), []),
            ([first], {"thread": "other-thread"}, (), [10]),
            ([first], {"account": "other-account"}, (), [10]),
            ([earlier, first], {}, (), [5]),
            ([attachment], {}, (), [40]),
            ([exchange], {}, (), [50]),
            ([unstable], {}, (), []),
            ([repeat, repeat], {}, (), []),
            ([first], {"account": ""}, (), []),
            ([auto], {}, ("sample-06",), [60]),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chat.db"
            cipher = InMemoryMockCipher()
            archive = ChatArchive(path, cipher)
            confirmed = {}
            now = 0
            for bubbles, options, automatic_ids, expected in rounds:
                with self.subTest(round=now):
                    dialog = read_window(bubbles, **options)
                    self.assertTrue(dialog["ok"])
                    self.assertEqual(
                        [(m["native_id"], m["source_sequence"]) for m in dialog["archive_messages"]],
                        [(native_id or None, seq if native_id else None) for native_id, seq, *_ in bubbles],
                    )
                    self.assertEqual(archive.capture("owner", dialog, automatic_ids=automatic_ids), len(expected))

                    def upload(messages):
                        self.assertEqual([m["source_sequence"] for m in messages], expected)
                        for record in messages:
                            key = record["client_message_id"]
                            self.assertNotIn(key, confirmed)
                            confirmed[key] = record
                        return {"acknowledged_client_message_ids": list(confirmed)}

                    self.assertEqual(archive.flush("owner", upload, now=now), len(expected))
                    now += 1

            records = list(confirmed.values())
            self.assertEqual(len({m["conversation_key"] for m in records}), 3)
            primary = records[0]["conversation_key"]
            timeline = sorted((m for m in records if m["conversation_key"] == primary), key=lambda m: m["source_sequence"])
            self.assertEqual([m.get("content") for m in timeline], [
                "较早样本", "样本提问", "样本提问", "样本已处理", None, None, "合成自动确认",
            ])
            self.assertEqual(timeline[0]["next_client_message_id"], timeline[1]["client_message_id"])
            self.assertEqual([m["kind"] for m in timeline[4:6]], ["attachment", "contact_exchange"])
            self.assertEqual([m["source"] for m in timeline[3::3]], ["observed", "auto"])

    def test_restart_after_lost_ack_and_partial_ack(self):
        bubbles = [
            ("sample-01", 1, "item-friend", "第一条", ""),
            ("sample-02", 2, "item-friend", "第二条", ""),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chat.db"
            cipher = InMemoryMockCipher()
            archive = ChatArchive(path, cipher)
            self.assertEqual(archive.capture("owner", read_window(bubbles)), 2)
            self.assertNotIn("第一条".encode(), path.read_bytes())
            committed = {}

            def lose_ack(messages):
                committed.update((m["client_message_id"], m) for m in messages)
                raise TimeoutError

            self.assertEqual(archive.flush("owner", lose_ack, now=0), 0)
            restarted = ChatArchive(path, cipher)
            restarted.flush("different-owner", lambda _: self.fail("cross-account upload"), now=5)
            restarted.flush("owner", lambda _: self.fail("retry too soon"), now=4)
            ids = list(committed)

            def partial(messages):
                self.assertEqual(messages, list(committed.values()))
                return {"acknowledged_client_message_ids": [ids[0]]}

            self.assertEqual(restarted.flush("owner", partial, now=5), 1)
            self.assertEqual(restarted.flush("owner", lambda _: {"ok": True}, now=15), 0)
            self.assertEqual(restarted.flush("owner", lambda rows: {
                "acknowledged_client_message_ids": [m["client_message_id"] for m in rows]
            }, now=35), 1)
            self.assertEqual(restarted.capture("owner", read_window(bubbles)), 0)

    def test_client_capability_and_account_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = PlatformClient(in_memory=True, retry_queue_path=Path(tmp) / "retry.json", cipher=InMemoryMockCipher())
            client._access_token = "sample-session"
            client._user = {"id": 1}
            self.assertEqual(client.chat_archive_scope(), "")
            client._user["desktop_chat_sync_v1"] = True
            scope = client.chat_archive_scope()
            dialog = read_window([("sample-01", 1, "item-friend", "合成消息", "")])
            self.assertEqual(client.capture_chat_archive(scope, dialog), 1)
            client._user["id"] = 2
            with self.assertRaises(PlatformClientError):
                client._request_json("POST", "/desktop/chat-sync/v1/messages", chat_archive_scope=scope)
            with patch.object(client, "_request_json") as upload:
                self.assertEqual(client.flush_chat_archive(), 0)
                upload.assert_not_called()
                client._user["id"] = 1
                upload.side_effect = lambda method, path, **kw: {
                    "acknowledged_client_message_ids": [row["client_message_id"] for row in kw["body"]["messages"]],
                }
                self.assertEqual(client.flush_chat_archive(), 1)
                self.assertEqual(upload.call_args.args, ("POST", "/desktop/chat-sync/v1/messages"))

    def test_authorized_selected_thread_archives_before_reply_and_never_clicks(self):
        native = "sample-thread"
        current = read_window([("sample-01", 1, "item-myself", "人工样本", "")], thread=native)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            boss = _IdentityReplyBoss([
                _row_item(
                    conversation_id=native, native_conversation_id=native,
                    is_selected=True, is_unread=False, unread_count=0,
                ),
                _row_item(conversation_id="another-read-thread", is_unread=False, unread_count=0),
            ])
            boss.current = current
            platform = _FakePlatformForReply()
            archive = ChatArchive(root / "chat.db", InMemoryMockCipher())
            platform.chat_archive_scope = lambda: "owner"
            platform.capture_chat_archive = archive.capture
            controller = ElectronAutoReplyController(
                boss_adapter=boss, anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
                config_provider=_make_test_provider(root), platform_client=platform,
                reply_db_path=root / "reply.db", reply_prefs_root=root,
            )
            with patch.object(boss, "open_chat_conversation") as open_chat:
                result = controller.process_unread_round()
                self.assertEqual(result["replied_count"], 0)
                open_chat.assert_not_called()
                self.assertFalse(boss.sent_batches)

            uploaded = []

            def upload(messages):
                uploaded.extend(messages)
                return {"acknowledged_client_message_ids": [row["client_message_id"] for row in messages]}

            self.assertEqual(archive.flush("owner", upload), 1)
            self.assertEqual(uploaded[0]["content"], "人工样本")
            self.assertFalse(platform.chat_ingests)
