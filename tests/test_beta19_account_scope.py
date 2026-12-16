import contextlib
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import ledger
from candidate_names import CandidateNames
from chat_archive import chat_archive_keys
from hosting_sidecar import protocol
from hosting_sidecar.server import SidecarServer
from hosting_sidecar.protocol import ProtocolError
from platform_client import PlatformClient, PlatformClientError, PlatformTelemetryReporter
from secrets_dpapi import InMemoryMockCipher


def record_server_fixture():
    server = SidecarServer.__new__(SidecarServer)
    server._record_identity_probe = threading.Lock()
    server._record_identity_probe_state_lock = threading.Lock()
    server._record_identity_pending = None
    server._record_identity_timeout_seconds = 3.0
    return server


class AccountScopeTests(unittest.TestCase):
    def test_greeting_records_wait_for_healthy_background_identity_read(self):
        server = record_server_fixture()
        server.platform_client = SimpleNamespace(candidate_name_scope=lambda: "owner")
        entered = threading.Event()

        def background_identity():
            entered.set()
            time.sleep(0.2)
            return "background-account"

        with tempfile.TemporaryDirectory() as root, ThreadPoolExecutor(max_workers=1) as pool:
            server.db_path = Path(root) / "ledger.sqlite3"
            self._ledger_fixture(server)
            for second_read, expected_total in (("boss-a", 3), ("boss-b", 0)):
                with self.subTest(second_read=second_read):
                    entered.clear()
                    observations = iter((background_identity, lambda: "boss-a", lambda: second_read))
                    observe = Mock(side_effect=lambda: next(observations)())
                    server.boss = SimpleNamespace(read_current_native_account_id=observe)
                    background = pool.submit(server._business_record_access)
                    self.assertTrue(entered.wait(2))
                    result = server._rpc_run_greeting_records({"scope": "all"})
                    self.assertEqual(result["total_history"], expected_total)
                    self.assertEqual(background.result(timeout=2)[2], chat_archive_keys("owner", "background-account", "")[0])
                    self.assertEqual(observe.call_count, 3)

    def test_slow_native_probe_fails_closed_until_fresh_retry(self):
        server = record_server_fixture()
        server._record_identity_timeout_seconds = 0.05
        server.platform_client = SimpleNamespace(candidate_name_scope=lambda: "owner")
        release = threading.Event()
        observed = Mock(side_effect=lambda: (release.wait(2), "old-account")[1])
        server.boss = SimpleNamespace(read_current_native_account_id=observed)
        try:
            with ThreadPoolExecutor(max_workers=8) as pool:
                attempts = [pool.submit(server._rpc_records_account, {}) for _ in range(40)]
                for attempt in attempts:
                    with self.assertRaisesRegex(ProtocolError, "records_identity_unavailable"):
                        attempt.result(timeout=1)
            with self.assertRaisesRegex(ProtocolError, "records_identity_unavailable"):
                server._rpc_run_greeting_records({})
            self.assertEqual(observed.call_count, 1)
            self.assertEqual(sum(thread.name == "records-identity" for thread in threading.enumerate()), 1)
        finally:
            release.set()
            self.assertTrue(server._record_identity_probe.acquire(timeout=2))
            server._record_identity_probe.release()

        server.boss.read_current_native_account_id = lambda: "fresh-account"
        server._record_identity_timeout_seconds = 3.0
        self.assertEqual(server._rpc_records_account({}), chat_archive_keys("owner", "fresh-account", "")[0])

    def test_knowledge_request_keeps_snapshot_owner_at_credential_selection(self):
        import cloud

        client = PlatformClient(in_memory=True, base_url="http://127.0.0.1:19011/platform")
        client._access_token, client._user = "fixture-a", {"id": 101}
        engine = cloud.Cloud({}, platform_client=client)
        question = "Synthetic A question about shift duration?"
        request = {
            "platform_job_id": 1, "platform_company_id": 2, "defer_side_effects": True,
            "snapshot": {"messages": [{"role": "candidate", "id": "fixture", "text": question}]},
        }
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock()
        response.read.return_value = b'{"reply":"Fixture answer","sources":[]}'
        with patch("urllib.request.urlopen", return_value=response) as transport:
            engine._generate_via_platform_knowledge(request)
            sent = transport.call_args.args[0]
            body = json.loads(sent.data)
            self.assertTrue(sent.full_url.endswith("/knowledge/query"))
            self.assertEqual(sent.get_header("Authorization"), "Bearer fixture-a")
            self.assertEqual(body["question"], question)
            self.assertEqual(body["conversation"][0]["text"], question)
            transport.reset_mock()
            send_request = client._request_json

            def switch_before_credentials(*args, **kwargs):
                client._access_token, client._user = "fixture-b", {"id": 102}
                return send_request(*args, **kwargs)

            with patch.object(client, "_request_json", side_effect=switch_before_credentials):
                with self.assertRaisesRegex(PlatformClientError, "candidate_owner_changed"):
                    engine._generate_via_platform_knowledge(request)
            transport.assert_not_called()
            request["snapshot"]["_candidate_owner"] = engine._candidate_owner
            new_engine = cloud.Cloud({}, platform_client=client)
            with self.assertRaisesRegex(PlatformClientError, "candidate_owner_changed"):
                new_engine.generate(request)
            transport.assert_not_called()

    def test_legacy_knowledge_retry_rechecks_snapshot_owner(self):
        import cloud

        client = PlatformClient(in_memory=True)
        client._access_token, client._user = "fixture-a", {"id": 101}
        engine = cloud.Cloud({}, platform_client=client)
        snapshot = {"_candidate_owner": client.candidate_name_scope()}

        def switch_account(_delay):
            client._access_token, client._user = "fixture-b", {"id": 102}

        with (
            patch.object(cloud, "load_key", return_value="fixture-key"),
            patch.object(engine.opener, "open", side_effect=TimeoutError) as transport,
            patch.object(cloud.time, "sleep", side_effect=switch_account),
        ):
            with self.assertRaisesRegex(PlatformClientError, "candidate_owner_changed"):
                engine.request_knowledge("api/v1/reply", {"question": "Fixture question"}, snapshot, api=True)
            transport.assert_called_once()
            self.assertEqual(transport.call_args.args[0].get_header("X-api-key"), "fixture-key")
        client._access_token, client._user = "fixture-a", {"id": 101}
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock()
        response.read.return_value = b'{"ok":true}'
        with (
            patch.object(cloud, "load_key", return_value="fixture-key"),
            patch.object(engine.opener, "open", side_effect=[TimeoutError, response]) as transport,
            patch.object(cloud.time, "sleep"),
        ):
            result = engine.request_knowledge("api/v1/reply", {"question": "Fixture question"}, snapshot, api=True)
            self.assertTrue(result["ok"])
            self.assertEqual(transport.call_count, 2)

    def test_run_summary_requires_current_run_owner(self):
        from test_beta11_auto_reply_identity import _IdentityReplyBoss, _make_test_provider

        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            client = PlatformClient(in_memory=True)
            client._access_token, client._user = "fixture-a", {"id": 101}
            boss = _IdentityReplyBoss([])
            boss.read_current_native_account_id = lambda: "fixture-native"
            server = SidecarServer(
                bearer_token="f" * 64, platform_client=client, boss_adapter=boss,
                provider=_make_test_provider(path), db_path=path / "ledger.db",
                reply_db_path=path / "reply.db", reply_prefs_root=path,
            )
            account_a = server._rpc_records_account({})
            with contextlib.closing(server._open_ledger()) as db:
                db.execute("""
                    INSERT INTO runs (run_id, started_at, deadline_at, target, profile_path, profile_hash, admission_build_id)
                    VALUES ('run-a', 'fixture', '', 1, 'fixture-a.md', 'test',
                            (SELECT build_id FROM installation_admission WHERE id=1))
                """)
                db.execute("INSERT INTO greeting_record_owners VALUES ('run-a', '', ?)", (account_a,))
                db.execute("""
                    INSERT INTO candidates (candidate_hash, project, run_id, status, created_at, updated_at)
                    VALUES ('fixture', 'test', 'run-a', 'sent', 'fixture', 'fixture')
                """)
            server._active_run_id = "run-a"
            server._active_job_owner = account_a
            server._active_job_title = "Synthetic Job A"
            server._active_wordbook_owner = account_a
            server._active_wordbook_info = {"title": "Synthetic Wordbook A"}
            own_status = server._rpc_run_status({})
            self.assertEqual(own_status["active_job_title"], "Synthetic Job A")
            self.assertEqual(own_status["active_wordbook"]["title"], "Synthetic Wordbook A")
            self.assertEqual(own_status["completed_count"], 1)
            self.assertEqual(own_status["stats"]["greeted"], 1)
            client._access_token, client._user = "fixture-b", {"id": 102}
            with patch.object(server, "emit_event") as events:
                server._on_loop_progress("run-a", {
                    "stage": "candidate_processed", "detail": "sent", "stats": {"sent": 9, "replied": 3},
                })
                method, pushed_status = events.call_args.args
                self.assertEqual(method, "event.run_state")
            for other_status in (server._rpc_run_status({}), server._rpc_run_status({"run_id": "run-a"}), pushed_status):
                self.assertEqual(other_status["records_account"], server._rpc_records_account({}))
                self.assertEqual(other_status["state"], own_status["state"])
                self.assertEqual(other_status["completed_count"], 0)
                self.assertEqual(other_status["stats"]["greeted"], 0)
                self.assertEqual(other_status["stats"]["replied"], 0)
                self.assertIsNone(other_status["active_job_title"])
                self.assertIsNone(other_status["active_wordbook"])
                self.assertIsNone(other_status.get("profile_path"))
                self.assertEqual(other_status["recent_outcomes"], [])
            server._active_run_id = None
            self.assertIsNone(server._rpc_run_status({})["active_job_title"])
            self.assertIsNone(server._rpc_run_status({})["active_wordbook"])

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
        server = record_server_fixture()
        server.platform_client = SimpleNamespace(candidate_name_scope=lambda: "owner-a")
        server.boss = SimpleNamespace(read_bound_native_account_id=lambda: "boss-a")
        server.auto_reply_controller = SimpleNamespace(status=lambda **kwargs: {})
        server._is_combined_reply_active = lambda: False
        server._read_reply_takeovers = lambda _, **kwargs: {}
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

    def test_reply_records_use_two_fresh_identity_reads_and_propagate_read_failure(self):
        server = record_server_fixture()
        server.platform_client = SimpleNamespace(candidate_name_scope=lambda: "owner")
        observe = Mock(return_value="native-a")
        server.boss = SimpleNamespace(read_current_native_account_id=observe)
        server.auto_reply_controller = SimpleNamespace(status=lambda **kwargs: {})
        server._is_combined_reply_active = lambda: False
        server._read_reply_takeovers = lambda _, **kwargs: {}
        account_key = chat_archive_keys("owner", "native-a", "")[0]
        preferences = Mock(return_value=SimpleNamespace(data={"sent_replies": [
            {"id": "fixture", "account_key": account_key, "candidate_name": "Synthetic Fixture"},
        ]}))
        server._open_reply_preferences = preferences
        records = server._rpc_reply_records_list({"scope": "all"})
        self.assertEqual(records["sent_records"][0]["candidate_name"], "Synthetic Fixture")
        self.assertEqual(observe.call_count, 2)

        observe.side_effect = ["native-a", "native-b"]
        with self.assertRaisesRegex(ProtocolError, "records_identity_changed"):
            server._rpc_reply_records_list({"scope": "all"})

        observe.side_effect = None
        observe.return_value = "native-b"
        records = server._rpc_reply_records_list({"scope": "all"})
        self.assertEqual((records["sent_records"], records["total"]), ([], 0))

        observe.return_value = ""
        with self.assertRaisesRegex(ProtocolError, "records_identity_unavailable"):
            server._rpc_reply_records_list({"scope": "all"})

        observe.return_value = "native-a"
        with patch.object(server.platform_client, "candidate_name_scope", side_effect=["owner", "other-owner"]):
            with self.assertRaisesRegex(ProtocolError, "records_identity_changed"):
                server._rpc_reply_records_list({"scope": "all"})

        preferences.side_effect = ValueError("invalid fixture")
        with self.assertRaisesRegex(ProtocolError, "reply_records_read_failed"):
            server._rpc_reply_records_list({"scope": "all"})

    def _reply_name_fixture(self, root, rows):
        server = record_server_fixture()
        server.reply_db_path = Path(root) / "reply.sqlite3"
        names = CandidateNames(Path(root) / "names.sqlite3", InMemoryMockCipher())
        server.platform_client = SimpleNamespace(candidate_name_scope=lambda: "owner", candidate_names=names)
        server.boss = SimpleNamespace(read_current_native_account_id=lambda: "native-b")
        server.auto_reply_controller = SimpleNamespace(status=lambda **kwargs: {})
        server._is_combined_reply_active = lambda: False
        server._open_reply_preferences = lambda: SimpleNamespace(data={"reply_records": rows})
        return server, names

    def test_legacy_reply_name_collisions_across_pages_accounts_and_handoffs(self):
        owner = "owner"
        account_a = chat_archive_keys(owner, "native-a", "")[0]
        account_b = chat_archive_keys(owner, "native-b", "")[0]
        other_key = chat_archive_keys("other-owner", "native-b", "")[0]
        rows = [
            {"id": "same", "account_key": account_a, "question": "A detail"},
            {"id": "same", "account_key": account_b, "conversation_key": "other-chat", "question": "B detail"},
            {"id": "own", "account_key": account_b, "conversation_key": "own-chat"},
            {"id": "own", "account_key": other_key, "question": "Other detail"},
            {"id": "conflicting", "record_owner": account_b, "account_key": account_a,
             "conversation_key": "conflicting-chat"},
            {"id": "unknown", "account_key": account_b, "record_owner": ""},
        ]
        with tempfile.TemporaryDirectory() as root:
            server, names = self._reply_name_fixture(root, rows)
            names.observe(owner, "same", "Fixture A", account="native-a")
            names.observe(owner, "chat:other-chat", "Other A", account="native-a")
            names.observe(owner, "own", "Unbound Fixture")
            names.observe("other-owner", "own", "Other Platform", account="native-b")
            names.observe(owner, "chat:own-chat", "Fixture B", account="native-b")
            import engine as reply_engine
            replies = reply_engine.Store(server.reply_db_path)
            for chat in ("own-chat", "other-chat", "conflicting-chat"):
                replies.record_handoff("chat:" + chat, "Fixture handoff", "", "")

            def page(offset):
                result = server._rpc_reply_records_list({"limit": 1, "offset": offset})
                self.assertEqual(result["total"], 2)
                self.assertCountEqual([r["candidate_name"] for r in result["takeovers"]], [None, "Fixture B"])
                return result["sent_records"][0]

            self.assertEqual(page(0)["candidate_name"], "Fixture B")
            collision = page(1)
            self.assertEqual((collision["id"], collision["question_summary"], collision["candidate_name"]),
                             ("same", "B detail", None))
            with patch.object(server.platform_client, "candidate_name_scope",
                              side_effect=[owner, owner, "other-owner", "other-owner"]):
                with self.assertRaisesRegex(ProtocolError, "records_identity_changed"):
                    page(0)
            server.boss.read_current_native_account_id = lambda: "native-a"
            a_row, = server._rpc_reply_records_list({})["sent_records"]
            self.assertEqual((a_row["candidate_name"], a_row["question_summary"]), ("Fixture A", "A detail"))
            server.platform_client.candidate_name_scope = lambda: "other-owner"
            server.boss.read_current_native_account_id = lambda: "native-b"
            other_row, = server._rpc_reply_records_list({})["sent_records"]
            self.assertEqual((other_row["candidate_name"], other_row["question_summary"]),
                             ("Other Platform", "Other detail"))

    def test_exclusive_name_lock_is_bounded_once_for_page_and_handoffs(self):
        account = chat_archive_keys("owner", "native-b", "")[0]
        rows = [{"id": f"fixture-{i}", "account_key": account, "conversation_key": "fixture-chat"}
                for i in range(200)]
        with tempfile.TemporaryDirectory() as root:
            server, names = self._reply_name_fixture(root, rows)
            names.observe("owner", "chat:fixture-chat", "Fixture Name", account="native-b")
            server._read_reply_takeovers = lambda *args, **kwargs: {
                "handoffs": [{"conversation": "chat:fixture-chat"}],
            }

            def read():
                return server._rpc_reply_records_list({"limit": 200})

            with contextlib.closing(sqlite3.connect(names.path)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                self.assertTrue(all(r["candidate_name"] == "Fixture Name" for r in read()["sent_records"]))
                writer.rollback()
                writer.execute("BEGIN EXCLUSIVE")
                with patch("candidate_names.sqlite3.connect", wraps=sqlite3.connect) as connections:
                    start = time.monotonic()
                    result = read()
                    self.assertLess(time.monotonic() - start, 2)
                    self.assertEqual(connections.call_count, 1)
                self.assertEqual((result["total"], len(result["sent_records"])), (200, 200))
                self.assertTrue(all(r["candidate_name"] is None for r in result["sent_records"]))
                self.assertIsNone(result["takeovers"][0]["candidate_name"])
                with patch.object(server.boss, "read_current_native_account_id", side_effect=["native-b", "native-a"]):
                    with self.assertRaisesRegex(ProtocolError, "records_identity_changed"):
                        read()
            result = read()
            self.assertTrue(all(r["candidate_name"] == "Fixture Name" for r in result["sent_records"]))
            self.assertEqual(result["takeovers"][0]["candidate_name"], "Fixture Name")

    def test_cumulative_reply_rpc_reads_committed_history_during_writer_reservation(self):
        import engine as reply_engine

        with tempfile.TemporaryDirectory() as root:
            server = record_server_fixture()
            server.reply_db_path = Path(root) / "reply.sqlite3"
            server.platform_client = SimpleNamespace(candidate_name_scope=lambda: "owner")
            observe = Mock(return_value="native-a")
            server.boss = SimpleNamespace(read_current_native_account_id=observe)
            server.auto_reply_controller = SimpleNamespace(status=lambda **kwargs: {})
            server._is_combined_reply_active = lambda: False
            account = chat_archive_keys("owner", "native-a", "")[0]
            server._open_reply_preferences = lambda: SimpleNamespace(data={"sent_replies": [
                {"id": "new", "record_owner": account, "candidate_name": "样本甲乙", "sent_at": "2026-12-15 09:30:00"},
                {"id": "old", "record_owner": account, "candidate_name": "样本丙丁", "sent_at": "2026-12-14 09:30:00"},
                {"id": "other", "record_owner": "other", "candidate_name": "其他样本", "sent_at": "2026-12-16 09:30:00"},
            ]})
            reply_engine.Store(server.reply_db_path)
            server._lock = threading.Lock()
            server._connections = set()
            server._desktop_connections = set()
            server._bearer_token = protocol.generate_bearer_token()
            queued = threading.Event()
            release = threading.Event()

            def queue_first(_):
                queued.set()
                if not release.wait(5):
                    raise AssertionError("fixture gate did not open")
                return {"ok": True}

            server._methods = {"reply.records.list": server._rpc_reply_records_list, "fixture.queue": queue_first}
            conn, client = protocol.make_in_memory_pair()
            worker = threading.Thread(target=server.serve_connection, args=(conn,), daemon=True)
            worker.start()
            try:
                def request(method, request_id, **params):
                    client.write_line(protocol.encode_message(protocol.make_request(method, params, request_id)))

                def response(timeout=3):
                    packet = client.read_line(timeout)
                    self.assertIsNotNone(packet, "RPC response deadline elapsed")
                    return protocol.decode_message(packet)

                request("auth.hello", 1, token=server._bearer_token, client="boss-hosting-desktop")
                self.assertTrue(response()["result"]["authenticated"])
                for page, expected in enumerate(("样本甲乙", "样本丙丁")):
                    with contextlib.closing(sqlite3.connect(server.reply_db_path)) as writer:
                        writer.execute("BEGIN IMMEDIATE")
                        if page == 0:
                            request("fixture.queue", 2)
                            self.assertTrue(queued.wait(2))
                        request("reply.records.list", 3 + page, scope="all", limit=1, offset=page)
                        if page == 0:
                            self.assertIsNone(client.read_line(0.03))
                            observe.assert_not_called()
                            release.set()
                            self.assertEqual(response()["id"], 2)
                        result = response()
                        self.assertEqual(result["id"], 3 + page)
                        self.assertEqual(result["result"]["total"], 2)
                        self.assertEqual(result["result"]["sent_records"][0]["candidate_name"], expected)
                self.assertEqual(observe.call_count, 4)

                with contextlib.closing(sqlite3.connect(server.reply_db_path)) as writer:
                    writer.execute("BEGIN EXCLUSIVE")
                    request("reply.records.list", 5, scope="all")
                    error = response(timeout=8)
                    self.assertEqual(error["id"], 5)
                    self.assertEqual(error["error"]["message"], "reply_records_read_failed")
                    self.assertNotIn("result", error)
                request("reply.records.list", 6, scope="all")
                self.assertEqual(response()["result"]["total"], 2)
            finally:
                release.set()
                client.close()
                worker.join(3)
                self.assertFalse(worker.is_alive())

    def test_legacy_handoff_requires_proven_conversation(self):
        import engine as reply_engine

        with tempfile.TemporaryDirectory() as root:
            server = record_server_fixture()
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
            with store.db() as db:
                db.execute("DROP TABLE handoff_owners")
            rows = server._rpc_reply_takeovers_list({})["handoffs"]
            self.assertEqual([row["question"] for row in rows], ["Confirmed fixture"])
            with contextlib.closing(sqlite3.connect(server.reply_db_path)) as db:
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name = 'handoff_owners'").fetchone())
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
            server = record_server_fixture()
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
            server = record_server_fixture()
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
