"""Deterministic, socket-free startup transport checks using simulated endpoints."""
import json
import socket
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request

from startup_cloud import network_summary
from startup_http import StartupHttp


def _answer(port=443):
    return socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)


class ConnectionDiagnostics(unittest.TestCase):
    def setUp(self):
        self.client = StartupHttp()
        self.addCleanup(self.client.close)
        self.metrics = {}
        self.context = MagicMock()
        self.context.wrap_socket.side_effect = lambda stream, **kw: stream
        self.proxies = self.enterContext(patch("startup_http.request.getproxies", return_value={}))
        self.resolve = self.enterContext(patch("socket.getaddrinfo", return_value=[_answer()]))
        self.socket = self.enterContext(patch("socket.socket"))
        self.send = self.enterContext(patch("http.client.HTTPSConnection.request"))
        self.response = MagicMock(status=200, length=0, will_close=False)
        self.response.__enter__.return_value = self.response
        self.response.read.return_value = b"{}"
        self.enterContext(patch("http.client.HTTPConnection.getresponse", return_value=self.response))

    def call(self, stage="login", first=8., budget=12.):
        req = Request("https://unit.invalid/check", data=b"{}" if stage == "login" else None)
        with self.client.open(req, stage=stage, first=first, budget=budget,
                              context=self.context, metrics=self.metrics) as response:
            return response.read()

    def test_dns_retry_contains_only_safe_fields(self):
        self.resolve.side_effect = [socket.gaierror(socket.EAI_AGAIN, "private diagnostic"), [_answer()]]
        self.assertEqual(self.call(), b"{}")
        first, second = self.metrics["attempt_details"]
        self.assertEqual(first["failed_phase"], "dns")
        self.assertEqual(first["error"], "dns")
        self.assertEqual(first["connect_limit_ms"], 3000)
        self.assertEqual(first["tcp_dials"], 0)
        self.assertFalse(first["sent"])
        self.assertEqual(second["connect_limit_ms"], 8000)
        self.assertEqual(second["resolved"], 1)
        self.assertTrue(second["sent"])
        self.assertTrue(self.metrics["recovered"])
        for name in ("dns_ms", "tcp_ms", "tls_ms", "headers_ms", "read_ms"):
            self.assertIn(name, second)
        self.send.assert_called_once()
        for value in ("unit.invalid", "127.0.0.1", "private diagnostic"):
            self.assertNotIn(value, json.dumps(self.metrics))

    def test_late_dns_resolution_cannot_send_after_connect_cutoff(self):
        entered, release, resolved = threading.Event(), threading.Event(), threading.Event()

        def resolve(*_):
            if not entered.is_set():
                entered.set()
                release.wait(2)
                resolved.set()
            return [_answer()]

        self.resolve.side_effect = resolve
        with patch("startup_http._FIRST_LOGIN_CONNECT_SECONDS", .15):
            try:
                self.call()
            finally:
                release.set()
            self.assertTrue(resolved.wait(1))
        first, second = self.metrics["attempt_details"]
        self.assertEqual(first["failed_phase"], "dns")
        self.assertFalse(first["sent"])
        self.assertTrue(second["sent"])
        self.assertLess(first["elapsed_ms"], 1000)
        self.send.assert_called_once()
        self.socket.assert_called_once()

    def test_first_address_timeout_can_use_an_alternate_without_replay(self):
        self.resolve.return_value = [_answer(), _answer(444)]
        blocked, ready = MagicMock(), MagicMock()
        blocked.connect.side_effect = TimeoutError()
        self.socket.side_effect = [blocked, ready]
        self.call()
        blocked.close.assert_called_once()
        self.assertLessEqual(blocked.settimeout.call_args.args[0], 1.5)
        self.assertEqual(self.metrics["resolved"], 2)
        self.assertEqual(self.metrics["tcp_dials"], 2)
        self.assertEqual(self.metrics["attempts"], 1)
        self.assertFalse(self.metrics["recovered"])
        self.send.assert_called_once()

    def test_tcp_failure_metrics_keep_attempts_separate(self):
        self.socket.return_value.connect.side_effect = [TimeoutError(), TimeoutError()]
        with self.assertRaises(TimeoutError):
            self.call(first=.5, budget=.7)
        self.assertEqual(self.metrics["failed_phase"], "tcp")
        self.assertTrue(self.metrics["retryable"])
        self.assertEqual(self.metrics["tcp_dials"], 2)
        self.assertEqual(len(self.metrics["attempt_details"]), 2)
        self.send.assert_not_called()
        for item in self.metrics["attempt_details"]:
            self.assertLessEqual(item["connect_limit_ms"], 500)
            self.assertEqual(item["failed_phase"], "tcp")
            self.assertFalse(item["sent"])

    def test_slow_response_does_not_trigger_connect_timeout_after_send(self):
        with patch("startup_http._FIRST_LOGIN_CONNECT_SECONDS", .1):
            self.response.read.side_effect = lambda _: (time.sleep(.2), b"{}")[1]
            self.assertEqual(self.call(first=.8, budget=1.), b"{}")
        self.assertEqual(self.metrics["attempts"], 1)
        self.assertTrue(self.metrics["attempt_details"][0]["sent"])
        self.send.assert_called_once()

    def test_known_auth_response_precludes_retry_even_if_body_times_out(self):
        self.response.status = 401
        self.response.read.side_effect = TimeoutError()
        with self.assertRaises((TimeoutError, HTTPError)):
            self.call("catalog")
        self.assertFalse(self.metrics["retryable"])
        self.assertEqual(self.metrics["error"], "http_401")
        self.send.assert_called_once()

    def test_proxy_tunnel_is_timed_separately(self):
        self.proxies.return_value = {"https": "http://proxy.invalid:8080"}
        with patch("startup_http.request.proxy_bypass", return_value=False), \
                patch("http.client.HTTPConnection._tunnel", side_effect=TimeoutError()):
            with self.assertRaises(TimeoutError):
                self.call()
        self.assertEqual(self.metrics["failed_phase"], "tunnel")
        self.assertTrue(self.metrics["proxy"])
        self.assertIn("tunnel_ms", self.metrics)
        self.assertNotIn("proxy.invalid", json.dumps(self.metrics))
        self.send.assert_not_called()

    def test_foreground_budget_still_limits_slow_tcp_attempts(self):
        release = threading.Event()
        self.socket.return_value.connect.side_effect = lambda *_: release.wait(2.)
        started = time.monotonic()
        try:
            with self.assertRaises(TimeoutError):
                self.call(first=.2, budget=.35)
        finally:
            release.set()
        self.assertLess(time.monotonic() - started, 1.2)
        self.assertEqual(self.metrics["attempts"], 2)
        self.assertEqual(self.metrics["failed_phase"], "tcp")
        self.send.assert_not_called()


