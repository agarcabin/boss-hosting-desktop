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
        self.document_bounds = dict(x=0, y=0, width=1100, height=800)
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
            be.CT_DOCUMENT, bounds=self.document_bounds,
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

    def wrap_name_text(self, roles):
        self.nest_pane_identity(1)
        name_box = self.header._children[0]
        name_box.CurrentName = self.pane_identity_node.CurrentName
        child = self.pane_identity_node
        for role in reversed(roles):
            child = Node(role, name=name_box.CurrentName, bounds=be._element_bounds(name_box), children=[child])
        name_box._children[:] = [child]

    def related_contacts(self):
        area = be._element_bounds(self.header._children[0])
        bounds = dict(x=area["x"] + 60, y=area["y"], width=65, height=area["height"])
        return Node(be.CT_LIST, name="相关联系人", bounds=bounds, children=[
            Node(be.CT_LIST_ITEM, name="合成甲", bounds=bounds, children=[
                Node(be.CT_TEXT, name="合成甲", bounds=bounds,
                     automation_id="conversationId=thread-related;geekId=geek-related"),
            ]),
        ])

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
    def test_classless_profile_list_is_not_a_second_conversation_history(self):
        fixture = ChatFixture(row_id="", pane_id="")
        fixture.row.CurrentClassName = ""
        fixture.row._children[1].CurrentName = "Demo甲"
        box = lambda x, y, w, h: dict(x=x, y=y, width=w, height=h)
        fixture.header = Node(be.CT_GROUP, bounds=box(460, 0, 630, 165), children=[
            Node(be.CT_TEXT, name="Demo甲", bounds=box(470, 22, 110, 24)),
            Node(be.CT_LIST, bounds=box(480, 100, 130, 25), children=[
                Node(be.CT_LIST_ITEM, name="Synthetic profile", bounds=box(480, 100, 130, 25)),
            ]),
            Node(be.CT_TEXT, name="沟通职位：", bounds=box(700, 100, 80, 25)),
            Node(be.CT_TEXT, name="合成岗位", bounds=box(790, 100, 120, 25)),
        ])
        fixture.bubbles[:] = [Node(be.CT_LIST, bounds=box(460, 200, 630, 420), children=[
            Node(be.CT_LIST_ITEM, bounds=box(460, 250, 630, 80), children=[
                Node(be.CT_TEXT, name="Synthetic question?", bounds=box(490, 270, 120, 30)),
            ]),
        ])]
        result = fixture.read()
        self.assertEqual(result["candidate_name"], "Demo甲")
        self.assertEqual(result["chat_diagnostics"]["header_name"], "Demo甲")
        self.assertEqual(result["chat_diagnostics"]["header_name_masked"], "Demo甲")
        self.assertFalse(result["selected_row_id"])
        self.assertEqual(result["chat_diagnostics"]["same_header_identity_count"], 1)
        self.assertEqual([(m["role"], m["text"]) for m in result["messages"]], [("candidate", "Synthetic question?")])

    def test_reply_with_unique_unselected_header_requires_unchanged_turn(self):
        for changed in (False, True):
            with self.subTest(changed=changed):
                fixture = ChatFixture(row_id="", pane_id="")
                fixture.row.CurrentClassName = ""
                def generate(_):
                    if changed:
                        fixture.bubbles.append(_bubble("extra-001", 2, "item-friend", "New question", y=300))
                    return {"action": "reply", "segments": ["Fixture answer"]}

                result, *_ = self.force_reply(fixture, generate)
                self.assertEqual(result["action"], "manual" if changed else "replied")
                self.assertEqual(fixture.submits, [] if changed else ["Fixture answer"])

    def test_row_only_id_can_be_absent_from_pane_but_cannot_conflict(self):
        for switches in (False, True):
            with self.subTest(switches=switches):
                fixture = ChatFixture(row_id="conversationId=list-only", pane_id="")
                fixture.row.CurrentClassName = ""
                if switches:
                    fixture.on_write = lambda: setattr(fixture.header, "CurrentAutomationId", "conversationId=new-pane")
                with (patch.object(fixture.adapter, "_write_chat_editor_text", side_effect=fixture.write),
                      patch.object(be, "_invoke_chat_submit", side_effect=fixture.submit)):
                    result = fixture.send("Fixture answer", expected_row_identity={
                        "expected_native_conv_id": be._chat_native_conversation_id("list-only"),
                    })
                self.assertEqual(result["ok"], not switches)
                self.assertEqual(fixture.submits, [] if switches else ["Fixture answer"])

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
            account, key = chat_archive_keys(scope, "account-fixture", be._chat_native_conversation_id("thread-original"))
            name = client.candidate_names.lookup(scope, "chat:" + key, account_key=account)
            return result, [(entry["conversation_key"], entry["content"]) for entry in messages], [
                entry["conversation_key"] for entry in metadata
            ], name, key

    def test_wrapped_name_conflict_and_controls_through_force_reply(self):
        for roles in ((be.CT_BUTTON,), (be.CT_PANE,), (59999,), (be.CT_BUTTON, 59999, be.CT_PANE)):
            for case in ("same", "no_pane_id", "before_generation", "during_generation"):
                with self.subTest(roles=roles, case=case):
                    fixture = ChatFixture(pane_id="" if case == "no_pane_id" else "thread-original")
                    fixture.wrap_name_text(roles)
                    if case == "before_generation":
                        fixture.replace_pane()

                    def generate(request):
                        self.assertEqual(request["snapshot"]["messages"][0]["text"], "Fixture A question?")
                        if case == "during_generation":
                            fixture.replace_pane()
                        return {"action": "reply", "text": "Fixture reply", "segments": ["Fixture reply"]}

                    result, messages, metadata, name, key = self.force_reply(fixture, generate)
                    conflict = case in ("before_generation", "during_generation")
                    self.assertEqual(fixture.writes, [] if conflict else ["Fixture reply"])
                    self.assertEqual(fixture.submits, [] if conflict else ["Fixture reply"])
                    self.assertEqual(result["action"], "manual" if conflict else "replied")
                    expected_messages = [] if case == "before_generation" else [(key, "Fixture A question?")]
                    if not conflict:
                        expected_messages.append((key, "Fixture reply"))
                    self.assertEqual(messages, expected_messages)
                    self.assertEqual(metadata, [] if case == "before_generation" else [key])
                    self.assertEqual(name or "", "" if case == "before_generation" else "合成甲")

    def test_related_contacts_do_not_override_or_supply_current_identity(self):
        for placement in ("header", "name"):
            for case in ("same", "no_ids", "conflict", "switch"):
                with self.subTest(placement=placement, case=case):
                    has_ids = case != "no_ids"
                    fixture = ChatFixture(
                        row_id="conversationId=thread-original;geekId=geek-original" if has_ids else "",
                        pane_id="thread-original" if has_ids else "",
                    )
                    fixture.wrap_name_text((be.CT_BUTTON, 59999, be.CT_PANE))
                    field = fixture.header._children[0]
                    fixture.pane_identity_node._bounds = dict(x=524, y=43, width=44, height=24)
                    parent = field if placement == "name" else fixture.header
                    parent._children.insert(0, fixture.related_contacts())
                    if case == "conflict":
                        fixture.replace_pane()
                    dialog = fixture.read()
                    pane_token = "thread-replacement" if case == "conflict" else "thread-original"
                    self.assertEqual(dialog["pane_native_conversation_id"],
                                     be._chat_native_conversation_id(pane_token) if has_ids else "")
                    self.assertEqual(dialog["native_identity_conflict"], case == "conflict")
                    self.assertEqual(dialog["native_candidate_id"], "geek-original" if has_ids else "")
                    self.assertEqual(dialog["native_geek_id"], "geek-original" if has_ids else "")

                    def generate(_):
                        self.assertNotEqual(case, "conflict")
                        if case == "switch":
                            fixture.replace_pane()
                        return {"action": "reply", "text": "Fixture reply"}

                    result, messages, metadata, name, key = self.force_reply(fixture, generate)
                    send = case in ("same", "no_ids")
                    self.assertEqual(result["action"], "replied" if send else "manual")
                    self.assertEqual(fixture.writes, ["Fixture reply"] if send else [])
                    self.assertEqual(fixture.submits, fixture.writes)
                    expected = [(key, "Fixture A question?")] if case in ("same", "switch") else []
                    if case == "same":
                        expected.append((key, "Fixture reply"))
                    self.assertEqual(messages, expected)
                    self.assertEqual(metadata, [key] if expected else [])
                    self.assertEqual(name or "", "合成甲" if expected else "")

    def test_collection_roles_are_excluded_even_when_marked_as_title_fields(self):
        # Native UIA roles and Chromium providers exposing the equivalent ARIA role.
        for role, aria in (
            (be.CT_LIST, ""), (be.CT_LIST_ITEM, ""), (50003, ""), (50009, ""),  # combo box, menu
            (50011, ""), (50023, ""), (50024, ""),  # menu item, tree, tree item
            (50028, ""), (50029, ""), (50036, ""), (be.CT_TAB_ITEM, ""),  # data grid, data item, table
            (be.CT_PANE, "listbox"), (be.CT_GROUP, "option"), (59999, "grid"),
        ):
            for placement in ("header", "name"):
                with self.subTest(role=role, aria=aria, placement=placement):
                    fixture = ChatFixture()
                    fixture.wrap_name_text((be.CT_PANE, be.CT_BUTTON))
                    field = fixture.header._children[0]
                    container = fixture.related_contacts()
                    container.CurrentControlType = role
                    container.CurrentAriaRole = aria
                    container.CurrentClassName = "name-box"
                    container.CurrentAutomationId = "conversationId=thread-related"
                    # The collection and its different visible name must not win title selection.
                    container._children[0]._children[0].CurrentName = "合成乙"
                    parent = fixture.header if placement == "header" else field
                    parent._children.insert(0, container)
                    dialog = fixture.read()
                    self.assertTrue(dialog["ok"], dialog.get("reason"))
                    self.assertEqual(dialog["candidate_name"], "合成甲")
                    self.assertFalse(dialog["native_identity_conflict"])
                    self.assertEqual(dialog["native_candidate_id"], "")
                    self.assertEqual(dialog["pane_native_conversation_id"],
                                     be._chat_native_conversation_id("thread-original"))

    def test_explicit_contact_list_class_on_generic_layout(self):
        fixture = ChatFixture(row_id="", pane_id="")
        fixture.wrap_name_text((be.CT_BUTTON, be.CT_PANE))
        field = fixture.header._children[0]
        contacts = fixture.related_contacts()
        contacts.CurrentControlType = be.CT_GROUP
        contacts.CurrentClassName = "related-contact-list"
        contacts._children[0].CurrentControlType = be.CT_PANE
        field._children.append(contacts)
        dialog = fixture.read()
        self.assertEqual(dialog["pane_native_conversation_id"], "")
        self.assertEqual(dialog["native_candidate_id"], "")
        self.assertEqual(dialog["candidate_name"], "合成甲")

    def test_contacts_in_title_cannot_replace_the_fallback_transcript(self):
        for layout in ("contacts_only", "positioned_transcript", "positioned_messages"):
            with self.subTest(layout=layout):
                fixture = ChatFixture()
                contacts = fixture.related_contacts()
                contacts._children.append(fixture.related_contacts()._children[0])
                for n, item in enumerate(contacts._children, 1):
                    item.CurrentAutomationId = f"messageId=related-{n:03};msgSeq={n}"
                fixture.header._children[0]._children.append(contacts)
                fixture.editor._bounds = dict(x=480, y=620, width=450, height=48)
                actual = fixture.bubbles[0]
                actual.CurrentClassName = ""
                fixture.bubbles.clear()
                if layout != "contacts_only":
                    bounds = be._element_bounds(actual) if layout == "positioned_transcript" else None
                    fixture.bubbles.append(Node(be.CT_LIST, bounds=bounds, children=[actual]))
                dialog = fixture.read()
                expected = [] if layout == "contacts_only" else ["Fixture A question?"]
                self.assertEqual([msg["text"] for msg in dialog["messages"]], expected)
                _, messages, _, _, key = self.force_reply(fixture, lambda _: {"action": "manual"})
                self.assertEqual(messages, [(key, text) for text in expected])
                self.assertEqual((fixture.writes, fixture.submits), ([], []))

    def test_visible_transcript_rows_near_header_are_read_and_archived(self):
        expected = ["First synthetic question?", "Second synthetic question?"]
        for scale in (1, 1.75):
            for positioned in (False, True):
                # The actual header ends at 120; 144 was the estimated cutoff at 100% DPI.
                for bottom in (128, 141, 142, 143, 144, 145, 146, 190):
                    with self.subTest(scale=scale, positioned=positioned, first_bottom=bottom):
                        fixture = ChatFixture()
                        fixture.wrap_name_text((be.CT_BUTTON, be.CT_PANE))
                        fixture.editor._bounds = dict(x=480, y=620, width=450, height=48)
                        rows = []
                        if bottom in (128, 190):
                            rows.append(Node(be.CT_LIST_ITEM, is_offscreen=True, name="Earlier offscreen message",
                                             bounds=dict(x=480, y=60, width=320, height=20)))
                        for seq, (y, body) in enumerate(zip((bottom - 20, 220), expected), 1):
                            box = dict(x=480, y=y, width=320, height=20)
                            rows.append(Node(be.CT_LIST_ITEM, bounds=box,
                                             automation_id=f"messageId=fixture-{seq};msgSeq={seq}",
                                             children=[Node(be.CT_TEXT, name=body, bounds=box)]))
                        bounds = dict(x=480, y=120, width=460, height=465) if positioned else None
                        fixture.bubbles[:] = [Node(be.CT_LIST, bounds=bounds, children=rows)]
                        contacts = fixture.related_contacts()
                        contacts._children[0].CurrentAutomationId = "messageId=related-001"
                        fixture.header._children[0]._children.append(contacts)

                        def scaled(box):
                            return {k: round(v * scale) for k, v in box.items()}

                        def scale_tree(node):
                            node._bounds = scaled(node._bounds)
                            for child in node._children:
                                scale_tree(child)

                        fixture.document_bounds = scaled(fixture.document_bounds)
                        for node in (fixture.row, fixture.header, fixture.editor, *fixture.bubbles):
                            scale_tree(node)
                        dialog = fixture.read()
                        _, archived, _, _, key = self.force_reply(fixture, lambda _: {"action": "manual"})
                        self.assertEqual(([m["text"] for m in dialog["messages"]], archived),
                                         (expected, [(key, text) for text in expected]))
                        self.assertEqual((fixture.writes, fixture.submits), ([], []))

    def test_separate_contact_list_cannot_replace_or_supply_messages(self):
        for has_transcript in (False, True):
            for owner in ("named_list", "aria_listbox", "sidebar", "row_preview", "embedded_collection", "in_message"):
                with self.subTest(has_transcript=has_transcript, owner=owner):
                    fixture = ChatFixture()
                    fixture.editor._bounds = dict(x=480, y=620, width=450, height=48)
                    box = dict(x=780, y=220, width=150, height=24)
                    contacts = Node(be.CT_LIST, name="相关联系人", bounds=box, children=[
                        Node(be.CT_LIST_ITEM, name="合成甲", automation_id=f"messageId=related-{n}",
                             bounds=box, children=[Node(be.CT_TEXT, name="合成甲", bounds=box)]) for n in range(3)
                    ])
                    if owner == "aria_listbox":
                        contacts.CurrentName = ""
                        contacts.CurrentAriaRole = "listbox"
                    if owner == "sidebar":
                        contacts.CurrentName = ""
                        contacts = Node(be.CT_GROUP, class_name="chat-sidebar", children=[contacts])
                    if owner == "row_preview":
                        fixture.row._children.append(_bubble("preview-001", 1, "item-friend", "List preview", y=150))
                    rows = [_bubble(f"fixture-{n}", n, "", f"Synthetic question {n}", y=220 + 50 * n)
                            for n in (1, 2)] if has_transcript else []
                    for row in rows:
                        row.CurrentClassName = ""
                    if owner == "embedded_collection":
                        rows.append(Node(be.CT_GROUP, class_name="related-contacts", bounds=box, children=[contacts]))
                    if owner == "in_message" and rows:
                        rows[0]._children.append(contacts)
                    fixture.bubbles[:] = [Node(be.CT_LIST, children=rows)] if rows else []
                    if owner not in ("row_preview", "embedded_collection", "in_message"):
                        fixture.bubbles.insert(0 if owner == "named_list" else len(fixture.bubbles), contacts)
                    expected = ["Synthetic question 1", "Synthetic question 2"] if has_transcript else []
                    dialog = fixture.read()
                    _, archived, _, _, key = self.force_reply(fixture, lambda _: {"action": "manual"})
                    self.assertEqual(([m["text"] for m in dialog["messages"]], archived),
                                     (expected, [(key, text) for text in expected]))
                    self.assertEqual((fixture.writes, fixture.submits), ([], []))

    def test_only_one_fallback_list_can_claim_the_transcript(self):
        for competing_id in (False, True):
            with self.subTest(competing_id=competing_id):
                fixture = ChatFixture()
                fixture.editor._bounds = dict(x=480, y=620, width=450, height=48)
                actual = fixture.bubbles[0]
                actual.CurrentClassName = ""
                box = be._element_bounds(actual)
                other = [Node(be.CT_TEXT, name="Separate list entry", bounds=box,
                              automation_id=f"msgId=other-{i}" if competing_id else "") for i in range(3)]
                fixture.bubbles[:] = [Node(be.CT_LIST, children=other), Node(be.CT_LIST, children=[actual])]
                dialog = fixture.read()
                _, archived, _, _, key = self.force_reply(fixture, lambda _: {"action": "manual"})
                expected = [] if competing_id else ["Fixture A question?"]
                self.assertEqual(([m["text"] for m in dialog["messages"]], archived),
                                 (expected, [(key, text) for text in expected]))

    def test_foreign_previews_never_supply_or_displace_transcript_rows(self):
        foreign = "conversationId=thread-other;geekId=geek-other"
        # Reuse the first genuine message ID to catch preview contamination before de-duplication.
        msg = "messageId=fixture-real-1;msgSeq=1"
        for owner, identity in (
            ("row", foreign + ";" + msg), ("row", msg + ";" + foreign),
            ("row", "conversationId=thread-other;" + msg), ("row", "geekId=geek-other;msgSeq=1"),
            ("row", foreign), ("row", msg), ("combo", msg), ("combo", ""),
            ("list", foreign), ("panel", foreign), ("row_child", foreign), ("row_link", foreign),
            ("embedded", foreign), ("embedded_group", foreign),
        ):
            for count in (0, 1, 2):
                for preview_first in (True, False):
                    with self.subTest(owner=owner, identity=identity, count=count, first=preview_first):
                        fixture = ChatFixture(row_id="conversationId=thread-original;geekId=geek-original")
                        fixture.editor._bounds = dict(x=480, y=620, width=450, height=48)
                        box = dict(x=780, y=218, width=180, height=90)
                        label = Node(be.CT_TEXT, name="合成甲", bounds=box)
                        preview = Node(be.CT_LIST_ITEM, name="合成甲", bounds=box, children=[
                            label, Node(be.CT_TEXT, name="Synthetic contact preview", bounds=box),
                        ])
                        container = Node(be.CT_LIST, children=[preview], bounds=box if preview_first else None)
                        if owner == "combo":
                            container = Node(50003, name="相关联系人", children=[container])
                        if owner == "panel":
                            container = Node(be.CT_PANE, children=[Node(be.CT_GROUP, children=[container])])
                        if owner in ("list", "panel"):
                            container.CurrentAutomationId = identity
                            preview.CurrentAutomationId = msg
                        elif owner in ("row_child", "row_link", "embedded_group"):
                            if owner == "row_link":
                                label.CurrentControlType = be.CT_HYPERLINK
                            else:
                                preview.CurrentName = ""
                            label.CurrentAutomationId = identity
                            if owner == "embedded_group":
                                preview.CurrentControlType = be.CT_GROUP
                            else:
                                preview.CurrentClassName = "item-friend"
                            preview.CurrentAutomationId = msg
                        else:
                            preview.CurrentAutomationId = identity
                        expected = [f"Current thread question {n}" for n in range(1, count + 1)]
                        rows = [_bubble(f"fixture-real-{n}", n, "", text, y=220 + 50 * n)
                                for n, text in enumerate(expected, 1)]
                        for row in rows:
                            row.CurrentClassName = ""
                            row.CurrentAutomationId += ";conversationId=thread-original;geekId=geek-original"
                        history = Node(be.CT_LIST, name="Message history", children=rows)
                        fixture.bubbles[:] = [history]
                        if owner in ("embedded", "embedded_group") and rows:
                            rows[0]._children.insert(0 if preview_first else len(rows[0]._children), container)
                        else:
                            fixture.bubbles.insert(0 if preview_first else 1, container)

                        dialog = fixture.read()
                        self.assertTrue(dialog["ok"])
                        self.assertFalse(dialog["native_identity_conflict"])
                        _, archived, _, _, key = self.force_reply(fixture, lambda _: {"action": "manual"})
                        self.assertEqual(([m["text"] for m in dialog["messages"]], archived),
                                         (expected, [(key, text) for text in expected]))
                        self.assertEqual((fixture.writes, fixture.submits), ([], []))

    def test_scoped_history_wins_over_standalone_preview_bubbles_and_their_timestamps(self):
        for marker in ("list_name", "list_class", "current_thread", "current_panel", "mixed_rows"):
            for count in (1, 2):
                with self.subTest(marker=marker, count=count):
                    fixture = ChatFixture()
                    fixture.editor._bounds = dict(x=480, y=620, width=450, height=48)
                    expected = [f"Current thread question {n}" for n in range(1, count + 1)]
                    rows = [_bubble(f"fixture-real-{n}", n, "", text, y=220 + 50 * n)
                            for n, text in enumerate(expected, 1)]
                    for row in rows:
                        row.CurrentClassName = ""
                    history = Node(be.CT_LIST, children=rows)
                    if marker == "list_name":
                        history.CurrentName = "Message history"
                    elif marker == "list_class":
                        history.CurrentClassName = "chat-message-list"
                    elif marker == "current_thread":
                        history.CurrentAutomationId = "conversationId=thread-original"
                    elif marker == "current_panel":
                        history = Node(be.CT_PANE, automation_id="conversationId=thread-original", children=[history])
                    else:
                        rows[0].CurrentClassName = "item-friend"
                        history.CurrentClassName = "chat-message-list"
                    # The preview reuses the same message ID. Only the current list owns the text.
                    preview = _bubble("fixture-real-1", 1, "item-friend", "Synthetic preview", y=195)
                    stamp = Node(be.CT_TEXT, name="昨天 13:15", bounds=dict(x=500, y=170, width=100, height=18))
                    fixture.bubbles[:] = [Node(be.CT_LIST, children=[stamp, preview]), history]
                    dialog = fixture.read()
                    _, archived, _, _, key = self.force_reply(fixture, lambda _: {"action": "manual"})
                    self.assertEqual(([m["text"] for m in dialog["messages"]], archived),
                                     (expected, [(key, text) for text in expected]))
                    self.assertEqual([m["sent_time_state"] for m in dialog["archive_messages"]],
                                     ["observed_only"] * count)
                    self.assertEqual((fixture.writes, fixture.submits), ([], []))

    def test_one_message_with_current_owner_and_a_contact_link_survives(self):
        for evidence in ("matching_thread", "matching_header_candidate"):
            with self.subTest(evidence=evidence):
                fixture = ChatFixture()
                fixture.header.CurrentAutomationId += ";geekId=geek-original"
                row = _bubble("chatId-real-single", 1, "", "合成甲", y=220, time_text="昨天 12:45")
                row.CurrentClassName = ""
                row.CurrentControlType = be.CT_LIST_ITEM
                row.CurrentName = "合成甲"
                owner = "conversationId=thread-original" if evidence == "matching_thread" else "geekId=geek-original"
                row.CurrentAutomationId += ";" + owner
                row._children.append(Node(be.CT_HYPERLINK, automation_id="conversationId=thread-other"))
                fixture.bubbles[:] = [Node(be.CT_LIST, children=[row])]
                dialog = fixture.read()
                _, archived, _, _, key = self.force_reply(fixture, lambda _: {"action": "manual"})
                self.assertEqual(([m["text"] for m in dialog["messages"]], archived),
                                 (["合成甲"], [(key, "合成甲")]))

    def assert_transcript(self, fixture, expected):
        dialog = fixture.read()
        self.assertTrue(dialog["ok"])
        self.assertFalse(dialog["native_identity_conflict"])
        _, archived, _, _, key = self.force_reply(fixture, lambda _: {"action": "manual"})
        self.assertEqual(([m["text"] for m in dialog["messages"]], archived),
                         (expected, [(key, text) for text in expected]))
        self.assertEqual((fixture.writes, fixture.submits), ([], []))

    def test_contact_row_owns_name_link_and_sibling_preview(self):
        for row_name in ("", "合成甲"):
            for identity_at in ("row", "link", "wrapped_link"):
                for count in (0, 1, 2):
                    with self.subTest(row_name=row_name, identity_at=identity_at, count=count):
                        fixture = ChatFixture(row_id="conversationId=thread-original;geekId=geek-original")
                        box = dict(x=770, y=220, width=180, height=90)
                        link = Node(be.CT_HYPERLINK, name="合成甲", bounds=box,
                                    children=[Node(be.CT_TEXT, name="合成甲", bounds=box)])
                        field = Node(be.CT_GROUP, children=[link]) if identity_at == "wrapped_link" else link
                        preview = Node(be.CT_LIST_ITEM, name=row_name, automation_id="messageId=fixture-real-1",
                                       children=[field, Node(be.CT_TEXT, name="Foreign contact preview", bounds=box)],
                                       bounds=box)
                        (preview if identity_at == "row" else link).CurrentAutomationId += (
                            ";conversationId=thread-other;geekId=geek-other")
                        fixture.bubbles[:] = [Node(be.CT_LIST, name="消息记录" if count else "",
                                                   children=[preview], bounds=box)]
                        expected = [f"Current A message {i}" for i in range(1, count + 1)]
                        if count:
                            rows = [_bubble(f"fixture-real-{i}", i, "item-friend", body, y=210+i*50)
                                    for i, body in enumerate(expected, 1)]
                            fixture.bubbles.append(Node(be.CT_LIST, name="消息记录",
                                                        automation_id="conversationId=thread-original", children=rows))
                        self.assert_transcript(fixture, expected)

    def test_owned_date_sections_keep_tree_order_and_exclude_independent_records(self):
        expected = ["Current A message 1", "Current A message 2"]
        for roles in ((be.CT_LIST, be.CT_LIST), (be.CT_LIST, be.CT_GROUP), (be.CT_GROUP, be.CT_LIST)):
            for layout in ("direct", "wrapped", "nested_list", "date_heading"):
                for native_bubble in (True, False):
                    with self.subTest(roles=roles, layout=layout, bubble=native_bubble):
                        fixture = ChatFixture()
                        history = Node(be.CT_LIST, name="消息记录", class_name="chat-message-list",
                                       automation_id="conversationId=thread-original")
                        for i, (role, day, body) in enumerate(zip(roles, ("昨天", "今天"), expected), 1):
                            row = _bubble(f"fixture-real-{i}", i, "item-friend", body, y=110 if i == 1 else 260)
                            if not native_bubble:
                                row.CurrentClassName = ""
                            row.CurrentAutomationId += ";conversationId=thread-original"
                            section = Node(role, name=day, children=[row])
                            if i == 1:
                                if layout == "wrapped":
                                    section = Node(be.CT_GROUP, children=[Node(be.CT_PANE, children=[section])])
                                if layout == "nested_list":
                                    section._children[:] = [Node(be.CT_GROUP, children=[Node(be.CT_LIST, children=[row])])]
                                if layout == "date_heading":
                                    section.CurrentName = ""
                                    section._children.insert(0, Node(be.CT_TEXT, name=day))
                            history._children.append(section)
                        foreign = _bubble("fixture-foreign", 9, "item-friend", "Foreign history", y=320)
                        history._children.append(Node(be.CT_LIST, name="昨天", automation_id="conversationId=thread-other",
                                                      children=[foreign]))
                        history._children.append(Node(be.CT_LIST, name="独立列表", children=[foreign]))
                        fixture.bubbles[:] = [history]
                        self.assert_transcript(fixture, expected)

    def test_message_links_and_quotes_do_not_claim_the_containing_row(self):
        for current_owner in (False, True):
            for embedded in ("link", "quote", "content_link"):
                with self.subTest(current_owner=current_owner, embedded=embedded):
                    fixture = ChatFixture()
                    body = "Current A message"
                    row = _bubble("fixture-real-1", 1, "item-friend", body, y=230)
                    if current_owner:
                        row.CurrentAutomationId += ";conversationId=thread-original"
                    target = Node(be.CT_HYPERLINK, name="合成甲", automation_id="conversationId=thread-other;geekId=geek-other")
                    if embedded == "quote":
                        target = Node(be.CT_GROUP, class_name="quoted-message", automation_id="geekId=geek-other",
                                      children=[target])
                    if embedded == "content_link":
                        target = Node(be.CT_GROUP, class_name="message-content", children=[target])
                    row._children.insert(0, target)
                    fixture.bubbles[:] = [Node(be.CT_LIST, class_name="chat-message-list", children=[row])]
                    self.assert_transcript(fixture, [body])

    def test_single_history_wrapper_chain_preserves_messages_and_archive_order(self):
        current = "conversationId=thread-original;geekId=geek-original"
        foreign = "conversationId=thread-other;geekId=geek-other"
        bodies = ["First synthetic A message", "Second synthetic A message"]
        wrappers = (
            (), ((be.CT_GROUP, "消息记录"),), ((be.CT_GROUP, ""),),
            ((be.CT_LIST, "版面"), (be.CT_PANE, "内容"), (be.CT_GROUP, "消息记录")),
            ((be.CT_PANE, "区域"), (be.CT_LIST, "Message history")) * 4,
        )
        for layers in wrappers:
            for dates in (False, True):
                for coexist in (False, True):
                    with self.subTest(layers=layers, dates=dates, coexist=coexist):
                        fixture = ChatFixture(row_id=current)
                        rows = []
                        for i, body in enumerate(bodies, 1):
                            row = _bubble(f"fixture-A-{i}", i, "item-friend", body, y=180 + i * 80)
                            row.CurrentAutomationId += ";" + current
                            if dates:
                                row = Node(be.CT_LIST, name=("昨天", "今天")[i-1], children=[row])
                            rows.append(row)
                        history = Node(be.CT_LIST, class_name="chat-message-list",
                                       automation_id=current, children=rows)
                        for level, (kind, label) in enumerate(layers):
                            # The structural path also survives a neutral intermediate wrapper.
                            history = Node(kind, name=label, automation_id="" if level % 2 else current,
                                           children=[history])
                        fixture.bubbles[:] = [history]
                        if coexist:
                            box = dict(x=775, y=240, width=200, height=70)
                            link = Node(be.CT_HYPERLINK, name="合成乙", automation_id=foreign, bounds=box)
                            preview = Node(be.CT_LIST_ITEM, automation_id="messageId=fixture-A-1", bounds=box,
                                           children=[link, Node(be.CT_TEXT, name="Synthetic B preview", bounds=box)])
                            fixture.bubbles.insert(0, Node(be.CT_LIST, bounds=box, children=[preview]))
                            fixture.bubbles.append(Node(be.CT_LIST, name="消息记录", automation_id=foreign,
                                                        children=[_bubble("fixture-A-2", 2, "item-friend",
                                                                          "Synthetic B history", y=320)]))
                        self.assert_transcript(fixture, bodies)

    def test_nested_history_respects_owner_conflicts_and_record_boundaries(self):
        current = "conversationId=thread-original;geekId=geek-original"
        for boundary in ("other_thread", "other_candidate", "quote", "contact", "message", "peer_histories"):
            with self.subTest(boundary=boundary):
                fixture = ChatFixture(row_id=current)
                body = _bubble("fixture-private", 1, "item-friend", "Unrelated synthetic text", y=240)
                inner = Node(be.CT_LIST, class_name="chat-message-list", automation_id=current, children=[body])
                middle = Node(be.CT_GROUP, name="布局", children=[inner])
                outer = Node(be.CT_GROUP, name="消息记录", automation_id=current, children=[middle])
                expected = []
                if boundary == "other_thread":
                    middle.CurrentAutomationId = "conversationId=thread-other"
                elif boundary == "other_candidate":
                    middle.CurrentAutomationId = "geekId=geek-other"
                elif boundary == "quote":
                    middle.CurrentClassName = "quoted-message"
                elif boundary == "contact":
                    middle.CurrentName = "相关联系人"
                elif boundary == "message":
                    middle = _bubble("fixture-real", 1, "item-friend", "Current synthetic message", y=220)
                    middle._children.append(inner)
                    outer._children[:] = [middle]
                    expected = ["Current synthetic message"]
                else:
                    sibling = Node(be.CT_LIST, name="消息记录", automation_id=current, children=[
                        _bubble("fixture-peer", 2, "item-friend", "Independent synthetic text", y=300)])
                    outer._children.append(Node(be.CT_PANE, children=[sibling]))
                fixture.bubbles[:] = [outer]
                self.assert_transcript(fixture, expected)

    def test_nested_history_cannot_override_a_conflicting_header(self):
        current = "conversationId=thread-original;geekId=geek-original"
        fixture = ChatFixture(row_id=current, pane_id="thread-other")
        history = Node(be.CT_LIST, class_name="chat-message-list", automation_id=current, children=fixture.bubbles[:])
        fixture.bubbles[:] = [Node(be.CT_GROUP, name="消息记录", automation_id=current, children=[history])]
        self.assertTrue(fixture.read()["native_identity_conflict"])
        calls = []
        result, archived, metadata, name, _ = self.force_reply(
            fixture, lambda request: calls.append(request) or {"action": "manual"})
        self.assertEqual(result["action"], "manual")
        self.assertEqual((calls, archived, metadata, name or "", fixture.writes, fixture.submits),
                         ([], [], [], "", [], []))

    def test_independent_histories_never_merge_even_with_same_name_and_date(self):
        for other_owner in ("thread-original", "thread-other", ""):
            for first in (True, False):
                with self.subTest(other=other_owner, first=first):
                    fixture = ChatFixture()
                    def history(owner, msg, text):
                        row = _bubble(msg, 1, "item-friend", text, y=225)
                        return Node(be.CT_LIST, name="消息记录",
                                    automation_id=f"conversationId={owner}" if owner else "",
                                    children=[Node(be.CT_LIST, name="今天", children=[row])])
                    actual = history("thread-original", "fixture-real", "Current A message")
                    other = history(other_owner, "fixture-other", "Independent entry")
                    fixture.bubbles[:] = [other, actual] if first else [actual, other]
                    self.assert_transcript(fixture, [] if other_owner == "thread-original" else ["Current A message"])

    def test_bound_pane_preserves_nested_dates_but_keeps_other_lists_separate(self):
        for outer in (be.CT_GROUP, be.CT_PANE, be.CT_LIST):
            for wrapped in (False, True):
                with self.subTest(outer=outer, wrapped=wrapped):
                    fixture = ChatFixture()
                    expected = ["First current message", "Second current message"]
                    parts = [Node(be.CT_GROUP if i == 1 else be.CT_LIST, name=day, children=[
                        _bubble(f"fixture-current-{i}", i, "item-friend", body, y=170+i*50)
                    ]) for i, (day, body) in enumerate(zip(("昨天", "今天"), expected), 1)]
                    parts.append(Node(be.CT_GROUP, name="前天", automation_id="conversationId=thread-other;geekId=geek-other",
                                      children=[_bubble("fixture-other", 3, "item-friend", "Foreign entry", y=320)]))
                    fixture.row.CurrentAutomationId += ";geekId=geek-original"
                    history = Node(outer, automation_id="conversationId=thread-original",
                                   children=[Node(be.CT_LIST, children=parts)] if wrapped else parts)
                    fixture.bubbles[:] = [history]
                    self.assert_transcript(fixture, expected)

    def test_native_bubbles_inside_presentational_list_items_keep_archive_ids(self):
        for count in (1, 2):
            with self.subTest(count=count):
                fixture = ChatFixture()
                expected = [f"Current nested message {i}" for i in range(1, count + 1)]
                rows = [Node(be.CT_LIST_ITEM, children=[
                    _bubble(f"fixture-nested-{i}", i, "item-friend", body, y=190+i*60)
                ]) for i, body in enumerate(expected, 1)]
                fixture.bubbles[:] = [Node(be.CT_LIST, name="消息记录", children=rows)]
                self.assert_transcript(fixture, expected)

    def test_profile_links_have_record_scope_only_in_the_contact_name_field(self):
        foreign = "geekId=geek-other;conversationId=thread-other"
        for other_name in ("合成甲", "合成乙"):
            for kind in ("preview", "reversed_preview", "wrapped_preview", "ordinary_link", "inside_message", "current_row"):
                with self.subTest(other_name=other_name, kind=kind):
                    fixture = ChatFixture()
                    box = dict(x=480, y=220, width=320, height=48)
                    profile = Node(be.CT_HYPERLINK, name=other_name, automation_id=foreign)
                    body = Node(be.CT_TEXT, name="Synthetic row content", bounds=box)
                    owner = ";conversationId=thread-original" if kind == "current_row" else ""
                    row = Node(be.CT_LIST_ITEM, automation_id="messageId=fixture-real" + owner,
                               bounds=box, children=[profile, body])
                    if kind == "inside_message":
                        row._children[:] = [Node(be.CT_GROUP, class_name="message-content", children=[profile, body])]
                    if kind == "wrapped_preview":
                        row._children[:] = [Node(be.CT_GROUP, children=list(row._children))]
                    if kind == "ordinary_link":
                        profile.CurrentAutomationId = ""
                    if kind == "reversed_preview":
                        row._children.reverse()
                    fixture.bubbles[:] = [Node(be.CT_LIST, bounds=box, children=[row])]
                    expected = [] if kind in ("preview", "reversed_preview", "wrapped_preview") else ["Synthetic row content"]
                    self.assert_transcript(fixture, expected)

    def test_selected_row_cannot_borrow_ids_from_nested_contacts(self):
        fixture = ChatFixture(row_id="", pane_id="")
        fixture.row._children.append(fixture.related_contacts())
        dialog = fixture.read()
        self.assertTrue(dialog["selected_row_id"])
        for key in ("native_conversation_id", "native_candidate_id", "native_geek_id"):
            self.assertEqual(dialog[key], "", key)

    def test_selected_item_in_related_contacts_is_not_a_conversation_row(self):
        for location in ("header", "name", "row"):
            with self.subTest(location=location):
                fixture = ChatFixture()
                fixture.wrap_name_text((be.CT_BUTTON, be.CT_PANE))
                contacts = fixture.related_contacts()
                related = row_item("conversationId=thread-related")
                related.CurrentClassName = "geek-item-wrap selected"
                related._children[1].CurrentName = "合成甲"
                related._bounds = be._element_bounds(contacts)
                contacts._children[:] = [related]
                parent = {"header": fixture.header, "name": fixture.header._children[0], "row": fixture.row}[location]
                parent._children.append(contacts)
                dialog = fixture.read()
                self.assertEqual(dialog["native_conversation_id"], be._chat_native_conversation_id("thread-original"))
                self.assertFalse(dialog["native_identity_conflict"])

    def test_only_visible_name_evidence_and_header_ancestors_contribute_ids(self):
        fixture = ChatFixture(row_id="")
        fixture.wrap_name_text((be.CT_BUTTON, 59999, be.CT_PANE))
        name_box = fixture.header._children[0]
        area = be._element_bounds(name_box)
        unrelated = "conversationId=thread-unrelated"

        def action():
            return Node(be.CT_BUTTON, name="更多", automation_id=unrelated, bounds=area, children=[
                Node(be.CT_TEXT, name="更多", automation_id=unrelated, bounds=area),
            ])

        name_box._children.extend([
            action(),
            Node(be.CT_GROUP, class_name="quoted-message", bounds=area,
                 children=[Node(be.CT_TEXT, name="合成甲", automation_id=unrelated, bounds=area)]),
            Node(be.CT_GROUP, bounds=area, is_offscreen=True,
                 children=[Node(be.CT_TEXT, name="合成甲", automation_id=unrelated, bounds=area)]),
            Node(be.CT_TEXT, automation_id=unrelated, bounds=dict(x=810, y=40, width=100, height=20)),
        ])
        fixture.header._children.extend([action(), Node(59999, automation_id=unrelated, bounds=area)])
        fixture.other_panels.append(Node(be.CT_GROUP, class_name="sidebar", automation_id=unrelated, bounds=area))
        dialog = fixture.read()
        self.assertEqual(dialog["candidate_name"], "合成甲")
        self.assertFalse(dialog["native_identity_conflict"])
        self.assertEqual(dialog["pane_native_conversation_id"], be._chat_native_conversation_id("thread-original"))
        fixture.header.CurrentAutomationId = "chatId=thread-second"
        self.assertTrue(fixture.read()["native_identity_conflict"])

    def test_action_and_its_visible_name_descendant_supply_evidence_independently(self):
        fixture = ChatFixture()
        fixture.wrap_name_text((be.CT_BUTTON, 59999))
        button = fixture.header._children[0]._children[0]
        button.CurrentName = "打开资料"
        button.CurrentAutomationId = "conversationId=thread-tool"
        self.assertFalse(fixture.read()["native_identity_conflict"])
        fixture.replace_pane()
        self.assertTrue(fixture.read()["native_identity_conflict"])

        # A visible control which directly presents the field name may be the
        # only place where UIA exposes the name and its explicit ID.
        button._children.clear()
        button.CurrentName = fixture.header._children[0].CurrentName
        self.assertTrue(fixture.read()["native_identity_conflict"])

    def test_name_evidence_can_belong_to_any_wrapper_presenting_the_visible_name(self):
        for role in (be.CT_BUTTON, be.CT_PANE, be.CT_GROUP, be.CT_HYPERLINK, 59999):
            for label in ("", "合成甲"):
                with self.subTest(role=role, label=label):
                    fixture = ChatFixture(pane_id="")
                    fixture.wrap_name_text((59999, role, be.CT_BUTTON))
                    name_box = fixture.header._children[0]
                    name_box.CurrentName = label
                    middle = name_box._children[0]._children[0]
                    middle.CurrentAutomationId = "conversationId=thread-original;chatId=thread-other"
                    self.assertTrue(fixture.read()["native_identity_conflict"])

    def test_repeated_name_labels_deduplicate_the_name_and_keep_both_id_sources(self):
        fixture = ChatFixture()
        fixture.wrap_name_text((be.CT_BUTTON,))
        name_box = fixture.header._children[0]
        area = be._element_bounds(name_box)
        duplicate = Node(be.CT_TEXT, name="合成甲", bounds=area, automation_id="conversationId=thread-original")
        name_box._children.append(duplicate)
        dialog = fixture.read()
        self.assertTrue(dialog["ok"])
        self.assertEqual(dialog["candidate_name"], "合成甲")
        self.assertFalse(dialog["native_identity_conflict"])
        duplicate.CurrentAutomationId = "conversationId=thread-other"
        self.assertTrue(fixture.read()["native_identity_conflict"])
        duplicate.CurrentControlType = be.CT_BUTTON
        self.assertTrue(fixture.read()["native_identity_conflict"])

    def test_enclosing_layout_group_cannot_override_a_marked_chat_header(self):
        fixture = ChatFixture()
        fixture.header = Node(be.CT_GROUP, bounds=be._element_bounds(fixture.header),
                              automation_id="conversationId=other-widget", children=[fixture.header])
        self.assertFalse(fixture.read()["native_identity_conflict"])

    def test_wrapped_name_without_either_native_conversation_id(self):
        fixture = ChatFixture(row_id="", pane_id="")
        fixture.wrap_name_text((be.CT_PANE, 59999, be.CT_BUTTON))
        dialog = fixture.read()
        self.assertEqual((dialog["native_conversation_id"], dialog["pane_native_conversation_id"]), ("", ""))
        result, messages, metadata, name, _ = self.force_reply(
            fixture, lambda _: {"action": "reply", "text": "Fixture reply", "segments": ["Fixture reply"]},
        )
        self.assertEqual(result["action"], "replied")
        self.assertEqual(fixture.writes, ["Fixture reply"])
        self.assertEqual(fixture.submits, ["Fixture reply"])
        self.assertEqual(messages, [])
        self.assertEqual(metadata, [])
        self.assertFalse(name)

    def test_geometrically_selected_visible_name_uses_the_same_subtree(self):
        fixture = ChatFixture()
        fixture.wrap_name_text((be.CT_BUTTON, 59999, be.CT_PANE))
        name_box = fixture.header._children[0]
        name_box.CurrentControlType = be.CT_TEXT
        name_box.CurrentClassName = ""
        fixture.header.CurrentClassName = ""
        self.assertEqual(fixture.read()["pane_native_conversation_id"], be._chat_native_conversation_id("thread-original"))
        fixture.replace_pane()
        self.assertTrue(fixture.read()["native_identity_conflict"])

    def test_split_name_keeps_display_order_across_unequal_wrapper_depths(self):
        fixture = ChatFixture()
        fixture.wrap_name_text((be.CT_BUTTON, 59999, be.CT_PANE))
        name_box = fixture.header._children[0]
        fixture.pane_identity_node.CurrentName = "合成"
        name_box._children.append(Node(be.CT_TEXT, name="甲", bounds=be._element_bounds(name_box)))
        dialog = fixture.read()
        self.assertTrue(dialog["ok"])
        self.assertEqual(dialog["candidate_name"], "合成甲")
        self.assertFalse(dialog["native_identity_conflict"])

    def test_incomplete_name_field_scan_cannot_use_partial_evidence(self):
        fixture = ChatFixture()
        fixture.wrap_name_text((be.CT_PANE,))
        name_box = fixture.header._children[0]
        name_box._children.extend(
            Node(be.CT_GROUP, children=[Node(be.CT_TEXT) for _ in range(40)]) for _ in range(45)
        )
        result, messages, metadata, name, _ = self.force_reply(fixture, lambda _: self.fail("unexpected generation"))
        self.assertFalse(result["ok"])
        self.assertEqual(fixture.writes, [])
        self.assertEqual(fixture.submits, [])
        self.assertEqual((messages, metadata, name or ""), ([], [], ""))

    def test_explicit_job_text_identity_in_same_header_is_preserved(self):
        fixture = ChatFixture()
        area = be._element_bounds(fixture.header._children[1])
        fixture.header._children[1] = Node(be.CT_GROUP, class_name="position-name", bounds=area, children=[
            Node(be.CT_TEXT, name="合成岗位", bounds=area, automation_id="conversationId=thread-other"),
        ])
        self.assertTrue(fixture.read()["native_identity_conflict"])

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
    def test_row_refresh_after_confirmed_receipt_supports_native_and_unique_composite_rows(self):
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
                self.assertTrue(result["ok"], result)
                self.assertEqual(fixture.submits, ["Fixture one", "Fixture two"])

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
                confirmed = change in ("none", "clock", "preview", "no-id", "delayed")
                self.assertEqual(result["ok"], confirmed, result)
                self.assertEqual(fixture.submits, ["Fixture one", "Fixture two"] if confirmed else ["Fixture one"])
                self.assertEqual(receipts, [("receipt-002",), ("receipt-003",)] if confirmed else [])
                if not confirmed:
                    self.assertTrue(result["pending_verification"])
