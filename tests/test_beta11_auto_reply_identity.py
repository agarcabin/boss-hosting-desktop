"""beta.11 regression: stable chat conversation identity and positioned-header job titles.

All fixtures are synthetic; no real candidate names, chat content or credentials.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from adapters import boss_electron as be
import anomaly_monitor as am
import electron_auto_reply as ear
from test_beta5_coworker_display_reply_force import (
    _FakePlatformForReply,
    _MockUiaNode as Node,
    _MockWalker as Walker,
    _make_test_provider,
)


def text_node(label: str, *, x: int = 0, y: int = 0, class_name: str = "") -> Node:
    return Node(be.CT_TEXT, name=label, class_name=class_name, bounds={"x": x, "y": y, "width": 80, "height": 18})


def chat_row(
    y: int,
    header: str,
    second_line: str,
    *,
    clock: str = "21:06",
    automation_id: str = "",
    unread: bool = True,
) -> Node:
    """Synthetic BOSS row: timestamp + masked name on the header line, title/preview below."""
    children = [
        text_node(clock, x=316, y=y),
        text_node(header, x=140, y=y),
        text_node(second_line, x=140, y=y + 30),
    ]
    if unread:
        children.append(Node(be.CT_TEXT, class_name="unread-dot"))
    return Node(
        be.CT_LIST_ITEM,
        automation_id=automation_id,
        bounds={"x": 60, "y": y, "width": 300, "height": 60},
        children=children,
    )


def build_doc(rows: list[Node]) -> tuple[Node, Walker]:
    walker = Walker()
    doc = walker.link(Node(be.CT_DOCUMENT, children=[Node(be.CT_LIST, children=rows)]))
    return doc, walker


def diagnostics_from(logs: list[str]) -> list[dict]:
    return [
        json.loads(message.split(" ", 1)[1])
        for message in logs
        if message.startswith("reply_job_diagnostic ")
    ]


class ChatRowIdentityTests(unittest.TestCase):
    def test_masked_duplicate_names_get_unique_positions_and_no_ambiguity(self):
        doc, walker = build_doc([
            chat_row(100, "陈**", "产品经理"),
            chat_row(180, "陈**", "产品经理"),
        ])
        rows = be.extract_chat_conversations(doc, walker=walker)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["candidate_name"] for r in rows}, {"陈**"})
        self.assertEqual({r["job_title"] for r in rows}, {"产品经理"})
        self.assertEqual(len({r["conversation_id"] for r in rows}), 2)
        self.assertEqual([r["identity_slot"] for r in rows], [1, 2])
        self.assertEqual({r["identity_source"] for r in rows}, {"composite_position"})
        self.assertEqual({r["identity_conflict_source"] for r in rows}, {"shared_composite_key"})
        self.assertFalse(any(r.get("identity_ambiguous") for r in rows))
        self.assertEqual(rows[0]["chat_diagnostics"]["title_source"], "positioned_second_line")

    def test_repeated_scan_of_same_row_merges_instead_of_conflicting(self):
        row = chat_row(100, "陈**", "产品经理")
        doc, walker = build_doc([row, row])
        rows = be.extract_chat_conversations(doc, walker=walker)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0].get("identity_ambiguous"))
        self.assertEqual(rows[0]["identity_conflict_source"], "")
        first_id = rows[0]["conversation_id"]
        rows_again = be.extract_chat_conversations(doc, walker=walker)
        self.assertEqual([r["conversation_id"] for r in rows_again], [first_id])

    def test_conversation_id_fallback_uses_preview_before_position(self):
        doc, walker = build_doc([
            chat_row(100, "陈**", "请问包吃住吗？"),
            chat_row(180, "陈**", "还在招聘吗？"),
        ])
        rows = be.extract_chat_conversations(doc, walker=walker)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["identity_source"] for r in rows}, {"composite"})
        self.assertEqual(len({r["conversation_id"] for r in rows}), 2)
        self.assertFalse(any(r.get("identity_ambiguous") for r in rows))

    def test_native_row_id_is_preferred_and_stable(self):
        doc, walker = build_doc([
            chat_row(100, "陈**", "产品经理", automation_id="conversation_id=demo001"),
            chat_row(180, "陈**", "产品经理", automation_id="conversation_id=demo002"),
        ])
        rows = be.extract_chat_conversations(doc, walker=walker)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["identity_source"] for r in rows}, {"native_row_id"})
        self.assertEqual(len({r["conversation_id"] for r in rows}), 2)
        self.assertTrue(all(r["conversation_id"].startswith("boss-conv-") for r in rows))
        rows_again = be.extract_chat_conversations(doc, walker=walker)
        self.assertEqual(
            [r["conversation_id"] for r in rows],
            [r["conversation_id"] for r in rows_again],
        )

    def test_known_published_title_beats_positioned_second_line_guess(self):
        doc, walker = build_doc([
            chat_row(100, "陈**", "装配检验员"),
            chat_row(180, "陈**", "请问包吃住吗？"),
        ])
        rows = be.extract_chat_conversations(doc, walker=walker, known_job_titles=("装配检验员",))
        self.assertEqual(rows[0]["job_title"], "装配检验员")
        self.assertEqual(rows[0]["preview"], "")
        self.assertEqual(rows[0]["chat_diagnostics"]["title_source"], "known_job_title")
        self.assertEqual(rows[1]["job_title"], "")
        self.assertEqual(rows[1]["preview"], "请问包吃住吗？")
        self.assertTrue(rows[1]["chat_diagnostics"]["title_looks_like_preview"])

    def test_coalesced_header_without_space_splits_masked_name_and_known_title(self):
        doc, walker = build_doc([chat_row(100, "陈**产品经理", "请问包吃住吗？")])
        rows = be.extract_chat_conversations(doc, walker=walker, known_job_titles=("产品经理",))
        self.assertEqual(rows[0]["candidate_name"], "陈**")
        self.assertEqual(rows[0]["job_title"], "产品经理")
        self.assertEqual(rows[0]["preview"], "请问包吃住吗？")
        self.assertEqual(rows[0]["chat_diagnostics"]["title_source"], "combined_header")
        self.assertFalse(rows[0].get("identity_ambiguous"))

    def test_conflicting_row_title_labels_are_a_title_problem_not_an_identity_problem(self):
        row = Node(
            be.CT_LIST_ITEM,
            bounds={"x": 60, "y": 100, "width": 300, "height": 60},
            children=[
                text_node("21:06", x=316, y=100),
                text_node("陈**", x=140, y=100),
                text_node("设备维护", x=140, y=130),
                Node(be.CT_GROUP, class_name="job-name", name="岗甲"),
                Node(be.CT_GROUP, class_name="job-name", name="岗乙"),
                Node(be.CT_TEXT, class_name="unread-dot"),
            ],
        )
        doc, walker = build_doc([row])
        rows = be.extract_chat_conversations(doc, walker=walker)
        self.assertEqual(rows[0]["job_title"], "")
        self.assertTrue(rows[0]["title_conflict"])
        self.assertFalse(rows[0].get("identity_ambiguous"))
        self.assertTrue(rows[0]["conversation_id"])


class _IdentityReplyBoss:
    """Minimal offline BOSS adapter returning scanner-shaped rows and matching dialogs."""

    def __init__(self, conversations: list[dict]) -> None:
        self.active_module = "chat"
        self.conversations = list(conversations)
        self.current: dict = {}
        self.sent_batches: list[list[str]] = []

    def current_display_info(self) -> tuple[str, str]:
        return "primary", "主屏"

    def detect_state(self, **_kwargs):
        return {
            "state": "workbench_ready",
            "active_module": "chat",
            "window": {"hwnd": 0x1001, "is_visible": True, "is_iconic": False},
            "documents": [{"url": "https://www.zhipin.com/web/client/index"}],
        }

    def read_unread_chat_badge(self, **_kwargs) -> int:
        return sum(1 for c in self.conversations if c.get("is_unread"))

    def ensure_chat_page(self, **_kwargs):
        return {"ok": True, "navigated": False, "previous_module": "chat", "active_module": "chat"}

    def scan_chat_conversations(self, **_kwargs):
        return [dict(c) for c in self.conversations]

    def open_chat_conversation(self, item: dict, **_kwargs):
        for conv in self.conversations:
            if conv["conversation_id"] == item["conversation_id"]:
                conv["is_unread"] = False
                conv["unread_count"] = 0
        self.current = {
            "ok": True,
            "conversation_id": item.get("identity_base_id") or item["conversation_id"],
            "selected_row_id": item["conversation_id"],
            "native_conversation_id": item.get("native_conversation_id", ""),
            "candidate_name": item["candidate_name"],
            "job_title": item["job_title"],
            "closed": False,
            "draft": "",
            "messages": [{"id": "m1", "role": "candidate", "text": "请问包吃住吗？", "kind": "text"}],
            "editor_found": True,
            "send_button_found": True,
        }
        return dict(self.current)

    def read_current_chat_dialog(self, **_kwargs):
        return dict(self.current)

    def send_chat_reply_segments(self, segments: list[str], **_kwargs):
        self.sent_batches.append(list(segments))
        for idx, seg in enumerate(segments):
            self.current.setdefault("messages", []).append(
                {"id": f"sent_{idx}", "role": "recruiter", "text": seg, "kind": "text"}
            )
        return {"ok": True, "sent_segments": list(segments)}


def _row_item(**overrides) -> dict:
    item = {
        "conversation_id": "conv-demo-1",
        "identity_base_id": be._make_chat_conversation_id("陈**", "装配检验员"),
        "native_conversation_id": "",
        "candidate_name": "陈**",
        "job_title": "装配检验员",
        "preview": "请问包吃住吗？",
        "chat_diagnostics": {"layout": "positioned_second_line", "title_source": "positioned_second_line"},
        "identity_source": "composite",
        "identity_slot": 0,
        "is_unread": True,
        "unread_count": 1,
        "is_selected": False,
    }
    item.update(overrides)
    return item


class AutoReplyIdentityTests(unittest.TestCase):
    def _controller(self, boss: _IdentityReplyBoss, tmp: str, logs: list[str]):
        root = Path(tmp)
        platform = _FakePlatformForReply()
        controller = ear.ElectronAutoReplyController(
            boss_adapter=boss,
            anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
            platform_client=platform,
            config_provider=_make_test_provider(root),
            reply_db_path=root / "reply.sqlite3",
            reply_prefs_root=root,
            on_log=lambda _lvl, msg: logs.append(msg),
            sleep_fn=lambda _s: None,
        )
        return controller, platform

    def test_reply_request_distinguishes_empty_reads_cards_and_recruiter_messages(self):
        fixture_body = "Synthetic message body excluded from diagnostics"
        cases = [
            ([], [], "no_messages_extracted", "unknown", "unknown", False, 0),
            ([], [{"role": "candidate", "kind": "attachment", "text": ""}],
             "latest_message_non_text_only", "candidate", "attachment", True, 1),
            ([], [{"role": "system", "kind": "contact_exchange", "text": ""}],
             "latest_message_non_text_only", "system", "contact_exchange", True, 1),
            ([{"role": "candidate", "kind": "text", "text": fixture_body}],
             [{"role": "candidate", "kind": "text", "text": fixture_body},
              {"role": "candidate", "kind": "attachment", "text": ""}],
             "latest_message_non_text_only", "candidate", "attachment", True, 1),
            ([{"role": "recruiter", "kind": "text", "text": fixture_body}], [],
             "latest_message_not_candidate", "recruiter", "text", False, 0),
            ([], [{"role": fixture_body, "kind": fixture_body, "text": ""}],
             "latest_message_non_text_only", "unknown", "unknown", False, 1),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            boss = _IdentityReplyBoss([])
            logs = []
            controller, platform = self._controller(boss, tmp, logs)
            dialog = boss.open_chat_conversation(_row_item())
            for messages, archive, reason, role, kind, card, empty in cases:
                with self.subTest(reason=reason, kind=kind):
                    logs.clear()
                    result = controller._execute_dialog_reply(
                        dict(dialog, messages=messages, archive_messages=archive),
                        {"mapped": True, "job_id": 223}, trace_id="fixture-trace", preview_only=True,
                    )
                    self.assertEqual((result["action"], result["reason"]), ("skipped", reason))
                    record, = diagnostics_from(logs)
                    self.assertEqual(record["stage"], "reply_request")
                    self.assertEqual(record["reason"], reason)
                    self.assertEqual(record["messages_count"], len(messages))
                    self.assertEqual(record["archive_messages_count"], len(archive))
                    self.assertEqual((record["last_role"], record["last_kind"]), (role, kind))
                    self.assertEqual(record["has_attachment_or_exchange"], card)
                    self.assertEqual(record["empty_body_skipped_count"], empty)
                    self.assertNotIn(fixture_body, repr(record))
                    self.assertNotIn(dialog["candidate_name"], repr(record))
            self.assertEqual(platform.kb_queries, [])

    def test_two_masked_duplicate_rows_reply_instead_of_identity_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            boss = _IdentityReplyBoss([
                _row_item(conversation_id="conv-demo-1-r01", identity_source="composite_position",
                          identity_conflict_source="shared_composite_key", identity_slot=1,
                          bounds={"x": 60, "y": 100, "width": 300, "height": 60}),
                _row_item(conversation_id="conv-demo-1-r02", identity_source="composite_position",
                          identity_conflict_source="shared_composite_key", identity_slot=2,
                          bounds={"x": 60, "y": 180, "width": 300, "height": 60}),
            ])
            logs: list[str] = []
            controller, platform = self._controller(boss, tmp, logs)
            from operation_counts import OperationCounts
            counts = OperationCounts(Path(tmp) / "operations.db", lambda: ("sample-person", 1), lambda: 1)
            controller.operation_counts = counts
            result = controller.process_unread_round(trigger="test_poll")
            self.assertEqual(counts.current()["replied"], 2)
            self.assertEqual(result["replied_count"], 2, result)
            self.assertEqual(len(boss.sent_batches), 2)
            self.assertEqual(len(platform.kb_queries), 2)
            self.assertEqual({q["job_id"] for q in platform.kb_queries}, {223})
            diagnostics = diagnostics_from(logs)
            row_logs = [d for d in diagnostics if d["stage"] == "conversation_row"]
            self.assertEqual(len(row_logs), 2)
            self.assertTrue(all(d["ok"] for d in row_logs))
            self.assertTrue(all(d["title_state"] == "present" for d in row_logs))
            self.assertEqual({d["identity_source"] for d in row_logs}, {"composite_position"})
            self.assertEqual({d["identity_conflict_source"] for d in row_logs}, {"shared_composite_key"})
            self.assertFalse(any(d.get("identity_ambiguous") for d in row_logs))
            self.assertNotIn("conversation_identity_incomplete", json.dumps(diagnostics))

    def test_extracted_positioned_header_rows_drive_real_replies(self):
        doc, walker = build_doc([
            chat_row(100, "陈**", "装配检验员", clock="21:06"),
            chat_row(180, "陈**", "装配检验员", clock="21:06"),
        ])
        rows = be.extract_chat_conversations(
            doc, walker=walker, known_job_titles=("装配检验员",),
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["job_title"] for r in rows], ["装配检验员", "装配检验员"])
        self.assertEqual(len({r["conversation_id"] for r in rows}), 2)
        self.assertFalse(any(r.get("identity_ambiguous") for r in rows))
        self.assertEqual({r["identity_source"] for r in rows}, {"composite_position"})
        with tempfile.TemporaryDirectory() as tmp:
            boss = _IdentityReplyBoss(rows)
            logs: list[str] = []
            controller, platform = self._controller(boss, tmp, logs)
            result = controller.process_unread_round(trigger="test_poll")
            self.assertEqual(result["replied_count"], 2, result)
            self.assertEqual(len(boss.sent_batches), 2)
            self.assertEqual({q["job_id"] for q in platform.kb_queries}, {223})
            row_logs = [d for d in diagnostics_from(logs) if d["stage"] == "conversation_row"]
            self.assertTrue(all(d["ok"] and d["title_state"] == "present" for d in row_logs))
            self.assertEqual({d["identity_source"] for d in row_logs}, {"composite_position"})

    def test_recalled_message_skips_only_one_conversation(self):
        with tempfile.TemporaryDirectory() as tmp:
            boss = _IdentityReplyBoss([
                _row_item(conversation_id="conv-demo-1-r01", identity_source="composite_position",
                          identity_conflict_source="shared_composite_key", identity_slot=1,
                          bounds={"x": 60, "y": 100, "width": 300, "height": 60}),
                _row_item(conversation_id="conv-demo-1-r02", identity_source="composite_position",
                          identity_conflict_source="shared_composite_key", identity_slot=2,
                          bounds={"x": 60, "y": 180, "width": 300, "height": 60}),
            ])
            opened = boss.open_chat_conversation
            def recall(item, **kw):
                dialog = opened(item, **kw)
                if item["identity_slot"] == 1:
                    dialog["all_messages"] = dialog["messages"] + [{"role": "system", "text": "你撤回了一条消息"}]
                return dialog
            boss.open_chat_conversation = recall
            controller, platform = self._controller(boss, tmp, [])
            result = controller.process_unread_round(trigger="test_poll")
            self.assertTrue(result["ok"])
            self.assertEqual(result["outcomes"][0]["reason"], "message_recalled")
            self.assertEqual(result["replied_count"], 1)
            self.assertEqual(len(platform.kb_queries), 1)
            self.assertEqual(len(boss.sent_batches), 1)
            self.assertEqual(controller._stats["handoffs"], 0)

    def test_missing_title_skips_with_diagnosable_parser_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            boss = _IdentityReplyBoss([
                _row_item(
                    conversation_id="conv-demo-2",
                    job_title="",
                    preview="请问包吃住吗？",
                    chat_diagnostics={
                        "layout": "timestamp_first",
                        "title_source": "none",
                        "title_looks_like_preview": True,
                        "title_conflict": False,
                    },
                ),
            ])
            logs: list[str] = []
            controller, platform = self._controller(boss, tmp, logs)
            result = controller.process_unread_round(trigger="test_poll")
            self.assertEqual([(o["action"], o["reason"]) for o in result["outcomes"]], [("skipped", "missing_job_title")])
            self.assertEqual(platform.kb_queries, [])
            self.assertEqual(boss.sent_batches, [])
            diagnostics = diagnostics_from(logs)
            row_log = next(d for d in diagnostics if d["stage"] == "conversation_row")
            handoff = next(d for d in diagnostics if d["stage"] == "job_handoff")
            self.assertTrue(row_log["ok"])
            self.assertEqual(row_log["title_state"], "missing")
            self.assertEqual(row_log["title_source"], "none")
            self.assertEqual(handoff["reason"], "missing_job_title")
            self.assertEqual(handoff["title_source"], "none")
            self.assertTrue(handoff["has_preview"])
            self.assertFalse(handoff["mapping_attempted"])

    def test_composite_row_id_matches_right_pane_base_id(self):
        dialog = {
            "ok": True,
            "conversation_id": be._make_chat_conversation_id("陈**", "装配检验员"),
            "selected_row_id": "conv-demo-1-r02",
            "native_conversation_id": "",
            "candidate_name": "陈**",
            "job_title": "装配检验员",
        }
        matched, reason = be._chat_dialog_matches_expected(
            dialog,
            expected_name="陈**",
            expected_job="装配检验员",
            expected_conv_id="conv-demo-1-r02",
        )
        self.assertTrue(matched, reason)
        mismatched_dialog = dict(dialog)
        mismatched_dialog["native_conversation_id"] = "boss-conv-aaaaaaaaaaaaaaaaaaaa"
        mismatched_dialog["selected_row_id"] = "boss-conv-aaaaaaaaaaaaaaaaaaaa"
        mismatch, mismatch_reason = be._chat_dialog_matches_expected(
            mismatched_dialog,
            expected_name="陈**",
            expected_job="装配检验员",
            expected_conv_id="boss-conv-ffffffffffffffffffff",
            expected_native_conv_id="boss-conv-ffffffffffffffffffff",
        )
        self.assertFalse(mismatch)
        self.assertEqual(mismatch_reason, "conversation_id_mismatch")


if __name__ == "__main__":
    unittest.main()
