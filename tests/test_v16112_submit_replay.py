"""Offline reply-controller and adapter regression for stale pane observations."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from adapters import boss_electron as be
from test_beta11_auto_reply_identity import Node
from test_beta13_dialog_identity import _FakeClock
import test_v16112_open_pane as fixtures


class SubmitReplay(unittest.TestCase):
    setUp = fixtures.OpenPaneTests.setUp
    incoming = fixtures.OpenPaneTests.incoming
    poll = fixtures.OpenPaneTests.poll

    def test_receipt_covers_append_but_not_same_question_after_reply(self):
        clock = _FakeClock()
        adapter = be.BossElectronAdapter(backend=SimpleNamespace(), sleep_fn=clock.sleep,
                                         monotonic_fn=clock.monotonic)
        adapter.bound_window = SimpleNamespace(hwnd=42)
        self.boss.send_chat_reply_segments = adapter.send_chat_reply_segments
        editor, button = Node(be.CT_GROUP), Node(be.CT_BUTTON)
        self.d["all_messages"][0].update(card_type="text")
        snapshots, writes = [], []

        def read():
            return dict(deepcopy(self.d), editor_element=editor, send_button=button,
                        draft=editor._value, draft_text_exact=True)

        def write(field, text):
            self.assertIs(field, editor)
            self.assertFalse(editor._value)
            editor._value = text
            writes.append(text)
            if not snapshots:
                self.incoming("还有夜班吗")
                self.d["all_messages"][-1].update(card_type="text")
                snapshots.append(deepcopy(self.d))
            return True

        def submit(target):
            self.assertIs(target, button)
            self.assertTrue(editor._value)
            msg = dict(id=f"msg-{len(self.d['messages'])}", kind="text",
                       role="recruiter", text=editor._value)
            for k in ("messages", "all_messages", "archive_messages"):
                self.d[k].append(dict(msg))
            self.d["all_messages"][-1].update(card_type="text")
            self.row.update(preview=editor._value, delivery_prefix="已读")
            editor._value = ""

        with (patch.object(adapter, "detect_state", return_value=dict(state="workbench_ready", active_module="chat")),
              patch.object(adapter, "_write_chat_editor_text", side_effect=write),
              patch.object(adapter, "read_current_chat_dialog", side_effect=read) as reads,
              patch.object(be, "_invoke_chat_submit", side_effect=submit) as click):
            self.assertEqual(self.poll()["replied_count"], 1)
            confirmed = deepcopy(self.d)
            self.dialogs[self.a] = self.d = snapshots[0]
            self.row.update(date="08:19", preview="还有夜班吗", delivery_prefix="",
                            conversation_id="conv-recycled")
            self.assertEqual(self.poll()["replied_count"], 0)
            self.assertEqual(reads.call_count, 3)  # original, ready draft, receipt
            self.assertEqual(len(writes), 1)
            click.assert_called_once()
            self.assertEqual(self.query.call_count, 1)
            self.assertFalse(self.boss.exchange_calls)
            self.dialogs[self.a] = self.d = confirmed
            self.incoming("还有夜班吗")
            self.d["all_messages"][-1].update(card_type="text")
            self.assertEqual(self.poll()["replied_count"], 1)
            self.assertEqual(self.query.call_count, 2)

    def test_failed_submit_does_not_conceal_appended_question(self):
        def fail(segments, **kwargs):
            self.incoming("还有夜班吗")
            kwargs["on_submitting"](self.d, segments[0], [])
            return dict(ok=False, reason="chat_turn_changed", sent_texts=[])

        with patch.object(self.boss, "send_chat_reply_segments", side_effect=fail):
            self.assertEqual(self.poll()["replied_count"], 0)
        self.assertEqual(self.poll()["replied_count"], 1)
        self.assertIn("还有夜班吗", self.query.call_args.args[0])
        self.assertEqual(len(self.boss.sent_batches), 1)


if __name__ == "__main__":
    unittest.main()
