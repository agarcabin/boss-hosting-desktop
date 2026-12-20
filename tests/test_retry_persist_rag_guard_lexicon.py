"""Offline unit tests for Wave 1-B reliability closure:
1. Persistent platform retry queue (atomic disk persistence, restart recovery, flush clear,
   backoff, size/count caps, binary image safety, sensitive field stripping, login/self-check/timer triggers).
2. Three-track RAG external channel hard guard (`channel="external"`, `include_internal=False`)
   and source track preservation/logging (`job_core` / `supplemental_qa` / `reference_doc`).
3. Cloud wordbook version-change & personal override detection across sync/effective fetch.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
REPLY_SCRIPTS_DIR = ENGINE_DIR / "combined_reply" / "backend" / "scripts"
for p in (str(ENGINE_DIR), str(ROOT), str(REPLY_SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import cloud as cloud_mod  # noqa: E402
import platform_client as pc  # noqa: E402
import secrets_dpapi  # noqa: E402
import state_paths  # noqa: E402
from hosting_sidecar import server as sidecar_server  # noqa: E402


class _MockCipher(secrets_dpapi.SecretCipher):
    def protect(self, plaintext: bytes) -> bytes:
        return b"MOCK:" + plaintext

    def unprotect(self, ciphertext: bytes) -> bytes:
        if not ciphertext.startswith(b"MOCK:"):
            raise ValueError("bad_mock_ciphertext")
        return ciphertext[5:]


class _FakeBossAdapter:
    def self_check(self, include_screenshot: bool = True) -> dict[str, Any]:
        return {
            "healthy": True,
            "state": "workbench_ready",
            "blocking_issues": [],
            "monitors": [
                {"index": 0, "is_primary": True, "rect": [0, 0, 1920, 1080], "work_rect": [0, 0, 1920, 1040], "width": 1920, "height": 1080},
            ],
            "window": {"hwnd": 1001, "visible": True, "is_on_primary_monitor": True},
        }

    def detect_state(self, ax_timeout_s: float = 0.2) -> dict[str, Any]:
        return {"state": "workbench_ready", "window": {"hwnd": 1001, "visible": True, "is_on_primary_monitor": True}}

    def list_display_monitors(self) -> list[dict[str, Any]]:
        return [{"index": 0, "is_primary": True, "rect": [0, 0, 1920, 1080], "work_rect": [0, 0, 1920, 1040], "width": 1920, "height": 1080}]

    def fetch_published_jobs(self, **kwargs: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "code": "ok",
            "message": "ok",
            "source": "mock",
            "account_label": "示例账号A",
            "jobs": [],
            "total_count": 0,
            "active_count": 0,
            "closed_count": 0,
            "fetched_at": "2026-12-11T08:00:00Z",
        }


class _PlatformServerState:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.fail_status: int | None = None
        self.candidates: list[dict[str, Any]] = []
        self.chats: list[dict[str, Any]] = []
        self.telemetry: list[dict[str, Any]] = []
        self.unanswered: list[dict[str, Any]] = []
        self.performance: list[dict[str, Any]] = []
        self.mappings_batch: list[dict[str, Any]] = []
        self.assets: list[dict[str, Any]] = []
        self.knowledge_requests: list[dict[str, Any]] = []
        self.knowledge_sources: list[dict[str, Any]] = [
            {"id": 1, "track": "job_core", "title": "岗位核心JD", "visibility": "public"},
            {"id": 2, "source_type": "supplemental_qa", "title": "高频补充问答", "visibility": "public"},
            {"id": 3, "kind": "reference_doc", "title": "园区班车说明", "visibility": "public"},
        ]
        self.knowledge_reply: str = "综合月薪 7500-9000 元，包住有餐补，园区有免费班车接送。"
        self.wordbook_version: int = 3
        self.wordbook_version_label: str = "v1.2@示例"
        self.wordbook_has_personal_override: bool = False
        self.wordbook_override_base_version: int = 2


def _start_mock_platform(state: _PlatformServerState) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path.endswith("/api/v1/health"):
                self._send_json(200, {"status": "ok"})
                return
            if path.endswith("/api/v1/wordbooks/501") or path.endswith("/api/v1/wordbooks/effective"):
                with state.lock:
                    pub_v = state.wordbook_version
                    v_label = state.wordbook_version_label
                    has_ov = state.wordbook_has_personal_override
                    ov_base = state.wordbook_override_base_version
                item: dict[str, Any] = {
                    "id": 501,
                    "wordbook_id": 501,
                    "code": "WB-501",
                    "title": "数控车床词库",
                    "company_id": 10,
                    "job_id": 101,
                    "company_name": "示例智造科技有限公司",
                    "job_title": "数控车床操作工",
                    "published_version": pub_v,
                    "version": pub_v,
                    "effective_source": "local_override" if has_ov else "team_published",
                    "has_my_override": has_ov,
                    "override_base_version": ov_base if has_ov else None,
                    "has_newer_team_version": bool(has_ov and pub_v > ov_base),
                    "published_markdown": f"# 数控车床操作工\n\n## 一、列表卡片\n\n### 1. 初筛词库\n数控车床、v{pub_v}\n",
                    "effective_markdown": f"# 数控车床操作工\n\n## 一、列表卡片\n\n### 1. 初筛词库\n数控车床、{'个人草稿' if has_ov else f'v{pub_v}'}\n",
                }
                if v_label:
                    item["version_label"] = v_label
                if has_ov:
                    item["personal_override"] = {
                        "base_version": ov_base,
                        "rendered_markdown": "# 数控车床操作工\n\n## 一、列表卡片\n\n### 1. 初筛词库\n数控车床、五轴草稿\n",
                        "note": "个人调试草稿",
                    }
                if path.endswith("/effective"):
                    self._send_json(200, {"items": [item]})
                else:
                    self._send_json(200, item)
                return
            self._send_json(404, {"detail": "not_found"})

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            if path.endswith("/api/v1/auth/login"):
                body = self._read_json()
                self._send_json(
                    200,
                    {
                        "access_token": "tok_test_session_alpha_99",
                        "user": {
                            "id": 7,
                            "username": body.get("username", "demo_user"),
                            "display_name": "测试招聘专员",
                            "role": "recruiter",
                            "team_id": "t1",
                            "team_name": "交付一组",
                            "is_active": True,
                        },
                        "ai_profile": {"configured": True, "provider": "deepseek", "model": "deepseek-flash"},
                    },
                )
                return

            with state.lock:
                fail_code = state.fail_status
            if fail_code is not None:
                self._send_json(fail_code, {"detail": "temporary_outage"})
                return

            if "/candidates/" in path and path.endswith("/assets"):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b""
                with state.lock:
                    state.assets.append({"path": path, "size": len(raw)})
                self._send_json(200, {"ok": True, "asset_id": len(state.assets)})
                return

            body = self._read_json()
            if path.endswith("/api/v1/knowledge/query"):
                with state.lock:
                    state.knowledge_requests.append(body)
                    sources = list(state.knowledge_sources)
                    reply_text = state.knowledge_reply
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "reply": reply_text,
                        "needs_verification": False,
                        "sources": sources,
                        "scope": body.get("scope", "job"),
                        "identity_id": body.get("identity_id", "hr-sim"),
                        "topic_category": "salary",
                    },
                )
                return

            with state.lock:
                if path.endswith("/api/v1/telemetry/candidates/batch"):
                    state.candidates.extend(body.get("records") or [])
                    self._send_json(200, {"inserted": len(body.get("records") or []), "duplicated": 0, "record_ids": [1]})
                elif path.endswith("/api/v1/chats/ingest"):
                    state.chats.append(body)
                    self._send_json(200, {"inserted": len(body.get("messages") or [])})
                elif path.endswith("/api/v1/telemetry/events/batch"):
                    state.telemetry.extend(body.get("events") or [])
                    self._send_json(200, {"inserted": len(body.get("events") or [])})
                elif path.endswith("/api/v1/unanswered-questions"):
                    state.unanswered.append(body)
                    self._send_json(200, {"id": len(state.unanswered)})
                elif path.endswith("/api/v1/performance/daily/ingest"):
                    state.performance.append(body)
                    self._send_json(200, {"ingested": len(body.get("records") or [])})
                elif path.endswith("/api/v1/mappings/batch"):
                    state.mappings_batch.append(body)
                    self._send_json(200, {"ok": True, "count": len(body.get("items") or []), "items": body.get("items") or []})
                else:
                    self._send_json(404, {"detail": "not_found"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, f"http://127.0.0.1:{port}/platform"


class RetryPersistRagGuardLexiconTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = _PlatformServerState()
        self.srv, self.base_url = _start_mock_platform(self.state)

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()

    # ------------------------------------------------------------------ 1. Persistent Retry Queue

    def test_state_paths_platform_retry_queue_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get(state_paths.STATE_DIR_ENV)
            os.environ[state_paths.STATE_DIR_ENV] = tmp
            try:
                p = state_paths.platform_retry_queue_path()
                self.assertEqual(p, Path(tmp) / "platform_retry_queue.json")
                wb_p = state_paths.wordbook_versions_path()
                self.assertEqual(wb_p, Path(tmp) / "wordbook_versions.json")
            finally:
                if old is None:
                    os.environ.pop(state_paths.STATE_DIR_ENV, None)
                else:
                    os.environ[state_paths.STATE_DIR_ENV] = old

    def test_retry_queue_persists_survives_restart_and_flushes_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            session_file = tmp_dir / "platform_session.dpapi"
            queue_file = tmp_dir / "platform_retry_queue.json"
            cipher = _MockCipher()

            client1 = pc.PlatformClient(
                self.base_url,
                session_path=session_file,
                retry_queue_path=queue_file,
                cipher=cipher,
            )
            client1.login("demo_user", "demo-pass-123")

            # Simulate outage -> enqueue 5 kinds of records
            self.state.fail_status = 503
            self.assertTrue(
                client1.upload_candidates_batch(
                    [{"candidate_uid": "cand-persist-1", "candidate_name": "测试候选人甲", "greet_status": "sent"}]
                )["queued"]
            )
            self.assertTrue(
                client1.ingest_chat(
                    "测试候选人甲",
                    [{"direction": "candidate", "content": "请问几点上班？"}],
                    candidate_uid="cand-persist-1",
                )["queued"]
            )
            self.assertTrue(
                client1.upload_telemetry_events([{"event_type": "greet_sent", "payload": {"score": 88}}])["queued"]
            )
            self.assertTrue(
                client1.ingest_daily_performance(
                    stat_date="2026-12-10",
                    boss_account_label="示例账号A",
                    records=[{
                        "scope_type": "all_jobs", "greeted_by_me": 12, "viewed_by_me": 20,
                        "viewed_me": 14, "candidate_new_greetings": 0, "chatted_by_me": 6,
                        "resumes_received": 0, "exchanged_contact": 0, "interview_accepted": 0,
                    }],
                )["queued"]
            )
            self.assertTrue(
                client1.sync_daily_mappings_batch(
                    [{"boss_published_title": "数控车床操作工", "company_id": 10, "job_id": 101}]
                )["queued"]
            )
            self.assertEqual(client1.pending_queue_size, 5)
            self.assertTrue(queue_file.is_file())

            disk_json = json.loads(queue_file.read_text(encoding="utf-8"))
            self.assertEqual(len(disk_json["items"]), 5)

            # Simulate full desktop restart with brand-new PlatformClient instance
            client2 = pc.PlatformClient(
                self.base_url,
                session_path=session_file,
                retry_queue_path=queue_file,
                cipher=cipher,
            )
            self.assertEqual(client2.pending_queue_size, 5)
            self.assertFalse(client2.is_authenticated)
            unsigned = client2.flush_retry_queue(ignore_backoff=True)
            self.assertEqual(unsigned["deferred"], 5)
            self.assertEqual(unsigned["remaining"], 5)
            self.assertEqual(unsigned["dropped"], 0)
            client2.login("demo_user", use_saved_password=True)

            # First flush after signing in while uploads still return errors -> backoff requeue written to disk
            still_out = client2.flush_retry_queue()
            self.assertEqual(still_out["succeeded"], 0)
            self.assertEqual(still_out["requeued"], 5)
            self.assertEqual(still_out["remaining"], 5)

            # Immediate flush respects backoff (defers all 5)
            self.state.fail_status = None
            deferred_res = client2.flush_retry_queue()
            self.assertEqual(deferred_res["deferred"], 5)
            self.assertEqual(deferred_res["succeeded"], 0)

            # Explicit flush (ignore_backoff=True) replays all 5 and clears disk file
            flushed = client2.flush_retry_queue(ignore_backoff=True)
            self.assertEqual(flushed["succeeded"], 5)
            self.assertEqual(flushed["remaining"], 0)
            self.assertEqual(len(self.state.candidates), 1)
            self.assertEqual(len(self.state.chats), 1)
            self.assertEqual(len(self.state.telemetry), 1)
            self.assertEqual(len(self.state.performance), 1)
            self.assertEqual(len(self.state.mappings_batch), 1)

            after_disk = json.loads(queue_file.read_text(encoding="utf-8"))
            self.assertEqual(after_disk["items"], [])

            # Restart again -> queue stays empty
            client3 = pc.PlatformClient(
                self.base_url,
                session_path=session_file,
                retry_queue_path=queue_file,
                cipher=cipher,
            )
            self.assertEqual(client3.pending_queue_size, 0)

    def test_retry_queue_strips_secrets_caps_size_and_omits_large_binary_images(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            queue_file = Path(tmp) / "platform_retry_queue.json"
            client = pc.PlatformClient(
                self.base_url,
                in_memory=True,
                retry_queue_path=queue_file,
                max_retry_queue=12,
                max_retry_queue_bytes=8192,
                max_asset_persist_bytes=512,
            )
            client.login("demo_user", "demo-pass-123")
            self.state.fail_status = 503

            fake_llm_key = "sk-" + "unittest_secret_value_99887766"
            fake_rag_key = "rag_" + "unittest_secret_value_11223344"
            fake_pem = "-----BEGIN " + "PRIVATE KEY-----\nTESTBODY\n-----END " + "PRIVATE KEY-----"
            large_png = b"\x89PNG\r\n\x1a\n" + (b"X" * 2048)

            # 1) Enqueue payload with sensitive keys/tokens and raw image fields
            client._enqueue_retry(
                "telemetry_events",
                {
                    "events": [
                        {
                            "event_type": "debug_probe",
                            "password": "top-secret-password",
                            "access_token": "tok_should_never_persist",
                            "api_key": fake_llm_key,
                            "authorization": "Bearer super_secret_bearer_token_99",
                            "note": f"Bearer live_token_xyz {fake_llm_key} {fake_rag_key} {fake_pem}",
                            "original_image_bytes": large_png,
                            "highlighted_image_bytes": large_png,
                            "safe_label": "ok",
                        }
                    ]
                },
                f"Authorization: Bearer err_secret_token_88 {fake_llm_key}",
            )

            # 2) Enqueue oversized candidate_asset image (>512 bytes) + small ocr_text asset (<=512 bytes)
            client.upload_candidate_asset(
                "cand-img-big",
                "exchanged_file",
                large_png,
                candidate_name="测试候选人乙",
            )
            client.upload_candidate_asset(
                "cand-ocr-small",
                "ocr_text",
                "5年数控车床经验".encode("utf-8"),
                mime_type="text/plain; charset=utf-8",
                candidate_name="测试候选人乙",
            )

            raw_disk = queue_file.read_text(encoding="utf-8")
            self.assertNotIn("top-secret-password", raw_disk)
            self.assertNotIn("tok_should_never_persist", raw_disk)
            self.assertNotIn("super_secret_bearer_token_99", raw_disk)
            self.assertNotIn("live_token_xyz", raw_disk)
            self.assertNotIn("err_secret_token_88", raw_disk)
            self.assertNotIn(fake_llm_key, raw_disk)
            self.assertNotIn(fake_rag_key, raw_disk)
            self.assertNotIn("TESTBODY", raw_disk)
            self.assertNotIn("original_image_bytes", raw_disk)
            self.assertNotIn("highlighted_image_bytes", raw_disk)
            self.assertIn("binary_omitted", raw_disk)
            self.assertLessEqual(len(raw_disk.encode("utf-8")), 8192)

            # 3) Simulate restart: oversized binary asset drops cleanly, small OCR asset replays!
            reloaded = pc.PlatformClient(
                self.base_url,
                in_memory=True,
                retry_queue_path=queue_file,
                max_retry_queue=12,
                max_retry_queue_bytes=8192,
                max_asset_persist_bytes=512,
            )
            reloaded.login("demo_user", "demo-pass-123")
            self.state.fail_status = None
            flushed = reloaded.flush_retry_queue(ignore_backoff=True)
            self.assertEqual(flushed["succeeded"], 2)  # telemetry + small ocr_text
            self.assertEqual(flushed["dropped"], 1)    # oversized omitted PNG
            self.assertEqual(flushed["remaining"], 0)
            self.assertEqual(len(self.state.assets), 1)

            # 4) Enforce byte-size cap when flooding many items
            self.state.fail_status = 503
            for idx in range(25):
                reloaded.upload_telemetry_events(
                    [{"event_type": f"flood_{idx}", "payload": {"blob": "A" * 800}}]
                )
            capped_bytes = queue_file.read_bytes()
            self.assertLessEqual(len(capped_bytes), 8192)
            self.assertLessEqual(reloaded.pending_queue_size, 12)

    def test_sidecar_auto_flushes_on_login_self_check_and_periodic_timer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            queue_file = tmp_dir / "platform_retry_queue.json"
            session_file = tmp_dir / "platform_session.dpapi"
            cipher = _MockCipher()

            # Pre-populate persisted retry queue while offline
            c0 = pc.PlatformClient(self.base_url, session_path=session_file, retry_queue_path=queue_file, cipher=cipher)
            c0.login("demo_user", "demo-pass-123")
            self.state.fail_status = 503
            c0.upload_telemetry_events([{"event_type": "from_prev_session"}])
            self.assertEqual(c0.pending_queue_size, 1)

            # 1) Login trigger via SidecarServer flushes persisted queue automatically
            self.state.fail_status = None
            c1 = pc.PlatformClient(self.base_url, session_path=session_file, retry_queue_path=queue_file, cipher=cipher)
            self.assertEqual(c1.pending_queue_size, 1)
            srv = sidecar_server.SidecarServer(
                bearer_token="a" * 64,
                boss_adapter=_FakeBossAdapter(),
                platform_client=c1,
                db_path=tmp_dir / "ledger.sqlite3",
                reply_db_path=tmp_dir / "reply.sqlite3",
                retry_flush_interval_seconds=0.05,
            )
            try:
                login_res = srv._rpc_platform_login({"username": "demo_user", "password": "demo-pass-123", "base_url": self.base_url})
                self.assertTrue(login_res["ok"])
                self.assertEqual(login_res["pending_queue_size"], 0)
                self.assertEqual(login_res["retry_queue_flushed"]["succeeded"], 1)

                # 2) Self-check trigger flushes persisted queue automatically
                self.state.fail_status = 503
                c1.upload_telemetry_events([{"event_type": "before_self_check"}])
                self.assertEqual(c1.pending_queue_size, 1)
                self.state.fail_status = None
                sc_res = srv._rpc_system_self_check({"check_updates": False, "sync_performance": False})
                self.assertTrue(sc_res.get("queue_flush_scheduled"))
                if srv._bg_flush_thread is not None:
                    srv._bg_flush_thread.join(timeout=3.0)
                self.assertEqual(c1.pending_queue_size, 0)

                # 3) Periodic background worker flushes queued items automatically
                self.state.fail_status = 503
                c1.upload_telemetry_events([{"event_type": "for_periodic_timer"}])
                self.assertEqual(c1.pending_queue_size, 1)
                self.state.fail_status = None
                srv.start_retry_flush_worker()
                deadline = time.time() + 2.0
                while c1.pending_queue_size > 0 and time.time() < deadline:
                    time.sleep(0.03)
                self.assertEqual(c1.pending_queue_size, 0)
            finally:
                srv.shutdown()

    # ------------------------------------------------------------------ 2. Three-Track External RAG Guard

    def test_query_knowledge_and_cloud_reply_lock_external_channel_and_log_tracks(self) -> None:
        client = pc.PlatformClient(self.base_url, in_memory=True)
        client.login("demo_user", "demo-pass-123")
        client._active_mapping = {"company_id": 10, "job_id": 101, "boss_published_title": "数控车床操作工"}

        # 1) PlatformClient.query_knowledge hard-locks include_internal=False when channel="external"
        direct = client.query_knowledge("请问薪资待遇如何？", channel="external", include_internal=True)
        self.assertEqual(direct["channel"], "external")
        self.assertFalse(direct["include_internal"])
        self.assertEqual(self.state.knowledge_requests[-1]["channel"], "external")
        self.assertIs(self.state.knowledge_requests[-1]["include_internal"], False)
        self.assertEqual(direct["source_tracks"], ["job_core", "supplemental_qa", "reference_doc"])

        # 2) cloud.py explicitly passes channel="external" + include_internal=False and logs tracks
        with tempfile.TemporaryDirectory() as tmp:
            binding = {"hwnd": 1, "pid": 2, "birth": 3, "chat_title": "BOSS"}
            cfg = {
                "reply_style": "自然亲切",
                "reply_identity": "hr-sim",
                "allowed_jobs": ["示例智造科技有限公司"],
                "state_dir": tmp,
                "binding": binding,
                "performance_log_scope": binding,
            }
            cloud = cloud_mod.Cloud(cfg, platform_client=client)
            req = {
                "request_id": "req-rag-guard-1",
                "snapshot": {
                    "conversation_id": "conv-1",
                    "candidate_name": "测试候选人丙",
                    "candidate_uid": "uid-cand-3",
                    "job_id": "示例智造科技有限公司",
                    "job_title": "数控车床操作工",
                    "messages": [{"id": "m1", "role": "candidate", "text": "请问有班车和餐补吗？"}],
                },
            }
            with self.assertLogs("boss_hosting.cloud_reply", level=logging.INFO) as log_cm:
                res = cloud.generate(req)
                cloud.flush_platform_hooks(timeout=3.0)

            self.assertEqual(res["action"], "reply")
            self.assertEqual(res["rag_channel"], "external")
            self.assertIs(res["include_internal"], False)
            self.assertEqual(res["source_tracks"], ["job_core", "supplemental_qa", "reference_doc"])
            last_req = self.state.knowledge_requests[-1]
            self.assertEqual(last_req["channel"], "external")
            self.assertIs(last_req["include_internal"], False)

            joined_logs = "\n".join(log_cm.output)
            self.assertIn("channel=external", joined_logs)
            self.assertIn("include_internal=False", joined_logs)
            self.assertIn("job_core,supplemental_qa,reference_doc", joined_logs)

            # Performance JSONL also contains tracks metadata
            perf_files = list((Path(tmp) / "performance").glob("*.jsonl"))
            self.assertEqual(len(perf_files), 1)
            perf_text = perf_files[0].read_text(encoding="utf-8")
            self.assertIn("platform.knowledge_query", perf_text)
            self.assertIn("reference_doc", perf_text)

            # 3) Defense-in-depth: if server leaks an internal source, auto-reply is blocked to manual!
            self.state.knowledge_sources = [
                {"id": 99, "track": "reference_doc", "title": "内部风评红线备注", "visibility": "internal"},
            ]
            self.state.knowledge_reply = "内部备注说明..."
            res_blocked = cloud.generate(req)
            self.assertEqual(res_blocked["action"], "manual")
            self.assertEqual(res_blocked["blocked_internal_sources"], 1)
            self.assertEqual(res_blocked["sources"], [])

    # ------------------------------------------------------------------ 3. Cloud Wordbook Version Change Detection

    def test_wordbook_version_change_and_personal_override_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ver_file = tmp_dir / "wordbook_versions.json"
            wb_cache = tmp_dir / "cloud_wordbooks"

            c1 = pc.PlatformClient(self.base_url, in_memory=True, wordbook_versions_path=ver_file)
            c1.login("demo_user", "demo-pass-123")

            # Baseline fetch at v3 -> version_changed is False
            wb1 = c1.fetch_effective_wordbook_markdown(job_id=101, wordbook_id=501, cache_dir=wb_cache)
            self.assertEqual(wb1["published_version"], 3)
            self.assertEqual(wb1["version_label"], "v1.2")
            self.assertFalse(wb1["version_changed"])
            self.assertFalse(wb1["has_personal_override"])

            # Team lead upgrades wordbook to v3.2 while user has a personal override based on v2
            self.state.wordbook_version = 4
            self.state.wordbook_version_label = "v4.1"
            self.state.wordbook_has_personal_override = True
            self.state.wordbook_override_base_version = 2

            # New client instance after restart detects upgrade vs persisted version_state
            c2 = pc.PlatformClient(self.base_url, in_memory=True, wordbook_versions_path=ver_file)
            c2.login("demo_user", "demo-pass-123")
            wb2 = c2.fetch_effective_wordbook_markdown(job_id=101, wordbook_id=501, cache_dir=wb_cache)
            self.assertTrue(wb2["version_changed"])
            self.assertEqual(wb2["previous_published_version"], 3)
            self.assertEqual(wb2["previous_version_label"], "v1.2")
            self.assertEqual(wb2["published_version"], 4)
            self.assertEqual(wb2["version_label"], "v4.1")
            self.assertTrue(wb2["has_personal_override"])
            self.assertTrue(wb2["has_newer_team_version"])

            # Subsequent fetch at same v4.1 -> version_changed resets to False
            wb3 = c2.fetch_effective_wordbook_markdown(job_id=101, wordbook_id=501, cache_dir=wb_cache)
            self.assertFalse(wb3["version_changed"])
            self.assertTrue(wb3["has_personal_override"])

            # sync_wordbooks detects bump to v5.0
            self.state.wordbook_version = 5
            self.state.wordbook_version_label = "v5.0"
            synced = c2.sync_wordbooks()
            self.assertTrue(synced["version_changed"])
            self.assertTrue(synced["has_personal_override"])
            self.assertEqual(len(synced["changed_wordbooks"]), 1)
            self.assertEqual(synced["items"][0]["version_label"], "v5.0")
            self.assertTrue(synced["items"][0]["version_changed"])
            self.assertTrue(synced["items"][0]["has_personal_override"])


if __name__ == "__main__":
    unittest.main()
