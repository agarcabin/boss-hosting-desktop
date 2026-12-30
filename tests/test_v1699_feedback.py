"""Offline tests for the explicit logs.feedback request and the actual sidecar formatter."""
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import platform_client as pc
from hosting_sidecar import protocol, server


class DesktopFeedback(unittest.TestCase):
    def setUp(self):
        self.s = s = server.SidecarServer.__new__(server.SidecarServer)
        s._lock = threading.RLock()
        s._feedback_guard = threading.Lock()
        s._feedback_retry = None
        self.example_number = "139" + "0" * 8
        s._logs = [{"timestamp": "12:00:00", "component": "demo", "message":
                    "正常 token=very_private_secret " + self.example_number + " 简历正文：机密内容"}]
        s.app_version = "1.6.99"
        self.client = c = pc.PlatformClient.__new__(pc.PlatformClient)
        c._lock = threading.RLock()
        c._base_url = "https://example.invalid"
        c._user = {"id": 1, "role": "recruiter", "username": "demo"}
        c._access_token = "synthetic"
        c._offline_mode = False
        c._reply_session_revision = 1
        self.post = c._request_json = Mock(return_value={
            "ok": True, "queued": True, "delivered": False, "filename": "server.txt"})
        s.platform_client = c
        self.params = {"account": "备注账号", "message": "测试留言", "request_id": str(uuid4())}

    def submit(self, **kw):
        return self.s._rpc_logs_feedback({**self.params, **kw})

    def test_sanitized_txt_is_private_and_deleted(self):
        self.assertIn("logs.feedback", server.ASYNC_RPC_METHODS)
        seen = []
        original = Path.write_bytes
        def observe(path, data):
            seen.append(path)
            return original(path, data)
        with patch.object(Path, "write_bytes", observe):
            result = self.submit()
        self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0].parent.exists())
        self.assertTrue(result["queued"])
        self.assertFalse(result["delivered"])
        self.assertEqual(result["line_count"], 1)
        self.assertNotIn("log_text", result)
        payload = self.post.call_args.kwargs["body"]
        self.assertEqual(self.post.call_args.args, ("POST", "/xiaoba/feedback"))
        self.assertFalse(self.post.call_args.kwargs["renew_on_expiry"])
        self.assertEqual(self.post.call_args.kwargs["expected_revision"], 1)
        self.assertEqual(self.post.call_args.kwargs["operation_person"], self.client.operation_person_stamp())
        self.assertEqual(set(payload), {"account", "message", "request_id", "version", "filename", "log_text"})
        self.assertEqual(payload["message"], "测试留言")
        self.assertEqual(payload["account"], "备注账号")
        self.assertRegex(payload["filename"], r"^boss-feedback-\d{8}-\d{6}\.txt$")
        text = payload["log_text"]
        self.assertIn("v1.6.99", text)
        self.assertIn("正常", text)
        for secret in ("very_private_secret", self.example_number, "机密内容", "测试留言"):
            self.assertNotIn(secret, text)

    def test_current_log_window_limits(self):
        self.s._logs = [{"message": f"log-{n:03d}"} for n in range(600)]
        self.assertEqual(self.submit()["line_count"], 500)
        self.assertNotIn("log-099", self.post.call_args.kwargs["body"]["log_text"])
        self.s._logs = [{"message": f"row-{n:03d} " + "示" * 970} for n in range(501)]
        reply = self.submit(request_id=str(uuid4()))
        text = self.post.call_args.kwargs["body"]["log_text"]
        self.assertLess(len(text.encode("utf-8")), 512 * 1024 + 1)
        self.assertEqual(text.count("row-"), reply["line_count"])
        self.assertIn("row-500", text)
        self.assertNotIn("row-001", text)

    def test_invalid_payload_missing_logs_and_guest_never_send(self):
        for kwargs in ({"message": ""}, {"account": "\n"}, {"request_id": "anything"},
                       {"output_path": "file.txt"}, {"message": "x"*1001}, {"account": "a"*81}):
            with self.assertRaises(protocol.ProtocolError):
                self.submit(**kwargs)
        self.client._user["role"] = "guest"
        with self.assertRaisesRegex(protocol.ProtocolError, "登录"):
            self.submit()
        self.client._user["role"] = "recruiter"
        self.s._logs = []
        with self.assertRaisesRegex(protocol.ProtocolError, "暂无"):
            self.submit()
        self.post.assert_not_called()

    def test_change_of_user_while_queued_or_writing_stops_post(self):
        original = self.client.operation_person_stamp()
        self.client._reply_session_revision += 1
        with self.assertRaisesRegex(protocol.ProtocolError, "登录账号已变化"):
            self.submit(_feedback_person=original)
        read = Path.read_bytes
        def switch(path):
            self.client._user["id"] = 2
            return read(path)
        with patch.object(Path, "read_bytes", switch):
            with self.assertRaisesRegex(protocol.ProtocolError, "登录账号已变化"):
                self.submit()
        self.post.assert_not_called()

    def test_retry_keeps_snapshot_and_id_and_reports_error_without_raw_text(self):
        self.post.side_effect = pc.PlatformClientError("测试留言", status_code=503)
        with self.assertRaises(protocol.ProtocolError) as caught:
            self.submit()
        self.assertNotIn("测试留言", str(caught.exception))
        self.assertEqual(self.post.call_count, 1)
        first = self.post.call_args.kwargs["body"]
        self.s._logs.append({"message": "new message"})
        self.post.side_effect = None
        self.post.return_value = {"ok": True, "delivered": True}
        self.assertTrue(self.submit()["delivered"])
        self.assertEqual(first, self.post.call_args.kwargs["body"])
        self.assertIsNone(self.s._feedback_retry)

    def test_http_errors_are_sanitized_and_no_implicit_resend(self):
        for status, expected in ((401, "登录"), (403, "权限"), (409, "冲突"), (413, "过大"), (429, "频繁")):
            self.post.side_effect = pc.PlatformClientError("private", status_code=status)
            with self.assertRaisesRegex(protocol.ProtocolError, expected) as caught:
                self.submit()
            self.assertNotIn("private", str(caught.exception))
        self.assertEqual(self.post.call_count, 5)

    def test_temp_failure_cleanup_and_no_credentials_in_error(self):
        seen = []
        def failed(path):
            seen.append(path)
            raise PermissionError("private")
        with patch.object(Path, "read_bytes", failed):
            with self.assertRaisesRegex(protocol.ProtocolError, "临时目录") as caught:
                self.submit()
        self.assertNotIn("private", str(caught.exception))
        self.assertFalse(seen[0].parent.exists())
        self.post.assert_not_called()

    def test_no_positive_acknowledgement_is_not_success(self):
        self.post.return_value = {"ok": True, "queued": False, "delivered": False}
        with self.assertRaisesRegex(protocol.ProtocolError, "无法确认"):
            self.submit()
        with self.s._feedback_guard:
            with self.assertRaisesRegex(protocol.ProtocolError, "正在提交"):
                self.submit()
        self.post.assert_called_once()
