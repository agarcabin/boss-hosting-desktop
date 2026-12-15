"""Synthetic UIA regressions for beta.19 chat identity and segmented receipts."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from adapters import boss_electron as be
from anomaly_monitor import AnomalyMonitor
from chat_archive import chat_archive_keys
from electron_auto_reply import ElectronAutoReplyController
from platform_client import PlatformClient
from secrets_dpapi import InMemoryMockCipher
from test_beta11_auto_reply_identity import (
    Node, Walker, _IdentityReplyBoss, _make_test_provider, text_node,
)
from test_beta13_dialog_identity import _FakeClock
from test_item92_chat_metadata import OBSERVED, _bubble, row_item


class ChatFixture:
    def __init__(self, *, row_id="conversationId=thread-original", pane_id="thread-original"):
        self.row = row_item(row_id)
        self.row.CurrentClassName = "selected"
        self.row._children[1].CurrentName = "合成甲"
        self.header = Node(
            be.CT_GROUP, class_name="chat-header",
            automation_id=f"conversationId={pane_id}" if pane_id else "",
            bounds={"x": 500, "y": 10, "width": 550, "height": 110},
            children=[
                Node(be.CT_TEXT, name="合成甲", class_name="name-box",
                     bounds={"x": 520, "y": 40, "width": 220, "height": 34}),
                Node(be.CT_TEXT, name="合成岗位", class_name="position-name",
                     bounds={"x": 520, "y": 80, "width": 220, "height": 34}),
            ],
        )
        self.editor = Node(be.CT_EDIT, class_name="boss-chat-editor-input")
        self.button = Node(be.CT_BUTTON, name="发送")
        self.bubbles = [_bubble("bubble-001", 1, "item-friend", "Fixture A question?", y=220)]
        self.other_panels = []
        self.pane_identity_node = self.header
        self.writes = []
        self.submits = []
        self.draft = ""
        self.on_write = lambda: None
        self.on_submit = self.append_receipt
        self.boss = _IdentityReplyBoss([])
        self.boss.read_current_chat_dialog = self.read
        self.boss.read_bound_native_account_id = lambda: "account-fixture"
        clock = _FakeClock()
        self.adapter = be.BossElectronAdapter(
            backend=SimpleNamespace(), sleep_fn=clock.sleep, monotonic_fn=clock.monotonic,
        )
        self.adapter.read_current_chat_dialog = self.read
        self.adapter.detect_state = self.boss.detect_state
        self.boss.send_chat_reply_segments = self.adapter.send_chat_reply_segments

    def read(self, **_kwargs):
        walker = Walker()
        doc = walker.link(Node(
            be.CT_DOCUMENT, bounds={"x": 0, "y": 0, "width": 1100, "height": 800},
            children=[
                Node(be.CT_LIST, children=[self.row]),
                Node(be.CT_GROUP, class_name="ui-dropmenu-label",
                     automation_id="bossAccountId=account-fixture"),
                self.header, self.editor, self.button, *self.bubbles, *self.other_panels,
            ],
        ))
        dialog = be.extract_current_chat_dialog(doc, walker=walker, observed_at=OBSERVED)
        dialog["draft"] = self.draft
        return dialog

    def replace_pane(self):
        self.pane_identity_node.CurrentAutomationId = "conversationId=thread-replacement"
        self.bubbles[0] = _bubble("bubble-002", 1, "item-friend", "Fixture B question?", y=220)

    def nest_pane_identity(self, depth):
        bounds = {"x": 523, "y": 43, "width": 150, "height": 24}
        self.pane_identity_node = Node(
            be.CT_TEXT, name="合成甲", automation_id=self.header.CurrentAutomationId, bounds=bounds,
        )
        self.header.CurrentAutomationId = ""
        child = self.pane_identity_node
        for _ in range(depth - 1):
            child = Node(be.CT_GROUP, children=[child])
        self.header._children[0] = Node(
            be.CT_GROUP, class_name="name-box", bounds=bounds, children=[child],
        )

    def write(self, editor, text):
        self.writes.append(text)
        self.draft = text
        self.on_write()
        return True

    def submit(self, button):
        self.submits.append(self.draft)
        self.on_submit()

    def append_receipt(self):
        sequence = len(self.bubbles) + 1
        self.bubbles.append(_bubble(
            f"receipt-{sequence:03}", sequence, "item-myself", self.draft, y=220 + 55 * sequence,
        ))
        self.draft = ""

    def send(self, *segments, **kwargs):
        before = self.read()
        return self.adapter.send_chat_reply_segments(
            list(segments), expected_conversation_id=before["conversation_id"],
            expected_selected_row_id=before["selected_row_id"],
            expected_messages=be._chat_message_identity(before),
            **be._chat_native_expectations(before), **kwargs,
        )


class PanelIdentityTests(unittest.TestCase):
    def force_reply(self, fixture, generate):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            client = PlatformClient(
                in_memory=True, retry_queue_path=path / "q.json", cipher=InMemoryMockCipher(),
            )
            client._user = {"id": 101, "desktop_chat_sync_v1": True, "desktop_chat_metadata_v1": True}
            client._access_token = "fixture-A"
            ctrl = ElectronAutoReplyController(
                boss_adapter=fixture.boss, anomaly_monitor=AnomalyMonitor(boss_adapter=fixture.boss),
                platform_client=client, config_provider=_make_test_provider(path),
                reply_db_path=path / "reply.db", reply_prefs_root=path,
            )
            with (
                patch.object(ctrl, "_resolve_job_mapping", return_value={"mapped": True, "job_id": 1}),
                patch.object(ctrl, "_build_cloud_engine",
                             return_value=(SimpleNamespace(generate=generate), lambda: None)),
                patch.object(fixture.adapter, "_write_chat_editor_text", side_effect=fixture.write),
                patch.object(be, "_invoke_chat_submit", side_effect=fixture.submit),
            ):
                result = ctrl.force_reply_current_dialog()
            scope = client.chat_archive_scope()
            messages, metadata = [], []
            client._chat_archive.flush(scope, lambda data: messages.extend(data) or {})
            client._chat_archive.flush_metadata(scope, lambda data: metadata.extend(data) or {})
            key = chat_archive_keys(scope, "account-fixture", be._chat_native_conversation_id("thread-original"))[1]
            name = client.candidate_names.lookup(scope, "chat:" + key)
            return result, [(entry["conversation_key"], entry["content"]) for entry in messages], [
                entry["conversation_key"] for entry in metadata
            ], name, key

    def test_conflicting_pane_cannot_archive_even_when_generation_would_handoff(self):
        for depth, conflict in ((0, False), (0, True), (1, False), (1, True), (16, True)):
            with self.subTest(depth=depth, conflict=conflict):
                fixture = ChatFixture()
                if depth:
                    fixture.nest_pane_identity(depth)
                if conflict:
                    fixture.replace_pane()
                generated = []
                result, messages, metadata, name, key = self.force_reply(
                    fixture, lambda _: generated.append(True) or {"action": "manual"},
                )
                self.assertEqual(result["action"], "manual")
                self.assertEqual(generated, [] if conflict else [True])
                self.assertEqual(messages, [] if conflict else [(key, "Fixture A question?")])
                self.assertEqual(metadata, [] if conflict else [key])
                self.assertEqual(name or "", "" if conflict else "合成甲")
                self.assertEqual(fixture.writes, [])
                self.assertEqual(fixture.submits, [])

    def test_pane_switch_during_generation_cannot_write_or_submit(self):
        for depth, switch in ((0, False), (0, True), (1, False), (1, True), (16, False), (16, True)):
            with self.subTest(depth=depth, switch=switch):
                fixture = ChatFixture()
                if depth:
                    fixture.nest_pane_identity(depth)

                def generate(request):
                    self.assertEqual(request["snapshot"]["messages"][0]["text"], "Fixture A question?")
                    if switch:
                        fixture.replace_pane()
                    return {"action": "reply", "text": "Fixture reply", "segments": ["Fixture reply"]}

                result, messages, metadata, name, key = self.force_reply(fixture, generate)
                self.assertEqual(fixture.writes, [] if switch else ["Fixture reply"])
                self.assertEqual(fixture.submits, [] if switch else ["Fixture reply"])
                self.assertEqual(result["action"], "manual" if switch else "replied")
                expected_messages = [(key, "Fixture A question?")]
                if not switch:
                    expected_messages.append((key, "Fixture reply"))
                self.assertEqual(messages, expected_messages)
                self.assertEqual(metadata, [key])
                self.assertEqual(name, "合成甲")

    def test_pane_switch_after_write_cannot_submit(self):
        fixture = ChatFixture()
        fixture.nest_pane_identity(4)
        fixture.on_write = fixture.replace_pane
        with (
            patch.object(fixture.adapter, "_write_chat_editor_text", side_effect=fixture.write),
            patch.object(be, "_invoke_chat_submit", side_effect=fixture.submit),
        ):
            result = fixture.send("Fixture reply")
        self.assertEqual(result["reason"], "conversation_changed_before_submit")
        self.assertEqual(fixture.writes, ["Fixture reply"])
        self.assertEqual(fixture.submits, [])

    def test_pane_switch_with_receipt_cannot_confirm_or_archive(self):
        fixture = ChatFixture()
        fixture.nest_pane_identity(4)
        receipts = []

        def submit():
            fixture.replace_pane()
            fixture.append_receipt()

        fixture.on_submit = submit
        with (
            patch.object(fixture.adapter, "_write_chat_editor_text", side_effect=fixture.write),
            patch.object(be, "_invoke_chat_submit", side_effect=fixture.submit),
        ):
            result = fixture.send("Fixture one", "Fixture two", on_archive_receipt=lambda *args: receipts.append(args))
        self.assertTrue(result["pending_verification"])
        self.assertEqual(result["sent_texts"], [])
        self.assertEqual(fixture.writes, ["Fixture one"])
        self.assertEqual(fixture.submits, ["Fixture one"])
        self.assertEqual(receipts, [])

    def test_conflicting_receipt_does_not_add_bubbles_or_metadata_to_the_outbox(self):
        fixture = ChatFixture()
        fixture.nest_pane_identity(4)

        def submit():
            fixture.replace_pane()
            fixture.append_receipt()

        fixture.on_submit = submit
        result, messages, metadata, name, key = self.force_reply(
            fixture, lambda _: {"action": "reply", "segments": ["Fixture one", "Fixture two"]},
        )
        self.assertTrue(result["pending_verification"])
        self.assertEqual(fixture.writes, ["Fixture one"])
        self.assertEqual(fixture.submits, ["Fixture one"])
        self.assertEqual(messages, [(key, "Fixture A question?")])
        self.assertEqual(metadata, [key])
        self.assertEqual(name, "合成甲")

    def test_pane_switch_after_confirmed_receipt_cannot_write_next_segment(self):
        fixture = ChatFixture()
        fixture.nest_pane_identity(4)
        receipts = []

        def receipt(_, ids):
            receipts.append(ids)
            fixture.replace_pane()

        with (
            patch.object(fixture.adapter, "_write_chat_editor_text", side_effect=fixture.write),
            patch.object(be, "_invoke_chat_submit", side_effect=fixture.submit),
        ):
            result = fixture.send("Fixture one", "Fixture two", on_archive_receipt=receipt)
        self.assertEqual(result["reason"], "conversation_changed_before_send")
        self.assertEqual(result["sent_texts"], ["Fixture one"])
        self.assertEqual(fixture.writes, ["Fixture one"])
        self.assertEqual(fixture.submits, ["Fixture one"])
        self.assertEqual(receipts, [("receipt-002",)])

    def test_classless_title_with_native_id_rejects_an_id_change_without_left_id(self):
        fixture = ChatFixture(row_id="")
        fixture.nest_pane_identity(3)
        fixture.header.CurrentClassName = ""
        fixture.header._children[0].CurrentClassName = ""

        def generate(_):
            fixture.pane_identity_node.CurrentAutomationId = "conversationId=thread-replacement"
            return {"action": "reply", "text": "Fixture reply"}

        result, messages, metadata, name, _ = self.force_reply(fixture, generate)
        self.assertEqual(result["reason"], "conversation_id_mismatch")
        self.assertEqual(fixture.writes, [])
        self.assertEqual(fixture.submits, [])
        self.assertEqual(messages, [])
        self.assertEqual(metadata, [])
        self.assertFalse(name)

    def test_transcript_conversation_link_does_not_identify_current_pane(self):
        fixture = ChatFixture()
        fixture.bubbles[0].CurrentAutomationId += ";conversationId=thread-linked"
        self.assertFalse(fixture.read()["native_identity_conflict"])

    def test_pane_checks_all_explicit_ids_even_without_a_left_native_id(self):
        fixture = ChatFixture(row_id="", pane_id="")
        fixture.nest_pane_identity(3)
        name_box = fixture.header._children[0]
        name_box._children.append(Node(
            be.CT_GROUP, bounds=be._element_bounds(name_box),
            automation_id="conversationId=thread-original;chatId=thread-second",
        ))
        fixture.pane_identity_node.CurrentAutomationId = "sessionId=thread-third"
        self.assertTrue(fixture.read()["native_identity_conflict"])
        fixture.pane_identity_node.CurrentAutomationId = "sessionId=thread-original"
        self.assertTrue(fixture.read()["native_identity_conflict"])

    def test_unrelated_hidden_and_quoted_ids_do_not_override_the_title(self):
        fixture = ChatFixture()
        fixture.nest_pane_identity(3)
        bounds = be._element_bounds(fixture.pane_identity_node)
        unrelated = "conversationId=thread-unrelated"
        hidden = Node(be.CT_GROUP, bounds=bounds, children=[
            Node(be.CT_TEXT, bounds=bounds, automation_id=unrelated),
        ])
        hidden.CurrentIsOffscreen = True
        fixture.header._children.extend([
            hidden,
            Node(be.CT_GROUP, class_name="message-quote", bounds=bounds, children=[
                Node(be.CT_HYPERLINK, bounds=bounds, automation_id=unrelated),
            ]),
            Node(be.CT_PANE, bounds=bounds, children=[
                Node(be.CT_TEXT, class_name="name-text", bounds=bounds, automation_id=unrelated),
            ]),
        ])
        fixture.other_panels.append(Node(be.CT_GROUP, bounds=bounds, automation_id=unrelated))
        fixture.bubbles[0]._children.append(Node(be.CT_HYPERLINK, bounds=bounds, automation_id=unrelated))
        result, messages, metadata, name, key = self.force_reply(
            fixture, lambda _: {"action": "reply", "text": "Fixture reply", "segments": ["Fixture reply"]},
        )
        self.assertEqual(result["action"], "replied")
        self.assertEqual(fixture.writes, ["Fixture reply"])
        self.assertEqual(fixture.submits, ["Fixture reply"])
        self.assertEqual(messages, [(key, "Fixture A question?"), (key, "Fixture reply")])
        self.assertEqual(metadata, [key])
        self.assertEqual(name, "合成甲")


class RowReceiptTests(unittest.TestCase):
    def test_row_refresh_after_confirmed_receipt_still_requires_native_identity(self):
        for row_id in ("geekId=fixture-geek", ""):
            with self.subTest(row_id=row_id):
                fixture = ChatFixture(row_id=row_id, pane_id="")

                def receipt(_, ids):
                    if ids == ("receipt-002",):
                        fixture.row._children[0].CurrentName = "21:07"

                with (
                    patch.object(fixture.adapter, "_write_chat_editor_text", side_effect=fixture.write),
                    patch.object(be, "_invoke_chat_submit", side_effect=fixture.submit),
                ):
                    result = fixture.send("Fixture one", "Fixture two", on_archive_receipt=receipt)
                self.assertEqual(result["ok"], bool(row_id), result)
                self.assertEqual(fixture.submits, ["Fixture one", "Fixture two"] if row_id else ["Fixture one"])

    def test_row_refresh_before_submit_does_not_rebind(self):
        fixture = ChatFixture(row_id="geekId=fixture-geek", pane_id="")

        def refresh():
            fixture.row._children[0].CurrentName = "21:07"

        fixture.on_write = refresh
        with (
            patch.object(fixture.adapter, "_write_chat_editor_text", side_effect=fixture.write),
            patch.object(be, "_invoke_chat_submit", side_effect=fixture.submit),
        ):
            result = fixture.send("Fixture one")
        self.assertEqual(result["reason"], "conversation_changed_before_submit")
        self.assertEqual(fixture.submits, [])

    def test_receipt_allows_only_a_proven_same_candidate_refresh(self):
        for change in (
            "none", "clock", "preview", "missing-id", "changed-id", "no-id", "no-receipt", "history", "delayed",
        ):
            with self.subTest(change=change):
                fixture = ChatFixture(
                    row_id="" if change == "no-id" else "geekId=fixture-geek", pane_id="",
                )
                before_row = fixture.read()["selected_row_id"]

                def submit():
                    if len(fixture.submits) == 1 and change != "none":
                        if change == "preview":
                            fixture.row._children.append(text_node("Fixture preview?", x=140, y=150))
                        else:
                            fixture.row._children[0].CurrentName = "21:07"
                        self.assertNotEqual(fixture.read()["selected_row_id"], before_row)
                    if change == "missing-id":
                        fixture.row.CurrentAutomationId = ""
                    if change == "changed-id":
                        fixture.row.CurrentAutomationId = "geekId=another-geek"
                    if change == "history":
                        fixture.bubbles[0] = _bubble(
                            "bubble-001", 1, "item-friend", "Different question?", y=220,
                        )
                    if change == "delayed" and len(fixture.submits) == 1:
                        def read_after_refresh():
                            first_poll = fixture.read()
                            fixture.append_receipt()
                            fixture.adapter.read_current_chat_dialog = fixture.read
                            return first_poll

                        fixture.adapter.read_current_chat_dialog = read_after_refresh
                    elif change != "no-receipt":
                        fixture.append_receipt()
                    else:
                        fixture.draft = ""

                fixture.on_submit = submit
                receipts = []
                with (
                    patch.object(fixture.adapter, "_write_chat_editor_text", side_effect=fixture.write),
                    patch.object(be, "_invoke_chat_submit", side_effect=fixture.submit),
                ):
                    result = fixture.send(
                        "Fixture one", "Fixture two", on_archive_receipt=lambda _, ids: receipts.append(ids),
                    )
                confirmed = change in ("none", "clock", "preview", "delayed")
                self.assertEqual(result["ok"], confirmed, result)
                self.assertEqual(fixture.submits, ["Fixture one", "Fixture two"] if confirmed else ["Fixture one"])
                self.assertEqual(receipts, [("receipt-002",), ("receipt-003",)] if confirmed else [])
                if not confirmed:
                    self.assertTrue(result["pending_verification"])
