import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import ledger
from candidate_names import CandidateNames
from chat_archive import chat_archive_keys
from hosting_sidecar.server import SidecarServer
from platform_client import PlatformClient, PlatformTelemetryReporter
from secrets_dpapi import InMemoryMockCipher


class AccountScopeTests(unittest.TestCase):
    def test_candidate_retry_survives_restart_and_waits_for_original_owner(self):
        with tempfile.TemporaryDirectory() as root:
            kwargs = dict(in_memory=True, retry_queue_path=Path(root) / "queue.json",
                          cipher=InMemoryMockCipher())
            client = PlatformClient(**kwargs)
            client._access_token, client._user = "fixture-a", {"id": 1}
            with patch("urllib.request.urlopen", side_effect=TimeoutError):
                self.assertTrue(client.upload_candidates_batch([{"candidate_uid": "fixture"}])["queued"])
            client = PlatformClient(**kwargs)
            client._access_token, client._user = "fixture-b", {"id": 2}
            with patch("urllib.request.urlopen", side_effect=TimeoutError) as send:
                self.assertEqual(client.flush_retry_queue()["deferred"], 1)
                send.assert_not_called()
            client._access_token, client._user = "fixture-a", {"id": 1}
            initial_base = client._base_url
            client._base_url = "http://127.0.0.1:19001/platform"
            with patch("urllib.request.urlopen") as send:
                self.assertEqual(client.flush_retry_queue()["deferred"], 1)
                send.assert_not_called()
            client._base_url = initial_base
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock()
            response.read.return_value = b"{}"
            with patch("urllib.request.urlopen", return_value=response) as send:
                self.assertEqual(client.flush_retry_queue()["succeeded"], 1)
                self.assertEqual(send.call_args.args[0].get_header("Authorization"), "Bearer fixture-a")
                self.assertEqual(json.loads(send.call_args.args[0].data)["records"][0]["candidate_uid"], "fixture")

    def test_memory_task_keeps_owner_and_transport_checks_again(self):
        client = PlatformClient(in_memory=True)
        client._access_token, client._user = "fixture-a", {"id": 1}
        reporter = PlatformTelemetryReporter(client)
        self.addCleanup(reporter.close)
        with patch.object(reporter, "_enqueue", return_value=True) as enqueue:
            self.assertTrue(reporter.report_candidate({"candidate_uid": "fixture"}))
        action, payload = enqueue.call_args.args

        client._access_token, client._user = "fixture-b", {"id": 2}
        with patch("urllib.request.urlopen") as send:
            reporter._handle_task(action, payload)
            send.assert_not_called()
        self.assertEqual(client.flush_retry_queue()["deferred"], 1)

        client._access_token, client._user = "fixture-a", {"id": 1}
        request = client._request_json

        def switch_then_request(*args, **kwargs):
            client._access_token, client._user = "fixture-b", {"id": 2}
            return request(*args, **kwargs)

        with patch.object(client, "_request_json", side_effect=switch_then_request):
            with patch("urllib.request.urlopen") as send:
                self.assertEqual(client.flush_retry_queue()["deferred"], 1)
                send.assert_not_called()
        self.assertEqual(client.pending_queue_size, 1)

    def test_cloud_hook_uses_the_owner_before_the_thread_starts(self):
        import cloud

        client = PlatformClient(in_memory=True)
        client._access_token, client._user = "fixture-a", {"id": 1}
        with patch.object(cloud.Cloud, "use_platform_knowledge", return_value=True):
            hooks = cloud.Cloud({}, platform_client=client)
            with patch.object(hooks, "_spawn_platform_hook") as spawn:
                hooks._dispatch_chat_ingest(snapshot={"candidate_name": "Fixture"}, question="Fixture question",
                                            reply_text="", reply_source="manual", job_id=1, company_id=1)
        send_chat = spawn.call_args.args[1]
        client._access_token, client._user = "fixture-b", {"id": 2}
        with patch("urllib.request.urlopen") as transport:
            send_chat()
            transport.assert_not_called()
        self.assertEqual(client.flush_retry_queue()["deferred"], 1)

    def test_unknown_persistent_jobs_are_not_claimed(self):
        client = PlatformClient(in_memory=True)
        client._access_token, client._user = "fixture-a", {"id": 1}
        client._enqueue_retry("candidates_batch", {"records": [{"candidate_uid": "legacy"}]}, "offline")
        with patch("urllib.request.urlopen") as send:
            self.assertEqual(client.flush_retry_queue()["deferred"], 1)
            send.assert_not_called()

    def test_reply_history_preserves_verified_legacy_and_filters_before_pagination(self):
        server = SidecarServer.__new__(SidecarServer)
        server.platform_client = SimpleNamespace(candidate_name_scope=lambda: "owner-a")
        server.boss = SimpleNamespace(read_bound_native_account_id=lambda: "boss-a")
        server.auto_reply_controller = SimpleNamespace(status=lambda **kwargs: {})
        server._is_combined_reply_active = lambda: False
        server._read_reply_takeovers = lambda _: {}
        record_owner = chat_archive_keys("owner-a", "boss-a", "")[0]
        server._open_reply_preferences = lambda: SimpleNamespace(data={
            "reply_records": [
                {"id": "legacy", "candidate_name": "Synthetic Fixture",
                 "question": "fixture question", "reply": "fixture answer"},
                {"id": "legacy-confirmed", "account_key": record_owner, "candidate_name": "Fixture One"},
            ],
            "sent_replies": [
                {"id": "confirmed", "record_owner": record_owner, "candidate_name": "Fixture Two"},
                {"id": "other", "record_owner": "other"},
            ],
        })
        result = server._rpc_reply_records_list({"limit": 1})
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["sent_records"][0]["candidate_name"], "Fixture Two")
        result = server._rpc_reply_records_list({"limit": 1, "offset": 1})
        self.assertEqual(result["sent_records"][0]["candidate_name"], "Fixture One")
        server.platform_client.candidate_name_scope = lambda: "owner-b"
        self.assertEqual(server._rpc_reply_records_list({})["total"], 0)
        server.platform_client.candidate_name_scope = lambda: ""
        self.assertEqual(server._rpc_reply_records_list({})["sent_records"], [])

    def test_legacy_handoff_requires_proven_conversation(self):
        import engine as reply_engine

        with tempfile.TemporaryDirectory() as root:
            server = SidecarServer.__new__(SidecarServer)
            server.reply_db_path = Path(root) / "reply.sqlite3"
            server.platform_client = SimpleNamespace(candidate_name_scope=lambda: "owner")
            server.boss = SimpleNamespace(read_bound_native_account_id=lambda: "boss-a")
            account_key, conversation = chat_archive_keys("owner", "boss-a", "fixture")
            server._open_reply_preferences = lambda: SimpleNamespace(data={"sent_replies": [
                {"account_key": account_key, "conversation_key": conversation},
            ]})
            store = reply_engine.Store(server.reply_db_path)
            store.record_handoff(f"chat:{conversation}", "Confirmed fixture", "", "")
            store.record_handoff("Unowned fixture", "", "", "")
            rows = server._rpc_reply_takeovers_list({})["handoffs"]
            self.assertEqual([row["question"] for row in rows], ["Confirmed fixture"])
            server.boss.read_bound_native_account_id = lambda: "boss-b"
            self.assertEqual(server._rpc_reply_takeovers_list({})["handoffs"], [])

    def _ledger_fixture(self, server):
        owner = chat_archive_keys("owner", "boss-a", "")[0]
        with contextlib.closing(server._open_ledger()) as db:
            db.execute("""CREATE TABLE assessments(run_id, candidate_hash, candidate_name, updated_at,
                       electronic_score, overall_score, decision, pros, cons, electronic_evidence)""")
            db.executemany("INSERT INTO assessments VALUES (?, ?, ?, ?, 70, 70, 'sent', '', '', '')", [
                ("run", "fixture", "Legacy Fixture", "2026-01-01T12:00:00+08:00"),
                ("run", "unknown", "Unowned Fixture", "2026-01-01T13:00:00+08:00"),
                ("other-run", "other", "Other Run Fixture", "2026-01-02T13:00:00+08:00"),
            ])
            audit = db.execute("INSERT INTO run_audit(run_id, at, event, detail) VALUES (?, ?, ?, ?)",
                               ("audit-run", "2026-01-01T09:00:00+08:00", "candidate_review", "fixture"))
            db.executemany("INSERT INTO greeting_record_owners VALUES (?, ?, ?)", [
                ("run", "fixture", owner), ("other-run", "other", owner),
                ("audit-run", f"audit:{audit.lastrowid}", owner),
            ])

    def test_summary_name_requires_current_platform_native_account_and_run(self):
        with tempfile.TemporaryDirectory() as root:
            server = SidecarServer.__new__(SidecarServer)
            server.db_path = Path(root) / "ledger.sqlite3"
            server._active_run_id = "run"
            self._ledger_fixture(server)
            names = CandidateNames(Path(root) / "names.sqlite3", InMemoryMockCipher())
            names.observe("owner", "run:fixture", "Synthetic Fixture", account="boss-a", geek_id="fixture")
            names.observe("owner", "other-run:other", "Other Fixture", account="boss-a", geek_id="other")
            server.platform_client = SimpleNamespace(candidate_names=names, candidate_name_scope=lambda: "owner")
            server.boss = SimpleNamespace(read_bound_native_account_id=lambda: "boss-a")
            params = {"ids": ["run:fixture", "other-run:other"]}
            self.assertEqual(server._rpc_run_recent_outcome_names(params), {"run:fixture": "Synthetic Fixture"})
            for native in ("boss-b", ""):
                server.boss.read_bound_native_account_id = lambda: native
                self.assertEqual(server._rpc_run_recent_outcome_names(params), {})
            server.boss.read_bound_native_account_id = lambda: "boss-a"
            server.platform_client.candidate_name_scope = lambda: "different-owner"
            self.assertEqual(server._rpc_run_recent_outcome_names(params), {})

    def test_legacy_assessments_and_audit_query_all_date_and_active_run(self):
        with tempfile.TemporaryDirectory() as root:
            server = SidecarServer.__new__(SidecarServer)
            server.db_path = Path(root) / "ledger.sqlite3"
            server._active_run_id = "run"
            server._records_today = lambda: "2026-01-01"
            server.platform_client = SimpleNamespace(candidate_name_scope=lambda: "owner")
            server.boss = SimpleNamespace(read_bound_native_account_id=lambda: "boss-a")
            self._ledger_fixture(server)
            for scope, total in (("recent", 1), ("today", 2), ("all", 3)):
                result = server._rpc_run_greeting_records({"scope": scope})
                self.assertEqual(result["counts"]["all"], total)
                self.assertEqual(result["total_history"], 3)
                by_id = {row["id"]: row for row in result["items"]}
                self.assertEqual(by_id["run:fixture"]["timestamp"], "2026-01-01T12:00:00+08:00")
                self.assertEqual(by_id["run:fixture"]["candidate_name"], "Legacy Fixture")
                self.assertNotIn("run:unknown", by_id)
                if scope != "recent":
                    self.assertTrue(any(key.startswith("audit-") for key in by_id))
            server.boss.read_bound_native_account_id = lambda: "boss-b"
            self.assertEqual(server._rpc_run_greeting_records({})["total_history"], 0)
