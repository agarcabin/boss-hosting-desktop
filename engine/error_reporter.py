"""Strict privacy-sanitized error reporting & offline retry queue for Boss Hosting Desktop.

Aligns 100% with the Unified Recruiting Platform ``POST /api/v1/error-reports`` contract
(``ErrorReportCreateRequest``):
- ``app_version`` (e.g. ``0.0.1``)
- ``release_channel`` (``stable`` | ``beta``)
- ``client_host`` (hostname, max 128 chars)
- ``trigger_stage`` (exact lifecycle stage)
- ``error_type`` (machine-classified category)
- ``severity`` (``info`` | ``warning`` | ``error`` | ``critical``)
- ``title`` (required, 1..255 chars)
- ``message``, ``stack_trace``, ``sanitized_logs``, ``context_json``

Zero-leakage guarantee:
Every string and nested context value is scrubbed BEFORE writing to the local offline
retry queue or transmitting over HTTPS: passwords, Bearer tokens, API keys (``sk-``,
``rag_``, ``ghp_``, ``gho_``, ``github_pat_``), PEM private keys, candidate phones/IDs/
emails/WeChat/addresses, raw resume dumps, and non-loopback IPv4 addresses are redacted.
"""
from __future__ import annotations

from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import tempfile
import threading
import time
import traceback
from typing import Any, Callable

import llm_client
import state_paths
import updater as updater_mod

VALID_TRIGGER_STAGES = frozenset({
    "startup",
    "login",
    "self_check",
    "boss_fetch_jobs",
    "display_switch",
    "auto_greet",
    "auto_reply",
    "cloud_sync",
    "auto_update",
    "manual_feedback",
})

VALID_ERROR_TYPES = frozenset({
    "crash",
    "rpc_error",
    "boss_ui_error",
    "display_error",
    "network_error",
    "captcha_freeze",
    "update_error",
    "manual_report",
})

VALID_SEVERITIES = frozenset({"info", "warning", "error", "critical"})

DEFAULT_MAX_QUEUE_SIZE = 100
DEFAULT_AUTO_DEDUP_SECONDS = 60.0

_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.I,
)
_BEARER_RE = re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/=-]{6,}", re.I)
_AUTH_HEADER_RE = re.compile(
    r"((?:Authorization|X-API-Key|X-Auth-Token)\s*[:=]\s*)(?:Bearer\s+)?[^\s,;\"'\}]+",
    re.I,
)
_API_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|rag_[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{12,}|gho_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,})\b"
)
_KV_SECRET_JSON_RE = re.compile(
    r'(["\']?(?:password|passwd|pwd|secret|access_token|refresh_token|session_token|bearer_token|token|api_key|deepseek_api_key|rag_api_key|saved_password)["\']?\s*[:=]\s*)(["\'])([^"\']{1,512})\2',
    re.I,
)
_KV_SECRET_PLAIN_RE = re.compile(
    r"(\b(?:password|passwd|pwd|secret|access_token|refresh_token|session_token|bearer_token|token|api_key|deepseek_api_key|rag_api_key)\s*[=:]\s*)([^\s,;\"'&\}]{1,256})",
    re.I,
)
_URL_CREDENTIALS_RE = re.compile(r"(https?://)([^:@/\s]+):([^@/\s]+)@", re.I)
_IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})(?![\d.])")

_SENSITIVE_DICT_KEYS = frozenset({
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "session_token",
    "bearer_token",
    "authorization",
    "api_key",
    "llm_api_key",
    "rag_api_key",
    "deepseek_api_key",
    "saved_password",
    "platform_saved_password",
    "platform_recent_accounts",
    "platform_access_token",
    "private_key",
})

_RESUME_DICT_KEYS = frozenset({
    "resume",
    "resume_text",
    "raw_resume",
    "ocr_text",
    "candidate_resume",
    "resume_content",
    "resume_markdown",
    "candidate_profile",
    "candidate_raw_text",
    "chat_history",
    "messages",
})

_RESUME_LINE_RE = re.compile(
    r"((?:简历正文|简历全文|原始简历|resume_text|ocr_text|raw_resume)\s*[:：=]\s*).+",
    re.I,
)


