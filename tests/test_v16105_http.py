"""Local-only coverage of startup transport deadlines and retry safety."""
import json
import socket
import ssl
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request

from startup_http import StartupHttp


class LocalHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.server.calls.append((self.connection, self.headers["X-Request-ID"]))
        status = self.server.statuses.pop(0)
        body = b'{"ok":true}' if status == 200 else b'{"code":"expired"}'
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.do_GET()

    def log_message(self, *args):
        pass


class TestStartupTransport(unittest.TestCase):
    def setUp(self):
        self.client = StartupHttp()
        self.addCleanup(self.client.close)
        self.proxies = self.enterContext(patch("startup_http.request.getproxies", return_value={}))
        self.metrics = {}

    def call(self, stage="catalog", url="https://unit.invalid/api", first=1., budget=2., context=None):
        self.metrics = {}
        req = Request(url, data=b"{}" if stage == "login" else None)
        with self.client.open(req, stage=stage, first=first, budget=budget, context=context,
                              metrics=self.metrics) as response:
            return response.read(5_000_001)

    def local(self, *statuses):
        server = ThreadingHTTPServer(("127.0.0.1", 0), LocalHandler)
        server.calls, server.statuses = [], list(statuses)
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.client.close)
        return server, "http://127.0.0.1:%d/api" % server.server_port

    def test_http11_reuse_and_origin_isolation(self):
        server, url = self.local(200, 200, 200)
        _, other = self.local(200)
        self.assertEqual(self.call("login", url), b'{"ok":true}')
        self.assertFalse(self.metrics["reused"])
        self.call(url=other)
        self.assertFalse(self.metrics["reused"])
        self.call("mappings", url)
        self.assertIs(server.calls[0][0], server.calls[1][0])
        self.assertTrue(self.metrics["reused"])
        self.assertNotEqual(server.calls[0][1], server.calls[1][1])
        self.client.close()
        self.call("wordbooks", url)
        self.assertFalse(self.metrics["reused"])

    def test_get_gateway_retry_preserves_request_id(self):
        server, url = self.local(503, 200)
        self.call(url=url)
        self.assertEqual([rid for _, rid in server.calls], [self.metrics["request_id"]] * 2)
        self.assertEqual(self.metrics["attempts"], 2)
        self.assertTrue(self.metrics["recovered"])
        self.assertEqual(self.metrics["first_error"], "http_503")
        self.assertEqual(self.metrics["error"], "")

    def test_never_replay_login_after_http_or_business_errors(self):
        server, url = self.local(503, 401, 403, 407, 429)
        for stage, status in [("login", 503), ("catalog", 401), ("catalog", 403),
                              ("wordbooks", 407), ("catalog", 429)]:
            with self.assertRaises(HTTPError) as caught:
                self.call(stage, url)
            self.assertEqual(caught.exception.code, status)
            self.assertEqual(json.loads(caught.exception.read())["code"], "expired")
            self.assertEqual(self.metrics["attempts"], 1)
        self.assertEqual(len(server.calls), 5)

    def test_tls_verification_error_not_replayed_and_no_error_details(self):
        context = MagicMock()
        context.wrap_socket.side_effect = ssl.SSLCertVerificationError("private diagnostic")
        with patch("startup_http.http.HTTPConnection.connect",
                   lambda conn: setattr(conn, "sock", MagicMock())):
            with self.assertRaises(ssl.SSLCertVerificationError):
                self.call("login", context=context)
        self.assertEqual(self.metrics["attempts"], 1)
        self.assertEqual(self.metrics["error"], "certificate")
        self.assertEqual(self.metrics["failed_phase"], "tls")
        self.assertNotIn("private diagnostic", str(self.metrics))
        self.assertNotIn("unit.invalid", str(self.metrics))
        self.assertEqual(context.wrap_socket.call_args.kwargs["server_hostname"], "unit.invalid")

    def test_presend_dns_failure_allows_one_login_retry(self):
        server, url = self.local(200)
        actual = socket.getaddrinfo
        calls = []

        def resolve(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise socket.gaierror(socket.EAI_AGAIN, "temporary")
            return actual(*args, **kwargs)

        with patch("socket.getaddrinfo", side_effect=resolve):
            self.call("login", url)
        self.assertEqual(self.metrics["first_error"], "dns")
        self.assertTrue(self.metrics["recovered"])
        self.assertEqual(len(server.calls), 1)

    def test_abandoned_dns_worker_cannot_send_login_later(self):
        server, url = self.local(200)
        gate, started, completed = threading.Event(), threading.Event(), threading.Event()
        actual = self.client._exchange

        def slow(req, context, attempt):
            if not started.is_set():
                started.set()
                gate.wait(2)
                try:
                    return actual(req, context, attempt)
                finally:
                    completed.set()
            return actual(req, context, attempt)

        with patch.object(self.client, "_exchange", side_effect=slow):
            try:
                self.call("login", url, first=.2, budget=.7)
            finally:
                gate.set()
            self.assertTrue(completed.wait(1))
        self.assertTrue(self.metrics["recovered"])
        self.assertEqual(len(server.calls), 1)

    def test_after_send_timeout_never_replays_login(self):
        server, url = self.local()
        with patch("startup_http.http.HTTPConnection.request", side_effect=TimeoutError()) as send:
            with self.assertRaises(TimeoutError):
                self.call("login", url)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(self.metrics["attempts"], 1)
        self.assertFalse(server.calls)

    def test_unresponsive_transport_respects_total_deadline(self):
        gate = threading.Event()
        with patch.object(self.client, "_exchange", side_effect=lambda *_: gate.wait(3)):
            started = time.monotonic()
            try:
                with self.assertRaises(TimeoutError):
                    self.call(first=.2, budget=.35)
            finally:
                gate.set()
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(self.metrics["attempts"], 2)
        self.assertFalse(self.metrics["recovered"])

    def test_tls_pool_is_bound_to_origin_and_tls_context(self):
        context = MagicMock()
        reply = MagicMock(status=200, length=0, will_close=False)
        reply.__enter__.return_value = reply
        reply.read.return_value = b"{}"
        with patch("startup_http.http.HTTPConnection.connect",
                   lambda conn: setattr(conn, "sock", MagicMock())), \
             patch("startup_http.http.HTTPSConnection.request"), \
             patch("startup_http.http.HTTPSConnection.getresponse", return_value=reply):
            self.call("login", context=context)
            self.assertFalse(self.metrics["reused"])
            self.call("catalog", context=context)
            self.assertTrue(self.metrics["reused"])
            context.wrap_socket.assert_called_once()
            self.call("catalog", context=MagicMock())
            self.assertFalse(self.metrics["reused"])

    def test_proxy_path_preserves_tunnel_and_does_not_replay_login(self):
        self.proxies.return_value = {"https": "http://proxy.invalid"}
        context = MagicMock()
        seen = []

        def attach(conn):
            seen.append((conn.host, conn._tunnel_host, conn._tunnel_port))
            conn.sock = MagicMock()

        with patch("startup_http.request.proxy_bypass", return_value=False), \
             patch("startup_http.http.HTTPConnection.connect", attach), \
             patch("startup_http.http.HTTPSConnection.request", side_effect=TimeoutError()) as send:
            with self.assertRaises(TimeoutError):
                self.call("login", context=context)
        self.assertEqual(send.call_count, 1)
        self.assertTrue(self.metrics["proxy"])
        self.assertFalse(self.metrics["retryable"])
        self.assertEqual(seen, [("proxy.invalid", "unit.invalid", 443)])
        self.assertEqual(context.wrap_socket.call_args.kwargs["server_hostname"], "unit.invalid")

    def test_proxy_authentication_and_certificate_failure_never_retry(self):
        self.proxies.return_value = {"https": "http://proxy.invalid:8080"}
        with patch("startup_http.request.proxy_bypass", return_value=False), \
             patch("startup_http.http.HTTPConnection.connect",
                   side_effect=OSError("Tunnel connection failed: 407 proxy authentication failed")):
            with self.assertRaises(OSError):
                self.call(context=MagicMock())
        self.assertTrue(self.metrics["proxy"])
        self.assertFalse(self.metrics["retryable"])
        self.assertEqual(self.metrics["error"], "proxy_auth")
        self.assertEqual(self.metrics["attempts"], 1)

    def test_double_transient_failure_signals_fallback(self):
        with patch("startup_http.http.HTTPConnection.connect", side_effect=TimeoutError()):
            with self.assertRaises(TimeoutError):
                self.call("catalog", context=MagicMock())
        self.assertEqual(self.metrics["attempts"], 2)
        self.assertTrue(self.metrics["retryable"])
        self.assertFalse(self.metrics["recovered"])


if __name__ == "__main__":
    unittest.main()
