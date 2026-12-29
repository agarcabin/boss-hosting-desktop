"""Offline regressions for reply and archive ownership across chat switches."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from adapters import boss_electron as be
import anomaly_monitor as am
import test_beta11_auto_reply_identity as reply_fixtures
from chat_archive import chat_archive_keys
from electron_auto_reply import ElectronAutoReplyController
from platform_client import PlatformClient
from secrets_dpapi import InMemoryMockCipher
from test_beta11_auto_reply_identity import (
    Node, Walker, _IdentityReplyBoss, _make_test_provider, _row_item,
)
from test_beta13_dialog_identity import _FakeClock
from test_item92_chat_metadata import OBSERVED, _bubble, row_item


class ReplySnapshotIdentityTests(unittest.TestCase):
    def test_composite_row_identity_is_preserved_through_every_segment(self):
        for phase in ("model", "missing_row", "changed_turn", "receipt", "second_segment", "unchanged", "repaint", "receipt_repaint", "receipt_read_error"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as tmp:
                self._check_composite_reply(tmp, phase)

    def _check_composite_reply(self, tmp, phase):
        row_a, row_b = "conv-fixture-row-a", "conv-fixture-row-b"
        boss = _IdentityReplyBoss([])
        boss.open_chat_conversation(_row_item(conversation_id=row_a))
        common = boss.current["conversation_id"]
        boss.current.update(native_account_id="fixture-account", editor_element=Node(be.CT_EDIT),
                            send_button=Node(be.CT_BUTTON))
        controller, _ = reply_fixtures.AutoReplyIdentityTests()._controller(boss, tmp, [])
        clock = _FakeClock()
        adapter = be.BossElectronAdapter(
            backend=SimpleNamespace(), sleep_fn=clock.sleep, monotonic_fn=clock.monotonic,
        )
        boss.send_chat_reply_segments = adapter.send_chat_reply_segments
        writes, submits = [], []
        receipt_read = False

        def switch(row):
            boss.current["selected_row_id"] = row
            boss.current["messages"] = [
                {"role": "candidate", "id": "other", "text": "Synthetic B question", "kind": "text"},
            ]

        def generate(request):
            self.assertEqual(request["conversation_id"], row_a)
            if phase == "model":
                switch(row_b)
            elif phase == "missing_row":
                boss.current.pop("selected_row_id")
            elif phase == "changed_turn":
                switch(row_a)
            segments = ["Synthetic A reply"]
            if phase != "model":
                segments.append("Synthetic continuation")
            return {"action": "reply", "text": "Synthetic A reply", "segments": segments}

        repainted = False
        def read_dialog():
            nonlocal receipt_read, repainted
            if submits and not repainted and phase in ("receipt_repaint", "receipt_read_error"):
                repainted = True
                if phase == "receipt_read_error":
                    raise OSError("provider invalidated")
                return dict(boss.read_current_chat_dialog(), selected_row_id="")
            if phase == "repaint" and receipt_read and not repainted:
                repainted = True
                return dict(boss.read_current_chat_dialog(), selected_row_id="")
            if submits:
                receipt_read = True
            return boss.read_current_chat_dialog()

        def detect_state(**kwargs):
            if phase == "second_segment" and receipt_read:
                switch(row_b)
            return boss.detect_state(**kwargs)

        def write(_, text):
            writes.append(boss.current.get("selected_row_id"))
            boss.current["draft"] = text
            return True

        def submit(_):
            submits.append(boss.current.get("selected_row_id"))
            if phase == "receipt":
                switch(row_a)
            boss.current["messages"].append({
                "role": "recruiter", "id": f"sent-{len(submits)}", "text": boss.current["draft"],
            })
            boss.current["draft"] = ""

        adapter.read_current_chat_dialog = read_dialog
        adapter.detect_state = detect_state
        with (
            patch.object(controller, "_build_cloud_engine",
                         return_value=(SimpleNamespace(generate=generate), lambda: None)),
            patch.object(adapter, "_write_chat_editor_text", side_effect=write),
            patch.object(be, "_invoke_chat_submit", side_effect=submit),
        ):
            result = controller.force_reply_current_dialog(preview_only=False)
        self.assertEqual(boss.current["conversation_id"], common)
        if phase in ("repaint", "receipt_repaint", "receipt_read_error"):
            self.assertTrue(repainted)
            self.assertEqual(writes, [row_a, row_a])
            self.assertEqual(submits, writes)
            self.assertTrue(result["ok"])
            return
        expected = [row_a] * {"unchanged": 2, "second_segment": 1, "receipt": 1}.get(phase, 0)
        self.assertEqual(writes, expected)
        self.assertEqual(submits, expected)
        self.assertEqual(result["ok"], phase == "unchanged")
        if phase != "unchanged":
            self.assertEqual(result["action"], "unconfirmed" if expected else "skipped")

    def test_conflicting_pane_cannot_write_archive_or_name(self):
        for entry in ("force", "idle", "direct"):
            for conflict in (True, False):
                with self.subTest(entry=entry, conflict=conflict), tempfile.TemporaryDirectory() as tmp:
                    self._check_archive(Path(tmp), entry, conflict)

    def _check_archive(self, path, entry, conflict):
        selected = row_item("conversationId=thread-original;geekId=geek-original")
        selected.CurrentClassName = "selected"
        selected._children[1].CurrentName = "合成甲"
        walker = Walker()

        def bounds(x, y, width, height):
            return dict(x=x, y=y, width=width, height=height)

        geek_id = "geek-replacement" if conflict else "geek-original"
        root = walker.link(Node(be.CT_DOCUMENT, bounds=bounds(0, 0, 1100, 800), children=[
            Node(be.CT_LIST, children=[selected]),
            Node(be.CT_GROUP, class_name="ui-dropmenu-label", automation_id="bossAccountId=account-fixture"),
            Node(be.CT_TEXT, name="合成甲", class_name="name-box", bounds=bounds(520, 40, 220, 34)),
            Node(be.CT_TEXT, name="合成岗位", class_name="position-name", bounds=bounds(520, 80, 220, 34)),
            Node(be.CT_GROUP, automation_id=f"geekId={geek_id}", bounds=bounds(530, 120, 120, 20)),
            Node(be.CT_EDIT, class_name="boss-chat-editor-input"),
            _bubble("bubble-001", 1, "item-friend", "Synthetic pane dialogue", y=220),
        ]))
        dialog = be.extract_current_chat_dialog(root, walker=walker, observed_at=OBSERVED)
        self.assertEqual(dialog["native_identity_conflict"], conflict)
        thread = dialog["native_conversation_id"]
        self.assertTrue(thread)
        client = PlatformClient(in_memory=True, retry_queue_path=path / "queue.json", cipher=InMemoryMockCipher())
        client._user = {"id": 101, "desktop_chat_sync_v1": True, "desktop_chat_metadata_v1": True}
        client._access_token = "fixture-A"
        boss = _IdentityReplyBoss([_row_item(
            conversation_id=thread, native_conversation_id=thread, is_selected=True,
            is_unread=False, unread_count=0,
        )])
        boss.current = dialog
        boss.read_bound_native_account_id = lambda: "account-fixture"
        controller = ElectronAutoReplyController(
            boss_adapter=boss, anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss), platform_client=client,
            config_provider=_make_test_provider(path), reply_db_path=path / "reply.db", reply_prefs_root=path,
        )
        scope, owner = client.chat_archive_scope(), client.candidate_name_scope()
        with (
            patch.object(controller, "_resolve_job_mapping", return_value={"mapped": True, "job_id": 1}),
            patch.object(controller, "_build_cloud_engine",
                         return_value=(SimpleNamespace(generate=lambda _: {"action": "manual"}), lambda: None)),
            patch.object(boss, "open_chat_conversation", return_value=dialog),
        ):
            if entry == "force":
                self.assertEqual(controller.force_reply_current_dialog()["action"], "skipped" if conflict else "manual")
            elif entry == "idle":
                controller.process_unread_round()
            else:
                client._chat_archive.capture_metadata(scope, dialog)
                client.capture_chat_archive(scope, dialog)
                controller._observe_chat_name(owner, dialog)
        self.assertFalse(boss.sent_batches)
        messages, metas = [], []
        client._chat_archive.flush(scope, lambda data: messages.extend(data) or {})
        client._chat_archive.flush_metadata(scope, lambda data: metas.extend(data) or {})
        key = chat_archive_keys(scope, "account-fixture", thread)[1]
        account, name_key = chat_archive_keys(owner, "account-fixture", thread)
        name = client.candidate_names.lookup(owner, f"chat:{name_key}", account_key=account)
        if conflict:
            self.assertEqual((messages, metas, name), ([], [], ""))
        else:
            self.assertEqual([msg["conversation_key"] for msg in messages], [key])
            self.assertEqual([meta["conversation_key"] for meta in metas], [key])
            self.assertEqual(messages[0]["content"], "Synthetic pane dialogue")
            self.assertEqual(metas[0]["source_candidate_name"], "合成甲")
            self.assertEqual(name, "合成甲")
