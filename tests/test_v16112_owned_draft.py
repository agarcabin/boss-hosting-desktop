"""Synthetic UIA. Only an already written, untouched reply may cross an incoming append."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from test_beta11_auto_reply_identity import Node
from test_beta13_dialog_identity import _FakeClock


def message(label, role="candidate"):
    return dict(id="aid:" + label, kind="text", role=role, text=label)


class OwnedDraft(unittest.TestCase):
    def exercise(self, change="", at=2, selected=False, response=False):
        messages = [message("起始"), message("旧气泡", "recruiter"), message("问题一")]
        if response:
            messages.append(message("上次已确认", "recruiter"))
        new = message("问题二")
        editor, peer = Node(be.CT_GROUP), Node(be.CT_GROUP)
        editor.GetRuntimeId = lambda: (2, 5)
        peer.GetRuntimeId = lambda: (2, 6) if change == "editor" else (2, 5)
        payload = "本次草稿"
        writes = []
        backend = SimpleNamespace(click_chat_point_direct=Mock())
        clock = _FakeClock()
        boss = be.BossElectronAdapter(backend=backend, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)
        boss.bound_window = SimpleNamespace(hwnd=42)
        original = dict(ok=True, candidate_name="示例甲", job_title="合成岗位", conversation_id="conv-pane",
                        selected_row_id="conv-old" if selected else "", native_account_id="fixture",
                        messages=messages, all_messages=messages, editor_element=editor,
                        chat_diagnostics=dict(same_header_identity_count=1, selected_row_count=int(selected)),
                        send_button=Node(be.CT_BUTTON), draft="")
        if change in ("parser", "other_card", "exchange"):
            original["all_messages"] = [dict(m, card_type="text", exchange_state=None, card_text="")
                                        for m in messages]
        reads = 0

        def write(field, text):
            self.assertIs(field, editor)
            writes.append(text)
            peer._value = text
            return change != "writer_failed"

        def read():
            nonlocal reads
            reads += 1
            if change == "parser" and not click.called:
                self.assertLessEqual(reads, 2, "ready editor must not trigger another chat page read")
            if reads < at:
                # For a delayed render only, the first draft read still has a
                # disabled button. A ready editor needs no second read.
                if reads > 1:
                    return dict(original, draft=peer._value, send_button=Node(be.CT_BUTTON, class_name="disabled"))
                return dict(original, draft=peer._value)
            tail = messages + [new]
            if change == "burst" and reads >= 2:
                tail += [message("问题三")]
            if change == "scroll":
                tail = tail[2:]
            if click.called and change != "timeout":
                if change == "race":
                    tail.append(message("问题三"))
                tail.append(message(payload, role="recruiter"))
            d = dict(original, draft=peer._value, messages=tail, all_messages=tail, editor_element=peer)
            if selected:
                d["selected_row_id"] = "conv-preview-updated" if not click.called else "conv-receipt"
            if change in ("parser", "other_card", "exchange"):
                # Like the live parser, messages contains plain bubbles, while
                # all_messages additionally describes the type of each event.
                d["all_messages"] = [dict(m, card_type="text", exchange_state=None, card_text="")
                                     for m in tail]
                if change == "other_card":
                    d["all_messages"][-1]["card_type"] = "attachment"
                if change == "exchange":
                    d["all_messages"][-1]["exchange_state"] = "request"
            if change == "manual" and reads >= at:
                d["draft"] = peer._value = payload + "人工"
            if change == "spaces":
                peer._value = payload + " "
                d["draft_text_exact"] = False
            if change == "candidate":
                d["candidate_name"] = "示例乙"
            if change == "account":
                d["native_account_id"] = "elsewhere"
            if change == "conflict":
                d["draft_conflict"] = True
            if change == "unconfirmed":
                d["submit_unconfirmed"] = True
            if change == "duplicate":
                d["chat_diagnostics"] = dict(same_header_identity_count=2)
            if change == "outgoing":
                tail[-1] = dict(new, role="recruiter")
            if change == "lost":
                d.update(messages=[new], all_messages=[new])
            if change == "notice":
                d["all_messages"] = messages + [dict(role="system", text="合成事件"), new]
            if change == "card":
                tail[-1] = dict(new, kind="contact_exchange")
            return d

        def verify(d, count):
            return (be._chat_tail_event(d) == be._chat_tail_event(original)
                    or (change != "guard" and d.get("_verified_append_origin") == be._chat_tail_event(original)))

        def submit(_):
            self.assertEqual(peer._value, payload)
            peer._value = ""

        checkpoint = Mock(side_effect=ValueError() if change == "journal" else None)
        with (patch.object(boss, "detect_state", return_value=dict(state="workbench_ready", active_module="chat")),
              patch.object(boss, "_write_chat_editor_text", side_effect=write),
              patch.object(boss, "read_current_chat_dialog", side_effect=read),
              patch.object(be, "_invoke_chat_submit", side_effect=submit) as click):
            result = boss.send_chat_reply_segments([payload, "陈旧二段"] if change == "multi" else [payload],
                expected_candidate_name="示例甲", expected_job_title="合成岗位",
                expected_conversation_id="conv-pane", expected_selected_row_id=original["selected_row_id"],
                on_submitting=checkpoint, expected_messages=be._chat_message_identity(original),
                cancel_check_fn=lambda: "cancelled" if change == "cancel" and reads >= 2 else None,
                turn_check_fn=verify, allow_inbound_append=change != "default")
        self.assertEqual(writes, [payload])
        backend.click_chat_point_direct.assert_not_called()
        return result, click, checkpoint, peer._value

    def test_preserve_original_when_candidate_text_is_appended(self):
        for at in (2, 3):
            for response in (False, True):
                for selected in (True, False):
                    with self.subTest(at=at, response=response, selected=selected):
                        result, click, checkpoint, draft = self.exercise(at=at, selected=selected, response=response)
                        self.assertTrue(result["ok"], result)
                        self.assertEqual(result["sent_texts"], ["本次草稿"])
                        click.assert_called_once()
                        checkpoint.assert_called_once()
                        self.assertEqual(checkpoint.call_args.args[1:], ("本次草稿", []))

    def test_preserve_unverified_or_edited_drafts_and_require_opt_in(self):
        for mode in ("editor", "manual", "spaces", "candidate", "account", "conflict", "duplicate", "outgoing",
                     "lost", "notice", "writer_failed", "unconfirmed", "card", "guard", "cancel", "journal", "default",
                     "other_card", "exchange"):
            with self.subTest(mode=mode):
                result, click, checkpoint, draft = self.exercise(mode)
                self.assertFalse(result["ok"])
                click.assert_not_called()
                if mode != "journal":
                    checkpoint.assert_not_called()
                self.assertTrue(draft)

    def test_new_questions_while_typing_do_not_duplicate_original_submit(self):
        for mode in ("burst", "race", "multi", "scroll"):
            with self.subTest(mode=mode):
                result, click, checkpoint, draft = self.exercise(mode)
                self.assertEqual(result["sent_texts"], ["本次草稿"])
                click.assert_called_once()

    def test_live_parser_text_type_submits_at_first_ready_read(self):
        result, click, checkpoint, draft = self.exercise("parser")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["sent_texts"], ["本次草稿"])
        self.assertEqual(draft, "")
        click.assert_called_once()
        checkpoint.assert_called_once()

    def test_ambiguous_receipt_never_schedules_a_followup_or_retries(self):
        result, click, checkpoint, _ = self.exercise("timeout")
        self.assertTrue(result["pending_verification"])
        checkpoint.assert_called_once()
        click.assert_called_once()

    def test_second_segment_can_be_submitted_with_new_question(self):
        clock = _FakeClock()
        boss = be.BossElectronAdapter(backend=SimpleNamespace(), sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)
        editor = Node(be.CT_GROUP)
        messages = [message("首问")]
        live = dict(ok=True, candidate_name="示例甲", job_title="合成岗位", conversation_id="conv-pane",
                    selected_row_id="", native_account_id="fixture", editor_element=editor,
                    chat_diagnostics=dict(same_header_identity_count=1, selected_row_count=0),
                    send_button=Node(be.CT_BUTTON))
        def read():
            return dict(live, draft=editor._value, messages=list(messages), all_messages=list(messages))
        def write(_, text):
            editor._value = text
            if text == "分段二":
                messages.append(message("追问"))
            return True
        def submit(_):
            messages.append(message(editor._value, "recruiter"))
            editor._value = ""
        checkpoint = Mock()
        with (patch.object(boss, "detect_state", return_value=dict(state="workbench_ready", active_module="chat")),
              patch.object(boss, "_write_chat_editor_text", side_effect=write),
              patch.object(boss, "read_current_chat_dialog", side_effect=read),
              patch.object(be, "_invoke_chat_submit", side_effect=submit) as click):
            result = boss.send_chat_reply_segments(["分段一","分段二"], expected_candidate_name="示例甲",
                expected_job_title="合成岗位", expected_conversation_id="conv-pane",
                on_submitting=checkpoint, expected_messages=be._chat_message_identity(read()),
                turn_check_fn=lambda d, n: True, allow_inbound_append=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["sent_texts"], ["分段一","分段二"])
        self.assertEqual(click.call_count, 2)
        self.assertEqual(checkpoint.call_args.args[1:], ("分段二", ["分段一"]))