class TestNetworkSummary(unittest.TestCase):
    def test_summary_preserves_two_safe_attempts_only(self):
        raw = dict(request_id="a" * 24, attempts=2, recovered=True, tcp_ms=16, dns_ms=1,
                   resolved=2, tcp_dials=2, headers={"detail": "private"}, attempt_details=[
                       dict(n=1, sent=False, tcp_ms=10, dns_ms=1, failed_phase="tcp",
                            error="timeout", errno=-3, connect_limit_ms=3000,
                            url="private", request_id="b" * 24, attempt_details=[{"url": "private"}]),
                       dict(n=2, sent=True, tunnel_ms=9, failed_phase="tunnel", error="proxy_auth"),
                       dict(n=3, error="private"),
                   ])
        net = network_summary(raw)
        self.assertEqual(net["request_id"], "a" * 24)
        self.assertEqual(net["tcp_dials"], 2)
        self.assertEqual(net["dns_ms"], 1)
        self.assertNotIn("private", json.dumps(net))
        self.assertEqual(net["attempt_details"], [
            dict(n=1, sent=False, tcp_ms=10, dns_ms=1, failed_phase="tcp",
                 error="timeout", errno=-3, connect_limit_ms=3000),
            dict(n=2, sent=True, tunnel_ms=9, failed_phase="tunnel", error="proxy_auth")])

    def test_summary_ignores_wrong_types_and_unknown_labels(self):
        self.assertEqual(network_summary(None), {})
        raw = dict(attempts=True, request_id=123, proxy=1, failed_phase={}, recovered="yes",
                   elapsed_ms=-1, dns_ms="private", tcp_ms=2**64, attempt_details=[
                       None, {"n": 9, "sent": "private", "error": "private", "errno": True}
                   ])
        self.assertEqual(network_summary(raw), {"attempt_details": [{"error": "other"}]})


if __name__ == "__main__":
    unittest.main()
