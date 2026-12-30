"""Bounded, origin-isolated HTTP/1.1 transport for login and startup reads."""
from __future__ import annotations

import errno
import http.client as http
import io
import secrets
import socket
import ssl
import threading
import time
from urllib import request
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit


_LIMIT = 5_000_001
_TRANSIENT = {errno.ECONNABORTED, errno.ECONNRESET, errno.ETIMEDOUT, errno.EPIPE,
              errno.ENETUNREACH, errno.EHOSTUNREACH, 10053, 10054, 10060}
_PHASES = ("connect", "dns", "tcp", "tunnel", "tls", "send", "headers", "read")
_FIRST_LOGIN_CONNECT_SECONDS = 3.0


def _failure(exc):
    """Return a safe category, retry hint and numeric code. Never log exception text."""
    if isinstance(exc, HTTPError):
        return "http_" + str(exc.code), exc.code in (502, 503, 504), exc.code
    e = exc.reason if isinstance(exc, URLError) else exc
    number = getattr(e, "winerror", None) or getattr(e, "errno", None) or 0
    if isinstance(e, ssl.SSLCertVerificationError):
        return "certificate", False, number
    if isinstance(e, ssl.SSLEOFError):
        return "tls_eof", True, number
    if isinstance(e, ssl.SSLError):
        return "tls", False, number
    if isinstance(e, socket.gaierror):
        return "dns", number in (socket.EAI_AGAIN, 11002), number
    if isinstance(e, OSError) and str(e).startswith("Tunnel connection failed: 407"):
        return "proxy_auth", False, 407
    if isinstance(e, TimeoutError):
        return "timeout", True, number
    if isinstance(e, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
                      http.IncompleteRead, http.RemoteDisconnected)) or number in _TRANSIENT:
        return "connection_lost", True, number
    return "transport", False, number


class _Attempt:
    """Arbitrate between deadline expiry and permission to send a request."""

    def __init__(self, until, connect_until):
        self.until = until
        self.connect_until = min(until, connect_until)
        self.lock = threading.Lock()
        self.cancelled = self.sent = self.reused = self.proxy = False
        self.tcp_dials = self.resolved = self.status = 0
        self.phase = "queue"
        self.socket = None
        self.start = self.since = time.monotonic()
        self.timings = {}
        self.done = threading.Event()
        self.result = self.error = None

    def enter(self, phase):
        with self.lock:
            now = time.monotonic()
            if self.cancelled or now >= (self.until if self.sent else self.connect_until):
                raise TimeoutError()
            self.timings[self.phase] = round(1000 * (now - self.since))
            self.phase, self.since = phase, now
            if phase == "send":
                # A POST is irrevocably committed *before* HTTPConnection.request.
                self.sent = True
            return (self.until if self.sent else self.connect_until) - now

    def dial(self, address, timeout, source_address):
        """Per-connection hook for http.client. Never patch the process resolver."""
        self.enter("dns")
        answers = socket.getaddrinfo(*address, 0, socket.SOCK_STREAM)
        self.resolved = len(answers)
        if not answers:
            raise socket.gaierror(socket.EAI_NONAME, "no addresses")
        self.enter("tcp")
        for index, (family, kind, protocol, _, target) in enumerate(answers):
            remaining = self.connect_until - time.monotonic()
            if self.cancelled or remaining <= 0:
                raise TimeoutError()
            # Leave at least one alternate endpoint a chance if the first stalls.
            cap = remaining / 2 if index == 0 and len(answers) > 1 else remaining
            stream = None
            try:
                stream = socket.socket(family, kind, protocol)
                stream.settimeout(min(timeout, cap))
                if source_address:
                    stream.bind(source_address)
                self.tcp_dials += 1
                stream.connect(target)
                if self.proxy:
                    stream.settimeout(self.enter("tunnel"))
                return stream
            except OSError:
                if stream is not None:
                    stream.close()
                if index == len(answers) - 1:
                    raise

    def expire(self, *, before_send=False):
        with self.lock:
            if before_send and self.sent:
                return False
            self.cancelled = True
            stream = self.socket
        if stream is not None:
            try:
                stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        return True

    def finish(self):
        with self.lock:
            self.cancelled = True
            times = dict(self.timings)
            times[self.phase] = round(1000 * (time.monotonic() - self.since))
            # Preserve 1.6.105's inclusive connection timing.
            times["connect"] = sum(times.get(k, 0) for k in ("connect", "dns", "tcp", "tunnel"))
            return times


