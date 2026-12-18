"""Item 92 desktop chat metadata, time layering and local record linkage tests (synthetic only)."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from adapters import boss_electron as be
import anomaly_monitor as am
from candidate_names import CandidateNames
from chat_archive import ChatArchive, LEGACY_MESSAGE_FIELDS, archive_id, chat_archive_keys, chat_candidate_uid
import electron_auto_reply as ear
from hosting_sidecar import server as sidecar_server
from platform_client import PlatformClient, PlatformClientError, _normalize_user
from secrets_dpapi import InMemoryMockCipher
from test_beta11_auto_reply_identity import (
    Node, Walker, _FakePlatformForReply, _IdentityReplyBoss, _make_test_provider, _row_item,
)

CN = timezone(timedelta(hours=8))
OBSERVED = datetime(2026, 12, 15, 21, 10, 0, tzinfo=CN)


def _bubble(native_id, sequence, side, content, *, y, time_text=None, extra_class=""):
    children = [
        Node(
            be.CT_TEXT, name=content,
            bounds={"x": 520, "y": y + 4, "width": 180, "height": 20},
        ),
    ]
    if time_text:
        children.append(
            Node(
                be.CT_TEXT, name=time_text, class_name="bubble-time",
                bounds={"x": 520, "y": y + 26, "width": 90, "height": 16},
            )
        )
    return Node(
        be.CT_GROUP,
        class_name=f"message-item {side} {extra_class}".strip(),
        automation_id=f"messageId={native_id};msgSeq={sequence}",
        bounds={"x": 480, "y": y, "width": 320, "height": 48},
        children=children,
    )


def read_dialog(
    nodes,
    *,
    name="甲**",
    job="合成岗位",
    thread="sample-thread",
    account="sample-account",
    candidate_token="",
    observed_at=OBSERVED,
):
    header_nodes = [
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
    if candidate_token:
        header_nodes.append(
            Node(
                be.CT_GROUP, automation_id=f"geekId={candidate_token}",
                bounds={"x": 530, "y": 120, "width": 120, "height": 20},
            )
        )
    walker = Walker()
    doc = walker.link(
        Node(
            be.CT_DOCUMENT,
            children=[*header_nodes, *nodes],
            bounds={"x": 0, "y": 0, "width": 1100, "height": 800},
        )
    )
    selected = [{
        "is_selected": True,
        "native_conversation_id": thread,
        "conversation_id": thread,
        "candidate_name": name,
        "job_title": job,
    }]
    with patch.object(be, "extract_chat_conversations", return_value=selected):
        return be.extract_current_chat_dialog(doc, walker=walker, observed_at=observed_at)


def row_item(automation_id: str):
    children = [
        Node(be.CT_TEXT, name="21:06", bounds={"x": 316, "y": 100, "width": 60, "height": 18}),
        Node(be.CT_TEXT, name="甲**", bounds={"x": 140, "y": 100, "width": 90, "height": 18}),
        Node(be.CT_TEXT, name="合成岗位", bounds={"x": 140, "y": 130, "width": 120, "height": 18}),
    ]
    return Node(
        be.CT_LIST_ITEM,
        automation_id=automation_id,
        bounds={"x": 60, "y": 100, "width": 300, "height": 60},
        children=children,
    )


def build_rows_doc(rows):
    walker = Walker()
    doc = walker.link(Node(be.CT_DOCUMENT, children=[Node(be.CT_LIST, children=rows)]))
    return doc, walker


class SourceMetadataExtractionTests(unittest.TestCase):
    def test_name_mask_full_and_placeholder_states(self):
        nodes = [_bubble("msg-0001", 1, "item-friend", "样本正文", y=220)]
        masked = read_dialog(nodes, name="甲**")
        self.assertEqual(masked["source_candidate_name"], "甲**")
        self.assertTrue(masked["source_name_masked"])

        full = read_dialog(nodes, name="示例甲")
        self.assertEqual(full["source_candidate_name"], "示例甲")
        self.assertFalse(full["source_name_masked"])

        placeholder = read_dialog(nodes, name="候选人")
        self.assertIsNone(placeholder["source_candidate_name"])
        self.assertIsNone(placeholder["source_name_masked"])

        blank = read_dialog(nodes, name="   ", job="   ")
        self.assertIsNone(blank["source_candidate_name"])
        self.assertIsNone(blank["source_name_masked"])

        scope = "owner-a"
        account_key, renamed_key = chat_archive_keys(scope, "sample-account", "sample-thread")
        renamed = read_dialog(nodes, name="乙**")
        _, after_key = chat_archive_keys(scope, "sample-account", renamed["native_conversation_id"])
        self.assertEqual(renamed_key, after_key)
        self.assertEqual(account_key, chat_archive_keys(scope, "sample-account", "sample-thread")[0])

    def test_job_title_truncated_and_placeholder_states(self):
        nodes = [_bubble("msg-0001", 1, "item-friend", "样本正文", y=220)]
        truncated = read_dialog(nodes, job="合成岗位…")
        self.assertEqual(truncated["source_job_title"], "合成岗位…")
        self.assertTrue(truncated["job_title_truncated"])

        normal = read_dialog(nodes, job="合成岗位")
        self.assertEqual(normal["source_job_title"], "合成岗位")
        self.assertFalse(normal["job_title_truncated"])

        for placeholder_job in ("未知岗位", "当前岗位", "未映射岗位"):
            missing = read_dialog(nodes, job=placeholder_job)
            self.assertIsNone(missing["source_job_title"])
            self.assertIsNone(missing["job_title_truncated"])

    def test_time_layers_message_separator_and_observed_only(self):
        nodes = [
            _bubble("msg-0001", 1, "item-friend", "无时间样本", y=120),
            Node(
                be.CT_TEXT, name="昨天 18:30", class_name="time-separator",
                bounds={"x": 600, "y": 180, "width": 120, "height": 20},
            ),
            _bubble("msg-0002", 2, "item-friend", "分隔条样本一", y=220),
            _bubble("msg-0003", 3, "item-myself", "分隔条样本二", y=280),
            Node(
                be.CT_TEXT, name="2026-12-14 10:58", class_name="time-separator",
                bounds={"x": 600, "y": 320, "width": 140, "height": 20},
            ),
            _bubble("msg-0004", 4, "item-friend", "精确时间样本", y=360),
            Node(
                be.CT_TEXT, name="2026-12-14", class_name="time-separator",
                bounds={"x": 600, "y": 420, "width": 100, "height": 20},
            ),
            _bubble("msg-0005", 5, "item-friend", "纯日期样本", y=460),
            _bubble("msg-0006", 6, "item-friend", "相对时间样本", y=520, time_text="刚刚"),
            _bubble("msg-0007", 7, "item-friend", "气泡内时间样本", y=580, time_text="21:06"),
            _bubble("msg-0008", 8, "item-friend", "无法解析时间样本", y=640, time_text="25:99"),
            _bubble("msg-0009", 9, "item-friend", "完整时间样本", y=700, time_text="2026-12-14 10:58"),
        ]
        dialog = read_dialog(nodes, observed_at=OBSERVED)
        self.assertTrue(dialog["ok"])
        self.assertEqual(dialog["observed_at"], OBSERVED.isoformat())
        messages = {m["native_id"]: m for m in dialog["archive_messages"]}
        self.assertEqual([m["native_id"] for m in dialog["archive_messages"]], [
            "msg-0001", "msg-0002", "msg-0003", "msg-0004", "msg-0005", "msg-0006", "msg-0007", "msg-0008", "msg-0009",
        ])
        self.assertEqual(messages["msg-0001"]["text"], "无时间样本")
        self.assertEqual(messages["msg-0001"]["sent_time_state"], "observed_only")
        self.assertIsNone(messages["msg-0001"]["sent_at"])
        self.assertIsNone(messages["msg-0001"]["sent_at_text"])
        self.assertEqual(messages["msg-0001"]["observed_at"], OBSERVED.isoformat())

        for key in ("msg-0002", "msg-0003"):
            self.assertEqual(messages[key]["sent_time_state"], "source_separator")
            self.assertEqual(messages[key]["sent_at_text"], "昨天 18:30")
            self.assertEqual(messages[key]["sent_at"], "2026-12-14T18:30:00+08:00")
            self.assertEqual(messages[key]["sent_at_precision"], "minute")
        self.assertEqual(messages["msg-0002"]["text"], "分隔条样本一")
        self.assertEqual(messages["msg-0003"]["text"], "分隔条样本二")

        self.assertEqual(messages["msg-0004"]["sent_time_state"], "source_separator")
        self.assertEqual(messages["msg-0004"]["sent_at"], "2026-12-14T10:58:00+08:00")
        self.assertEqual(messages["msg-0004"]["sent_at_text"], "2026-12-14 10:58")

        self.assertEqual(messages["msg-0005"]["sent_time_state"], "source_separator")
        self.assertEqual(messages["msg-0005"]["sent_at"], "2026-12-14T00:00:00+08:00")
        self.assertEqual(messages["msg-0005"]["sent_at_precision"], "day")

        self.assertEqual(messages["msg-0006"]["sent_time_state"], "source_message")
        self.assertEqual(messages["msg-0006"]["sent_at_text"], "刚刚")
        self.assertIsNone(messages["msg-0006"]["sent_at"])
        self.assertEqual(messages["msg-0006"]["sent_at_precision"], "unknown")
        self.assertEqual(messages["msg-0006"]["text"], "相对时间样本")

        self.assertEqual(messages["msg-0007"]["sent_time_state"], "source_message")
        self.assertEqual(messages["msg-0007"]["sent_at"], "2026-12-15T21:06:00+08:00")
        self.assertEqual(messages["msg-0007"]["sent_at_precision"], "minute")
        self.assertEqual(messages["msg-0007"]["source_sequence"], 7)
        self.assertEqual(messages["msg-0007"]["text"], "气泡内时间样本")

        self.assertEqual(messages["msg-0008"]["sent_time_state"], "unknown")
        self.assertIsNone(messages["msg-0008"]["sent_at"])
        self.assertEqual(messages["msg-0008"]["sent_at_text"], "25:99")
        self.assertEqual(messages["msg-0008"]["sent_at_precision"], "unknown")
        self.assertEqual(messages["msg-0008"]["text"], "无法解析时间样本")

        self.assertEqual(messages["msg-0009"]["sent_time_state"], "source_message")
        self.assertEqual(messages["msg-0009"]["sent_at"], "2026-12-14T10:58:00+08:00")
        self.assertEqual(messages["msg-0009"]["text"], "完整时间样本")
        for entry in dialog["archive_messages"]:
            self.assertNotIn("昨天 18:30", entry["text"] or "")
            self.assertNotIn("21:06", entry["text"] or "")
            self.assertNotIn("25:99", entry["text"] or "")
            self.assertTrue(entry["observed_at"])

    def test_ambiguous_pure_clock_beyond_twelve_hours_is_not_fabricated(self):
        observed = datetime(2026, 12, 15, 9, 0, 0, tzinfo=CN)
        dialog = read_dialog(
            [_bubble("msg-0001", 1, "item-friend", "模糊时间样本", y=220, time_text="09:05")],
            observed_at=observed,
        )
        entry = dialog["archive_messages"][0]
        self.assertEqual(entry["sent_time_state"], "source_message")
        self.assertEqual(entry["sent_at_text"], "09:05")
        self.assertIsNone(entry["sent_at"])
        self.assertEqual(entry["sent_at_precision"], "minute")
        self.assertEqual(entry["observed_at"], observed.isoformat())

    def test_relative_minute_and_unrecognized_parser_cases(self):
        parsed = be._parse_chat_sent_time("5分钟前", OBSERVED)
        self.assertTrue(parsed["recognized"])
        self.assertEqual(parsed["sent_at"], "2026-12-15T21:05:00+08:00")
        self.assertEqual(parsed["sent_at_precision"], "minute")
        unknown = be._parse_chat_sent_time("25:99", OBSERVED)
        self.assertFalse(unknown["recognized"])
        self.assertIsNone(unknown["sent_at"])
        self.assertEqual(unknown["sent_at_text"], "25:99")
        self.assertEqual(unknown["sent_at_precision"], "unknown")

    def test_identity_tokens_split_conversation_and_candidate(self):
        cases = [
            ("conversation_id=demo-conv-1", True, ""),
            ("geekId=sample-geek", False, "sample-geek"),
            ("conversationId=demo-conv-2;geekId=sample-geek", True, "sample-geek"),
        ]
        for automation_id, has_conversation, candidate_token in cases:
            with self.subTest(automation_id=automation_id):
                doc, walker = build_rows_doc([row_item(automation_id)])
                rows = be.extract_chat_conversations(doc, walker=walker)
                self.assertEqual(len(rows), 1)
                row = rows[0]
                self.assertEqual(bool(row["native_conversation_id"]), has_conversation)
                self.assertEqual(row["native_candidate_id"], candidate_token)
        doc_a, walker_a = build_rows_doc([row_item("conversation_id=demo-conv-1")])
        doc_b, walker_b = build_rows_doc([row_item("conversation_id=demo-conv-2")])
        conv_a = be.extract_chat_conversations(doc_a, walker=walker_a)[0]["native_conversation_id"]
        conv_b = be.extract_chat_conversations(doc_b, walker=walker_b)[0]["native_conversation_id"]
        self.assertNotEqual(conv_a, conv_b)
        self.assertNotEqual(
            chat_archive_keys("owner", "sample-account", conv_a)[1],
            chat_archive_keys("owner", "sample-account", conv_b)[1],
        )
        # A candidate-only row cannot produce a conversation archive key.
        doc_c, walker_c = build_rows_doc([row_item("geekId=sample-geek")])
        geek_row = be.extract_chat_conversations(doc_c, walker=walker_c)[0]
        self.assertEqual(geek_row["native_conversation_id"], "")
        self.assertNotEqual(geek_row["identity_source"], "native_row_id")


class ChatArchiveMetadataTests(unittest.TestCase):
    def _dialog(self, *, name="示例甲", job="合成岗位", thread="sample-thread", candidate_token="sample-geek"):
        nodes = [
            _bubble("msg-0001", 1, "item-friend", "样本正文", y=220, time_text="21:06"),
        ]
        return read_dialog(
            nodes, name=name, job=job, thread=thread,
            candidate_token=candidate_token, observed_at=OBSERVED,
        )

    def test_metadata_encrypted_idempotent_and_flush_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chat.db"
            cipher = InMemoryMockCipher()
            archive = ChatArchive(path, cipher)
            dialog = self._dialog()
            captured_at = "2026-12-15T10:00:00+08:00"
            self.assertEqual(archive.capture("owner", dialog, captured_at=captured_at), 1)
            raw = path.read_bytes()
            for forbidden in ("示例甲", "合成岗位", "2026-12-15T21:06:00+08:00", "样本正文"):
                self.assertNotIn(forbidden.encode("utf-8"), raw)
            with closing(sqlite3.connect(path)) as db:
                row = db.execute("SELECT payload, digest FROM conversations").fetchone()
                self.assertIsNotNone(row)
                self.assertIsNotNone(row[0])
                self.assertIsNotNone(row[1])
                self.assertNotIn("示例甲", row[1])
            self.assertEqual(
                archive.capture_metadata("owner", dialog, captured_at="2026-12-15T11:00:00+08:00"), 0,
            )
            changed = self._dialog(name="乙**")
            self.assertEqual(
                archive.capture_metadata("owner", changed, captured_at="2026-12-15T12:00:00+08:00"), 1,
            )
            uploaded = []

            def upload(conversations):
                uploaded.extend(conversations)
                return {"acknowledged_conversation_keys": [c["conversation_key"] for c in conversations]}

            self.assertEqual(archive.flush_metadata("owner", upload, now=100), 1)
            self.assertEqual(uploaded[0]["source_candidate_name"], "乙**")
            self.assertTrue(uploaded[0]["source_name_masked"])
            self.assertEqual(uploaded[0]["source_job_title"], "合成岗位")
            self.assertEqual(uploaded[0]["candidate_uid"], chat_candidate_uid(uploaded[0]["account_key"], "sample-geek"))
            self.assertEqual(uploaded[0]["history_scope"], "visible_window")
            with closing(sqlite3.connect(path)) as db:
                payload, digest = db.execute("SELECT payload, digest FROM conversations").fetchone()
                self.assertIsNone(payload)
                self.assertIsNotNone(digest)
            self.assertEqual(
                archive.capture_metadata("owner", changed, captured_at="2026-12-15T13:00:00+08:00"), 0,
            )
            # Cross-owner scope isolation: another scope never flushes this owner's row.
            self.assertEqual(archive.flush_metadata("other-owner", lambda _: self.fail("cross-scope"), now=200), 0)
            self.assertEqual(
                archive.capture_metadata("other-owner", dialog, captured_at=captured_at), 1,
            )

    def test_metadata_partial_ack_retry_backoff_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chat.db"
            cipher = InMemoryMockCipher()
            archive = ChatArchive(path, cipher)
            dialog_a = self._dialog(thread="thread-a")
            dialog_b = self._dialog(thread="thread-b", name="乙**")
            archive.capture_metadata("owner", dialog_a, captured_at="2026-12-15T10:00:00+08:00")
            archive.capture_metadata("owner", dialog_b, captured_at="2026-12-15T10:00:00+08:00")
            seen = {}

            def lose_ack(rows):
                seen.update((r["conversation_key"], r) for r in rows)
                raise TimeoutError

            self.assertEqual(archive.flush_metadata("owner", lose_ack, now=0), 0)
            restarted = ChatArchive(path, cipher)
            restarted.flush_metadata("different-owner", lambda _: self.fail("cross-owner"), now=5)
            restarted.flush_metadata("owner", lambda _: self.fail("retry too soon"), now=4)
            keys = list(seen)

            def partial(rows):
                self.assertEqual({r["conversation_key"] for r in rows}, set(keys))
                return {"acknowledged_conversation_keys": [keys[0]]}

            self.assertEqual(restarted.flush_metadata("owner", partial, now=5), 1)
            self.assertEqual(restarted.flush_metadata("owner", lambda _: {"ok": True}, now=15), 0)
            self.assertEqual(
                restarted.flush_metadata(
                    "owner",
                    lambda rows: {"acknowledged_conversation_keys": [r["conversation_key"] for r in rows]},
                    now=35,
                ),
                1,
            )
            self.assertEqual(
                restarted.capture_metadata("owner", dialog_a, captured_at="2026-12-15T14:00:00+08:00"), 0,
            )

    def test_legacy_payload_upload_and_metadata_field_stripping(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chat.db"
            cipher = InMemoryMockCipher()
            archive = ChatArchive(path, cipher)
            dialog = self._dialog()
            archive.capture("owner", dialog, captured_at="2026-12-15T10:00:00+08:00")
            account_key, conversation_key = chat_archive_keys("owner", "sample-account", "sample-thread")
            legacy_id = archive_id("boss-bubble", conversation_key, "legacy-1")
            legacy_record = {
                "client_message_id": legacy_id,
                "account_key": account_key,
                "conversation_key": conversation_key,
                "direction": "candidate",
                "kind": "text",
                "source": "observed",
                "history_scope": "visible_window",
                "source_sequence": 0,
                "previous_client_message_id": None,
                "next_client_message_id": None,
                "content": "旧版样本",
            }
            with closing(archive._connect()) as db, db:
                db.execute(
                    "INSERT OR IGNORE INTO bubbles(scope, id, payload) VALUES (?, ?, ?)",
                    ("owner", legacy_id, cipher.protect(json.dumps(legacy_record, ensure_ascii=False).encode("utf-8"))),
                )
            legacy_upload = []

            def upload_legacy(messages):
                legacy_upload.extend(messages)
                return {"acknowledged_client_message_ids": [m["client_message_id"] for m in messages]}

            self.assertEqual(archive.flush("owner", upload_legacy, now=0, include_metadata=False), 2)
            by_content = {m.get("content"): m for m in legacy_upload}
            self.assertEqual(by_content["旧版样本"], legacy_record)
            for record in legacy_upload:
                self.assertTrue(set(record).issubset(set(LEGACY_MESSAGE_FIELDS)))
            self.assertNotIn("sent_at_text", by_content["样本正文"])
            self.assertNotIn("observed_at", by_content["样本正文"])

            newer_dialog = self._dialog(thread="thread-new", name="乙**")
            archive.capture("owner", newer_dialog, captured_at="2026-12-15T10:05:00+08:00")
            newer_upload = []

            def upload_newer(messages):
                newer_upload.extend(messages)
                return {"acknowledged_client_message_ids": [m["client_message_id"] for m in messages]}

            self.assertEqual(archive.flush("owner", upload_newer, now=100, include_metadata=True), 1)
            self.assertEqual(newer_upload[0]["sent_at_text"], "21:06")
            self.assertEqual(newer_upload[0]["sent_time_state"], "source_message")
            self.assertEqual(newer_upload[0]["observed_at"], OBSERVED.isoformat())

    def test_capability_negotiation_and_old_protocol_compatibility(self):
        self.assertEqual(_normalize_user({})["id"], None)
        only_sync = _normalize_user({"id": 1, "username": "sample", "desktop_chat_sync_v1": True})
        self.assertTrue(only_sync.get("desktop_chat_sync_v1"))
        self.assertNotIn("desktop_chat_metadata_v1", only_sync)
        both = _normalize_user({
            "id": 1, "username": "sample",
            "desktop_chat_sync_v1": True, "desktop_chat_metadata_v1": True,
        })
        self.assertTrue(both.get("desktop_chat_metadata_v1"))
        with tempfile.TemporaryDirectory() as tmp:
            client = PlatformClient(
                in_memory=True, retry_queue_path=Path(tmp) / "retry.json", cipher=InMemoryMockCipher(),
            )
            client._access_token = "sample-session"
            client._user = {"id": 1, "desktop_chat_sync_v1": True}
            dialog = read_dialog(
                [
                    _bubble("msg-0001", 1, "item-friend", "样本正文", y=220, time_text="21:06"),
                    Node(
                        be.CT_TEXT, name="昨天 18:30", class_name="time-separator",
                        bounds={"x": 600, "y": 180, "width": 120, "height": 20},
                    ),
                ],
                name="示例甲", job="合成岗位", candidate_token="sample-geek",
            )
            scope = client.chat_archive_scope()
            self.assertEqual(client.capture_chat_archive(scope, dialog), 1)
            self.assertFalse(client.chat_metadata_enabled())
            calls = []

            def fake_sync_only(method, path, **kw):
                calls.append((method, path, kw["body"]))
                if path.endswith("/messages"):
                    return {"acknowledged_client_message_ids": [m["client_message_id"] for m in kw["body"]["messages"]]}
                return {"acknowledged_conversation_keys": [c["conversation_key"] for c in kw["body"]["conversations"]]}

            with patch.object(client, "_request_json", side_effect=fake_sync_only):
                self.assertEqual(client.flush_chat_archive(), 1)
            self.assertEqual([c[1] for c in calls], ["/desktop/chat-sync/v1/messages"])
            for record in calls[0][2]["messages"]:
                for new_field in ("sent_at", "sent_at_text", "sent_at_precision", "sent_time_state", "observed_at"):
                    self.assertNotIn(new_field, record)

            client._user["desktop_chat_metadata_v1"] = True
            self.assertTrue(client.chat_metadata_enabled())
            self.assertEqual(client.capture_chat_archive(scope, dialog), 0)
            dialog2 = read_dialog(
                [_bubble("msg-0002", 2, "item-myself", "新消息", y=240, time_text="21:11")],
                name="乙**", job="合成岗位", thread="thread-2", candidate_token="sample-geek",
            )
            self.assertEqual(client.capture_chat_archive(scope, dialog2), 1)
            calls.clear()
            with patch.object(client, "_request_json", side_effect=fake_sync_only):
                self.assertEqual(client.flush_chat_archive(), 1)
            self.assertEqual(
                [c[1] for c in calls],
                ["/desktop/chat-sync/v1/conversations", "/desktop/chat-sync/v1/messages"],
            )
            self.assertEqual(calls[0][0], "POST")
            conversations = calls[0][2]["conversations"]
            self.assertEqual(len(conversations), 2)
            newest = next(c for c in conversations if c["source_candidate_name"] == "乙**")
            self.assertTrue(newest["source_name_masked"])
            self.assertEqual(newest["candidate_uid"], chat_candidate_uid(newest["account_key"], "sample-geek"))
            self.assertEqual(newest["history_scope"], "visible_window")
            self.assertRegex(newest["captured_at"], r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}")
            message_payload = calls[1][2]["messages"][0]
            self.assertEqual(message_payload["sent_at_text"], "21:11")
            self.assertEqual(message_payload["sent_time_state"], "source_message")
            self.assertIn("observed_at", message_payload)

            client._user["id"] = 2
            self.assertEqual(client.capture_chat_archive(scope, dialog2), 0)
            with patch.object(client, "_request_json") as upload:
                self.assertEqual(client.flush_chat_archive(), 0)
                upload.assert_not_called()
            with self.assertRaises(PlatformClientError):
                client._request_json("POST", "/desktop/chat-sync/v1/conversations", chat_archive_scope=scope)
            client._user["id"] = 1


class ReplyRecordMetadataTests(unittest.TestCase):
    def test_local_names_resolve_same_native_identity_for_sent_reply_and_handoff(self):
        from candidate_names import CandidateNames
        from secrets_dpapi import InMemoryMockCipher

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            platform = _FakePlatformForReply()
            platform.candidate_names = CandidateNames(root / "names.sqlite3", InMemoryMockCipher())
            platform.candidate_name_scope = lambda: "synthetic-owner"
            boss = _IdentityReplyBoss([])
            boss.read_bound_native_account_id = lambda: "synthetic-boss"
            server = sidecar_server.SidecarServer(
                bearer_token="b" * 64, auto_start_monitor=False, db_path=root / "ledger.sqlite3",
                reply_db_path=root / "reply.sqlite3", reply_prefs_root=root, boss_adapter=boss,
                platform_client=platform,
            )
            dialog = {
                "ok": True, "native_account_id": "synthetic-boss", "native_conversation_id": "synthetic-chat",
                "native_geek_id": "synthetic-geek", "candidate_name": "示**", "source_name_masked": True,
            }
            controller = server.auto_reply_controller
            linkage = ear.sent_reply_chat_linkage(dialog, "synthetic-owner")
            controller._persist_sent_reply(
                candidate_alias="示**", job_title="合成岗位", question_summary="问题样本",
                reply_text="回复样本", needs_verification=False, turn_fingerprint="synthetic-turn",
                name_source=dialog, name_owner="synthetic-owner", conversation_key=linkage["conversation_key"],
            )
            controller._persist_handoff(
                conversation_id="synthetic-chat", candidate_alias="示**", job_title="合成岗位",
                question_summary="问题样本", reason="原因样本", name_source=dialog, name_owner="synthetic-owner",
            )
            self.assertIsNone(server._rpc_reply_records_list({})["sent_records"][0]["candidate_name"])
            server._observe_greeting_name(
                "synthetic-owner", "synthetic-run", "synthetic-candidate", "示例甲",
                "synthetic-boss", "synthetic-geek",
            )
            result = server._rpc_reply_records_list({})
            self.assertEqual(result["sent_records"][0]["candidate_name"], "示例甲")
            self.assertEqual(result["takeovers"][0]["candidate_name"], "示例甲")
            self.assertEqual(controller._dialog_display_name("synthetic-owner", dialog), "示例甲")
            self.assertEqual(controller._dialog_display_name("synthetic-owner", {
                **dialog, "native_geek_id": "synthetic-other",
            }), "")
            summary = server._adapt_result_for_desktop(
                "reply.takeovers.list", server.dispatch("reply.takeovers.list", {})
            )
            self.assertIsNone(summary[0]["candidate_name"])
            self.assertIsNone(controller._open_preferences().data["sent_replies"][-1]["candidate_name"])
            # Switching platform account isolates records; switching BOSS account does not block.
            platform.candidate_name_scope = lambda: "different-owner"
            boss.read_bound_native_account_id = lambda: "synthetic-boss"
            result = server._rpc_reply_records_list({})
            self.assertEqual(result["sent_records"], [])
            self.assertEqual(result["takeovers"], [])
            platform.candidate_name_scope = lambda: "synthetic-owner"
            boss.read_bound_native_account_id = lambda: "other-boss"
            result = server._rpc_reply_records_list({})
            self.assertEqual(len(result["sent_records"]), 1)
            self.assertEqual(len(result["takeovers"]), 1)

    def test_sent_reply_record_fields_and_legacy_rpc_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixed_now = datetime(2026, 12, 15, 2, 0, 0, tzinfo=timezone.utc)
            boss = _IdentityReplyBoss([])
            boss.read_bound_native_account_id = lambda: "sample-account"
            platform = _FakePlatformForReply()
            platform.candidate_name_scope = lambda: "owner"
            from candidate_names import CandidateNames
            from secrets_dpapi import InMemoryMockCipher
            platform.candidate_names = CandidateNames(root / "names.sqlite3", InMemoryMockCipher())
            controller = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
                platform_client=platform,
                config_provider=_make_test_provider(root),
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                clock_fn=lambda: fixed_now,
            )
            dialog = {
                "ok": True,
                "native_account_id": "sample-account",
                "native_conversation_id": "sample-thread",
                "native_candidate_id": "sample-geek",
                "candidate_name": "示例甲",
                "source_candidate_name": "示例甲",
                "source_name_masked": False,
                "job_title": "合成岗位",
            }
            linkage = ear.sent_reply_chat_linkage(dialog, "owner")
            account_key, conversation_key = chat_archive_keys("owner", "sample-account", "sample-thread")
            self.assertEqual(linkage["candidate_name"], "示例甲")
            self.assertFalse(linkage["source_name_masked"])
            self.assertEqual(linkage["account_key"], account_key)
            self.assertEqual(linkage["conversation_key"], conversation_key)
            self.assertEqual(linkage["candidate_uid"], chat_candidate_uid(account_key, "sample-geek"))
            no_scope = ear.sent_reply_chat_linkage(dialog, "")
            self.assertIsNone(no_scope["conversation_key"])
            self.assertIsNone(no_scope["candidate_uid"])
            self.assertEqual(no_scope["candidate_name"], "示例甲")

            controller._persist_sent_reply(
                candidate_alias="示**",
                candidate_name=linkage["candidate_name"],
                source_name_masked=linkage["source_name_masked"],
                account_key=linkage["account_key"],
                conversation_key=linkage["conversation_key"],
                candidate_uid=linkage["candidate_uid"],
                job_title="合成岗位",
                question_summary="请问包吃住吗？",
                reply_text="您好，包吃住。",
                needs_verification=False,
                turn_fingerprint="turn-sample",
                name_source=dialog, name_owner="owner",
            )
            prefs = controller._open_preferences()
            stored = prefs.data["sent_replies"][-1]
            self.assertIsNone(stored["candidate_name"])
            self.assertEqual(stored["candidate_alias"], "示**")
            self.assertEqual(stored["conversation_key"], conversation_key)
            self.assertEqual(stored["candidate_uid"], chat_candidate_uid(account_key, "sample-geek"))
            self.assertEqual(
                stored["sent_at"],
                fixed_now.astimezone().replace(microsecond=0).isoformat(),
            )
            self.assertEqual(
                stored["timestamp"],
                fixed_now.astimezone(CN).strftime("%Y-%m-%d %H:%M:%S"),
            )
            platform_owner_key = chat_archive_keys("owner", "", "")[0]
            legacy = {
                "id": "legacy-reply-1",
                "account_key": platform_owner_key,
                "timestamp": "2026-12-14 09:30:00",
                "candidate_alias": "历**",
                "job_title": "合成岗位",
                "question_summary": "历史样本问题",
                "reply_text": "历史样本回答",
                "knowledge_track": "公开轨 (external)",
            }
            prefs.data["sent_replies"].insert(0, legacy)
            prefs.flush()

            srv = sidecar_server.SidecarServer(
                bearer_token="a" * 64,
                provider=_make_test_provider(root),
                boss_adapter=boss,
                platform_client=platform,
                db_path=root / "ledger.sqlite3",
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                auto_start_monitor=False,
            )
            result = srv._rpc_reply_records_list({"limit": 20})
            self.assertTrue(result["ok"])
            by_id = {r["id"]: r for r in result["sent_records"]}
            legacy_item = by_id["legacy-reply-1"]
            self.assertIsNone(legacy_item["candidate_name"])
            self.assertIsNone(legacy_item["conversation_key"])
            self.assertIsNone(legacy_item["candidate_uid"])
            self.assertIsNone(legacy_item["sent_at"])
            self.assertEqual(legacy_item["timestamp"], "2026-12-14 09:30:00")
            self.assertEqual(legacy_item["candidate_alias"], "历**")
            new_item = next(r for r in result["sent_records"] if r["id"] == stored["id"])
            self.assertEqual(new_item["candidate_name"], "示例甲")
            self.assertEqual(new_item["conversation_key"], conversation_key)
            self.assertEqual(new_item["candidate_uid"], chat_candidate_uid(account_key, "sample-geek"))
            with unittest.mock.patch.object(srv, "_records_today", return_value="2026-12-15"):
                prefs = srv._open_reply_preferences()
                prefs.data["sent_replies"].extend([
                    {"id": "before", "account_key": platform_owner_key, "run_id": "latest", "sent_at": "2026-12-14T15:59:59Z"},
                    {"id": "after", "account_key": platform_owner_key, "run_id": "latest", "sent_at": "2026-12-14T16:00:00Z"},
                    {"id": "other-run", "account_key": platform_owner_key, "run_id": "earlier", "sent_at": "2026-12-14T16:00:01Z"},
                ])
                prefs.data["reply_records"] = [
                    {"id": "imported", "account_key": platform_owner_key, "timestamp": "2026-12-15 08:00:00"},
                    {"id": "after", "account_key": platform_owner_key, "timestamp": "2026-12-15 09:00:00"},
                ]
                prefs.flush()
                self.assertEqual(srv._rpc_reply_records_list({"scope": "recent"})["sent_records"], [])
                srv.auto_reply_controller.note_combined_run("latest")
                recent = srv._rpc_reply_records_list({"scope": "recent", "limit": 1, "offset": 1})
                self.assertEqual(recent["total"], 2)
                self.assertEqual([row["id"] for row in recent["sent_records"]], ["before"])
                today = srv._rpc_reply_records_list({"scope": "today"})
                today_ids = {row["id"] for row in today["sent_records"]}
                self.assertTrue({"after", "other-run", "imported"} <= today_ids)
                self.assertNotIn("before", today_ids)
                self.assertEqual(srv._rpc_reply_records_list({"scope": "all", "limit": 1})["total"], 6)

            self.assertEqual(new_item["source_name_masked"], False)
            self.assertEqual(new_item["sent_at"], stored["sent_at"])

    def test_greeting_records_expose_name_and_chat_link_missing_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "ledger.sqlite3"
            with closing(sqlite3.connect(db_path)) as db:
                db.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS assessments (
                        run_id TEXT NOT NULL,
                        candidate_hash TEXT NOT NULL,
                        candidate_name TEXT NOT NULL,
                        assessed_at TEXT,
                        updated_at TEXT NOT NULL,
                        electronic_score INTEGER,
                        overall_score INTEGER,
                        decision TEXT NOT NULL,
                        pros TEXT NOT NULL DEFAULT '',
                        cons TEXT NOT NULL DEFAULT '',
                        electronic_evidence TEXT,
                        PRIMARY KEY(run_id, candidate_hash)
                    );
                    CREATE TABLE IF NOT EXISTS run_identity (
                        run_id TEXT PRIMARY KEY,
                        position TEXT
                    );
                    """
                )
                db.execute(
                    "INSERT INTO assessments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "run-1", "hash-full", "示例甲", "2026-12-15T09:00:00+08:00",
                        "2026-12-15T09:00:00+08:00", 80, 80, "sent", "装配", "无",
                        json.dumps({"candidate_alias": "示**", "job_title": "合成岗位"}, ensure_ascii=False),
                    ),
                )
                db.execute(
                    "INSERT INTO assessments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "run-1", "hash-masked", "乙**", "2026-12-15T09:01:00+08:00",
                        "2026-12-15T09:01:00+08:00", 70, 70, "skipped", "装配", "无",
                        json.dumps({"candidate_alias": "乙**", "job_title": "合成岗位"}, ensure_ascii=False),
                    ),
                )
                db.execute(
                    "INSERT INTO assessments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "run-1", "hash-missing", "", "2026-12-15T09:02:00+08:00",
                        "2026-12-15T09:02:00+08:00", 60, 60, "review", "装配", "无",
                        json.dumps({"candidate_alias": "张**", "job_title": "合成岗位"}, ensure_ascii=False),
                    ),
                )
                db.commit()
            srv = sidecar_server.SidecarServer(
                bearer_token="a" * 64,
                provider=_make_test_provider(root),
                boss_adapter=_IdentityReplyBoss([]),
                platform_client=PlatformClient(in_memory=True),
                db_path=db_path,
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                auto_start_monitor=False,
            )
            srv.platform_client.candidate_name_scope = lambda: "fixture-owner"
            srv._observe_native_record_account = lambda: "fixture-boss"
            owner = chat_archive_keys("fixture-owner", "", "")[0]
            with closing(srv._open_ledger()) as db:
                db.execute("INSERT INTO greeting_record_owners SELECT run_id, candidate_hash, ? FROM assessments", (owner,))
            res = srv._rpc_run_greeting_records({"decision": "all", "scope": "all", "limit": 20})
            self.assertTrue(res["ok"])
            by_alias = {item["candidate_alias"]: item for item in res["items"]}
            self.assertEqual(by_alias["示**"]["candidate_name_state"], "source_full")
            self.assertEqual(by_alias["示**"]["chat_link_state"], "unlinked")
            self.assertEqual(by_alias["乙**"]["candidate_name_state"], "source_masked")
            self.assertEqual(by_alias["张**"]["candidate_name_state"], "missing")
            self.assertEqual(by_alias["张**"]["candidate_name"], "")
            self.assertEqual(by_alias["张**"]["chat_link_state"], "unlinked")
            self.assertEqual(by_alias["张**"]["candidate_alias"], "张**")

            srv.platform_client.candidate_names = CandidateNames(root / "names.sqlite3", InMemoryMockCipher())
            srv.boss.read_bound_native_account_id = lambda: "fixture-boss"
            dialog = read_dialog(
                [_bubble("message-fixture", 1, "item-myself", "样本正文", y=220, time_text="21:06")],
                name="乙样本", job="合成岗位", account="fixture-boss", candidate_token="candidate-fixture",
            )
            account_key, conversation_key = chat_archive_keys("fixture-owner", "fixture-boss", "sample-thread")
            candidate_uid = chat_candidate_uid(account_key, "candidate-fixture")
            archive = ChatArchive(root / "chat.sqlite3", InMemoryMockCipher())
            self.assertEqual(archive.capture("fixture-owner", dialog, captured_at=OBSERVED.isoformat()), 1)
            conversations, messages = [], []

            def confirm_conversations(batch):
                conversations.extend(batch)
                return {"acknowledged_conversation_keys": [row["conversation_key"] for row in batch]}

            def confirm_messages(batch):
                messages.extend(batch)
                return {"acknowledged_client_message_ids": [row["client_message_id"] for row in batch]}

            self.assertEqual(archive.flush_metadata("different-owner", self.fail), 0)
            self.assertEqual(archive.flush_metadata("fixture-owner", confirm_conversations), 1)
            self.assertEqual(archive.flush("fixture-owner", confirm_messages), 1)
            metadata, = conversations
            message, = messages
            self.assertEqual(
                (metadata["source_candidate_name"], metadata["source_job_title"], metadata["candidate_uid"]),
                ("乙样本", "合成岗位", candidate_uid),
            )
            for row in (metadata, message):
                self.assertEqual((row["account_key"], row["conversation_key"]), (account_key, conversation_key))
            self.assertEqual(message["sent_at_text"], "21:06")
            self.assertEqual(message["sent_at"], "2026-12-15T21:06:00+08:00")
            self.assertEqual(message["observed_at"], metadata["captured_at"])
            self.assertNotEqual(message["sent_at"], message["observed_at"])

            # The greeting already observed the candidate identity. Only the chat supplies the full name.
            srv.platform_client.candidate_names.observe(
                "fixture-owner", by_alias["乙**"]["id"], "乙**",
                account="fixture-boss", geek_id="candidate-fixture",
            )
            controller = srv.auto_reply_controller
            self.assertEqual(controller._observe_chat_name("fixture-owner", dialog), conversation_key)
            masked_dialog = {**dialog, "candidate_name": "乙**", "source_candidate_name": "乙**",
                             "source_name_masked": True}
            linkage = ear.sent_reply_chat_linkage(masked_dialog, "fixture-owner")
            controller._persist_sent_reply(
                candidate_alias="乙**", job_title="合成岗位", question_summary="样本问题",
                reply_text="样本回答", needs_verification=False, turn_fingerprint="fixture-turn",
                name_source=masked_dialog, name_owner="fixture-owner",
                account_key=linkage["account_key"], conversation_key=linkage["conversation_key"],
                candidate_uid=linkage["candidate_uid"], source_name_masked=linkage["source_name_masked"],
            )
            greeting = next(row for row in srv._rpc_run_greeting_records({})["items"]
                            if row["id"] == by_alias["乙**"]["id"])
            reply, = srv._rpc_reply_records_list({})["sent_records"]
            for row in (greeting, reply):
                self.assertEqual(
                    (row["candidate_name"], row["job_title"], row["conversation_key"]),
                    ("乙样本", "合成岗位", conversation_key),
                )
            self.assertEqual(greeting["chat_link_state"], "linked")
            self.assertEqual(greeting["timestamp"], "2026-12-15T09:01:00+08:00")
            self.assertEqual(reply["candidate_uid"], candidate_uid)
            self.assertNotEqual(reply["sent_at"], message["observed_at"])

            # Switching platform account isolates records; switching BOSS account does not block.
            srv.platform_client.candidate_name_scope = lambda: "different-owner"
            srv._observe_native_record_account = lambda: "fixture-boss"
            srv.boss.read_bound_native_account_id = lambda: "fixture-boss"
            self.assertEqual(srv._rpc_run_greeting_records({})["items"], [])
            self.assertEqual(srv._rpc_reply_records_list({})["sent_records"], [])

            srv.platform_client.candidate_name_scope = lambda: "fixture-owner"
            srv._observe_native_record_account = lambda: "different-boss"
            srv.boss.read_bound_native_account_id = lambda: "different-boss"
            self.assertEqual(len(srv._rpc_run_greeting_records({})["items"]), 3)
            self.assertEqual(len(srv._rpc_reply_records_list({})["sent_records"]), 1)


if __name__ == "__main__":
    unittest.main()