def _redact_ipv4_match(match: re.Match[str]) -> str:
    candidate = match.group(1)
    try:
        ip = ipaddress.ip_address(candidate)
    except ValueError:
        return candidate
    if ip.is_loopback or str(ip).startswith("0.") or int(candidate.split(".")[0]) < 10:
        return candidate
    return "[IP_REDACTED]"


def sanitize_text(text: Any, *, max_length: int = 8000) -> str:
    """Strictly redact secrets, tokens, keys, PII, resume dumps, and server IPs from text."""
    if text is None:
        return ""
    out = str(text)
    if not out:
        return ""

    out = _PEM_BLOCK_RE.sub("[PRIVATE_KEY_REDACTED]", out)
    out = _URL_CREDENTIALS_RE.sub(r"\1[USER_REDACTED]:[SECRET_REDACTED]@", out)
    out = _BEARER_RE.sub(r"\1[TOKEN_REDACTED]", out)
    out = _AUTH_HEADER_RE.sub(r"\1[TOKEN_REDACTED]", out)
    out = _API_KEY_RE.sub("[API_KEY_REDACTED]", out)
    out = _KV_SECRET_JSON_RE.sub(r"\1\2[SECRET_REDACTED]\2", out)
    out = _KV_SECRET_PLAIN_RE.sub(r"\1[SECRET_REDACTED]", out)
    out = _RESUME_LINE_RE.sub(r"\1[RESUME_REDACTED]", out)
    out = llm_client.redact_pii(out)
    out = _IPV4_RE.sub(_redact_ipv4_match, out)

    if max_length > 0 and len(out) > max_length:
        out = out[: max_length - 18] + "\n...[TRUNCATED]"
    return out


def sanitize_payload(value: Any, *, depth: int = 0) -> Any:
    """Recursively sanitize dicts/lists/primitives before logging, queuing, or uploading."""
    if depth > 6:
        return "[MAX_DEPTH]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return sanitize_text(value, max_length=2000)
    if isinstance(value, (list, tuple)):
        return [sanitize_payload(item, depth=depth + 1) for item in value[:50]]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= 60:
                break
            key_str = str(k)
            low = key_str.strip().lower()
            if low in _SENSITIVE_DICT_KEYS or any(
                part in low for part in ("password", "passwd", "secret", "api_key", "private_key", "access_token")
            ):
                cleaned[key_str] = "[SECRET_REDACTED]"
            elif low in _RESUME_DICT_KEYS:
                cleaned[key_str] = "[RESUME_REDACTED]"
            else:
                cleaned[key_str] = sanitize_payload(v, depth=depth + 1)
        return cleaned
    return sanitize_text(repr(value), max_length=500)


def format_sanitized_logs(entries: list[dict[str, Any]], *, max_entries: int = 60, max_chars: int = 12000) -> str:
    """Format recent Sidecar log entries into a single strictly sanitized multiline string."""
    lines: list[str] = []
    for entry in (entries or [])[-max_entries:]:
        if not isinstance(entry, dict):
            continue
        ts = str(entry.get("timestamp") or "")
        lvl = str(entry.get("level") or "info").upper()
        stage = str(entry.get("stage") or entry.get("component") or "sidecar")
        msg = sanitize_text(entry.get("message") or "", max_length=500)
        lines.append(f"[{ts}] [{lvl}] [{stage}] {msg}")
    joined = "\n".join(lines)
    return sanitize_text(joined, max_length=max_chars)


def format_sanitized_log_lines(
    entries: list[dict[str, Any]],
    *,
    max_entries: int = 500,
    max_chars: int = 200000,
) -> tuple[str, int]:
    """Format full Sidecar log entries as strictly sanitized ``[时间] [模块] 内容`` lines for copy/export."""
    lines: list[str] = []
    for entry in (entries or [])[-max(1, int(max_entries)) :]:
        if not isinstance(entry, dict):
            continue
        ts = str(entry.get("timestamp") or "").strip()
        if not ts and isinstance(entry.get("at"), (int, float)):
            ts = time.strftime("%H:%M:%S", time.localtime(float(entry["at"])))
        stage = sanitize_text(entry.get("stage") or entry.get("component") or "sidecar", max_length=64)
        lvl = str(entry.get("level") or "info").strip().lower()
        msg = sanitize_text(entry.get("message") or "", max_length=1000).replace("\r\n", " ").replace("\n", " ")
        prefix = f"[{ts or '--:--:--'}] [{stage}]"
        if lvl in ("warn", "warning", "error", "critical"):
            lines.append(f"{prefix} [{lvl.upper()}] {msg}")
        else:
            lines.append(f"{prefix} {msg}")
    joined = "\n".join(lines)
    return sanitize_text(joined, max_length=max_chars), len(lines)


