"""Offline tests for the BOSS unread-only list dropping a submitted row."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from test_beta13_dialog_identity import _FakeClock, _MockUiaNode


class DetachedReceiptTests(unittest.TestCase):
    def exercise(self, *, mode="missing", history=False, delay=0, multiple=False, timeout=None, read_cost=0):
        clock = _FakeClock()
        backend = SimpleNamespace(click_chat_point_direct=Mock())
        adapter = be.BossElectronAdapter(backend=backend, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)
        adapter.bound_window = SimpleNamespace(hwnd=1)
        header = dict(candidate_name="甲示例", job_title="示例岗位", conversation_id="conv-pane")
        prior = [dict(id="aid:old", role="candidate", kind="text", text="还有名额吗")] if history else []
        events = list(prior)
        if not history and mode != "no_anchor":
            events.append(dict(id="card1", role="candidate", kind="contact_exchange", card_type="wechat_exchange",
                               exchange_state="exchanged", card_text="交换微信成功"))
        before = dict(ok=True, **header, selected_row_id="conv-original", messages=prior, all_messages=events,
                      chat_diagnostics=dict(selected_row_count=1, same_header_identity_count=1),
                      editor_element=_MockUiaNode(be.CT_GROUP), send_button=_MockUiaNode(be.CT_GROUP))
        if mode == "ambiguous_before":
            before["chat_diagnostics"]["same_header_identity_count"] = 2
        if mode.startswith("native_"):
            before[mode] = "fixture-id"
        self.clicks, self.writes, self.observations = [], [], []
        self.receipt = Mock()
        text = "已收到，谢谢您"
        draft = ""

        def write(_, value):
            nonlocal draft
            self.writes.append(value)
            draft = value
            return True

        def submit(_):
            nonlocal draft
            self.clicks.append((clock.now, draft))
            if mode != "draft":
                draft = ""

        def read():
            if not self.clicks:
                if mode == "before_submit" and self.writes:
                    return dict(before, selected_row_id="", draft=draft)
                return dict(before, draft=draft)
            clock.sleep(read_cost)
            age = clock.now - self.clicks[0][0]
            self.observations.append(age)
            i = len(self.observations)
            selected = mode in ("stable", "recall_after_first") or (mode == "repaint" and i >= 2)
            d = dict(before, draft=draft, selected_row_id="conv-original" if selected else "",
                     chat_diagnostics=dict(selected_row_count=int(selected), same_header_identity_count=int(selected)))
            if mode.startswith("native_"):
                d.pop(mode)
            if mode == "ambiguous_after":
                d["chat_diagnostics"]["same_header_identity_count"] = 2
            if mode == "switch":
                d["candidate_name"] = "乙示例"
            if mode == "job":
                d["job_title"] = "其他岗位"
            if mode == "pane":
                d["conversation_id"] = "conv-other"
            if mode == "history_lost":
                d.update(messages=[], all_messages=[])
            if mode == "card_changed":
                d["all_messages"] = [dict(events[0], card_text="其他卡片")]
            if mode == "recall_after_first" and self.receipt.called:
                d["all_messages"] = events + [{"role": "system", "text": "你撤回了一条消息"}]
                return d
            if age >= delay:
                bubble = dict(role="recruiter", id=f"aid:{i}" if mode=="unstable" else "aid:new",
                              kind="text", text=text if mode!="mismatch" else text+"！")
                d.update(messages=d["messages"]+[bubble], all_messages=d["all_messages"]+[bubble])
            return d

        kwargs = dict(expected_candidate_name=header["candidate_name"], expected_job_title=header["job_title"],
                      expected_conversation_id=header["conversation_id"], expected_selected_row_id="conv-original",
                      expected_messages=be._chat_message_identity(before), on_archive_receipt=self.receipt,
                      **be._chat_native_expectations(before))
        if timeout is not None:
            kwargs["receipt_timeout_s"] = timeout
        with (patch.object(adapter, "detect_state", return_value={"state": "workbench_ready"}),
              patch.object(adapter, "read_current_chat_dialog", side_effect=read),
              patch.object(adapter, "_noactivate_scope", side_effect=nullcontext),
              patch.object(adapter, "_write_chat_editor_text", side_effect=write),
              patch.object(be, "_invoke_chat_submit", side_effect=submit)):
            out = adapter.send_chat_reply_segments([text, "不应提交"] if multiple else [text], **kwargs)
        backend.click_chat_point_direct.assert_not_called()
        self.assertEqual(len(self.clicks), 0 if mode == "before_submit" else 1)
        self.assertEqual(self.writes, [text])
        return out

    def test_manual_recall_after_first_segment(self):
        result = self.exercise(mode="recall_after_first", history=True, multiple=True)
        self.receipt.assert_called_once()
        self.assertEqual(result.get("detail_reason", result["reason"]), "message_recalled")
        self.assertEqual(len(result["sent_texts"]), 1)

    def test_two_slow_stable_reads_allow_exactly_one_more_observation(self):
        for delay in (13, 60):
            result = self.exercise(mode="stable", history=True, delay=delay, read_cost=6.25)
            self.assertEqual(len(self.observations), 3, result)
            self.assertEqual(result["ok"], delay == 13)
            if delay == 60:
                self.assertTrue(result["pending_verification"])

    def test_two_stable_samples_with_exchange_anchor_or_history(self):
        for history in (False, True):
            with self.subTest(history=history):
                result = self.exercise(history=history)
                self.assertTrue(result["ok"], result)
                self.assertEqual(len(self.observations), 2)
                self.receipt.assert_called_once()

    def test_repaint_recovers_and_pre_submit_still_requires_identity(self):
        self.assertTrue(self.exercise(mode="repaint")["ok"])
        self.assertEqual(len(self.observations), 2)
        self.assertEqual(self.exercise(mode="before_submit")["reason"], "conversation_changed_before_submit")

    def test_delayed_and_absent_bubbles(self):
        for mode in ("stable", "missing"):
            with self.subTest(mode=mode):
                self.assertTrue(self.exercise(mode=mode, delay=3.5)["ok"])
                self.assertGreater(self.observations[-1], 3.2)
                result = self.exercise(mode=mode, delay=10)
                self.assertTrue(result["pending_verification"])
                self.assertLessEqual(self.observations[-1], 5.06)
                self.assertEqual(result["receipt_state"], "bubble_not_visible" if mode=="stable"
                                 else "selection_missing_bubble_not_visible")
                self.receipt.assert_not_called()

    def test_insufficient_or_conflicting_evidence_never_confirms(self):
        for mode, state in (
            ("no_anchor","selection_missing_unverified"), ("ambiguous_before","selection_missing_unverified"),
            ("ambiguous_after","identity_conflict"), ("pane","identity_conflict"),
            ("card_changed","selection_missing_anchor_changed"), ("history_lost","selection_missing_history_changed"),
            ("switch","identity_conflict"), ("job","identity_conflict"), ("draft","draft_not_cleared"),
            ("unstable","selection_missing_unstable"), ("mismatch","selection_missing_bubble_mismatch"),
            ("native_candidate_id","identity_conflict"), ("native_geek_id","identity_conflict"),
            ("native_account_id","identity_conflict"), ("native_conversation_id","identity_conflict"),
        ):
            with self.subTest(mode=mode):
                result = self.exercise(mode=mode, history=mode=="history_lost", timeout=0.6)
                self.assertEqual(result["receipt_state"], state, result)
                self.assertTrue(result["submit_unconfirmed"])
                self.assertEqual(result["sent_texts"], [])
                if state == "identity_conflict":
                    self.assertEqual(len(self.observations), 1)
                self.receipt.assert_not_called()

    def test_missing_row_can_only_confirm_the_submitted_segment(self):
        result = self.exercise(multiple=True)
        self.assertEqual(result["reason"], "chat_turn_changed")
        self.assertEqual(result["sent_texts"], ["已收到，谢谢您"])
        self.receipt.assert_called_once()
