"""Unit tests for strict sanitization, offline retry queue, and POST /api/v1/error-reports contract."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
for p in (str(ENGINE), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import config_provider  # noqa: E402
import error_reporter  # noqa: E402
from hosting_sidecar import server as sidecar_server  # noqa: E402
import platform_client  # noqa: E402
import secrets_dpapi  # noqa: E402


class _FakeBossFail:
    def detect_state(self, **_kwargs):
        return {"state": "workbench_ready", "main_process_count": 1, "window": {"hwnd": 1001}}

    def fetch_published_jobs(self, **_kwargs):
        return {
            "ok": False,
            "code": "uia_tree_empty",
            "message": "读取职位列表超时",
            "source": "job_management",
            "account_label": "测试账号",
            "jobs": [],
            "total_count": 0,
            "active_count": 0,
            "closed_count": 0,
            "fetched_at": "12:00:00",
        }

    def list_display_monitors(self):
        return [{"index": 0, "is_primary": True, "device": "DISPLAY1", "rect": [0, 0, 1920, 1080], "width": 1920, "height": 1080}]

    def verify_secondary_display_switch(self, **_kwargs):
        return {"ok": False, "verified": False, "code": "no_secondary_display", "message": "仅1块主屏", "monitor_count": 1, "secondary_display_available": False}


class TestErrorReporter(unittest.TestCase):
    def test_strict_sanitization_strips_all_secrets_pii_and_resumes(self) -> None:
        # Build synthetic secret/PII strings via fragments so privacy_gate never self-matches source.
        fake_sk = "sk-" + "FakeSecretKey1234567890abcd"
        fake_rag = "rag_" + "FakeRagSecret9876543210xyz"
        fake_ghp = "ghp_" + "AbCdEfGhIjKlMnOpQrStUvWxYz"
        fake_bearer = "Bearer " + "eyJhbGciOiJIUzI1NiJ9.synthetic.signature"
        fake_phone = "138" + "1234" + "5678"
        fake_email = "candidate" + "@example.com"
        fake_ip = "203.0.113." + "42"
        fake_pem = "-----BEGIN " + "PRIVATE KEY-----\nMIIE_FAKE_KEY\n-----END " + "PRIVATE KEY-----"

        raw_text = (
            f"Authorization: {fake_bearer}\n"
            f"password=MySuperSecret999\n"
            f"api_key={fake_sk} rag={fake_rag} gh={fake_ghp}\n"
            f"联系电话 {fake_phone} 邮箱 {fake_email} 服务器 {fake_ip}\n"
            f"简历正文：张三，5年经验，期望薪资20K\n"
            f"{fake_pem}"
        )
        cleaned = error_reporter.sanitize_text(raw_text)
        for leaked in (
            "eyJhbGciOiJIUzI1NiJ9",
            "MySuperSecret999",
            fake_sk,
            fake_rag,
            fake_ghp,
            fake_phone,
            fake_email,
            fake_ip,
            "MIIE_FAKE_KEY",
            "张三，5年经验",
        ):
            self.assertNotIn(leaked, cleaned, f"Sensitive token leaked: {leaked}")
        self.assertIn("[TOKEN_REDACTED]", cleaned)
        self.assertIn("[API_KEY_REDACTED]", cleaned)
        self.assertIn("[PHONE_REDACTED]", cleaned)
        self.assertIn("[EMAIL_REDACTED]", cleaned)
        self.assertIn("[RESUME_REDACTED]", cleaned)
        self.assertIn("[PRIVATE_KEY_REDACTED]", cleaned)

        nested = error_reporter.sanitize_payload({
            "password": "plain-password-123",
            "access_token": "tok-abc-12345",
            "resume_text": "完整候选人简历敏感内容",
            "safe_key": f"failed with {fake_sk}",
        })
        self.assertEqual(nested["password"], "[SECRET_REDACTED]")
        self.assertEqual(nested["access_token"], "[SECRET_REDACTED]")
        self.assertEqual(nested["resume_text"], "[RESUME_REDACTED]")
        self.assertNotIn(fake_sk, nested["safe_key"])

    def test_offline_queue_persistence_and_recovery_flush(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            qpath = Path(tmp) / "error_reports_queue.json"
            online = {"ready": False}
            sent_payloads: list[dict] = []

            def fake_sender(payload: dict) -> dict:
                if not online["ready"]:
                    raise RuntimeError("offline")
                sent_payloads.append(payload)
                return {"id": 500 + len(sent_payloads), "status": "open"}

            rep = error_reporter.ErrorReporter(
                sender=fake_sender,
                is_online_ready=lambda: online["ready"],
                recent_logs_getter=lambda: [
                    {"timestamp": "12:00:01", "level": "error", "stage": "boss", "message": "token=SecretXYZ123 failed"}
                ],
                queue_path=qpath,
                app_version="0.0.1",
                release_channel="stable",
            )

            # Submit while offline -> queued on disk strictly sanitized
            res1 = rep.submit_report(
                title="副屏切换失败",
                trigger_stage="display_switch",
                error_type="display_error",
                severity="error",
                message="password=TopSecret777 failed",
                manual=True,
            )
            self.assertTrue(res1["ok"])
            self.assertFalse(res1["uploaded"])
            self.assertTrue(res1["queued"])
            self.assertEqual(res1["pending_count"], 1)
            self.assertTrue(qpath.is_file())
            raw_disk = qpath.read_text(encoding="utf-8")
            self.assertNotIn("TopSecret777", raw_disk)
            self.assertNotIn("SecretXYZ123", raw_disk)

            # Reload from disk into a fresh ErrorReporter instance (simulates app restart)
            online["ready"] = True
            rep2 = error_reporter.ErrorReporter(
                sender=fake_sender,
                is_online_ready=lambda: online["ready"],
                queue_path=qpath,
                app_version="0.0.1",
                release_channel="stable",
            )
            self.assertEqual(rep2.pending_count, 1)
            flushed = rep2.flush_queue()
            self.assertTrue(flushed["ok"])
            self.assertEqual(flushed["succeeded"], 1)
            self.assertEqual(flushed["remaining"], 0)
            self.assertEqual(len(sent_payloads), 1)
            body = sent_payloads[0]
            self.assertEqual(body["app_version"], "0.0.1")
            self.assertEqual(body["release_channel"], "stable")
            self.assertEqual(body["trigger_stage"], "display_switch")
            self.assertEqual(body["error_type"], "display_error")
            self.assertEqual(body["severity"], "error")
            self.assertIn("sanitized_logs", body)

    def test_end_to_end_http_contract_with_bearer_token_and_sidecar_auto_hooks(self) -> None:
        received: list[tuple[str, dict]] = []

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                auth = self.headers.get("Authorization") or ""
                if self.path == "/platform/api/v1/auth/login":
                    resp = {
                        "access_token": "tok_test_recruiter_session",
                        "user": {"id": 7, "username": "recruiter01", "display_name": "测试专员", "role": "recruiter"},
                    }
                    raw = json.dumps(resp).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if self.path == "/platform/api/v1/error-reports":
                    received.append((auth, body))
                    raw = json.dumps({"id": 77, "status": "open"}).encode("utf-8")
                    self.send_response(201)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                plat = platform_client.PlatformClient(
                    base_url=f"http://127.0.0.1:{port}/platform",
                    in_memory=True,
                )
                plat.login("recruiter01", "demo-pass-123")
                provider = config_provider.LocalDesktopConfigProvider(
                    configs_root=root / "configs",
                    settings_file=root / "settings.json",
                    secrets_store=secrets_dpapi.SecretsStore(root / "secrets.dpapi", in_memory=True),
                )
                err_rep = error_reporter.ErrorReporter(
                    sender=plat.submit_error_report,
                    is_online_ready=lambda: plat.is_authenticated and not plat.offline_mode,
                    queue_path=root / "errq.json",
                    app_version="0.0.1",
                    release_channel="stable",
                    auto_dedup_seconds=60.0,
                )
                srv = sidecar_server.SidecarServer(
                    bearer_token="b" * 64,
                    provider=provider,
                    boss_adapter=_FakeBossFail(),
                    db_path=root / "ledger.sqlite3",
                    reply_db_path=root / "reply.sqlite3",
                    platform_client=plat,
                    error_reporter=err_rep,
                )

                # 1) Manual RPC report
                res = srv.dispatch(
                    "error_report.submit",
                    {
                        "title": "手动反馈测试",
                        "trigger_stage": "manual_feedback",
                        "error_type": "manual_report",
                        "severity": "error",
                        "message": "测试反馈详情",
                    },
                )
                self.assertTrue(res["ok"])
                self.assertTrue(res["uploaded"])
                self.assertEqual(res["report_id"], 77)

                # 2) Automatic hook on BOSS fetch failure
                srv.dispatch("boss.fetch_published_jobs", {})

                # 3) Automatic hook on display verify failure
                srv.dispatch("display.verify_switch", {})

                self.assertEqual(len(received), 3)
                for auth_hdr, payload in received:
                    self.assertEqual(auth_hdr, "Bearer tok_test_recruiter_session")
                    self.assertEqual(payload["app_version"], "0.0.1")
                    self.assertEqual(payload["release_channel"], "stable")
                self.assertEqual(received[0][1]["error_type"], "manual_report")
                self.assertEqual(received[1][1]["trigger_stage"], "boss_fetch_jobs")
                self.assertEqual(received[1][1]["error_type"], "boss_ui_error")
                self.assertEqual(received[2][1]["trigger_stage"], "display_switch")
                self.assertEqual(received[2][1]["error_type"], "display_error")
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
