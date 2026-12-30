"""An incoming message can be visible at the same time as the outgoing receipt."""
import unittest
from unittest.mock import Mock

from operation_counts import OperationCounts
import test_v16112_open_pane as fixtures


class ConfirmedTurnTests(unittest.TestCase):
    setUp = fixtures.OpenPaneTests.setUp
    poll = fixtures.OpenPaneTests.poll
    incoming = fixtures.OpenPaneTests.incoming

    def test_confirmed_before_new_turn_counts_once_without_another_read(self):
        ctrl = self.ctrl
        ctrl.operation_counts = OperationCounts(
            ctrl.reply_db_path.with_name("counts.db"), lambda: ("test-owner", 1), lambda: 1)
        send = self.boss.send_chat_reply_segments
        request = self.boss.request_chat_exchange = Mock()
        reads = self.boss.read_current_chat_dialog

        def interrupted(segments, **kwargs):
            kwargs["on_submitting"](self.d, segments[0], [])
            send(segments[:1], **kwargs)
            self.incoming("还有夜班吗")
            return dict(ok=False, reason="chat_turn_changed", sent_texts=segments[:1])

        self.boss.send_chat_reply_segments = interrupted
        result = self.poll()
        self.assertEqual(result["replied_count"], 1, result)
        self.assertEqual(result["selected_replied"], 1)
        self.assertEqual(result["outcomes"][0]["confirmed_segments"], 1)
        self.assertEqual(result["outcomes"][0]["sent_texts"], self.boss.sent_batches[0][1])
        self.assertEqual(reads.call_count, 2)
        self.assertEqual(ctrl._stats["replied"], 1)
        self.assertEqual(ctrl.operation_counts.current()["replied"], 1)
        self.assertEqual(len(self.boss.sent_batches), 1)
        self.assertEqual(self.query.call_count, 1)
        request.assert_not_called()
        self.boss.send_chat_reply_segments = send
        self.assertEqual(self.poll()["replied_count"], 1)
        self.assertEqual(self.poll()["replied_count"], 0)
        self.assertEqual(len(self.boss.sent_batches), 2)
        self.assertEqual(self.query.call_count, 2)

    def test_no_confirmation_still_skips_the_turn(self):
        self.boss.send_chat_reply_segments = Mock(
            return_value=dict(ok=False, reason="chat_turn_changed", sent_texts=[]))
        result = self.poll()
        self.assertEqual(result["replied_count"], 0)
        self.assertEqual(result["outcomes"][0]["action"], "skipped")
        self.assertEqual(self.ctrl._stats["replied"], 0)
        self.assertFalse(self.boss.exchange_calls)


if __name__ == "__main__":
    unittest.main()