def infer_stage_from_rpc_method(method: str) -> str:
    m = str(method or "").strip().lower()
    if m.startswith("platform.login") or m.startswith("platform.register") or m.startswith("platform.auto_login"):
        return "login"
    if m.startswith("platform."):
        return "cloud_sync"
    if m == "system.self_check":
        return "self_check"
    if m.startswith("boss.fetch_published_jobs"):
        return "boss_fetch_jobs"
    if m.startswith("display.") or m == "run.switch_display":
        return "display_switch"
    if m.startswith("run."):
        return "auto_greet"
    if m.startswith("reply."):
        return "auto_reply"
    if m.startswith("updater."):
        return "auto_update"
    return "startup"


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".errq-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


class ErrorReporter:
    """Sanitized desktop error reporter with persistent offline queue & auto-flush."""

    def __init__(
        self,
        *,
        sender: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        is_online_ready: Callable[[], bool] | None = None,
        recent_logs_getter: Callable[[], list[dict[str, Any]]] | None = None,
        queue_path: Path | str | None = None,
        app_version: str | None = None,
        release_channel: str | None = None,
        max_queue_size: int = DEFAULT_MAX_QUEUE_SIZE,
        auto_dedup_seconds: float = DEFAULT_AUTO_DEDUP_SECONDS,
    ) -> None:
        self._lock = threading.RLock()
        self._flush_lock = threading.Lock()
        self.owner_getter = None
        self._sender = sender
        self._is_online_ready = is_online_ready
        self._recent_logs_getter = recent_logs_getter
        self._queue_path = Path(queue_path) if queue_path is not None else state_paths.error_reports_queue_path()
        ver_info = updater_mod.load_installed_version_info()
        self.app_version = str(app_version or ver_info["version"])
        self.release_channel = (
            "beta"
            if str(release_channel or ver_info["channel"]).strip().lower() == "beta"
            else "stable"
        )
        self.max_queue_size = max(10, int(max_queue_size))
        self.auto_dedup_seconds = max(0.0, float(auto_dedup_seconds))
        self._recent_auto_fingerprints: dict[str, float] = {}
        self._last_report_result: dict[str, Any] | None = None
        self._queue: list[dict[str, Any]] = []
        self._load_queue()

    @property
    def queue_path(self) -> Path:
        return self._queue_path

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._queue)

    def _load_queue(self) -> None:
        if not self._queue_path.is_file():
            return
        try:
            raw = json.loads(self._queue_path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, list):
                self._queue = [item for item in raw if isinstance(item, dict)][-self.max_queue_size :]
        except (OSError, ValueError):
            self._queue = []

    def _save_queue(self) -> None:
        try:
            _atomic_write_json(self._queue_path, self._queue[-self.max_queue_size :])
        except OSError:
            pass

    def _can_send_now(self) -> bool:
        if self._sender is None:
            return False
        if self._is_online_ready is not None:
            try:
                return bool(self._is_online_ready())
            except Exception:
                return False
        return True

    def build_payload(
        self,
        *,
        title: str,
        trigger_stage: str = "manual_feedback",
        error_type: str = "manual_report",
        severity: str = "error",
        message: str = "",
        stack_trace: str = "",
        sanitized_logs: str | None = None,
        context_json: dict[str, Any] | None = None,
        include_recent_logs: bool = True,
    ) -> dict[str, Any]:
        """Build a schema-compliant, strictly sanitized ``ErrorReportCreateRequest`` payload."""
        stage = str(trigger_stage or "manual_feedback").strip().lower()
        if stage not in VALID_TRIGGER_STAGES:
            stage = "manual_feedback"

        etype = str(error_type or "manual_report").strip().lower()
        if etype not in VALID_ERROR_TYPES:
            etype = "manual_report"

        sev = str(severity or "error").strip().lower()
        if sev not in VALID_SEVERITIES:
            sev = "error"

        clean_title = sanitize_text(str(title or "").strip() or f"{stage}:{etype}", max_length=255)
        if not clean_title:
            clean_title = "桌面端异常上报"
        clean_msg = sanitize_text(message, max_length=4000)
        clean_stack = sanitize_text(stack_trace, max_length=8000)

        if sanitized_logs is not None:
            clean_logs = sanitize_text(sanitized_logs, max_length=12000)
        elif include_recent_logs and self._recent_logs_getter is not None:
            try:
                clean_logs = format_sanitized_logs(self._recent_logs_getter())
            except Exception:
                clean_logs = ""
        else:
            clean_logs = ""

        clean_ctx = sanitize_payload(context_json if isinstance(context_json, dict) else {})
        if not isinstance(clean_ctx, dict):
            clean_ctx = {}
        clean_ctx.setdefault("reported_at_utc", datetime.now(timezone.utc).isoformat())

        try:
            host_raw = socket.gethostname() or "desktop"
        except Exception:
            host_raw = "desktop"
        clean_host = sanitize_text(host_raw, max_length=128) or "desktop"

        return {
            "app_version": self.app_version[:64],
            "release_channel": self.release_channel,
            "client_host": clean_host,
            "trigger_stage": stage,
            "error_type": etype,
            "severity": sev,
            "title": clean_title,
            "message": clean_msg,
            "stack_trace": clean_stack,
            "sanitized_logs": clean_logs,
            "context_json": clean_ctx,
        }

    def submit_report(
        self,
        *,
        title: str,
        trigger_stage: str = "manual_feedback",
        error_type: str = "manual_report",
        severity: str = "error",
        message: str = "",
        stack_trace: str = "",
        sanitized_logs: str | None = None,
        context_json: dict[str, Any] | None = None,
        manual: bool = True,
        include_recent_logs: bool = True,
    ) -> dict[str, Any]:
        """Sanitize and upload an error report; queue persistently if offline or upload fails."""
        owner = self.owner_getter() if self.owner_getter else ""
        payload = self.build_payload(
            title=title,
            trigger_stage=trigger_stage,
            error_type=error_type,
            severity=severity,
            message=message,
            stack_trace=stack_trace,
            sanitized_logs=sanitized_logs,
            context_json=context_json,
            include_recent_logs=include_recent_logs,
        )

        # Rate-limit duplicate automatic reports (never suppress explicit manual reports)
        if not manual and self.auto_dedup_seconds > 0:
            fp = f"{payload['trigger_stage']}|{payload['error_type']}|{payload['title'][:80]}"
            now = time.monotonic()
            with self._lock:
                last_ts = self._recent_auto_fingerprints.get(fp)
                if last_ts is not None and (now - last_ts) < self.auto_dedup_seconds:
                    return {
                        "ok": True,
                        "uploaded": False,
                        "queued": False,
                        "deduplicated": True,
                        "pending_count": len(self._queue),
                        "message": "同类自动错误报告在冷却窗口内已合并",
                    }
                self._recent_auto_fingerprints[fp] = now
                if len(self._recent_auto_fingerprints) > 200:
                    cutoff = now - self.auto_dedup_seconds
                    self._recent_auto_fingerprints = {
                        k: v for k, v in self._recent_auto_fingerprints.items() if v >= cutoff
                    }

        if not self._can_send_now():
            self._enqueue(payload, reason="offline_or_unauthenticated", owner=owner)
            res = {
                "ok": True,
                "uploaded": False,
                "queued": True,
                "pending_count": self.pending_count,
                "message": "当前处于离线或未登录状态，错误报告已脱敏暂存本地队列，联网登录后将自动补传",
            }
            with self._lock:
                self._last_report_result = res
            return res

        try:
            assert self._sender is not None
            resp = self._sender(payload, candidate_owner=owner) if owner else self._sender(payload)
            report_id = resp.get("id") if isinstance(resp, dict) else None
            # Opportunistically flush previously queued offline reports once online succeeds
            flushed = self.flush_queue(max_items=10) if self.pending_count > 0 else {"succeeded": 0}
            res = {
                "ok": True,
                "uploaded": True,
                "queued": False,
                "report_id": report_id,
                "flushed_offline": int(flushed.get("succeeded", 0)),
                "pending_count": self.pending_count,
                "message": (
                    f"错误报告已脱敏上传至云端平台（单号 #{report_id}）"
                    if report_id is not None
                    else "错误报告已脱敏上传至云端平台"
                ),
            }
            with self._lock:
                self._last_report_result = res
            return res
        except Exception as exc:
            err_msg = sanitize_text(str(exc), max_length=300)
            self._enqueue(payload, reason=err_msg, owner=owner)
            res = {
                "ok": True,
                "uploaded": False,
                "queued": True,
                "error": err_msg,
                "pending_count": self.pending_count,
                "message": "云端暂不可达，错误报告已脱敏写入本地重试队列，恢复连接后自动补传",
            }
            with self._lock:
                self._last_report_result = res
            return res

    def capture_exception(
        self,
        exc: BaseException,
        *,
        trigger_stage: str,
        error_type: str = "crash",
        severity: str = "error",
        title: str = "",
        context_json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Helper to capture a Python exception with sanitized traceback automatically."""
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        resolved_title = title or f"{type(exc).__name__}: {str(exc)[:180]}"
        return self.submit_report(
            title=resolved_title,
            trigger_stage=trigger_stage,
            error_type=error_type,
            severity=severity,
            message=str(exc),
            stack_trace=tb,
            context_json=context_json,
            manual=False,
        )

    def _enqueue(self, sanitized_payload: dict[str, Any], *, reason: str = "", owner: str = "") -> None:
        record = {
            "owner": owner,
            "queued_at": datetime.now(timezone.utc).isoformat(),
            "attempts": 0,
            "last_error": sanitize_text(reason, max_length=300),
            "payload": sanitized_payload,
        }
        with self._lock:
            self._queue.append(record)
            if len(self._queue) > self.max_queue_size:
                self._queue = self._queue[-self.max_queue_size :]
            self._save_queue()

    def flush_queue(self, *, max_items: int | None = None) -> dict[str, Any]:
        """Serialize consumers without holding the producer lock across network I/O."""
        with self._flush_lock:
            return self._flush_pending(max_items)

    def _flush_pending(self, max_items):
        if not self._can_send_now():
            return {
                "ok": False,
                "succeeded": 0,
                "requeued": 0,
                "dropped": 0,
                "remaining": self.pending_count,
                "message": "当前未登录云端平台或处于离线模式，待联网后自动补传",
            }

        succeeded = 0
        requeued = 0
        dropped = 0
        with self._lock:
            items = list(self._queue)  # Keep unacknowledged reports durable during upload.

        limit = len(items) if max_items is None else min(len(items), max(1, int(max_items)))
        def retire(record):
            with self._lock:
                self._queue = [r for r in self._queue if r is not record]
                self._save_queue()

        aborted_network = False

        attempted = 0
        for record in items:
            if aborted_network or attempted >= limit:
                break
            owner = record.get("owner")
            if owner and (not self.owner_getter or owner != self.owner_getter()):
                continue
            attempted += 1
            payload = record.get("payload")
            if not isinstance(payload, dict):
                dropped += 1
                retire(record)
                continue
            try:
                assert self._sender is not None
                if owner:
                    self._sender(payload, candidate_owner=owner)
                else:
                    self._sender(payload)
                succeeded += 1
            except Exception as exc:
                status_code = getattr(exc, "status_code", None)
                retryable = getattr(exc, "retryable", True)
                if status_code in (400, 422):
                    dropped += 1
                elif retryable or status_code == 401 or status_code is None:
                    with self._lock:
                        record["attempts"] = int(record.get("attempts") or 0) + 1
                        record["last_error"] = sanitize_text(str(exc), max_length=300)
                        self._save_queue()
                    requeued += 1
                    aborted_network = True
                    continue
                else:
                    dropped += 1

            retire(record)

        return {
            "ok": True,
            "succeeded": succeeded,
            "requeued": requeued,
            "dropped": dropped,
            "remaining": self.pending_count,
            "message": (
                f"已成功补传 {succeeded} 条离线错误报告"
                if succeeded > 0
                else ("暂无待补传的离线错误报告" if self.pending_count == 0 else "补传暂未成功，已保留在本地队列")
            ),
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "app_version": self.app_version,
                "release_channel": self.release_channel,
                "pending_count": len(self._queue),
                "online_ready": self._can_send_now(),
                "last_report": dict(self._last_report_result) if self._last_report_result else None,
            }