class StartupHttp:
    """Pool up to three idle sockets, leased exclusively for one response at a time."""

    def __init__(self):
        self._lock = threading.Lock()
        self._idle = []
        self._generation = 0
        self._slots = threading.BoundedSemaphore(6)
        self._context = None

    def close(self):
        with self._lock:
            self._generation += 1
            old, self._idle = self._idle, []
        for _, _, conn in old:
            conn.close()

    def _lease(self, key):
        with self._lock:
            for i in range(len(self._idle) - 1, -1, -1):
                origin, at, conn = self._idle[i]
                if time.monotonic() - at > 20:
                    self._idle.pop(i)
                    conn.close()
                elif origin == key:
                    self._idle.pop(i)
                    return self._generation, conn
            return self._generation, None

    def _release(self, key, generation, conn):
        with self._lock:
            if self._generation == generation and len(self._idle) < 3:
                self._idle.append((key, time.monotonic(), conn))
                return
        conn.close()

    def _exchange(self, req, context, attempt):
        url = urlsplit(req.full_url)
        host = url.hostname
        if not host or url.scheme not in ("http", "https") or url.username is not None:
            raise ValueError("invalid startup endpoint")
        tls = url.scheme == "https"
        port = url.port or (443 if tls else 80)
        # Let urllib apply system bypass rules and proxy credentials to the
        # attempt-local request. Keep proxy auth out of the TLS tunnel.
        proxy = request.getproxies().get(url.scheme)
        if proxy:
            if not tls and "://" in proxy and urlsplit(proxy).scheme != "http":
                raise URLError("unsupported proxy protocol")
            request.ProxyHandler({}).proxy_open(req, proxy, url.scheme)
        attempt.proxy = bool(req.has_proxy() or req._tunnel_host)
        proxy_auth = req.get_header("Proxy-authorization")
        headers = dict(req.header_items())
        if tls or not attempt.proxy:
            headers.pop("Proxy-authorization", None)
        endpoint = (req.host, None) if attempt.proxy else (host, port)
        key = (url.scheme, host, port, context, endpoint, bool(proxy_auth))
        generation, conn = self._lease(key)
        attempt.reused = conn is not None
        try:
            if conn is None:
                timeout = attempt.enter("connect")
                if tls:
                    if context is None:
                        if self._context is None:
                            ctx = ssl.create_default_context()
                            ctx.set_alpn_protocols(["http/1.1"])
                            self._context = ctx
                        context = self._context
                    conn = http.HTTPSConnection(*endpoint, timeout=timeout, context=context)
                    if attempt.proxy:
                        tunnel = {"Proxy-Authorization": proxy_auth} if proxy_auth else {}
                        conn.set_tunnel(host, port, headers=tunnel)
                else:
                    conn = http.HTTPConnection(*endpoint, timeout=timeout)
                # Separate DNS/TCP and TLS. Use verified SNI and HTTP/1.1, and
                # never let request() implicitly reconnect an expired lease.
                conn.auto_open = False
                conn._create_connection = attempt.dial
                try:
                    http.HTTPConnection.connect(conn)
                finally:
                    # An idle socket must not retain the attempt's body or exception.
                    conn._create_connection = socket.create_connection
                if tls:
                    conn.sock.settimeout(attempt.enter("tls"))
                    conn.sock = context.wrap_socket(conn.sock, server_hostname=host)
            with attempt.lock:
                attempt.socket = conn.sock
            conn.sock.settimeout(attempt.enter("send"))
            conn.request(req.get_method(), req.selector, body=req.data, headers=headers)
            conn.sock.settimeout(attempt.enter("headers"))
            with conn.getresponse() as response:
                attempt.status = response.status
                remaining = attempt.enter("read")
                if conn.sock is not None:
                    conn.sock.settimeout(remaining)
                if not 200 <= response.status < 300:
                    raise HTTPError(req.full_url, response.status, "platform HTTP error",
                                    response.headers, io.BytesIO(response.read(4096)))
                payload = response.read(_LIMIT)
                if len(payload) < _LIMIT and response.length:
                    raise http.IncompleteRead(payload, response.length)
                keep = not response.will_close and response.isclosed() and len(payload) < _LIMIT
            with attempt.lock:
                attempt.socket = None
                if keep and not proxy_auth and conn.sock is not None and not attempt.cancelled:
                    self._release(key, generation, conn)
                    conn = None
            return payload
        finally:
            if conn is not None:
                conn.close()

    def _bounded(self, req, context, attempt):
        # getaddrinfo and slow, trickling HTTP replies can outlive socket.timeout.
        # Bound caller latency and the number of outstanding workers. Workers hold
        # no platform state and must pass enter("send") even after a slow resolve.
        if not self._slots.acquire(timeout=max(0, attempt.connect_until - time.monotonic())):
            raise TimeoutError()

        def run():
            try:
                attempt.result = self._exchange(req, context, attempt)
            except Exception as exc:
                attempt.error = exc
            finally:
                attempt.done.set()
                self._slots.release()

        try:
            threading.Thread(target=run, name="startup-http", daemon=True).start()
        except RuntimeError:
            self._slots.release()
            raise
        if not attempt.done.wait(max(0, attempt.connect_until - time.monotonic())):
            # A slow DNS lookup must not consume the entire first request budget.
            # Once send has started, leave the normal response deadline intact.
            if attempt.expire(before_send=True):
                raise TimeoutError()
            if not attempt.done.wait(max(0, attempt.until - time.monotonic())):
                attempt.expire()
                raise TimeoutError()
        if attempt.error is not None:
            raise attempt.error
        return attempt.result

    def open(self, req, *, stage, first, budget, context, metrics):
        method = req.get_method()
        if (stage, method) not in {("login", "POST"), ("catalog", "GET"),
                                   ("mappings", "GET"), ("wordbooks", "GET")}:
            raise ValueError("unsupported startup operation")
        start = time.monotonic()
        end = start + budget
        rid = secrets.token_hex(12)
        metrics.update(stage=stage, request_id=rid, attempts=0, recovered=False,
                       error="", first_error="", failed_phase="", reused=False,
                       proxy=False, retryable=False, attempt_details=[], tcp_dials=0, resolved=0)
        try:
            for n in (1, 2):
                # Keep proxy mutations, auth changes and late workers attempt-local.
                outgoing = request.Request(req.full_url, data=req.data, method=method,
                                           headers=dict(req.header_items()))
                outgoing.add_unredirected_header("X-Request-ID", rid)
                metrics["attempts"] = n
                now = time.monotonic()
                until = min(end, now + first)
                connect_until = now + _FIRST_LOGIN_CONNECT_SECONDS if stage == "login" and n == 1 else until
                attempt = _Attempt(until, connect_until)
                code, err_no = "", 0
                try:
                    data = self._bounded(outgoing, context, attempt)
                except (OSError, http.HTTPException, ValueError, RuntimeError) as exc:
                    code, transient, err_no = _failure(exc)
                    # No replay if an auth/business rejection's response body stalled.
                    if 400 <= attempt.status < 500:
                        code, transient, err_no = "http_" + str(attempt.status), False, attempt.status
                    metrics.update(error=code, failed_phase=attempt.phase, errno=err_no,
                                   retryable=transient and (method == "GET" or not attempt.sent))
                    if n == 1:
                        metrics["first_error"] = code
                    if n == 2 or not metrics["retryable"] or end - time.monotonic() <= 0.1:
                        if not isinstance(exc, OSError):
                            raise URLError(exc) from None
                        raise
                else:
                    metrics.update(error="", recovered=n > 1, retryable=False)
                    return io.BytesIO(data)
                finally:
                    timings = attempt.finish()
                    detail = dict(n=n, sent=attempt.sent, reused=attempt.reused, proxy=attempt.proxy,
                                  failed_phase=attempt.phase if code else "", error=code,
                                  errno=err_no, tcp_dials=attempt.tcp_dials, resolved=attempt.resolved,
                                  connect_limit_ms=max(0, round((attempt.connect_until - now) * 1000)),
                                  elapsed_ms=round((time.monotonic() - now) * 1000))
                    for phase, ms in timings.items():
                        if phase in _PHASES:
                            key = phase + "_ms"
                            detail[key] = ms
                            metrics[key] = metrics.get(key, 0) + ms
                    metrics["attempt_details"].append(detail)
                    metrics["tcp_dials"] += attempt.tcp_dials
                    metrics["resolved"] += attempt.resolved
                    metrics["reused"] |= attempt.reused
                    metrics["proxy"] |= attempt.proxy
                time.sleep(0.05)
        finally:
            metrics["elapsed_ms"] = round((time.monotonic() - start) * 1000)
