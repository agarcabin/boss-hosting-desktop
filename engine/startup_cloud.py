"""Bounded, concurrent startup reads. Only non-sensitive timings are serialized."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
import time
import uuid


class CloudBatch(dict):
    """The dict contains only numeric/boolean timing fields for existing reports."""

    def __init__(self, current):
        super().__init__()
        self.network = {}
        self.raw_mappings = None
        self.wordbooks = None
        self.started = time.monotonic()
        self.current = current
        self.cancelled = threading.Event()
        self.transient = False

    def can_apply(self):
        return not self.cancelled.is_set() and self.current() and time.monotonic() < self.started + 8.2

    def remaining(self):
        return max(0., self.started + 8.2 - time.monotonic())

    def is_transient(self, stage, exc):
        # Do not retry session changes, invalid payloads, permissions, or certificate failures.
        net = self.network.get(stage, {})
        if isinstance(exc, TimeoutError):
            return True
        if getattr(exc, "status_code", None) in (502, 503, 504):
            return True
        return getattr(exc, "code", None) == "network_error" and bool(net.get("retryable"))

    def collect(self, catalog, mappings):
        result, failures = {}, []
        for stage, future in (("catalog", catalog), ("mappings", mappings)):
            if future is None:
                continue
            try:
                result[stage] = future.result(timeout=self.remaining())
            except Exception as exc:
                self[stage + "_failed"] = True
                failures.append(self.is_transient(stage, exc))
                if isinstance(exc, TimeoutError):
                    self[stage + "_deadline"] = True
        self.transient = bool(failures) and all(failures)
        self.cancelled.set()
        return result


def start_reads(client, current):
    stamp = client.reply_session_stamp()
    timings = CloudBatch(current)
    online = client.is_authenticated and not client.offline_mode

    def read(kind):
        if not timings.can_apply() or client.reply_session_stamp() != stamp:
            raise RuntimeError("session_changed")
        if kind == "wordbooks":
            return client._selector_get("/wordbooks/effective", startup_timings=timings,
                                        revision=stamp[1], auth_required=True)
        if kind == "catalog":
            return client.get_selector_catalog(active_only=True, include_paused=True, startup_timings=timings)
        return client.get_daily_mappings(startup_timings=timings)

    executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="startup-cloud")
    try:
        if online:
            timings.wordbooks = executor.submit(read, "wordbooks")
        catalog = executor.submit(read, "catalog") if online else None
        mappings = executor.submit(read, "mappings")
        return stamp, catalog, mappings, timings
    finally:
        executor.shutdown(wait=False)


def _network_fields(metrics, *, attempt=False):
    numbers = ("elapsed_ms", "connect_ms", "dns_ms", "tcp_ms", "tunnel_ms", "tls_ms",
               "send_ms", "headers_ms", "read_ms", "tcp_dials", "resolved")
    numbers += ("n", "connect_limit_ms") if attempt else ("attempts",)
    flags = ("reused", "proxy", "sent") if attempt else ("reused", "proxy", "retryable", "recovered")
    data = {}
    for key in numbers:
        value = metrics.get(key)
        if type(value) is int and 0 <= value <= (2 if key in ("n", "attempts") else 2**31 - 1):
            data[key] = value
    number = metrics.get("errno")
    if type(number) is int and -(2**31) <= number < 2**31:
        data["errno"] = number
    for key in flags:
        if type(metrics.get(key)) is bool:
            data[key] = metrics[key]
    for field in ("failed_phase", "first_error", "error"):
        value = metrics.get(field)
        if not isinstance(value, str) or not value:
            continue
        if value in {"connect", "tls", "send", "headers", "read", "dns", "tcp", "tunnel",
                     "proxy_auth", "timeout",
                     "transport", "tls_eof", "connection_lost", "certificate", "pool",
                     "deadline", "prepare", "queue", "session_changed", "invalid_json"}:
            data[field] = value
        elif value.startswith("http_") and len(value) == 8 and value.isascii() and value[5:].isdigit():
            data[field] = value
        else:
            data[field] = "other"
    return data


def network_summary(metrics):
    """Keep the error text, URL, headers and response data out of logs and metrics."""
    if not isinstance(metrics, dict):
        return {}
    data = _network_fields(metrics)
    rid = metrics.get("request_id")
    if isinstance(rid, str) and len(rid) == 24 and all(c in "0123456789abcdef" for c in rid):
        data["request_id"] = rid
    details = metrics.get("attempt_details")
    if isinstance(details, list):
        data["attempt_details"] = [_network_fields(item, attempt=True)
                                   for item in details[:2] if isinstance(item, dict)]
    return data


def save_metrics(directory, name, fields):
    path = directory / name
    temp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(fields, ensure_ascii=True), encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
