import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import anomaly_monitor as am
from adapters import boss_electron as be
from electron_auto_reply import ElectronAutoReplyController
from operation_counts import OperationCounts
from platform_client import PlatformClient
from secrets_dpapi import InMemoryMockCipher
from test_beta11_auto_reply_identity import Node, _IdentityReplyBoss, _make_test_provider, _row_item
from test_beta13_dialog_identity import _FakeClock


class ReplyPlatformSessionTests(unittest.TestCase):
    def test_platform_session_is_rechecked_through_each_segment(self):
        for monitor in (False, True):
            for timing, expected_writes, expected_submits in (
                ("unchanged", [101, 101], [101, 101]),
                ("response", [], []),
                ("logout", [], []),
                ("switch_back", [], []),
                ("before_write", [], []),
                ("before_submit", [101], []),
                ("first_receipt", [101], [101]),
                ("before_write_back", [], []),
                ("before_submit_back", [101], []),
                ("first_receipt_back", [101], [101]),
            ):
                with self.subTest(monitor=monitor, timing=timing):
                    self._check_reply(monitor, timing, expected_writes, expected_submits)
            for timing in ("unchanged", "first_receipt", "first_receipt_back"):
                with self.subTest(monitor=monitor, timing=timing, clock_refresh=True):
                    expected = [101, 101] if timing == "unchanged" else [101]
                    self._check_reply(monitor, timing, expected, expected, clock_refresh=True)

    def test_platform_switch_while_waiting_for_ready_button(self):
        for timing in ("before_submit", "before_submit_back"):
            with self.subTest(timing=timing):
                self._check_reply(True, timing, [101], [], delayed_button=True)

    def _check_reply(self, monitor, timing, expected_writes, expected_submits, *, clock_refresh=False,
                     delayed_button=False):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            client = PlatformClient(
                in_memory=True, base_url="http://127.0.0.1:19011/platform",
                retry_queue_path=path / "q.json", cipher=InMemoryMockCipher(),
            )
            boss = _IdentityReplyBoss([])
            row = _row_item(conversation_id="conv-fixture-row")
            boss.open_chat_conversation(row)
            boss.current.update(
                native_account_id="fixture-boss", editor_element=Node(be.CT_EDIT),
                send_button=Node(be.CT_BUTTON),
            )
            if clock_refresh:
                boss.current.update(
                    native_candidate_id="fixture-candidate",
                    selected_row_native_candidate_id="fixture-candidate",
                    chat_diagnostics={"same_header_identity_count": 1},
                )
            boss.current["messages"][0]["text"] = "Synthetic question about shift duration?"
            if monitor:
                boss.conversations = [dict(row, is_selected=True, is_unread=False, unread_count=0)]
            boss.read_bound_native_account_id = lambda: "fixture-boss"
            ctrl = ElectronAutoReplyController(
                boss_adapter=boss, anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
                platform_client=client, config_provider=_make_test_provider(path),
                reply_db_path=path / "reply.db", reply_prefs_root=path,
                operation_counts=OperationCounts(path / "operations.db", client.operation_person_stamp, lambda: 1),
            )
            clock = _FakeClock()
            adapter = be.BossElectronAdapter(
                backend=SimpleNamespace(), sleep_fn=clock.sleep, monotonic_fn=clock.monotonic,
            )
            adapter.detect_state = boss.detect_state
            boss.send_chat_reply_segments = adapter.send_chat_reply_segments
            writes, submits, requests, submitted_texts = [], [], [], []
            switched = False
            answer_read = False
            draft_reads = 0
            # Automatic replies use the first ready readback. A forced reply
            # retains its second check, and a disabled button delays readiness.
            submit_read = 1 if monitor and not delayed_button else 2

            def change_session():
                nonlocal switched
                switched = True
                if timing == "logout":
                    client.logout(revoke_remote=False)
                    return
                client.login("fixture-b", "synthetic", remember_password=False)
                if timing.endswith("_back"):
                    client.login("fixture-a", "synthetic", remember_password=False)

            def http(req, **kwargs):
                response = MagicMock()
                if req.full_url.endswith("/auth/login"):
                    username = json.loads(req.data)["username"]
                    account = 101 if username == "fixture-a" else 102
                    response.__enter__.return_value.read.return_value = json.dumps({
                        "access_token": f"fixture-{account}",
                        "user": {"id": account, "username": username, "role": "recruiter"},
                    }).encode()
                    return response
                self.assertTrue(req.full_url.endswith("/knowledge/query"), req.full_url)
                requests.append(req.get_header("Authorization"))

                def read(*args):
                    nonlocal answer_read
                    answer_read = True
                    if timing in {"response", "switch_back", "logout"}:
                        change_session()
                    return json.dumps({"reply": "Synthetic shift A answer with additional shift details.", "sources": []}).encode()

                response.__enter__.return_value.read.side_effect = read
                return response

            def read_dialog():
                nonlocal draft_reads
                dialog = boss.read_current_chat_dialog()
                if writes and not submits:
                    draft_reads += 1
                    if delayed_button and draft_reads == 1:
                        dialog["send_button"] = Node(be.CT_BUTTON, class_name="disabled")
                if not switched and answer_read and (
                    (timing.startswith("before_write") and not writes)
                    or (timing.startswith("before_submit") and draft_reads == submit_read)
                    or (timing.startswith("first_receipt") and len(submits) == 1)
                ):
                    change_session()
                return dialog

            def account_id():
                return (client.user or {}).get("id")

            def write(_, text):
                writes.append(account_id())
                boss.current["draft"] = text
                return True

            def submit(_):
                submits.append(account_id())
                submitted_texts.append(boss.current["draft"])
                boss.current["messages"].append({
                    "role": "recruiter", "id": f"r{len(submits)}", "text": boss.current["draft"],
                })
                boss.current["draft"] = ""
                if clock_refresh and len(submits) == 1:
                    boss.current["selected_row_id"] = "conv-fixture-row-refreshed"

            adapter.read_current_chat_dialog = read_dialog
            mapping = {"mapped": True, "job_id": 1, "company_id": 2, "reply_enabled": True}
            with (
                patch.object(ctrl, "_resolve_job_mapping", return_value=mapping),
                patch("urllib.request.urlopen", side_effect=http),
                patch("socket.socket.connect", side_effect=AssertionError("real socket access forbidden")),
                patch.object(adapter, "_write_chat_editor_text", side_effect=write),
                patch.object(be, "_invoke_chat_submit", side_effect=submit),
                patch("cloud.Cloud.commit_deferred_side_effects") as commit,
            ):
                client.login("fixture-a", "synthetic", remember_password=False)
                if monitor:
                    result = ctrl.process_unread_round(
                        trigger="standalone_poll", cancel_check_fn=lambda: None,
                    )["outcomes"][0]
                else:
                    result = ctrl.force_reply_current_dialog()

            self.assertEqual(requests, ["Bearer fixture-101"])
            if timing == "unchanged" or timing.startswith("before_submit"):
                self.assertEqual(draft_reads, submit_read)
            self.assertEqual((writes, submits), (expected_writes, expected_submits), result["action"])
            if timing == "unchanged":
                self.assertEqual(result["action"], "replied")
                self.assertEqual(ctrl.operation_counts.current()["replied"], 1)
                commit.assert_called_once()
            else:
                self.assertFalse((path / "operations.db").exists())
                self.assertTrue(switched)
                self.assertEqual(result["action"], "cancelled")
                self.assertEqual(result["reason"], "cancelled:platform_session_changed")
                commit.assert_not_called()
                if timing.startswith("first_receipt"):
                    self.assertEqual(result["sent_texts"], submitted_texts)
                    self.assertTrue(result["pending_verification"])
                    self.assertEqual(
                        next(iter(ctrl._unconfirmed_turns.values()))["sent_texts"], result["sent_texts"],
                    )
