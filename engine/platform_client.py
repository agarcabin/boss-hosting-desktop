"""Stdlib-only Unified Recruiting Platform client with Windows DPAPI session storage.

Connects Boss Hosting Desktop to the Unified Recruiting Platform backend without adding
any third-party runtime dependencies so portable Python builds work out of the box:

- Auth & Whitelist: ``POST /api/v1/auth/login``, ``POST /api/v1/auth/register``,
  ``POST /api/v1/auth/logout``, ``GET /api/v1/auth/me``,
  ``GET /api/v1/auth/runtime-ai-config``.
- Unified AI Thinking Gateway: ``POST /api/v1/ai/think``.
- Selector & Daily Mappings: ``GET /api/v1/selector/catalog``,
  ``POST /api/v1/mappings/daily``, ``GET /api/v1/wordbooks/effective`` (with
  fallback to ``GET /api/v1/wordbooks``).
- Telemetry, Candidate Registry, In-Memory Assets, Chats & Unanswered Questions:
  ``POST /api/v1/telemetry/sessions``, ``POST /api/v1/telemetry/events/batch``,
  ``POST /api/v1/candidates/batch``, ``POST /api/v1/candidates/{uid}/assets``,
  ``POST /api/v1/chats/ingest``, ``POST /api/v1/unanswered-questions``.

All session tokens and platform metadata are encrypted at rest via Windows DPAPI
(``engine/secrets_dpapi.py``) and never written in plaintext.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from contextlib import closing
from itertools import groupby
import base64
import hashlib
import json
import logging
import os
from pathlib import Path
import queue
import re
import secrets
import socket
import sqlite3
import ssl
import tempfile
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request
import uuid

import secrets_dpapi
from chat_archive import ChatArchive, archive_id
from candidate_names import CandidateNames
import state_paths
from reply_fallback_cache import FallbackCache
from resume_image import encode_review_image
from resume_parser import REVIEW_CONFIDENCE

PLATFORM_ROLES = frozenset({
    "super_admin",
    "admin",
    "recruiting_lead",
    "recruiter",
    "sales_bd",
    "guest",
})

GUEST_BLOCKED_MESSAGE = (
    "当前为游客身份（仅可浏览），请联系管理员在平台升级为正式角色后点击刷新权限"
)

VALID_ASSET_KINDS = frozenset({
    "ocr_text",
    "exchanged_file",
})
_CANDIDATES_BATCH_PATH = "/telemetry/candidates/batch"
_PERFORMANCE_COUNTS = (
    "viewed_by_me", "viewed_me", "greeted_by_me", "candidate_new_greetings",
    "chatted_by_me", "resumes_received", "exchanged_contact", "interview_accepted",
)
_BOSS_MONTHLY_METRICS = (
    "viewed_by_me", "viewed_me", "chatted_by_me", "greeted_by_me",
    "candidate_new_greetings", "resumes_received", "exchanged_phone", "exchanged_wechat",
)
_DISK_IMAGE_PAUSED = "disk_low_watermark_image_paused"
_TELEMETRY_VALIDATION_STATUSES = (400, 422)
_MAX_TELEMETRY_DURATION_SECONDS = 86400

VALID_STAGE_NAMES = frozenset({
    "list_screen",
    "open_resume",
    "capture_ocr",
    "rule_score",
    "ai_review",
    "min_view_wait",
    "greet_click_verify",
})

DEFAULT_PLATFORM_BASE_URL = "https://new.jiebo.vip/platform"
_LEGACY_DEFAULT_PLATFORM_URLS = frozenset({
    "http://127.0.0.1:8095",
    "http://localhost:8095",
})

DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_AI_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_RETRY_QUEUE = 200
DEFAULT_MAX_RETRY_QUEUE_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_ASSET_PERSIST_BYTES = 64 * 1024
DEFAULT_MAX_RETRY_ATTEMPTS = 20

VALID_KNOWLEDGE_TRACKS = frozenset({
    "job_core",
    "supplemental_qa",
    "reference_doc",
})

_RETRY_SENSITIVE_KEYS = frozenset({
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
    "x-api-key",
    "x-auth-token",
})

_RETRY_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "api_key",
    "private_key",
    "access_token",
    "refresh_token",
    "session_token",
    "bearer_token",
)

_RETRY_BINARY_IMAGE_KEYS = frozenset({
    "original_image_bytes",
    "highlighted_image_bytes",
})

_RETRY_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.I,
)
_RETRY_BEARER_RE = re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/=-]{6,}", re.I)
_RETRY_API_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|rag_[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{12,}|gho_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,})\b"
)
_RETRY_URL_CRED_RE = re.compile(r"(https?://)([^:@/\s]+):([^@/\s]+)@", re.I)

_SCENE_TO_TASK_TYPE: dict[str, str] = {
    "greet_review": "greet_review",
    "overall_review": "greet_review",
    "misjudgment_review": "greet_review",
    "summary": "greet_review",
    "resume_score": "resume_score",
    "assessment": "resume_score",
    "auto_reply": "auto_reply",
    "reply": "auto_reply",
    "followups": "auto_reply",
    "wordbook_expand": "wordbook_expand",
    "wordbook": "wordbook_expand",
}

_SESSION_DPAPI_FIELDS = (
    "platform_base_url",
    "platform_base_url_custom",
    "platform_access_token",
    "platform_user_json",
    "platform_ai_profile_json",
    "platform_rag_profile_json",
    "platform_rag_runtime_json",
    "platform_active_mapping_json",
    "platform_daily_mappings_json",
    "platform_offline_mode",
    "platform_saved_username",
    "platform_saved_password",
    "platform_recent_accounts",
    "platform_remember_password",
    "platform_auto_login",
    "platform_auto_launch_boss",
)


def _parse_dpapi_bool(raw: Any, default: bool = True) -> bool:
    text = str(raw if raw is not None else "").strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


def _china_today_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def _closed_monthly_date(value, today):
    if isinstance(value, str) and len(value) == 10 and value < today:
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        except ValueError:
            pass
    raise ValueError("invalid_monthly_date")


def _monthly_fields(raw, *, account=False):
    # Do not truncate identifiers. A prefix collision would query a different scope.
    keys = ("boss_account_label", "boss_account_id") if account else ("boss_job_title", "boss_job_id")
    if not isinstance(raw, dict) or any(k not in keys for k in raw):
        raise ValueError("invalid_monthly_identity")
    out = {}
    for key in keys:
        value = raw.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or len(value.strip()) > (128 if key == "boss_account_label" else 180):
            raise ValueError("invalid_monthly_identity")
        if value.strip():
            out[key] = value.strip()
    if account and "boss_account_label" not in out:
        raise ValueError("missing_monthly_account")
    return out


def boss_native_job_id(row):
    """Never substitute the cloud job ID for a BOSS listing ID."""
    key = str(row.get("boss_job_key") or row.get("key") or "")
    return str(row.get("boss_job_id") or (key[8:] if key.startswith("boss-id:") else "")).strip()


def listing_key(row):
    """Stable local identity. Old cloud-only records may only have a title."""
    native = boss_native_job_id(row)
    if native:
        return "boss-id:" + native
    return str(row.get("boss_job_key") or row.get("key") or
               "title:" + str(row.get("boss_published_title") or row.get("title") or "").strip())


@dataclass(frozen=True)
class ReplyBinding:
    """One approved card for one hosting run. Never persisted or expanded by sync."""
    session: tuple[str, int]
    account: str
    slot: str
    key: str
    title: str
    company_id: int | None
    job_id: int
    followup: bool = False


def reply_switch(row, *, followup=False):
    enabled = row.get("auto_reply", row.get("reply_enabled", False))
    return row.get("auto_followup", enabled) is True if followup else bool(enabled)


def platform_job_label(user):
    if isinstance(user, dict):
        for key in ("display_name", "employee_name", "full_name", "username"):
            val = str(user.get(key) or "").strip()
            if val:
                return val[:64]
        uid = user.get("id")
        if isinstance(uid, int) and not isinstance(uid, bool):
            return f"platform:{uid}"
        if isinstance(uid, str) and uid.strip():
            return f"platform:{uid.strip()}"[:64]
    return "当前BOSS账号"


def mapping_account_matches(left, right):
    a, b = (str(r.get("boss_account_id") or "").strip() for r in (left, right))
    if a and b:
        return a == b
    # The cache is already partitioned by _bind_mapping_owner. Display
    # labels are optional and can change within one platform login.
    return True


def gate_job_actions(row):
    # Older saved rows may not carry readiness until the first catalog arrives.
    # Treat explicit negatives independently, never infer selection from availability.
    if row.get("wordbook_ready") is False:
        row.update(auto_greet=False, greet_target=0)
    if row.get("rag_ready") is False:
        row.update(auto_reply=False, reply_enabled=False, auto_followup=False)
    return row


class PlatformClientError(RuntimeError):
    """Structured error raised on platform HTTP or network failures."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str = "platform_error",
        detail: Any = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.retryable = retryable

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "status_code": self.status_code,
            "message": str(self),
            "retryable": self.retryable,
        }


_SAFE_ERROR_DETAIL_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,80}$")


def sanitize_platform_error_detail(exc: Exception) -> str:
    """Return a short, PII-free, credential-free diagnostic error token."""
    if isinstance(exc, PlatformClientError):
        detail = exc.detail
        if isinstance(detail, str):
            clean = detail.strip()
            if clean and _SAFE_ERROR_DETAIL_RE.fullmatch(clean):
                return clean
        elif isinstance(detail, dict):
            nested_code = str(detail.get("code") or detail.get("error") or "").strip()
            if nested_code and _SAFE_ERROR_DETAIL_RE.fullmatch(nested_code):
                return nested_code
        elif isinstance(detail, list) and detail:
            parts: list[str] = []
            for item in detail[:3]:
                if not isinstance(item, dict):
                    continue
                loc = ".".join(str(seg) for seg in (item.get("loc") or ()) if str(seg))[:36]
                err_type = str(item.get("type") or "").strip()[:24]
                seg = f"{loc}:{err_type}" if loc and err_type else (loc or err_type)
                if seg and _SAFE_ERROR_DETAIL_RE.fullmatch(seg):
                    parts.append(seg)
            if parts:
                return ",".join(parts)[:80]
        code = str(exc.code or "").strip()
        if code and _SAFE_ERROR_DETAIL_RE.fullmatch(code):
            return code
        if type(exc.status_code) is int and 100 <= exc.status_code <= 599:
            return f"http_{exc.status_code}"
        return "request_failed"
    if isinstance(exc, sqlite3.Error):
        return "sqlite_error"
    if isinstance(exc, OSError):
        return "io_error"
    name = type(exc).__name__
    return name if _SAFE_ERROR_DETAIL_RE.fullmatch(name) else "unexpected_error"


def format_platform_error_diag(exc: Exception) -> str:
    """Format a strictly sanitized ``status=<code|none> detail=<token>`` diagnostic string."""
    detail = sanitize_platform_error_detail(exc)
    if isinstance(exc, PlatformClientError):
        status = exc.status_code if (type(exc.status_code) is int and 100 <= exc.status_code <= 599) else None
        status_str = str(status) if status is not None else "none"
        return f"status={status_str} detail={detail}"
    return f"status=none detail={detail}"


def telemetry_error_summary(exc: Exception) -> str:
    # Server messages, details and even error codes can echo the request.
    status = exc.status_code if isinstance(exc, PlatformClientError) else None
    if type(status) is int and 100 <= status <= 599:
        return f"status_code={status} error_code=http_{status}"
    if isinstance(exc, PlatformClientError):
        code = exc.code if exc.code in ("telemetry_session_id_missing", "network_error") else "platform_error"
    elif isinstance(exc, sqlite3.Error):
        code = "sqlite_error"
    elif isinstance(exc, OSError):
        code = "io_error"
    else:
        code = "unexpected_error"
    return f"error_code={code}"


def normalize_base_url(raw_url: str) -> str:
    """Validate and normalize a platform base URL (supports subpaths like ``/platform``)."""
    text = str(raw_url or "").strip()
    if not text:
        raise ValueError("platform_base_url_required")
    parsed = urllib.parse.urlparse(text)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("invalid_platform_base_url")
    clean_path = (parsed.path or "").rstrip("/")
    if clean_path.lower().endswith("/api/v1"):
        clean_path = clean_path[:-7].rstrip("/")
    netloc = parsed.hostname
    if ":" in netloc and not netloc.startswith("["):
        netloc = f"[{netloc}]"
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"
    return f"{parsed.scheme}://{netloc}{clean_path}"


def is_legacy_default_base_url(raw_url: str) -> bool:
    """Return True if ``raw_url`` points to the retired localhost:8095 default."""
    text = str(raw_url or "").strip()
    if not text:
        return False
    try:
        normalized = normalize_base_url(text).lower()
    except ValueError:
        return False
    return normalized in _LEGACY_DEFAULT_PLATFORM_URLS


def map_scene_to_task_type(scene: str) -> str:
    norm = str(scene or "greet_review").strip().lower()
    return _SCENE_TO_TASK_TYPE.get(norm, "greet_review")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_json_loads(raw: str, default: Any = None) -> Any:
    text = str(raw or "").strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


_DEPRECATED_DEEPSEEK_MODEL_ALIASES: dict[str, str] = {
    "deepseek-chat": "deepseek-flash",
    "deepseek-reasoner": "deepseek-v4-pro",
}


def _normalize_platform_model_name(raw_model: Any, *, default: str = "deepseek-flash") -> str:
    text = str(raw_model or "").strip()
    if not text:
        return default
    return _DEPRECATED_DEEPSEEK_MODEL_ALIASES.get(text.lower(), text)


def _normalize_ai_profile(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    key_masked = str(raw.get("key_masked") or raw.get("masked_key") or "").strip()
    return {
        "configured": bool(raw.get("configured", False)),
        "provider": str(raw.get("provider") or "deepseek"),
        "model": _normalize_platform_model_name(raw.get("model")),
        "base_url": str(raw.get("base_url") or ""),
        "key_masked": key_masked,
        "masked_key": key_masked,
        "source": str(raw.get("source") or "none"),
    }


def _extract_raw_rag_payload(resp: Any) -> dict[str, Any] | None:
    if not isinstance(resp, dict):
        return None
    user_obj = resp.get("user") if isinstance(resp.get("user"), dict) else {}
    for candidate in (
        resp.get("rag_profile"),
        resp.get("rag_config"),
        resp.get("cloud_rag"),
        resp.get("knowledge_base"),
        user_obj.get("rag_profile"),
        user_obj.get("rag_config"),
        user_obj.get("cloud_rag"),
    ):
        if isinstance(candidate, dict):
            return candidate
    return None


def _normalize_rag_profile(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    raw_url = str(
        raw.get("base_url") or raw.get("rag_base_url") or raw.get("cloud_url") or ""
    ).strip()
    raw_user = str(
        raw.get("username") or raw.get("rag_username") or raw.get("cloud_username") or ""
    ).strip()
    raw_key = str(
        raw.get("api_key") or raw.get("rag_api_key") or raw.get("token") or ""
    ).strip()
    base_url_masked = (
        str(raw.get("base_url_masked") or "").strip()
        or (secrets_dpapi.mask_url(raw_url) if raw_url else "")
    )
    username_masked = (
        str(raw.get("username_masked") or "").strip()
        or (secrets_dpapi.mask_secret(raw_user) if raw_user else "")
    )
    key_masked = (
        str(raw.get("key_masked") or raw.get("masked_key") or "").strip()
        or (secrets_dpapi.mask_secret(raw_key) if raw_key else "")
    )
    managed = bool(raw.get("managed_by_platform", True))
    if "configured" in raw:
        configured = bool(raw.get("configured"))
    else:
        configured = bool(raw_url or raw_key or base_url_masked or key_masked or managed)
    return {
        "configured": configured,
        "managed_by_platform": managed,
        "base_url_masked": base_url_masked,
        "username_masked": username_masked,
        "key_masked": key_masked,
        "source": str(raw.get("source") or "platform_default"),
    }


def _extract_rag_runtime(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, str] = {}
    raw_url = str(
        raw.get("base_url") or raw.get("rag_base_url") or raw.get("cloud_url") or ""
    ).strip()
    raw_console = str(
        raw.get("console_url") or raw.get("rag_console_url") or raw.get("cloud_console_url") or ""
    ).strip()
    raw_user = str(
        raw.get("username") or raw.get("rag_username") or raw.get("cloud_username") or ""
    ).strip()
    raw_key = str(
        raw.get("api_key") or raw.get("rag_api_key") or raw.get("token") or ""
    ).strip()
    if raw_url:
        try:
            out["rag_base_url"] = (
                secrets_dpapi.validate_https_url(raw_url)
                if raw_url.startswith("https://")
                else normalize_base_url(raw_url)
            )
        except ValueError:
            pass
    if raw_console:
        try:
            out["rag_console_url"] = (
                secrets_dpapi.validate_https_url(raw_console)
                if raw_console.startswith("https://")
                else normalize_base_url(raw_console)
            )
        except ValueError:
            pass
    if raw_user:
        out["rag_username"] = raw_user
    if raw_key:
        out["rag_api_key"] = raw_key
    return out or None


def _normalize_user(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    role = str(raw.get("role") or "recruiter").strip()
    if role not in PLATFORM_ROLES:
        role = "recruiter"
    username = str(raw.get("username") or "").strip()
    employee_name = str(raw.get("employee_name") or "").strip() or str(raw.get("full_name") or "").strip()
    display_name = str(raw.get("display_name") or "").strip()
    # The platform serializes the employee name as display_name. Its guest
    # registration can seed the same field with the login name.
    if display_name.casefold() == username.casefold():
        display_name = ""
    user = {
        "id": raw.get("id"),
        "username": username,
        "display_name": employee_name or display_name,
        "role": role,
        "team_id": raw.get("team_id"),
        "team_name": str(raw.get("team_name") or raw.get("team_id") or "未分组"),
        "is_active": bool(raw.get("is_active", True)),
    }
    if raw.get("desktop_chat_sync_v1") is True:
        user["desktop_chat_sync_v1"] = True
    if raw.get("desktop_chat_metadata_v1") is True:
        user["desktop_chat_metadata_v1"] = True
    return user


def _encode_multipart(
    fields: dict[str, str],
    file_field: str,
    filename: str,
    content_type: str,
    file_bytes: bytes,
) -> tuple[bytes, str]:
    boundary = f"----BossHostingPlatformBoundary{secrets.token_hex(12)}"
    crlf = b"\r\n"
    parts: list[bytes] = []
    for key, val in fields.items():
        if val is None:
            continue
        safe_key = str(key).replace('"', "_")
        parts.append(f"--{boundary}".encode("ascii"))
        parts.append(f'Content-Disposition: form-data; name="{safe_key}"'.encode("utf-8"))
        parts.append(b"")
        parts.append(str(val).encode("utf-8"))

    safe_filename = str(filename or "asset.bin").replace('"', "_").replace("\r", "").replace("\n", "")
    safe_mime = str(content_type or "application/octet-stream").replace("\r", "").replace("\n", "")
    parts.append(f"--{boundary}".encode("ascii"))
    parts.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_filename}"'.encode("utf-8")
    )
    parts.append(f"Content-Type: {safe_mime}".encode("utf-8"))
    parts.append(b"")
    parts.append(bytes(file_bytes))
    parts.append(f"--{boundary}--".encode("ascii"))
    parts.append(b"")
    return crlf.join(parts), f"multipart/form-data; boundary={boundary}"


def _atomic_write_json_bytes(path: Path, raw_bytes: bytes, *, prefix: str = ".plat-") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _is_sensitive_retry_key(key: str) -> bool:
    low = str(key or "").strip().lower()
    if not low:
        return False
    if low in _RETRY_SENSITIVE_KEYS:
        return True
    return any(part in low for part in _RETRY_SENSITIVE_KEY_PARTS)


def _scrub_retry_text(text: Any, *, max_length: int = 8000) -> str:
    if text is None:
        return ""
    out = str(text)
    if not out:
        return ""
    out = _RETRY_PEM_RE.sub("[PRIVATE_KEY_REDACTED]", out)
    out = _RETRY_URL_CRED_RE.sub(r"\1[USER_REDACTED]:[SECRET_REDACTED]@", out)
    out = _RETRY_BEARER_RE.sub(r"\1[TOKEN_REDACTED]", out)
    out = _RETRY_API_KEY_RE.sub("[API_KEY_REDACTED]", out)
    if max_length > 0 and len(out) > max_length:
        out = out[:max_length]
    return out


def _binary_meta_summary(raw: bytes | bytearray) -> dict[str, Any]:
    blob = bytes(raw)
    return {
        "binary_omitted": True,
        "size_bytes": len(blob),
        "sha256_prefix": hashlib.sha256(blob).hexdigest()[:16],
    }


def _sanitize_retry_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 8:
        return "[MAX_DEPTH]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (bytes, bytearray)):
        return _binary_meta_summary(value)
    if isinstance(value, str):
        return _scrub_retry_text(value, max_length=16000)
    if isinstance(value, (list, tuple)):
        return [_sanitize_retry_value(item, depth=depth + 1) for item in value]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            low = key_str.strip().lower()
            if _is_sensitive_retry_key(low):
                # Never write credentials, tokens, or API keys to disk.
                continue
            if low in _RETRY_BINARY_IMAGE_KEYS:
                meta_key = low[:-6] + "_meta" if low.endswith("_bytes") else f"{low}_meta"
                if isinstance(v, (bytes, bytearray)):
                    cleaned[meta_key] = _binary_meta_summary(v)
                elif isinstance(v, str) and v:
                    cleaned[meta_key] = {
                        "binary_omitted": True,
                        "size_bytes": len(v.encode("utf-8", errors="ignore")),
                    }
                continue
            cleaned[key_str] = _sanitize_retry_value(v, depth=depth + 1)
        return cleaned
    return _scrub_retry_text(repr(value), max_length=1000)


def _contains_omitted_binary(value: Any, *, depth: int = 0) -> bool:
    if depth > 8:
        return False
    if isinstance(value, dict):
        if value.get("binary_omitted") is True:
            return True
        return any(_contains_omitted_binary(v, depth=depth + 1) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_omitted_binary(it, depth=depth + 1) for it in value)
    return False


def _mask_fallback_name(raw_name: str) -> str:
    s = str(raw_name or "").strip()
    if not s:
        return ""
    if len(s) <= 1:
        return "*"
    return s[0] + ("*" * min(6, len(s) - 1))


def _redact_retry_pii_fallback(value: Any, *, key_hint: str = "", depth: int = 0, resume: bool = False) -> Any:
    """Minimize PII on disk if the DPAPI retry payload cannot be encrypted."""
    if depth > 8:
        return "[MAX_DEPTH]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        import llm_client as _llm_mod

        if key_hint == "ocr_text" or (resume and key_hint in ("personal_advantage", "summary", "company", "school", "decision_reason")):
            # Free text and organization names can identify a candidate without recognizable PII patterns.
            return ""
        redacted = _llm_mod.redact_pii(_scrub_retry_text(value, max_length=16000))
        if key_hint in ("candidate_name", "name"):
            return _mask_fallback_name(redacted)
        return redacted
    if isinstance(value, (list, tuple)):
        return [_redact_retry_pii_fallback(it, key_hint=key_hint, depth=depth + 1, resume=resume) for it in value]
    if isinstance(value, dict):
        return {
            str(k): _redact_retry_pii_fallback(v, key_hint=str(k).strip().lower(), depth=depth + 1,
                                              resume=resume or k == "resume_profile_json")
            for k, v in value.items()
            if not _is_sensitive_retry_key(str(k))
        }
    return _scrub_retry_text(repr(value), max_length=1000)


def _normalize_knowledge_track(source: Any) -> str:
    if not isinstance(source, dict):
        return "unknown"
    for field_name in (
        "track",
        "source_track",
        "track_type",
        "source_type",
        "doc_type",
        "kind",
        "layer",
        "type",
    ):
        raw = str(source.get(field_name) or "").strip().lower()
        if not raw:
            continue
        if raw in VALID_KNOWLEDGE_TRACKS:
            return raw
        if raw in ("core", "job_jd", "jd", "job_profile", "job_info", "position_core"):
            return "job_core"
        if raw in ("qa", "faq", "supplemental", "unanswered_qa", "qa_pair", "qa_supplement"):
            return "supplemental_qa"
        if raw in ("reference", "doc", "document", "company_doc", "external_doc", "ref_doc", "reference_document"):
            return "reference_doc"
    return "unknown"


def _is_internal_knowledge_source(source: Any) -> bool:
    if not isinstance(source, dict):
        return False
    if source.get("is_internal") is True or source.get("internal") is True:
        return True
    for field_name in ("visibility", "channel", "audience", "access_level", "exposure"):
        val = str(source.get(field_name) or "").strip().lower()
        if val in ("internal", "private", "internal_only", "staff_only"):
            return True
    return False


def _parse_version_tuple(label: str, fallback_int: int) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(label or ""))]
    if nums:
        return tuple(nums)
    return (int(fallback_int),)


_WORDBOOK_LABEL_RE = re.compile(r"^[vV]?\s*(\d+)\.(\d+)(?:\s*@.*)?$")
# The web platform upgrades empty / malformed legacy labels to ``v1.0`` (see
# ``backend.wordbook_diff.normalize_version_label``); the desktop mirrors it.
LEGACY_WORDBOOK_VERSION_LABEL = "v1.0"


def normalize_wordbook_version_label(label: Any) -> str:
    """Return the web-facing ``vX.Y`` label (author suffix stripped) or ``""``.

    The integer ``version`` / ``published_version`` is a database revision
    counter and is never a display label, so bare integers (``2`` / ``v2``) and
    any other malformed text normalise to ``""`` (caller decides the fallback).
    """
    raw = str(label or "").strip()
    if not raw:
        return ""
    m = _WORDBOOK_LABEL_RE.match(raw)
    if not m:
        return ""
    major, minor = int(m.group(1)), int(m.group(2))
    if minor >= 10:
        major += minor // 10
        minor = minor % 10
    return f"v{major}.{minor}"


def _wordbook_override_base_label(item: dict[str, Any], base_version: Any) -> str:
    """Real web label for a personal draft's base revision, or ``""`` if unknown."""
    direct = normalize_wordbook_version_label(item.get("override_base_version_label"))
    if direct:
        return direct
    versions = item.get("versions")
    if isinstance(versions, list) and base_version is not None:
        for row in versions:
            if isinstance(row, dict) and str(row.get("version")) == str(base_version):
                lbl = normalize_wordbook_version_label(row.get("version_label"))
                if lbl:
                    return lbl
    return ""


def _extract_wordbook_version_meta(item: dict[str, Any]) -> tuple[int, str]:
    raw_pub = item.get("published_version")
    raw_ver = item.get("version")
    raw_label = ""
    for label_key in (
        "version_label",
        "published_version_label",
        "active_version_label",
        "active_version",
        "lexicon_version",
    ):
        cand = normalize_wordbook_version_label(item.get(label_key))
        if cand:
            raw_label = cand
            break

    pub_int = 1
    has_numeric_version = False
    for candidate in (raw_pub, raw_ver):
        if candidate is None or candidate == "":
            continue
        if isinstance(candidate, bool):
            continue
        if isinstance(candidate, int):
            pub_int = max(1, candidate)
            has_numeric_version = True
            break
        m = re.search(r"\d+", str(candidate))
        if m:
            pub_int = max(1, int(m.group(0)))
            has_numeric_version = True
            break

    if raw_label:
        norm_label = raw_label
    elif isinstance(raw_ver, str) and normalize_wordbook_version_label(raw_ver):
        norm_label = normalize_wordbook_version_label(raw_ver)
    elif has_numeric_version or any(
        str(item.get(k) or "").strip()
        for k in ("version_label", "published_version_label", "active_version_label", "active_version", "lexicon_version")
    ):
        # Revision counter only (or a malformed label): never synthesise ``v<n>``.
        norm_label = LEGACY_WORDBOOK_VERSION_LABEL
    else:
        norm_label = ""
    return pub_int, norm_label


def _is_version_upgraded(
    prev_version: int | None,
    prev_label: str,
    cur_version: int,
    cur_label: str,
) -> bool:
    if prev_version is None and not prev_label:
        return False
    prev_tuple = _parse_version_tuple(prev_label, prev_version if prev_version is not None else 0)
    cur_tuple = _parse_version_tuple(cur_label, cur_version)
    max_len = max(len(prev_tuple), len(cur_tuple))
    prev_padded = prev_tuple + (0,) * (max_len - len(prev_tuple))
    cur_padded = cur_tuple + (0,) * (max_len - len(cur_tuple))
    if cur_padded > prev_padded:
        return True
    if prev_version is not None and cur_version > prev_version:
        return True
    return False


@dataclass
class _RetryTask:
    kind: str
    payload: dict[str, Any]
    attempts: int = 0
    created_at: float = field(default_factory=time.time)
    next_retry_at: float = 0.0
    last_error: str = ""
    candidate_owner: str = ""


_LEGACY_PLATFORM_SESSION_FIELDS = (
    "platform_access_token", "platform_user_json", "platform_ai_profile_json",
    "platform_rag_profile_json", "platform_rag_runtime_json", "platform_auto_login",
    "platform_offline_mode",
)


class PlatformClient:
    """Thread-safe stdlib HTTP client for the Unified Recruiting Platform."""

    def __init__(
        self,
        base_url: str = "",
        *,
        session_path: Path | str | None = None,
        secrets_store: secrets_dpapi.SecretsStore | None = None,
        cipher: secrets_dpapi.SecretCipher | None = None,
        in_memory: bool = False,
        startup_http=None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        ai_timeout_seconds: float = DEFAULT_AI_TIMEOUT_SECONDS,
        ssl_context: ssl.SSLContext | None = None,
        max_retry_queue: int = DEFAULT_MAX_RETRY_QUEUE,
        retry_queue_path: Path | str | None = None,
        max_retry_queue_bytes: int = DEFAULT_MAX_RETRY_QUEUE_BYTES,
        max_asset_persist_bytes: int = DEFAULT_MAX_ASSET_PERSIST_BYTES,
        wordbook_versions_path: Path | str | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._xiaoba_seen: dict[str, float] = {}
        self._renew_lock = threading.Lock()
        self._login_time = time.monotonic()
        self._logging_out = False
        self._renew_after = 0.0
        self.notice_log = None
        self._region_lock = threading.Lock()
        self._region_pending = {}
        self._region_worker_active = False
        self._performance_ingest_lock = threading.Lock()
        self._performance_receipts: dict[str, None] = {}
        self.timeout_seconds = max(1.0, float(timeout_seconds))
        self.ai_timeout_seconds = max(3.0, float(ai_timeout_seconds))
        self._ssl_context = ssl_context
        self.startup_http = startup_http
        self.login_metrics = {}
        self._on_event = on_event

        if secrets_store is not None:
            self._store = secrets_store
        else:
            target_path = Path(session_path) if session_path is not None else state_paths.platform_session_path()
            self._store = secrets_dpapi.SecretsStore(
                target_path,
                cipher=cipher,
                in_memory=in_memory,
            )

        if cipher is not None:
            self._retry_cipher: secrets_dpapi.SecretCipher | None = cipher
        elif secrets_store is not None and not secrets_store.in_memory:
            self._retry_cipher = secrets_store.cipher
        elif os.name == "nt":
            self._retry_cipher = secrets_dpapi.WindowsDpapiCipher(
                description="BossHostingDesktop RetryQueue"
            )
        else:
            self._retry_cipher = None

        if retry_queue_path is not None:
            self._retry_queue_path: Path | None = Path(retry_queue_path)
        elif in_memory:
            self._retry_queue_path = None
        elif session_path is not None:
            self._retry_queue_path = Path(session_path).resolve().parent / "platform_retry_queue.json"
        else:
            self._retry_queue_path = state_paths.platform_retry_queue_path()

        self._chat_archive = (
            ChatArchive(self._retry_queue_path.with_name("chat_archive.sqlite3"), self._retry_cipher)
            if self._retry_queue_path is not None and self._retry_cipher is not None else None
        )
        self._chat_archive_flush_lock = threading.Lock()
        self.candidate_names = (
            CandidateNames(self._retry_queue_path.with_name("candidate_names.sqlite3"), self._retry_cipher)
            if self._retry_queue_path is not None and self._retry_cipher is not None else None
        )

        if wordbook_versions_path is not None:
            self._wordbook_versions_path: Path | None = Path(wordbook_versions_path)
        elif in_memory:
            self._wordbook_versions_path = None
        elif session_path is not None:
            self._wordbook_versions_path = Path(session_path).resolve().parent / "wordbook_versions.json"
        else:
            self._wordbook_versions_path = state_paths.wordbook_versions_path()

        self.fallback_cache = FallbackCache(
            self, self._retry_queue_path.with_name("reply_fallbacks") if self._retry_queue_path else None
        )
        self._max_retry_queue = max(10, int(max_retry_queue))
        self._max_retry_queue_bytes = max(4096, int(max_retry_queue_bytes))
        self._max_asset_persist_bytes = max(0, int(max_asset_persist_bytes))

        self._base_url: str = DEFAULT_PLATFORM_BASE_URL
        self._base_url_custom: bool = False
        self._access_token: str = ""
        self._reply_session_revision = 0
        self._user: dict[str, Any] | None = None
        self._ai_profile: dict[str, Any] | None = None
        self._rag_profile: dict[str, Any] | None = None
        self._rag_runtime: dict[str, str] | None = None
        self._offline_mode: bool = False
        self._active_mapping: dict[str, Any] | None = None
        self._daily_mappings: dict[str, dict[str, Any]] = {}
        self._recent_cloud_jobs = None
        self._selector_jobs = {}
        self._selector_revision = None
        self._selector_complete = False
        self._job_sort_order: list[str] = []
        self._active_wordbook: dict[str, Any] | None = None
        self._wordbook_versions: dict[str, dict[str, Any]] = {}
        self._saved_username: str = ""
        self._saved_password: str = ""
        self._remember_password: bool = True
        self._auto_launch_boss: bool = True
        self._retry_queue: deque[_RetryTask] = deque(maxlen=self._max_retry_queue)
        self._telemetry_db = (
            self._retry_queue_path.with_name("run_telemetry.sqlite3")
            if self._retry_queue_path is not None else None
        )
        self._telemetry_pending_path = (
            self._telemetry_db.with_suffix(".pending.json") if self._telemetry_db is not None else None
        )
        self._telemetry_events: deque[dict[str, Any]] = deque()
        self._telemetry_flush_lock = threading.Lock()
        self._telemetry_write_lock = threading.Lock()
        self._telemetry_pending_writes: deque[dict[str, Any]] = deque()
        self._telemetry_session: tuple[str, str, int] | None = None

        self._load_persisted_session()
        self._load_persisted_retry_queue()
        self._load_wordbook_versions()
        if base_url and str(base_url).strip():
            normalized = normalize_base_url(base_url)
            self._bind_login_server(normalized)

    # ------------------------------------------------------------------ Session DPAPI Persistence

    def _load_persisted_session(self) -> None:
        try:
            data = self._store.load()
        except Exception:
            data = {}
        self._mapping_owner = str(data.get("platform_mapping_owner") or "")
        inventories = _safe_json_loads(data.get("platform_saved_job_lists_json", ""))
        self._saved_job_lists = inventories if isinstance(inventories, dict) else {}
        self._mapping_username = str(data.get("platform_saved_username") or "")
        raw_mapping = _safe_json_loads(data.get("platform_active_mapping_json", ""))
        self._active_mapping = dict(raw_mapping) if isinstance(raw_mapping, dict) and raw_mapping else None
        raw_daily_map = _safe_json_loads(data.get("platform_daily_mappings_json", ""))
        self._daily_mappings = {}
        if isinstance(raw_daily_map, dict):
            for k, v in raw_daily_map.items():
                if isinstance(k, str) and isinstance(v, dict) and (v.get("job_id") is not None or v.get("boss_published_title")):
                    self._daily_mappings[k] = dict(v)
        elif isinstance(raw_daily_map, list):
            for item in raw_daily_map:
                if isinstance(item, dict) and item.get("boss_published_title"):
                    self._daily_mappings[str(item["boss_published_title"]).strip()] = dict(item)
        if self._active_mapping and self._active_mapping.get("boss_published_title"):
            title_key = str(self._active_mapping["boss_published_title"]).strip()
            if title_key and title_key not in self._daily_mappings:
                self._daily_mappings[title_key] = dict(self._active_mapping)
        raw_sort_order = _safe_json_loads(data.get("platform_job_sort_order_json", ""))
        self._job_sort_order = (
            [str(k).strip() for k in raw_sort_order if str(k).strip()]
            if isinstance(raw_sort_order, list)
            else []
        )
        self._saved_username = str(data.get("platform_saved_username") or "").strip()
        self._saved_password = str(data.get("platform_saved_password") or "")
        self._remember_password = _parse_dpapi_bool(data.get("platform_remember_password"), default=True)
        self._auto_launch_boss = _parse_dpapi_bool(data.get("platform_auto_launch_boss"), default=True)
        if not self._remember_password:
            self._saved_password = ""
        raw_url = str(data.get("platform_base_url") or "").strip()
        custom_flag = str(data.get("platform_base_url_custom") or "").strip() == "1"
        was_bound_to_legacy_session = bool(data.get("platform_access_token") and data.get("platform_user_json"))
        migrated_legacy_default = False

        if raw_url:
            try:
                normalized = normalize_base_url(raw_url)
            except ValueError:
                normalized = ""
            if not normalized:
                self._base_url = DEFAULT_PLATFORM_BASE_URL
                self._base_url_custom = False
            elif is_legacy_default_base_url(normalized) and not was_bound_to_legacy_session and not custom_flag:
                # Smoothly migrate legacy 127.0.0.1:8095 / localhost:8095 defaults to cloud /platform
                # while keeping previously bound servers and explicitly customized local dev URLs intact.
                self._base_url = DEFAULT_PLATFORM_BASE_URL
                self._base_url_custom = False
                migrated_legacy_default = True
            else:
                self._base_url = normalized
                self._base_url_custom = normalized != DEFAULT_PLATFORM_BASE_URL
        else:
            self._base_url = DEFAULT_PLATFORM_BASE_URL
            self._base_url_custom = False

        self._recent_accounts: dict[str, str] = {}
        try:
            history = json.loads(data.get("platform_recent_accounts") or "{}")
            if history.get("server") == self._base_url:
                self._recent_accounts = {u: p for u, p in list(history["accounts"].items())[:10]
                                         if u and isinstance(p, str)}
        except (ValueError, TypeError, KeyError, AttributeError):
            pass
        if self._saved_username:
            self._recent_accounts[self._saved_username] = self._saved_password

        # Clear obsolete platform session fields without touching other stored credentials.
        if migrated_legacy_default or any(data.get(key) for key in _LEGACY_PLATFORM_SESSION_FIELDS):
            try:
                self._persist_session()
            except Exception:
                pass

    def _clear_job_state(self):
        self._recent_cloud_jobs = None
        self._daily_mappings.clear()
        self._job_sort_order.clear()
        self._active_mapping = self._active_wordbook = None
        self._mapping_owner = self._mapping_username = ""

    def _bind_mapping_owner(self, base, user, username):
        if base != self._base_url:
            self._recent_accounts.clear()
        owner = archive_id("platform-jobs", base, str(user.get("id") or ""), username)
        # Upgrade legacy local mappings only for the same saved login and server.
        if (self._mapping_owner != owner if self._mapping_owner else
                (base != self._base_url or not self._mapping_username or self._mapping_username != username)):
            self._clear_job_state()
        self._mapping_owner, self._mapping_username = owner, username
        self._upgrade_job_labels(user)
        # Upgrade only locally saved listings from the same verified platform login.
        # Do not seed history from a fetch, an AI suggestion or a daily cloud refresh.
        if owner not in self._saved_job_lists:
            groups = {}
            for row in self._daily_mappings.values():
                if row.get("boss_original_title") and row.get("boss_job_key"):
                    scope = self._inventory_scope(row.get("boss_account_id"), row.get("boss_account_label"))
                    groups.setdefault(scope, []).append(self._inventory_item(row))
            if groups:
                self._saved_job_lists[owner] = [
                    dict(account_id=key[0], account_label=key[1], saved_at="", items=rows)
                    for key, rows in groups.items()]

    @staticmethod
    def _inventory_scope(account_id, label):
        label = str(label or "").strip()
        return str(account_id or "").strip(), "" if label == "当前BOSS账号" else label

    @staticmethod
    def _inventory_item(row):
        # Card identity only. No action switches, quotas, candidate data or runnable mappings.
        return dict(key=str(row.get("boss_job_key") or ""), id=boss_native_job_id(row),
                    title=str(row.get("boss_original_title") or row["boss_published_title"]),
                    display=str(row.get("boss_display_title") or ""),
                    city=str(row.get("boss_city") or ""), company=str(row.get("company_name") or ""),
                    mapped=bool(row.get("job_id") or row.get("cloud_job_id")),
                    position=str(row.get("cloud_job_name") or row.get("job_title") or ""))

    def saved_job_lists(self):
        with self._lock:
            if not self.is_authenticated or self.is_guest or not self._mapping_owner:
                return []
            return self._saved_job_lists.get(self._mapping_owner, [])

    def previous_job_list(self, meta, person):
        """Freeze the preceding inventory before this scan replaces it."""
        with self._lock:
            if not person[0] or person != self.operation_person_stamp():
                return None
            account, label = self._inventory_scope(meta.get("boss_account_id"),
                                                  meta.get("observed_account_label") or meta.get("account_label"))
            old = next((entry for entry in self.saved_job_lists() if
                        (entry["account_id"] == account if account else
                         not entry["account_id"] and label and entry["account_label"] == label)), None)
            if not old:
                return None
            items = []
            for saved in old["items"]:
                item = dict(saved)
                matches = [m for m in self._daily_mappings.values()
                           if (not m.get("boss_account_id") or str(m["boss_account_id"]) == account)
                           and (not m.get("boss_account_label") or m["boss_account_label"] in (label, "当前BOSS账号"))
                           and (item["id"] == boss_native_job_id(m) if item["id"] and boss_native_job_id(m)
                                else item["title"] == m.get("boss_published_title"))]
                if len(matches) == 1:
                    current = self._inventory_item(matches[0])
                    for field in ("company", "position", "mapped"):
                        item[field] = current[field]
                items.append(item)
            return {**old, "items": items}

    def remember_job_list(self, rows, meta, person, *, delete_key="", from_scan=False):
        """A scan contributes card identities, never mappings or action switches."""
        with self._lock:
            if (not person[0] or person != self.operation_person_stamp() or not self._mapping_owner
                    or (not delete_key and not rows and not (from_scan and meta.get("inventory_complete")))
                    or meta.get("scope_unverified") or not self.is_authenticated or self.is_guest):
                return
            account, label = self._inventory_scope(meta.get("boss_account_id"),
                                                  meta.get("observed_account_label") or meta.get("account_label"))
            def same(entry):
                if account or entry["account_id"]:
                    return entry["account_id"] == account
                return entry["account_label"] == label
            history = self.saved_job_lists()
            old = next((entry for entry in history if same(entry)), None)
            if from_scan and not (account or label):
                return
            if delete_key:
                if not old:
                    return
                items = [item for item in old["items"] if item["key"] != delete_key]
                if len(items) == len(old["items"]):
                    return
            else:
                items = [self._inventory_item(row) for row in rows]
                # An incomplete scan cannot establish that another listing is gone.
                if old and (from_scan or not meta.get("ok") or meta.get("partial") or
                            (meta.get("paging") or {}).get("complete") is False):
                    if from_scan:
                        for item in items:
                            prior = next((v for v in old["items"] if
                                          (v["id"] == item["id"] if item["id"] else v["key"] == item["key"])), None)
                            if prior:
                                for field in ("display", "company", "position"):
                                    item[field] = prior[field]
                                item["mapped"] = prior.get("mapped", bool(prior["position"]))
                    keys = {item["key"] for item in items}
                    ids = {item["id"] for item in items if item["id"]}
                    names = {item["title"] for item in items}
                    items.extend(item for item in old["items"] if item["key"] not in keys
                                 and item["id"] not in ids and item["title"] not in names
                                 and (not from_scan or not meta.get("inventory_complete")
                                      or item["key"].startswith("manual:")))
            updated = dict(account_id=account, account_label=label,
                           saved_at=datetime.now().astimezone().isoformat(timespec="seconds"), items=items)
            remaining = [entry for entry in history if not same(entry)]
            lists = {**self._saved_job_lists, self._mapping_owner: ([updated] if items else []) + remaining}
            self._store.update({"platform_saved_job_lists_json": json.dumps(lists, ensure_ascii=False)})
            self._saved_job_lists = lists

    def _persist_session(self) -> None:
        patch = {
            **dict.fromkeys(_LEGACY_PLATFORM_SESSION_FIELDS, ""),
            "platform_base_url": self._base_url,
            "platform_base_url_custom": "1" if self._base_url_custom else "",
            "platform_mapping_owner": self._mapping_owner,
            "platform_saved_job_lists_json": json.dumps(self._saved_job_lists, ensure_ascii=False),
            "platform_active_mapping_json": (
                json.dumps(self._active_mapping, ensure_ascii=False) if self._active_mapping else ""
            ),
            "platform_daily_mappings_json": (
                json.dumps(self._daily_mappings, ensure_ascii=False) if self._daily_mappings else ""
            ),
            "platform_job_sort_order_json": (
                json.dumps(self._job_sort_order, ensure_ascii=False) if self._job_sort_order else ""
            ),
            "platform_recent_accounts": json.dumps({"server": self._base_url, "accounts": self._recent_accounts}),
            "platform_saved_username": self._saved_username,
            "platform_saved_password": self._saved_password if self._remember_password else "",
            "platform_remember_password": "1" if self._remember_password else "0",
            "platform_auto_launch_boss": "1" if self._auto_launch_boss else "0",
        }
        self._store.update(patch)

    # ------------------------------------------------------------------ Properties & Status

    @property
    def base_url(self) -> str:
        with self._lock:
            return self._base_url

    @property
    def access_token(self) -> str:
        """Return current bearer token strictly for in-process platform requests."""
        with self._lock:
            return self._access_token

    @property
    def is_authenticated(self) -> bool:
        with self._lock:
            return bool(self._base_url and self._access_token and self._user)

    @property
    def is_guest(self) -> bool:
        with self._lock:
            return bool(self._user and str(self._user.get("role") or "").strip() == "guest")

    @property
    def active_wordbook(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._active_wordbook) if self._active_wordbook else None

    @property
    def offline_mode(self) -> bool:
        with self._lock:
            return self._offline_mode

    @property
    def user(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._user) if self._user else None

    @property
    def ai_profile(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._ai_profile) if self._ai_profile else None

    @property
    def active_mapping(self) -> dict[str, Any] | None:
        with self._lock:
            return self.apply_job_readiness(self._active_mapping) if self._active_mapping else None

    @property
    def pending_queue_size(self) -> int:
        with self._lock:
            return len(self._retry_queue)

    @property
    def retry_queue_path(self) -> Path | None:
        return self._retry_queue_path

    @property
    def wordbook_versions_path(self) -> Path | None:
        return self._wordbook_versions_path

    def can_use_cloud_ai(self) -> bool:
        """Return True iff logged into platform as a formal (non-guest) user with DeepSeek matched."""
        with self._lock:
            return bool(
                self._base_url
                and self._access_token
                and not self._offline_mode
                and not self.is_guest
                and isinstance(self._ai_profile, dict)
                and self._ai_profile.get("configured")
            )

    def can_use_cloud_rag(self) -> bool:
        """Return True iff logged into platform as a formal (non-guest) user with cloud RAG available."""
        with self._lock:
            if not (
                self._base_url
                and self._access_token
                and self._user
                and not self._offline_mode
                and not self.is_guest
            ):
                return False
            if isinstance(self._rag_profile, dict):
                return bool(self._rag_profile.get("configured", True))
            return True

    def effective_rag_profile(self) -> dict[str, Any] | None:
        """Return strictly sanitized cloud RAG status (never exposes plaintext credentials)."""
        with self._lock:
            if isinstance(self._rag_profile, dict):
                return dict(self._rag_profile)
            if self.can_use_cloud_rag():
                username = str((self._user or {}).get("username") or "").strip()
                return {
                    "configured": True,
                    "managed_by_platform": True,
                    "base_url_masked": secrets_dpapi.mask_url(self._base_url) if self._base_url else "",
                    "username_masked": secrets_dpapi.mask_secret(username) if username else "",
                    "key_masked": "",
                    "source": "platform_default",
                }
            return None

    def get_runtime_rag_config(self) -> dict[str, str]:
        """Return in-process runtime cloud RAG configuration when platform-managed RAG is active."""
        with self._lock:
            if not self.can_use_cloud_rag():
                return {}
            if isinstance(self._rag_runtime, dict) and self._rag_runtime:
                out = dict(self._rag_runtime)
                out["source"] = "platform_default"
                return out
            return {
                "platform_base_url": self._base_url,
                "source": "platform_gateway",
            }

    @property
    def rag_profile(self) -> dict[str, Any] | None:
        return self.effective_rag_profile()

    def set_offline_mode(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            if self._offline_mode != bool(enabled):
                self._reply_session_revision += 1
            self._offline_mode = bool(enabled)
            self._persist_session()
            return self.status()

    def _bind_login_server(self, normalized: str) -> None:
        if normalized != self._base_url:
            self._clear_job_state()
            self._reply_session_revision += 1
            self._saved_password = ""
            self._saved_username = ""
            self._recent_accounts.clear()
            self._access_token = ""
            self._user = self._ai_profile = self._rag_profile = self._rag_runtime = None
        self._base_url = normalized
        self._base_url_custom = normalized != DEFAULT_PLATFORM_BASE_URL

    def set_base_url(self, base_url: str) -> str:
        normalized = normalize_base_url(base_url)
        with self._lock:
            self._bind_login_server(normalized)
            self._persist_session()
            return normalized

    def login_prefs(self) -> dict[str, Any]:
        """Return sanitized startup login preferences (never exposes plaintext saved password)."""
        with self._lock:
            return {
                "remember_password": bool(self._remember_password),
                "auto_launch_boss": bool(self._auto_launch_boss),
                "recent_accounts": [{"username": u, "has_saved_password": bool(p)}
                                    for u, p in self._recent_accounts.items()],
                "saved_username": self._saved_username,
                "has_saved_password": bool(self._remember_password and self._saved_username and self._saved_password),
            }

    def update_login_prefs(
        self,
        *,
        remember_password: bool | None = None,
        auto_launch_boss: bool | None = None,
        clear_saved_password: bool = False,
        username: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            selected = self._saved_username if username is None else username.strip()
            if remember_password is False and selected in self._recent_accounts:
                self._recent_accounts[selected] = ""
            if remember_password is not None and selected == self._saved_username:
                self._remember_password = bool(remember_password)
                if not self._remember_password:
                    self._saved_password = ""
            if auto_launch_boss is not None:
                self._auto_launch_boss = bool(auto_launch_boss)
            if clear_saved_password:
                self._saved_password = ""
                if self._saved_username:
                    self._recent_accounts[self._saved_username] = ""
            self._persist_session()
            return self.login_prefs()

    def job_sort_order(self) -> list[str]:
        with self._lock:
            return list(self._job_sort_order)

    def save_job_sort_order(self, order_keys: list[str]) -> list[str]:
        """Persist ordered BOSS job keys/titles across restarts and job refreshes."""
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw_k in order_keys or []:
            k = str(raw_k or "").strip()
            if k and k not in seen:
                seen.add(k)
                cleaned.append(k)
        with self._lock:
            for prev_k in self._job_sort_order:
                if prev_k not in seen:
                    seen.add(prev_k)
                    cleaned.append(prev_k)
            self._job_sort_order = cleaned
            for idx_m, (t_key, item) in enumerate(list(self._daily_mappings.items())):
                b_key = str(item.get("boss_job_key") or "")
                t_token = f"title:{t_key}"
                if b_key and b_key in self._job_sort_order:
                    item["sort_order"] = self._job_sort_order.index(b_key)
                elif t_token in self._job_sort_order:
                    item["sort_order"] = self._job_sort_order.index(t_token)
                elif t_key in self._job_sort_order:
                    item["sort_order"] = self._job_sort_order.index(t_key)
                else:
                    item.setdefault("sort_order", 10_000 + idx_m)
            self._persist_session()
            return list(self._job_sort_order)

    def reply_binding_slots(self, keys):
        """Locate exact saved card keys once at startup, without a title fallback."""
        with self._lock:
            return [(slot, dict(row)) for slot, row in self._daily_mappings.items()
                    if listing_key(row) in keys]

    def checked_reply_bindings(self, scope):
        """Saved settings can revoke a grant, never supply additional reply candidates."""
        with self._lock:
            session = self.reply_session_stamp()
            result = []
            for grant in scope:
                row = self._daily_mappings.get(grant.slot)
                if (grant.session != session or not row or listing_key(row) != grant.key
                        or not reply_switch(row, followup=grant.followup)
                        or row.get("job_id") != grant.job_id or row.get("company_id") != grant.company_id):
                    continue
                result.append((grant, dict(row)))
            return result

    def daily_mappings_list(self) -> list[dict[str, Any]]:
        with self._lock:
            order_index = {k: i for i, k in enumerate(self._job_sort_order)}
            indexed = list(enumerate(self._daily_mappings.values()))

            def _rank(pair: tuple[int, dict[str, Any]]) -> tuple[int, int]:
                orig_idx, item = pair
                b_key = str(item.get("boss_job_key") or "").strip()
                title = str(item.get("boss_published_title") or "").strip()
                if b_key and b_key in order_index:
                    return (order_index[b_key], orig_idx)
                if title and f"title:{title}" in order_index:
                    return (order_index[f"title:{title}"], orig_idx)
                if title and title in order_index:
                    return (order_index[title], orig_idx)
                raw_so = item.get("sort_order")
                if isinstance(raw_so, int) and not isinstance(raw_so, bool):
                    return (10_000 + raw_so, orig_idx)
                return (1_000_000 + orig_idx, orig_idx)

            indexed.sort(key=_rank)
            return [self.apply_job_readiness(v) for _, v in indexed]

    def status(self) -> dict[str, Any]:
        """Return strictly sanitized platform status (never exposes plaintext access token or password)."""
        with self._lock:
            effective_base = self._base_url or DEFAULT_PLATFORM_BASE_URL
            return {
                "authenticated": bool(effective_base and self._access_token and self._user),
                "is_guest": self.is_guest,
                "offline_mode": self._offline_mode,
                "base_url": effective_base,
                "default_base_url": DEFAULT_PLATFORM_BASE_URL,
                "using_default_base_url": effective_base == DEFAULT_PLATFORM_BASE_URL,
                "base_url_masked": secrets_dpapi.mask_url(effective_base) if effective_base else "",
                "token_masked": secrets_dpapi.mask_secret(self._access_token) if self._access_token else "",
                "user": dict(self._user) if self._user else None,
                "operation_stats_owner": self.operation_person_stamp()[0],
                "ai_profile": dict(self._ai_profile) if self._ai_profile else None,
                "cloud_ai_ready": self.can_use_cloud_ai(),
                "rag_profile": self.effective_rag_profile(),
                "cloud_rag_ready": self.can_use_cloud_rag(),
                "active_mapping": self.active_mapping,
                "daily_mappings": self.daily_mappings_list(),
                "saved_job_lists": self.saved_job_lists(),
                "active_wordbook": dict(self._active_wordbook) if self._active_wordbook else None,
                "pending_queue_size": len(self._retry_queue),
                "login_prefs": self.login_prefs(),
            }

    # ------------------------------------------------------------------ URL & Low-Level HTTP

    def _build_url(self, api_path: str, *, base_url_override: str | None = None, query: dict[str, Any] | None = None) -> str:
        with self._lock:
            root = normalize_base_url(base_url_override) if base_url_override else self._base_url
        if not root:
            raise PlatformClientError("请先配置招聘一体化平台服务器地址", code="platform_base_url_missing")
        clean = str(api_path or "").strip()
        if not clean.startswith("/"):
            clean = "/" + clean
        if not clean.startswith("/api/v1/") and clean not in ("/api/v1", "/openapi.json"):
            clean = "/api/v1" + clean
        url = root.rstrip("/") + clean
        if query:
            pairs = [(k, str(v)) for k, v in query.items() if v is not None and str(v) != ""]
            if pairs:
                url = url + "?" + urllib.parse.urlencode(pairs)
        return url

    def _parse_http_error(self, exc: urllib.error.HTTPError) -> PlatformClientError:
        status = int(exc.code)
        raw_body = ""
        try:
            raw_body = exc.read(4096).decode("utf-8", errors="replace").strip()
        except Exception:
            raw_body = ""
        parsed = _safe_json_loads(raw_body)
        code = f"http_{status}"
        message = f"平台请求失败（HTTP {status}）"
        detail: Any = raw_body[:300]
        if isinstance(parsed, dict):
            detail = parsed.get("detail", parsed)
            if isinstance(detail, dict):
                code = str(detail.get("code") or parsed.get("code") or code)
                message = str(detail.get("message") or parsed.get("message") or message)
            else:
                code = str(parsed.get("code") or (detail if isinstance(detail, str) and detail else code))
                if parsed.get("message"):
                    message = str(parsed["message"])
                elif isinstance(detail, str) and detail:
                    message = self._friendly_error_message(detail, status)
        retryable = status in (408, 429, 500, 502, 503, 504)
        return PlatformClientError(
            message,
            status_code=status,
            code=code,
            detail=detail,
            retryable=retryable,
        )

    @staticmethod
    def _friendly_error_message(code: str, status: int) -> str:
        mapping = {
            "invalid_credentials": "用户名或密码错误，请重新输入",
            "not_in_whitelist": "该姓名不在启用中的花名册白名单中，禁止注册",
            "already_registered": "该白名单人员已完成注册，请直接登录",
            "username_taken": "用户名已被占用，请更换用户名",
            "authentication_required": "云端登录态已失效，请重新登录",
            "invalid_session": "云端会话无效或已退出，请重新登录",
            "session_expired": "云端会话已过期，请重新登录",
            "deepseek_key_not_configured": "当前账号尚未在云端匹配 DeepSeek API Key",
            "forbidden_role": "当前账号角色无权执行该操作",
            "job_not_found": "未找到对应的云端统一岗位",
            "company_job_mismatch": "所选企业与岗位不匹配",
            "wordbook_not_found": "未找到对应的云端词库",
        }
        return mapping.get(code, f"平台返回错误（{code} / HTTP {status}）")

    def maintain_session(self, *, timeout_seconds: float = 8) -> None:
        with self._lock:
            if not self.is_authenticated or self._offline_mode or self._logging_out:
                return
            token, stamp = self._access_token, self.reply_session_stamp()
            due = time.monotonic() - self._login_time >= 11 * 3600
        # Validate before proactive renewal so revoked sessions stay revoked.
        try:
            self._request_json("GET", "/auth/me", timeout_seconds=min(timeout_seconds, self.timeout_seconds), expected_revision=stamp[1])
            if due:
                self._renew_desktop(stamp, token)
        except PlatformClientError as exc:
            if exc.status_code == 401 and not exc.retryable:
                with self._lock:
                    # A newer successful login always wins over a late 401.
                    if self.reply_session_stamp() != stamp or self._access_token != token:
                        return
                    if exc.code == "session_expired" and time.monotonic() < self._renew_after < float("inf"):
                        raise PlatformClientError("登录续期等待网络恢复", code="network_error", retryable=True) from exc
                    self._reply_session_revision += 1
                    self._access_token = ""
                    self._user = self._ai_profile = self._rag_profile = self._rag_runtime = None
                    self._logging_out = True
                self._notice_event("session_invalid")
            raise
        with self._lock:
            if self.reply_session_stamp() == stamp:
                self._verified_session = (stamp, time.monotonic())

    def verify_schedule_session(self):
        with self._lock:
            stamp, checked = getattr(self, "_verified_session", (None, 0))
            if stamp == self.reply_session_stamp() and time.monotonic() - checked < 60:
                return
        self.maintain_session(timeout_seconds=4)

    def session_monitor(self, stop: threading.Event) -> None:
        delay = backoff = 5
        while not stop.wait(delay):
            try:
                self.maintain_session()
            except PlatformClientError as exc:
                if exc.retryable:
                    delay = backoff
                    backoff = min(120, backoff * 2)
                    continue
            except (OSError, ValueError):
                delay = 60
                continue
            delay, backoff = 300, 5

    def _open_request(self, req, timeout, token, stamp, startup_net=None):
        def send():
            if startup_net is None or self.startup_http is None:
                return urllib.request.urlopen(req, timeout=timeout, context=self._ssl_context)
            stage, deadline, metrics = startup_net
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("startup deadline")
            return self.startup_http.open(req, stage=stage, first=min(timeout, remaining),
                                          budget=remaining, context=self._ssl_context, metrics=metrics)
        try:
            return send()
        except urllib.error.HTTPError as exc:
            error = self._parse_http_error(exc)
            if not token or error.status_code != 401 or error.code != "session_expired":
                raise error from None
        # Only explicit expiry before handling permits one replay, including uploads.
        if not self._renew_desktop(stamp, token):
            raise error
        with self._lock:
            if self._logging_out or stamp != self.reply_session_stamp():
                raise error
            req.add_header("Authorization", f"Bearer {self._access_token}")
        return send()

    def _request_json(
        self,
        method: str,
        api_path: str,
        *,
        body: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        auth_required: bool = True,
        base_url_override: str | None = None,
        timeout_seconds: float | None = None,
        chat_archive_scope: str | None = None,
        telemetry_owner: str | None = None,
        candidate_owner: str | None = None,
        operation_person: tuple[str, int] | None = None,
        renew_on_expiry: bool = True,
        expected_revision: int | None = None,
        startup_net=None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {"Accept": "application/json"}
        with self._lock:
            stamp = self.reply_session_stamp()
            if expected_revision is not None and stamp[1] != expected_revision:
                raise PlatformClientError("session_changed", code="session_changed")
            self._check_candidate_owner(candidate_owner)
            if operation_person is not None and operation_person != self.operation_person_stamp():
                raise PlatformClientError("operation_person_changed", code="operation_person_changed")
            if telemetry_owner is not None and (
                self._offline_mode or telemetry_owner != self._performance_owner()
            ):
                raise PlatformClientError("telemetry_owner_changed", code="telemetry_owner_changed", retryable=True)
            if chat_archive_scope is not None and chat_archive_scope != self.chat_archive_scope():
                raise PlatformClientError("chat_archive_scope_changed", code="chat_archive_scope_changed")
            url = self._build_url(api_path, base_url_override=base_url_override, query=query)
            token = self._access_token if auth_required else ""
        if auth_required:
            if not token:
                raise PlatformClientError(
                    "尚未登录招聘一体化平台",
                    status_code=401,
                    code="authentication_required",
                    retryable=False,
                )
            headers["Authorization"] = f"Bearer {token}"

        data_bytes: bytes | None = None
        if body is not None:
            data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method.upper())
        timeout = float(timeout_seconds or self.timeout_seconds)
        try:
            retry_token = token if renew_on_expiry and api_path != "/auth/logout" and not base_url_override else ""
            with self._open_request(req, timeout, retry_token, stamp, startup_net) as resp:
                raw = resp.read(5_000_001)
                if len(raw) > 5_000_000:
                    raise PlatformClientError("平台响应体积超限", code="response_too_large")
                if not raw:
                    return {}
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {"data": parsed}
        except urllib.error.HTTPError as exc:
            raise self._parse_http_error(exc) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            raise PlatformClientError(
                f"无法连接云端平台：{type(exc).__name__}",
                code="network_error",
                detail=str(exc),
                retryable=True,
            ) from None
        except ValueError as exc:
            raise PlatformClientError(
                f"平台返回了无法解析的 JSON：{exc}",
                code="invalid_json",
                retryable=False,
            ) from None

    def _request_multipart(
        self,
        api_path: str,
        *,
        fields: dict[str, str],
        file_field: str,
        filename: str,
        content_type: str,
        file_bytes: bytes,
        timeout_seconds: float | None = None,
        candidate_owner: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._check_candidate_owner(candidate_owner)
            url = self._build_url(api_path)
            stamp = self.reply_session_stamp()
            token = self._access_token
        if not token:
            raise PlatformClientError(
                "尚未登录招聘一体化平台",
                status_code=401,
                code="authentication_required",
                retryable=False,
            )
        payload_bytes, multipart_ct = _encode_multipart(
            fields,
            file_field=file_field,
            filename=filename,
            content_type=content_type,
            file_bytes=file_bytes,
        )
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "Content-Type": multipart_ct,
        }
        req = urllib.request.Request(url, data=payload_bytes, headers=headers, method="POST")
        timeout = float(timeout_seconds or self.timeout_seconds)
        try:
            with self._open_request(req, timeout, token, stamp) as resp:
                raw = resp.read(2_000_001)
                if not raw:
                    return {}
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {"data": parsed}
        except urllib.error.HTTPError as exc:
            raise self._parse_http_error(exc) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            raise PlatformClientError(
                f"资产上传网络异常：{type(exc).__name__}",
                code="network_error",
                detail=str(exc),
                retryable=True,
            ) from None

    # ------------------------------------------------------------------ Auth & Runtime AI

    def health(self, *, base_url: str | None = None) -> dict[str, Any]:
        started = time.perf_counter()
        data = self._request_json(
            "GET",
            "/health",
            auth_required=False,
            base_url_override=base_url,
            timeout_seconds=min(8.0, self.timeout_seconds),
        )
        return {
            "ok": str(data.get("status") or "").lower() == "ok",
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            **data,
        }

    def login(
        self,
        username: str,
        password: str = "",
        *,
        base_url: str | None = None,
        client_type: str = "desktop",
        remember_password: bool | None = None,
        auto_launch_boss: bool | None = None,
        use_saved_password: bool = False,
    ) -> dict[str, Any]:
        self.login_metrics = {}
        uname = str(username or "").strip()
        pwd = str(password or "")
        with self._lock:
            target_base = normalize_base_url(base_url) if base_url else (self._base_url or DEFAULT_PLATFORM_BASE_URL)
            if not pwd and use_saved_password:
                if remember_password is not False and target_base == self._base_url:
                    uname = uname or self._saved_username
                    pwd = self._recent_accounts.get(uname, "")
        if not uname or not pwd:
            raise ValueError("username_and_password_required")

        if not target_base:
            raise ValueError("platform_base_url_required")

        resp = self._request_json(
            "POST",
            "/auth/login",
            body={
                "username": uname,
                "password": pwd,
                "client_type": client_type,
            },
            auth_required=False,
            base_url_override=target_base,
            **({"startup_net": ("login", time.monotonic() + 12, self.login_metrics),
                "timeout_seconds": min(8.0, self.timeout_seconds)} if self.startup_http else {}),
        )
        token = str(resp.get("access_token") or resp.get("token") or "").strip()
        if not token:
            raise PlatformClientError("平台登录响应缺少访问令牌", code="missing_access_token")
        user_obj = _normalize_user(resp.get("user"))
        ai_obj = _normalize_ai_profile(
            resp.get("ai_profile")
            or resp.get("matched_ai_engine")
            or (resp.get("user") or {}).get("ai_engine")
        )
        raw_rag = _extract_raw_rag_payload(resp)
        rag_obj = _normalize_rag_profile(raw_rag)
        rag_rt = _extract_rag_runtime(raw_rag)
        with self._lock:
            self._bind_mapping_owner(target_base, user_obj, uname)
            self._base_url = target_base
            self._base_url_custom = target_base != DEFAULT_PLATFORM_BASE_URL
            self._reply_session_revision += 1
            self._access_token = token
            self._logging_out = False
            self._login_time = time.monotonic()
            self._renew_after = 0.0
            self._user = user_obj
            self._ai_profile = ai_obj
            self._rag_profile = rag_obj
            self._rag_runtime = rag_rt
            self._offline_mode = False
            if remember_password is not None:
                self._remember_password = bool(remember_password)
            if auto_launch_boss is not None:
                self._auto_launch_boss = bool(auto_launch_boss)
            self._saved_username = uname
            self._recent_accounts.pop(uname, None)
            self._recent_accounts = {uname: pwd if self._remember_password else "",
                                     **dict(list(self._recent_accounts.items())[:9])}
            if self._remember_password:
                self._saved_password = pwd
            else:
                self._saved_password = ""
            self._persist_session()
            out = self.status()
        out["ok"] = True
        if out.get("is_guest"):
            out["message"] = GUEST_BLOCKED_MESSAGE
        else:
            out["message"] = (
                f"登录成功，已自动匹配云端 DeepSeek 引擎（{ai_obj['key_masked']}）"
                if (ai_obj and ai_obj.get("configured") and ai_obj.get("key_masked"))
                else ("登录成功，已自动匹配云端 DeepSeek 引擎" if (ai_obj and ai_obj.get("configured")) else "登录成功")
            )
        return out

    def register(
        self,
        username: str,
        password: str,
        display_name: str = "",
        *,
        employee_name: str = "",
        full_name: str = "",
        base_url: str | None = None,
        client_type: str = "desktop",
        remember_password: bool | None = None,
        auto_launch_boss: bool | None = None,
        **extra_fields: Any,
    ) -> dict[str, Any]:
        uname = str(username or "").strip()
        pwd = str(password or "")
        resolved_employee = str(employee_name or full_name or display_name or "").strip()
        if not resolved_employee:
            raise ValueError("employee_name_required")
        if len(uname) < 2:
            raise ValueError("username_too_short")
        if len(pwd) < 6:
            raise ValueError("password_too_short")

        target_base = normalize_base_url(base_url) if base_url else (self.base_url or DEFAULT_PLATFORM_BASE_URL)
        if not target_base:
            raise ValueError("platform_base_url_required")

        payload: dict[str, Any] = {
            "employee_name": resolved_employee,
            "full_name": str(full_name or resolved_employee).strip(),
            "username": uname,
            "password": pwd,
            "client_type": client_type,
        }
        for k, v in extra_fields.items():
            if v is not None and k not in payload:
                payload[k] = v

        resp = self._request_json(
            "POST",
            "/auth/register",
            body=payload,
            auth_required=False,
            base_url_override=target_base,
        )
        token = str(resp.get("access_token") or resp.get("token") or "").strip()
        if not token:
            raise PlatformClientError("平台注册响应缺少访问令牌", code="missing_access_token")
        user_obj = _normalize_user(resp.get("user"))
        ai_obj = _normalize_ai_profile(
            resp.get("matched_ai_engine")
            or resp.get("ai_profile")
            or (resp.get("user") or {}).get("ai_engine")
        )
        raw_rag = _extract_raw_rag_payload(resp)
        rag_obj = _normalize_rag_profile(raw_rag)
        rag_rt = _extract_rag_runtime(raw_rag)
        with self._lock:
            self._bind_mapping_owner(target_base, user_obj, uname)
            self._base_url = target_base
            self._base_url_custom = target_base != DEFAULT_PLATFORM_BASE_URL
            self._reply_session_revision += 1
            self._access_token = token
            self._logging_out = False
            self._login_time = time.monotonic()
            self._renew_after = 0.0
            self._user = user_obj
            self._ai_profile = ai_obj
            self._rag_profile = rag_obj
            self._rag_runtime = rag_rt
            self._offline_mode = False
            if remember_password is not None:
                self._remember_password = bool(remember_password)
            if auto_launch_boss is not None:
                self._auto_launch_boss = bool(auto_launch_boss)
            self._saved_username = uname
            self._recent_accounts.pop(uname, None)
            self._recent_accounts = {uname: pwd if self._remember_password else "",
                                     **dict(list(self._recent_accounts.items())[:9])}
            if self._remember_password:
                self._saved_password = pwd
            else:
                self._saved_password = ""
            self._persist_session()
            out = self.status()
        out["ok"] = True
        out["matched_ai_engine"] = ai_obj
        out["message"] = (
            GUEST_BLOCKED_MESSAGE
            if out.get("is_guest")
            else str(resp.get("message") or "白名单注册成功并已自动登录")
        )
        return out

    def me(self) -> dict[str, Any]:
        stamp = self.reply_session_stamp()
        resp = self._request_json("GET", "/auth/me", auth_required=True, expected_revision=stamp[1])
        user_obj = _normalize_user(resp.get("user"))
        ai_obj = _normalize_ai_profile(
            resp.get("ai_profile") or (resp.get("user") or {}).get("ai_engine")
        )
        raw_rag = _extract_raw_rag_payload(resp)
        rag_obj = _normalize_rag_profile(raw_rag)
        rag_rt = _extract_rag_runtime(raw_rag)
        with self._lock:
            if stamp != self.reply_session_stamp():
                raise PlatformClientError("登录状态已变化", code="session_changed")
            if user_obj is not None:
                if self._user and user_obj.get("id") != self._user.get("id"):
                    raise PlatformClientError("登录用户不一致", code="session_changed")
                previous_owner = self.candidate_name_scope()
                self._user = user_obj
                if self.candidate_name_scope() != previous_owner:
                    self._reply_session_revision += 1
            if ai_obj is not None:
                self._ai_profile = ai_obj
            if rag_obj is not None:
                self._rag_profile = rag_obj
            if rag_rt is not None:
                self._rag_runtime = rag_rt
            self._persist_session()
            return self.status()

    def logout(self, *, revoke_remote: bool = True, clear_saved_password: bool = False) -> dict[str, Any]:
        if self.startup_http is not None:
            self.startup_http.close()
        with self._lock:
            self._logging_out = True
            self._reply_session_revision += 1
            revision = self._reply_session_revision
        if revoke_remote and self.is_authenticated:
            try:
                self._request_json("POST", "/auth/logout", body={}, auth_required=True, timeout_seconds=5.0,
                                   expected_revision=revision)
            except PlatformClientError:
                pass
        with self._lock:
            if self._reply_session_revision != revision and not self._logging_out:
                return self.status()
            self._access_token = ""
            self._user = None
            self._ai_profile = None
            self._rag_profile = None
            self._rag_runtime = None
            self._clear_job_state()
            if clear_saved_password:
                self._saved_password = ""
                if self._saved_username:
                    self._recent_accounts[self._saved_username] = ""
            self._persist_session()
            out = self.status()
        out["ok"] = True
        return out

    def get_runtime_ai_config(self) -> dict[str, Any]:
        resp = self._request_json("GET", "/auth/runtime-ai-config", auth_required=True)
        ai_obj = _normalize_ai_profile(resp)
        if ai_obj is None:
            ai_obj = {
                "configured": False,
                "provider": "deepseek",
                "model": "deepseek-flash",
                "base_url": "",
                "key_masked": "",
                "masked_key": "",
                "source": "none",
            }
        raw_rag = _extract_raw_rag_payload(resp)
        rag_obj = _normalize_rag_profile(raw_rag)
        rag_rt = _extract_rag_runtime(raw_rag)
        with self._lock:
            self._ai_profile = ai_obj
            if rag_obj is not None:
                self._rag_profile = rag_obj
            if rag_rt is not None:
                self._rag_runtime = rag_rt
            self._persist_session()
        return ai_obj

    # ------------------------------------------------------------------ Unified AI Think Gateway

    def ai_think(
        self,
        scene: str,
        messages: list[dict[str, str]] | None = None,
        *,
        prompt: str = "",
        system_prompt: str | None = None,
        context: dict[str, Any] | None = None,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 1200,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        task_type = map_scene_to_task_type(scene)
        outbound_messages: list[dict[str, str]] | None = None
        if messages:
            outbound_messages = []
            has_system = any(str(m.get("role") or "") == "system" for m in messages if isinstance(m, dict))
            if system_prompt and not has_system:
                outbound_messages.append({"role": "system", "content": str(system_prompt)})
            for m in messages:
                if not isinstance(m, dict):
                    continue
                role = str(m.get("role") or "user").strip()
                content = str(m.get("content") or "")
                if role in ("system", "user", "assistant") and content:
                    outbound_messages.append({"role": role, "content": content})

        resolved_model = _normalize_platform_model_name(model) if model else None
        body: dict[str, Any] = {
            "task_type": task_type,
            "prompt": str(prompt or ""),
            "system_prompt": system_prompt,
            "messages": outbound_messages,
            "context": dict(context or {}),
            "model": resolved_model,
            "temperature": float(temperature),
            "max_tokens": max(16, min(int(max_tokens), 8192)),
        }
        resp = self._request_json(
            "POST",
            "/ai/think",
            body=body,
            auth_required=True,
            timeout_seconds=float(timeout_seconds or self.ai_timeout_seconds),
        )
        content = str(resp.get("content") or "")
        return {
            "ok": True,
            "task_type": str(resp.get("task_type") or task_type),
            "provider": str(resp.get("provider") or "deepseek"),
            "model": _normalize_platform_model_name(resp.get("model") or resolved_model),
            "content": content,
            "usage": resp.get("usage") if isinstance(resp.get("usage"), dict) else {},
            "latency_ms": int(resp.get("latency_ms") or 0),
            "log_id": resp.get("log_id"),
            "key_masked": str(resp.get("key_masked") or ""),
            "choices": [{"message": {"role": "assistant", "content": content}}],
        }

    # ------------------------------------------------------------------ Unified Selector, Mappings & Wordbooks

    def apply_job_readiness(self, mapping):
        """Return an effective mapping. Bindings survive if one or both actions are unavailable."""
        row = dict(mapping)
        job_id = row.get("cloud_job_id") or row.get("job_id")
        with self._lock:
            if job_id and self._selector_revision == self._reply_session_revision:
                selected = self._selector_jobs.get(str(job_id))
                # A binding identifies a company/job pair. Never silently
                # replace its owner when the catalog changes.
                wrong_company = (selected and row.get("company_id") is not None
                                 and str(row["company_id"]) != str(selected.get("company_id")))
                if wrong_company or (not selected and self._selector_complete):
                    row.update(mapping_invalid=True, wordbook_ready=False, rag_ready=False)
                elif selected:
                    row.pop("mapping_invalid", None)
                    row.update(selected)
        return gate_job_actions(row)

    def selector_knowledge_status(self) -> dict[str, Any]:
        revision = self.reply_session_stamp()[1]
        data = self._request_json("GET", "/selector/knowledge-status", auth_required=True)
        items = [row for row in data.get("items", []) if isinstance(row, list) and len(row) == 3
                 and type(row[0]) is int and type(row[1]) is int and row[1] >= 0 and type(row[2]) is bool]
        with self._lock:
            if revision != self._reply_session_revision:
                raise PlatformClientError("登录状态已变化", code="session_changed")
            if self._selector_revision == revision:
                for job_id, count, pending in items:
                    cached = self._selector_jobs.get(str(job_id))
                    if cached is not None:
                        cached["rag_ready"] = count > 0
        return {"items": items}

    def _selector_get(self, route, *, startup_timings, revision, **kwargs):
        if startup_timings is None:
            return self._request_json("GET", route, **kwargs)
        stage = {"/selector/catalog": "catalog", "/wordbooks/effective": "wordbooks",
                 "/mappings/daily": "mappings"}[route]
        started = time.monotonic()
        try:
            first, budget = (4., 8.) if stage == "wordbooks" else (3., 6.)
            network = getattr(startup_timings, "network", None)
            if self.startup_http is not None and network is not None:
                deadline = startup_timings.started + budget
                kwargs["startup_net"] = (stage, deadline, network.setdefault(stage, {}))
            return self._request_json("GET", route, timeout_seconds=min(first, self.timeout_seconds),
                                      expected_revision=revision, **kwargs)
        except Exception as exc:
            startup_timings[stage + "_failed"] = True
            if network is not None:
                metric = network.setdefault(stage, {})
                if not metric.get("error"):
                    code = getattr(exc, "code", "")
                    metric["error"] = (code if code in ("session_changed", "invalid_json")
                                       else "deadline" if isinstance(exc, TimeoutError) else "other")
            raise
        finally:
            startup_timings[stage + "_ms"] = round((time.monotonic() - started) * 1000)

    def get_selector_catalog(self, *, active_only: bool = True, include_paused: bool = False,
                             startup_timings=None) -> dict[str, Any]:
        revision = self.reply_session_stamp()[1]
        resp = self._selector_get(
            "/selector/catalog", startup_timings=startup_timings, revision=revision,
            query={"active_only": "true" if active_only and not include_paused else "false"},
            auth_required=True,
        )
        if not isinstance(resp.get("items"), list):
            raise PlatformClientError("岗位目录数据不完整，请重新刷新", code="invalid_catalog")
        items = resp["items"]
        if include_paused:
            # The server's all-status endpoint includes filled roles and inactive companies.
            visible = []
            for company in items:
                if not isinstance(company, dict) or company.get("status", "active") != "active":
                    continue
                jobs = [job for job in company.get("jobs") or []
                        if isinstance(job, dict) and job.get("status", "active") in ("active", "paused")]
                if jobs:
                    visible.append(dict(company, jobs=jobs))
            items = visible
        # The selector describes team publications. Resolve the current actor's
        # effective source by exact wordbook ID, independently of catalog order.
        try:
            wordbooks = getattr(startup_timings, "wordbooks", None)
            if wordbooks is None:
                effective = self._selector_get("/wordbooks/effective", startup_timings=startup_timings,
                                               revision=revision, auth_required=True)
            else:
                effective = wordbooks.result(timeout=startup_timings.remaining())
        except (PlatformClientError, TimeoutError):
            effective = {}
        by_id = {
            row["wordbook_id"]: row for row in (effective.get("items") or [])
            if isinstance(row, dict) and row.get("wordbook_id") is not None
        }
        for company in items:
            if not isinstance(company, dict):
                continue
            for job in company.get("jobs") or []:
                book = job.get("wordbook") if isinstance(job, dict) else None
                if not isinstance(book, dict):
                    continue
                info = by_id.get(book.get("id"), {})
                source = info.get("effective_source")
                label = (
                    info.get("published_version_label")
                    or info.get("version_label")
                    or info.get("active_version")
                    or book.get("published_version_label")
                    or book.get("version_label")
                    or book.get("active_version")
                )
                # The website normalises labels to ``vX.Y[@author]``; ``version`` is only
                # the integer revision counter and must never become ``v<n>`` in the UI.
                norm_lbl = normalize_wordbook_version_label(label)
                if norm_lbl:
                    book["version_label"] = norm_lbl
                    book["active_version"] = norm_lbl
                # No canonical label: leave the entry alone; the UI falls back to the website's
                # ``v1.0`` and never renders the integer ``version`` revision counter.
                if source in ("local_override", "personal_override") or info.get("has_my_override"):
                    book["effective_source"] = "personal_override"
                elif source == "team_published":
                    book["effective_source"] = source
        # The self-check's active-only list must not discard paused jobs from the editor.
        lookup = {}
        for company in items:
            if not isinstance(company, dict):
                continue
            for job in company.get("jobs") or []:
                if not isinstance(job, dict) or not job.get("job_id"):
                    continue
                book = job.get("wordbook") or {}
                rag = job.get("rag_sync") or {}
                lookup[str(job["job_id"])] = {
                    "company_id": company.get("company_id"), "company_name": company.get("company_name") or "",
                    "job_title": job.get("title") or "", "cloud_job_name": job.get("title") or "",
                    "wordbook_id": book.get("id"),
                    "wordbook_ready": bool(book.get("id")) and job.get("wordbook_ready") is not False,
                    "rag_ready": rag.get("rag_ready", job.get("rag_ready")) is True,
                }
        with self._lock:
            if (revision != self._reply_session_revision or
                    (hasattr(startup_timings, "can_apply") and not startup_timings.can_apply())):
                raise PlatformClientError("登录状态已变化", code="session_changed")
            if include_paused or self._selector_revision != revision:
                self._selector_jobs = {}
                self._selector_complete = include_paused
            self._selector_jobs.update(lookup)
            self._selector_revision = revision
        job_count = sum(len(comp.get("jobs") or []) for comp in items if isinstance(comp, dict))
        return {
            "items": items,
            "company_count": len(items),
            "job_count": job_count,
        }

    def confirm_daily_mapping(
        self,
        boss_account_label: str,
        boss_published_title: str,
        company_id: int | None,
        job_id: int,
        wordbook_id: int | None = None,
        reply_enabled: bool = True,
        *,
        mapping_date: str | None = None,
        boss_job_status: str | None = None,
        boss_city: str | None = None,
        boss_salary: str | None = None,
        viewed_me_count: int | None = None,
        chatted_count: int | None = None,
        interested_count: int | None = None,
    ) -> dict[str, Any]:
        label = str(boss_account_label or "").strip()
        title = str(boss_published_title or "").strip()
        if not label or not title:
            raise ValueError("boss_account_label_and_title_required")
        payload: dict[str, Any] = {
            "boss_account_label": label,
            "boss_published_title": title,
            "job_id": int(job_id),
            "reply_enabled": bool(reply_enabled),
        }
        if company_id is not None:
            payload["company_id"] = int(company_id)
        if wordbook_id is not None:
            payload["wordbook_id"] = int(wordbook_id)
        if mapping_date:
            payload["mapping_date"] = str(mapping_date).strip()
        if boss_job_status is not None and str(boss_job_status).strip():
            payload["boss_job_status"] = str(boss_job_status).strip()
        if boss_city is not None and str(boss_city).strip():
            payload["boss_city"] = str(boss_city).strip()
        if boss_salary is not None and str(boss_salary).strip():
            payload["boss_salary"] = str(boss_salary).strip()
        if viewed_me_count is not None:
            payload["viewed_me_count"] = max(0, int(viewed_me_count))
        if chatted_count is not None:
            payload["chatted_count"] = max(0, int(chatted_count))
        if interested_count is not None:
            payload["interested_count"] = max(0, int(interested_count))

        stamp = self.reply_session_stamp()
        try:
            resp = self._request_json("POST", "/mappings/daily", body=payload, auth_required=True, expected_revision=stamp[1])
        except PlatformClientError as exc:
            if exc.status_code in (404, 405):
                resp = self._request_json("POST", "/mappings", body=payload, auth_required=True, expected_revision=stamp[1])
            else:
                raise
        record = dict(resp)
        record.setdefault("boss_account_label", label)
        record.setdefault("boss_published_title", title)
        if company_id is not None:
            record.setdefault("company_id", int(company_id))
        record.setdefault("job_id", int(job_id))
        if wordbook_id is not None:
            record.setdefault("wordbook_id", int(wordbook_id))
        record.setdefault("reply_enabled", bool(reply_enabled))
        record.setdefault("mapping_date", str(mapping_date or _china_today_iso()))
        for meta_key in (
            "boss_job_status",
            "boss_city",
            "boss_salary",
            "viewed_me_count",
            "chatted_count",
            "interested_count",
        ):
            if meta_key in payload:
                record.setdefault(meta_key, payload[meta_key])
        with self._lock:
            if stamp != self.reply_session_stamp():
                raise PlatformClientError("登录状态已变化", code="session_changed")
            slot = self._mapping_slot(title, record)
            prev = dict(self._daily_mappings.get(slot) or {})
            for keep_key in ("auto_greet", "greet_target", "cloud_job_name", "boss_job_key", "boss_job_id",
                             "boss_account_id", "boss_original_title", "boss_display_title", "boss_title_aliases"):
                if keep_key in prev and keep_key not in record:
                    record[keep_key] = prev[keep_key]
            record["auto_reply"] = bool(record.get("reply_enabled", True))
            record.setdefault("cloud_job_id", record.get("job_id"))
            if record.get("job_title") and not record.get("cloud_job_name"):
                record["cloud_job_name"] = str(record["job_title"])
            self._active_mapping = dict(record)
            self._daily_mappings[slot] = dict(record)
            self._active_wordbook = None
            self._persist_session()
        return record

    def sync_daily_mappings_batch(
        self,
        items: list[dict[str, Any]],
        *,
        boss_account_label: str = "",
        mapping_date: str | None = None,
        enqueue_on_failure: bool = True,
    ) -> dict[str, Any]:
        """Batch upsert today's BOSS-to-cloud job mappings with live job metrics via ``POST /api/v1/mappings/batch``."""
        target_date = str(mapping_date or _china_today_iso()).strip()
        mapping_owner = self.candidate_name_scope()
        default_label = str(boss_account_label or "").strip() or "当前BOSS账号"
        normalized: list[dict[str, Any]] = []
        for raw in items or []:
            if not isinstance(raw, dict):
                continue
            title = str(raw.get("boss_published_title") or raw.get("boss_job_title") or "").strip()
            raw_job_id = raw.get("job_id") if raw.get("job_id") is not None else raw.get("unified_job_id")
            if not title or raw_job_id is None:
                continue
            raw_comp_id = raw.get("company_id") if raw.get("company_id") is not None else raw.get("unified_company_id")
            entry: dict[str, Any] = {
                "mapping_date": str(raw.get("mapping_date") or target_date).strip(),
                "boss_account_label": str(raw.get("boss_account_label") or default_label).strip() or default_label,
                "boss_published_title": title,
                "boss_job_title": title,
                "job_id": int(raw_job_id),
                "unified_job_id": int(raw_job_id),
                "reply_enabled": bool(raw.get("reply_enabled", True)),
                "auto_reply_enabled": bool(raw.get("reply_enabled", True)),
            }
            if raw_comp_id is not None:
                entry["company_id"] = int(raw_comp_id)
                entry["unified_company_id"] = int(raw_comp_id)
            if raw.get("wordbook_id") is not None:
                entry["wordbook_id"] = int(raw["wordbook_id"])
            if raw.get("boss_job_status") is not None and str(raw.get("boss_job_status")).strip():
                entry["boss_job_status"] = str(raw["boss_job_status"]).strip()
            if raw.get("boss_city") is not None and str(raw.get("boss_city")).strip():
                entry["boss_city"] = str(raw["boss_city"]).strip()
            if raw.get("boss_salary") is not None and str(raw.get("boss_salary")).strip():
                entry["boss_salary"] = str(raw["boss_salary"]).strip()
            if raw.get("viewed_me_count") is not None:
                entry["viewed_me_count"] = max(0, int(raw["viewed_me_count"]))
            if raw.get("chatted_count") is not None:
                entry["chatted_count"] = max(0, int(raw["chatted_count"]))
            if raw.get("interested_count") is not None:
                entry["interested_count"] = max(0, int(raw["interested_count"]))
            normalized.append(entry)

        if not normalized:
            return {"ok": True, "count": 0, "items": []}

        body = {
            "mapping_date": target_date,
            "boss_account_label": default_label,
            "items": normalized,
        }
        try:
            resp = self._request_json("POST", "/mappings/batch", body=body, auth_required=True,
                                      candidate_owner=mapping_owner or None)
            resp_items = resp.get("items") if isinstance(resp.get("items"), list) else normalized
        except PlatformClientError as exc:
            if exc.status_code not in (404, 405):
                if enqueue_on_failure and exc.retryable:
                    self._enqueue_retry("daily_mappings_batch", body, str(exc), candidate_owner=mapping_owner)
                    return {"ok": False, "queued": True, "count": 0, "error": str(exc), "code": exc.code}
                raise
            resp_items = []
            for item in normalized:
                resp_items.append(
                    self.confirm_daily_mapping(
                        boss_account_label=item["boss_account_label"],
                        boss_published_title=item["boss_published_title"],
                        company_id=item.get("company_id"),
                        job_id=item["job_id"],
                        wordbook_id=item.get("wordbook_id"),
                        reply_enabled=bool(item.get("reply_enabled", True)),
                        mapping_date=item.get("mapping_date"),
                        boss_job_status=item.get("boss_job_status"),
                        boss_city=item.get("boss_city"),
                        boss_salary=item.get("boss_salary"),
                        viewed_me_count=item.get("viewed_me_count"),
                        chatted_count=item.get("chatted_count"),
                        interested_count=item.get("interested_count"),
                    )
                )
            resp = {"ok": True, "count": len(resp_items), "items": resp_items}

        with self._lock:
            if mapping_owner != self.candidate_name_scope():
                raise PlatformClientError("岗位同步账号已切换", code="candidate_owner_changed")
            for item in resp_items:
                if isinstance(item, dict) and item.get("boss_published_title") and item.get("job_id") is not None:
                    t_key = str(item["boss_published_title"]).strip()
                    slot = self._cloud_mapping_slot(t_key, item)
                    if slot is None:
                        continue
                    prev = dict(self._daily_mappings.get(slot) or {})
                    merged_item = {**prev, **item}
                    merged_item["auto_reply"] = bool(merged_item.get("auto_reply", merged_item.get("reply_enabled", True)))
                    merged_item["reply_enabled"] = bool(merged_item["auto_reply"])
                    merged_item["cloud_job_id"] = merged_item.get("job_id")
                    self._daily_mappings[slot] = merged_item
            self._persist_session()
        return {"ok": True, "count": len(resp_items), **resp}

    def remove_local_job_card(self, key: str, title: str, label: str) -> None:
        """Forget only this local binding. Never call the BOSS/cloud job APIs."""
        with self._lock:
            def matches(row):
                if not row:
                    return False
                if row.get("boss_job_key"):
                    return row["boss_job_key"] == key
                return not key.startswith("manual:") and row.get("boss_published_title") == title

            removed = [t for t, row in self._daily_mappings.items() if matches(row)]
            for t in removed:
                del self._daily_mappings[t]
            if matches(self._active_mapping):
                self._active_mapping = None
                self._active_wordbook = None
            tokens = {key, *("title:" + t for t in removed)}
            self._job_sort_order = [item for item in self._job_sort_order if item not in tokens]
            self._persist_session()

    def _upgrade_job_labels(self, user):
        """Fold legacy placeholders only inside the verified platform owner's inventory."""
        label = platform_job_label(user)
        if label == "当前BOSS账号":
            return
        current = {r.get("boss_published_title"): r for r in self._daily_mappings.values()
                   if r.get("boss_account_label") == label and not r.get("boss_account_id")}
        for slot, row in list(self._daily_mappings.items()):
            if row.get("boss_account_label") != "当前BOSS账号" or row.get("boss_account_id"):
                continue
            title = row.get("boss_published_title")
            newer = current.get(title)
            if newer is not None:
                a, b = boss_native_job_id(row), boss_native_job_id(newer)
                if (a and b and a != b) or any(str(row.get(k)) != str(newer.get(k))
                                              for k in ("company_id", "job_id")):
                    continue
                # An explicit local edit takes precedence over cloud-only defaults.
                if row.get("boss_original_title") and not newer.get("boss_original_title"):
                    newer.update(row, boss_account_label=label)
                del self._daily_mappings[slot]
            else:
                row["boss_account_label"] = label
                current[title] = row
        active = self._active_mapping
        if active and not active.get("boss_account_id") and active.get("boss_account_label") == "当前BOSS账号":
            active["boss_account_label"] = label

    def _mapping_slot(self, title, row):
        """Keep distinct cards even when BOSS displays the same title."""
        key = listing_key(row)
        compatible = [(slot, item) for slot, item in self._daily_mappings.items()
                      if mapping_account_matches(item, row)]
        for slot, item in compatible:
            if listing_key(item) == key:
                return slot
        for slot, item in compatible:
            if item.get("boss_published_title") == title and (
                    key.startswith("title:") or listing_key(item).startswith("title:")):
                return slot
        if title not in self._daily_mappings:
            return title
        return "listing:" + archive_id("boss-job", str(row.get("boss_account_id") or ""), key)

    def _cloud_mapping_slot(self, title, row):
        if row.get("boss_account_label") == "当前BOSS账号" and not row.get("boss_account_id"):
            row["boss_account_label"] = platform_job_label(self._user)
        slot = self._mapping_slot(title, row)
        prev = self._daily_mappings.get(slot) or {}
        # A cloud row may lack native IDs. It cannot reactivate a locally
        # detached job or silently transfer its switches to a different binding.
        if prev.get("boss_original_title"):
            for key in ("job_id", "company_id", "boss_job_id"):
                if row.get(key) is not None and str(row[key]) != str(prev.get(key)):
                    return None
        if not prev and not boss_native_job_id(row):
            for saved in self._daily_mappings.values():
                if (title in (saved.get("boss_title_aliases") or ())
                        and mapping_account_matches(saved, row)):
                    return None
        return slot

    def save_local_job_configs(
        self,
        configs: list[dict[str, Any]],
        *,
        active_title: str | None = None,
        preserve_order: bool = False,
    ) -> list[dict[str, Any]]:
        """Persist per-job multi-select hosting configs (auto_reply, auto_greet, greet_target, cloud binding)."""
        saved: list[dict[str, Any]] = []
        new_order_keys: list[str] = []
        with self._lock:
            self._upgrade_job_labels(self._user)
            for sort_idx, cfg in enumerate(configs or []):
                if not isinstance(cfg, dict):
                    continue
                title = str(cfg.get("boss_published_title") or "").strip()
                if not title:
                    continue
                if cfg.get("boss_account_label") == "当前BOSS账号" and not cfg.get("boss_account_id"):
                    cfg = dict(cfg, boss_account_label=platform_job_label(self._user))
                slot = self._mapping_slot(title, cfg)
                prev = dict(self._daily_mappings.get(slot) or {})
                native = boss_native_job_id(cfg)
                if native and boss_native_job_id(prev) not in ("", native):
                    prev = {}
                key = str(cfg.get("boss_job_key") or "")
                def same_listing(other):
                    prior_id = boss_native_job_id(other)
                    if native and prior_id:
                        return native == prior_id
                    return key == other.get("boss_job_key")
                if key and cfg.get("boss_original_title"):
                    # Retire the prior title of this exact listing, never another
                    # listing mapped to the same cloud knowledge base.
                    for old_slot, old in list(self._daily_mappings.items()):
                        if (old_slot != slot and same_listing(old)
                                and mapping_account_matches(old, cfg)
                                and (native or not old.get("boss_account_id") or cfg.get("boss_account_id"))):
                            del self._daily_mappings[old_slot]
                merged = {**prev, **cfg}
                merged["boss_published_title"] = title
                merged["sort_order"] = prev.get("sort_order", cfg.get("sort_order", sort_idx)) if preserve_order else sort_idx
                b_key = str(merged.get("boss_job_key") or f"title:{title}").strip()
                if b_key and b_key not in new_order_keys:
                    new_order_keys.append(b_key)
                t_tok = f"title:{title}"
                if t_tok not in new_order_keys:
                    new_order_keys.append(t_tok)
                if merged.get("cloud_job_id") is not None and merged.get("job_id") is None:
                    merged["job_id"] = int(merged["cloud_job_id"])
                elif merged.get("job_id") is not None:
                    merged["job_id"] = int(merged["job_id"])
                    merged["cloud_job_id"] = int(merged["job_id"])
                if merged.get("cloud_job_name") and not merged.get("job_title"):
                    merged["job_title"] = str(merged["cloud_job_name"])
                elif merged.get("job_title") and not merged.get("cloud_job_name"):
                    merged["cloud_job_name"] = str(merged["job_title"])
                auto_reply = bool(merged.get("auto_reply", merged.get("reply_enabled", False)))
                merged["auto_reply"] = auto_reply
                merged["reply_enabled"] = auto_reply
                merged["auto_greet"] = bool(merged.get("auto_greet", False))
                merged["greet_target"] = max(0, int(merged.get("greet_target") or 0))
                self._daily_mappings[slot] = merged
                active = self._active_mapping or {}
                if (mapping_account_matches(active, cfg) and
                        (active.get("boss_published_title") == title or
                         same_listing(active))):
                    self._active_mapping = dict(merged) if merged.get("job_id") else None
                saved.append(dict(merged))
            if new_order_keys and not preserve_order:
                for prev_k in self._job_sort_order:
                    if prev_k not in new_order_keys:
                        new_order_keys.append(prev_k)
                self._job_sort_order = new_order_keys
            selected = next((m for m in saved if m.get("boss_published_title") == active_title
                             and m.get("job_id") is not None), None)
            if selected:
                self._active_mapping = dict(selected)
                self._active_wordbook = None
            self._persist_session()
        return saved

    def closed_month_titles(self, person, month):
        with self._lock:
            snapshot = getattr(self, "_closed_month_jobs", None)
            if (snapshot and snapshot[:2] == (self.reply_session_stamp(), month)
                    and person == self.operation_person_stamp() and person[0]):
                return snapshot[2]
            return ()

    def restore_cloud_bindings(self, jobs, label, person):
        """Use the latest saved binding of this platform user for each unique open title."""
        from collections import Counter
        counts = Counter(str(j.get("title") or j.get("boss_published_title") or "").strip() for j in jobs)
        with self._lock:
            if (not self._recent_cloud_jobs or self._recent_cloud_jobs[0] != self.reply_session_stamp()
                    or person != self.operation_person_stamp() or not person[0]):
                return 0
            restored = 0
            for title, count in counts.items():
                row = self._recent_cloud_jobs[1].get(title)
                if not row or not title or count != 1 or row.get("job_status") in ("deleted", "closed", "disabled"):
                    continue
                if self.apply_job_readiness(row).get("mapping_invalid"):
                    continue
                local = [r for r in self._daily_mappings.values()
                         if r.get("boss_published_title") == title and r.get("job_id")]
                if local:
                    continue
                item = {**row, "boss_account_label": label}
                slot = self._mapping_slot(title, item)
                previous = self._daily_mappings.get(slot, {})
                if previous.get("boss_original_title") and previous.get("job_id") is None:
                    continue  # Explicitly detached here.
                self._daily_mappings[slot] = {**previous, **item, "cloud_job_id": item["job_id"],
                    "cloud_job_name": item.get("job_title") or item.get("mapped_job_title") or "",
                    "auto_reply": False, "reply_enabled": False, "auto_reply_enabled": False,
                    "auto_greet": False, "auto_followup": False, "greet_target": 0}
                restored += 1
            if restored:
                self._persist_session()
            return restored

    def get_daily_mappings(self, *, mapping_date: str | None = None, startup_timings=None) -> dict[str, Any]:
        """Stage this user's latest bindings for the open list, or read an explicit date."""
        target_date = str(mapping_date or _china_today_iso()).strip()
        source = "local_cache"
        stamp = self.reply_session_stamp()
        if self.is_authenticated and not self._offline_mode:
            with self._lock:
                baseline = ({title: dict(row) for title, row in self._daily_mappings.items()}
                            if startup_timings is not None else None)
            try:
                uid = (self.user or {}).get("id")
                # An undated user-scoped read includes previous days and works on a new PC.
                query = {"recruiter_id": uid} if uid else {}
                if mapping_date or not uid:
                    query["mapping_date"] = target_date
                resp = self._selector_get(
                    "/mappings/daily", startup_timings=startup_timings, revision=stamp[1],
                    query=query,
                    auth_required=True,
                )
                raw_items = resp.get("items") if isinstance(resp.get("items"), list) else (
                    resp.get("data") if isinstance(resp.get("data"), list) else []
                )
                with self._lock:
                    if stamp != self.reply_session_stamp():
                        raise PlatformClientError("登录状态已变化", code="session_changed")
                    if baseline is not None and target_date != _china_today_iso():
                        raise PlatformClientError("日期已变化", code="date_changed")
                    if hasattr(startup_timings, "can_apply"):
                        if not startup_timings.can_apply():
                            raise PlatformClientError("自检状态已变化", code="session_changed")
                        if not (isinstance(resp.get("items"), list) or isinstance(resp.get("data"), list)):
                            raise PlatformClientError("映射数据不完整", code="invalid_mappings")
                    if uid:
                        raw_items = [r for r in raw_items if isinstance(r, dict)
                                     and str(r.get("recruiter_id", r.get("recruiter_user_id", uid))) == str(uid)]
                    if uid and not mapping_date:
                        # API order is most recent date then latest edit. Keep only the first
                        # binding per BOSS title and never import another user's switches.
                        recent = {}
                        today_rows = []
                        for row in raw_items:
                            title = str(row.get("boss_published_title") or "").strip()
                            if not title or not row.get("job_id") or (row.get("mapping_date") or "") > target_date:
                                continue
                            if row.get("mapping_date") and (row.get("recruiter_id") or row.get("recruiter_user_id")):
                                recent.setdefault(title, row)
                            else:
                                today_rows.append(row)
                        self._recent_cloud_jobs = (stamp, recent)
                        # Only live observations from this platform user count for a
                        # closed month. Never restore a historical row into today's editor.
                        if target_date.endswith("-01"):
                            month = (date.fromisoformat(target_date) - timedelta(days=1)).isoformat()[:7]
                            titles = dict.fromkeys(
                                str(row.get("boss_published_title") or "").strip() for row in raw_items
                                if str(row.get("mapping_date") or "").startswith(month + "-")
                                and str(row.get("recruiter_id") or row.get("recruiter_user_id")) == str(uid)
                                and row.get("boss_job_status") in ("开放中", "招聘中", "在招", "active"))
                            self._closed_month_jobs = (stamp, month, tuple(t for t in titles if 0 < len(t) <= 180))
                        raw_items = today_rows
                    if hasattr(startup_timings, "can_apply"):
                        startup_timings.raw_mappings = {
                            "source": "cloud", "mapping_date": target_date, "items": raw_items,
                        }
                    for item in raw_items:
                        if not isinstance(item, dict):
                            continue
                        title = str(item.get("boss_published_title") or "").strip()
                        if title and item.get("job_id") is not None:
                            # A late startup response must not overwrite an intervening edit.
                            slot = self._cloud_mapping_slot(title, item)
                            if slot is None or (baseline is not None and baseline.get(slot) != self._daily_mappings.get(slot)):
                                continue
                            prev = dict(self._daily_mappings.get(slot) or {})
                            merged_item = {**prev, **item}
                            # Follow-up permission is local and specific to this binding.
                            if prev and str(prev.get("job_id")) != str(item["job_id"]):
                                merged_item["auto_followup"] = False
                            elif "auto_followup" in prev:
                                merged_item["auto_followup"] = prev["auto_followup"]
                            if "auto_reply" not in prev:
                                merged_item["auto_reply"] = bool(item.get("reply_enabled", True))
                            else:
                                merged_item["reply_enabled"] = bool(merged_item["auto_reply"])
                            merged_item["cloud_job_id"] = item["job_id"]
                            if item.get("job_title") or item.get("mapped_job_title"):
                                merged_item["cloud_job_name"] = str(item.get("job_title") or item["mapped_job_title"])
                            self._daily_mappings[slot] = merged_item
                    if self._daily_mappings:
                        self._persist_session()
                source = "cloud"
            except PlatformClientError as exc:
                if hasattr(startup_timings, "can_apply") or exc.status_code not in (403, 404, 405):
                    raise
        with self._lock:
            items = self.daily_mappings_list()
        return {
            "ok": True,
            "source": source,
            "mapping_date": target_date,
            "count": len(items),
            "items": items,
            "active_mapping": self.active_mapping,
        }

    def sync_boss_region(self, city, district, areas, *, person):
        """PUT is a complete snapshot. Never truncate or drop an invalid area."""
        values = [str(v).strip() if isinstance(v, str) else "" for v in (city, district, *areas)]
        for i, value in enumerate(values):
            if (not value or value == "不限" or len(value) > (40 if i < 2 else 80)
                    or not re.fullmatch(r"[\w\u3400-\u9fff·•（）() .&/＋+\-－、]+", value)
                    or re.search(r"\d{7,}", value)):
                raise PlatformClientError("区域名称校验未通过", code="invalid_region")
        names = list(dict.fromkeys(values[2:]))
        if not 1 <= len(names) <= 300:
            raise PlatformClientError("商圈数量校验未通过", code="invalid_region")
        if not person or not person[0] or person != self.operation_person_stamp():
            raise PlatformClientError("登录状态已变化", code="operation_person_changed")
        response = self._request_json("PUT", "/boss-regions",
                                      body={"city": values[0], "district": values[1], "areas": names},
                                      operation_person=person, timeout_seconds=5)
        if type(response.get("count")) is not int or response["count"] != len(names):
            raise PlatformClientError("服务端未确认完整商圈数量", code="region_count_mismatch")
        return response

    def schedule_boss_region_sync(self, city, district, areas, *, person, log):
        # Only a verified region reaches here. No network wait inside the UI lock.
        # Serialize snapshots and keep the latest one for each owner/district.
        key = (person, city, district)
        with self._region_lock:
            self._region_pending[key] = (tuple(areas), log)
            if self._region_worker_active:
                return
            self._region_worker_active = True
            try:
                threading.Thread(target=self._drain_boss_regions, name="boss-region-sync", daemon=True).start()
            except Exception:
                self._region_worker_active = False
                self._region_pending.pop(key, None)
                raise

    def _drain_boss_regions(self):
        while True:
            with self._region_lock:
                if not self._region_pending:
                    self._region_worker_active = False
                    return
                key = next(iter(self._region_pending))
                names, log = self._region_pending.pop(key)
            person, city, district = key
            started = time.monotonic()
            for attempt in (1, 2):
                try:
                    result = self.sync_boss_region(city, district, names, person=person)
                    message = f"团队商圈同步成功 count={result['count']}"
                    level = "info"
                    break
                except Exception as exc:
                    status = exc.status_code if isinstance(exc, PlatformClientError) else None
                    code = exc.code if isinstance(exc, PlatformClientError) else ""
                    transient = (isinstance(exc, (TimeoutError, OSError)) or code == "network_error"
                                 or status in (408, 500, 502, 503, 504))
                    if attempt == 1 and transient:
                        time.sleep(.6)
                        with self._region_lock:
                            if key not in self._region_pending:
                                continue
                    # Never include response bodies, tenant/account data or raw exceptions.
                    why = {401: "登录已失效", 403: "请核对组织和草稿权限", 404: "接口未找到",
                           405: "接口不支持写入", 422: "商圈数据未通过校验",
                           429: "接口限流"}.get(status)
                    if not why:
                        why = {"invalid_region": "本地商圈数据未通过校验",
                               "operation_person_changed": "登录状态已变化",
                               "region_count_mismatch": "服务端确认数量不一致",
                               "invalid_json": "响应格式异常"}.get(code, "网络或服务暂不可用" if transient else "请求异常")
                    level = "warning"
                    message = f"区域已核对，团队商圈同步失败（{why}） http={status or 0} count={len(names)}"
                    break
            try:
                log(level, f"{message} attempts={attempt} elapsed_ms={round(1000*(time.monotonic()-started))}")
            except Exception:
                pass  # The loop may already have stopped.

    def sync_wordbooks(
        self,
        *,
        company_id: int | None = None,
        job_id: int | None = None,
    ) -> dict[str, Any]:
        """Pull effective cloud wordbooks (team published + current recruiter local overrides)."""
        try:
            resp = self._request_json("GET", "/wordbooks/effective", auth_required=True)
            items = resp.get("items") if isinstance(resp.get("items"), list) else []
            source = "effective"
        except PlatformClientError as exc:
            if exc.status_code not in (403, 404):
                raise
            query: dict[str, Any] = {}
            if company_id is not None:
                query["company_id"] = int(company_id)
            if job_id is not None:
                query["job_id"] = int(job_id)
            resp = self._request_json("GET", "/wordbooks", query=query, auth_required=True)
            raw_items = resp.get("items") if isinstance(resp.get("items"), list) else []
            items = [
                {
                    "wordbook_id": w.get("id"),
                    "code": w.get("code", ""),
                    "title": w.get("title", ""),
                    "company_id": w.get("company_id"),
                    "job_id": w.get("job_id"),
                    "company_name": w.get("company_name", ""),
                    "job_title": w.get("job_title", ""),
                    "effective_source": "local_override" if w.get("has_my_override") else "team_published",
                    "published_version": w.get("published_version") or w.get("version", 1),
                    "version_label": (
                        w.get("published_version_label")
                        or w.get("version_label")
                        or w.get("active_version")
                        or ""
                    ),
                    "active_version": (
                        w.get("active_version")
                        or w.get("published_version_label")
                        or w.get("version_label")
                        or ""
                    ),
                    "override_base_version": None,
                    "has_newer_team_version": False,
                    "effective_config_json": w.get("config_json") or {},
                    "effective_markdown": w.get("rendered_markdown") or "",
                    "published_config_json": w.get("config_json") or {},
                    "published_markdown": w.get("rendered_markdown") or "",
                    "override_note": "",
                }
                for w in raw_items
                if isinstance(w, dict)
            ]
            source = "wordbooks"

        if company_id is not None:
            items = [i for i in items if i.get("company_id") in (None, int(company_id))]
        if job_id is not None:
            items = [i for i in items if i.get("job_id") in (None, int(job_id))]

        enriched_items: list[dict[str, Any]] = []
        changed_wordbooks: list[dict[str, Any]] = []
        any_version_changed = False
        any_personal_override = False
        for raw_item in items:
            if not isinstance(raw_item, dict):
                continue
            item = dict(raw_item)
            wb_id = item.get("wordbook_id") if item.get("wordbook_id") is not None else item.get("id")
            item_job_id = item.get("job_id")
            pub_ver, ver_label = _extract_wordbook_version_meta(item)
            eff_source = str(item.get("effective_source") or "").strip().lower()
            has_personal = bool(
                eff_source in ("local_override", "personal_override")
                or item.get("has_my_override")
                or item.get("is_personal_override")
                or item.get("has_personal_override")
                or isinstance(item.get("personal_override"), dict)
                or isinstance(item.get("my_override"), dict)
            )
            ov_base = item.get("override_base_version")
            has_newer = bool(
                item.get("has_newer_team_version")
                or (has_personal and ov_base is not None and pub_ver > int(ov_base))
            )
            ver_check = self._record_and_check_wordbook_version(
                wordbook_id=int(wb_id) if wb_id is not None else None,
                job_id=int(item_job_id) if item_job_id is not None else None,
                published_version=pub_ver,
                version_label=ver_label,
            )
            item["published_version"] = pub_ver
            item["version_label"] = ver_label
            item["active_version"] = ver_label
            item["override_base_version_label"] = _wordbook_override_base_label(item, ov_base) or (
                ver_label if (ov_base is None or int(ov_base) == pub_ver) else ""
            )
            item["version_changed"] = bool(ver_check["version_changed"])
            item["previous_published_version"] = ver_check["previous_published_version"]
            item["previous_version_label"] = ver_check["previous_version_label"]
            item["has_personal_override"] = has_personal
            item["is_personal_override"] = has_personal
            item["has_newer_team_version"] = has_newer
            try:
                import hr_job as _hr_job_mod

                item["list_filters"] = _hr_job_mod.extract_wordbook_list_filters(item)
            except Exception:
                pass
            if item["version_changed"]:
                any_version_changed = True
            if has_personal:
                any_personal_override = True
            if item["version_changed"] or has_newer:
                changed_wordbooks.append(
                    {
                        "wordbook_id": int(wb_id) if wb_id is not None else None,
                        "job_id": int(item_job_id) if item_job_id is not None else None,
                        "title": str(item.get("title") or "").strip(),
                        "job_title": str(item.get("job_title") or "").strip(),
                        "published_version": pub_ver,
                        "version_label": ver_label,
                        "previous_published_version": ver_check["previous_published_version"],
                        "previous_version_label": ver_check["previous_version_label"],
                        "version_changed": bool(item["version_changed"]),
                        "has_personal_override": has_personal,
                        "has_newer_team_version": has_newer,
                    }
                )
            with self._lock:
                if self._active_wordbook is not None:
                    act_wb_id = self._active_wordbook.get("wordbook_id")
                    act_job_id = self._active_wordbook.get("job_id")
                    if (wb_id is not None and act_wb_id == int(wb_id)) or (
                        item_job_id is not None and act_job_id == int(item_job_id)
                    ):
                        self._active_wordbook["published_version"] = pub_ver
                        self._active_wordbook["version_label"] = ver_label
                        self._active_wordbook["active_version"] = ver_label
                        self._active_wordbook["has_personal_override"] = has_personal
                        self._active_wordbook["is_personal_override"] = has_personal
                        self._active_wordbook["has_newer_team_version"] = has_newer
                        if item["version_changed"]:
                            self._active_wordbook["version_changed"] = True
                            self._active_wordbook["previous_published_version"] = ver_check["previous_published_version"]
                            self._active_wordbook["previous_version_label"] = ver_check["previous_version_label"]
            enriched_items.append(item)

        return {
            "ok": True,
            "source": source,
            "count": len(enriched_items),
            "items": enriched_items,
            "version_changed": any_version_changed,
            "has_personal_override": any_personal_override,
            "changed_wordbooks": changed_wordbooks,
            "synced_at": _utc_now_iso(),
        }

    @staticmethod
    def _extract_wordbook_markdown_and_source(
        item: dict[str, Any],
    ) -> tuple[str, bool, int, int | None, bool, str, dict[str, Any]]:
        """Extract effective markdown prioritizing personal_override / my_override over published vN."""
        published_version = int(item.get("published_version") or item.get("version") or 1)
        override_base_version: int | None = item.get("override_base_version")
        has_newer = bool(item.get("has_newer_team_version", False))
        override_note = str(item.get("override_note") or "").strip()

        for override_key in ("personal_override", "my_override"):
            ov = item.get(override_key)
            if isinstance(ov, dict):
                ov_md = str(
                    ov.get("rendered_markdown")
                    or ov.get("effective_markdown")
                    or ov.get("markdown")
                    or ""
                ).strip()
                if ov_md:
                    ov_base = ov.get("base_version", override_base_version)
                    ov_newer = bool(
                        ov.get(
                            "has_newer_team_version",
                            (int(ov_base) < published_version) if ov_base is not None else has_newer,
                        )
                    )
                    ov_note = str(ov.get("note") or override_note).strip()
                    ov_cfg = dict(ov.get("config_json")) if isinstance(ov.get("config_json"), dict) else {}
                    if isinstance(ov.get("list_filters"), dict) and "list_filters" not in ov_cfg:
                        ov_cfg["list_filters"] = dict(ov["list_filters"])
                    elif isinstance(item.get("list_filters"), dict) and "list_filters" not in ov_cfg:
                        ov_cfg["list_filters"] = dict(item["list_filters"])
                    return (
                        ov_md,
                        True,
                        published_version,
                        int(ov_base) if ov_base is not None else None,
                        ov_newer,
                        ov_note,
                        ov_cfg,
                    )

        direct_override_md = str(
            item.get("personal_override_markdown") or item.get("my_override_markdown") or ""
        ).strip()
        if direct_override_md:
            cfg = item.get("effective_config_json") or item.get("config_json") or {}
            return (
                direct_override_md,
                True,
                published_version,
                int(override_base_version) if override_base_version is not None else None,
                has_newer,
                override_note,
                cfg if isinstance(cfg, dict) else {},
            )

        eff_source = str(item.get("effective_source") or "").strip().lower()
        is_personal = eff_source in ("personal_override", "local_override") or bool(item.get("has_my_override"))
        if is_personal:
            md = str(
                item.get("effective_markdown")
                or item.get("rendered_markdown")
                or item.get("published_markdown")
                or ""
            ).strip()
            cfg = item.get("effective_config_json") or item.get("config_json") or {}
            return (
                md,
                True,
                published_version,
                int(override_base_version) if override_base_version is not None else None,
                has_newer,
                override_note,
                cfg if isinstance(cfg, dict) else {},
            )

        published_md = str(
            item.get("published_markdown")
            or item.get("rendered_markdown")
            or item.get("effective_markdown")
            or ""
        ).strip()
        raw_cfg = item.get("published_config_json") or item.get("config_json") or item.get("effective_config_json") or {}
        cfg = dict(raw_cfg) if isinstance(raw_cfg, dict) else {}
        if isinstance(item.get("list_filters"), dict) and "list_filters" not in cfg:
            cfg["list_filters"] = dict(item["list_filters"])
        elif isinstance(item.get("config"), dict) and isinstance(item["config"].get("list_filters"), dict) and "list_filters" not in cfg:
            cfg["list_filters"] = dict(item["config"]["list_filters"])
        return (
            published_md,
            False,
            published_version,
            None,
            False,
            "",
            cfg,
        )

    @staticmethod
    def _compile_hr_compatible_markdown(
        markdown: str,
        *,
        config_json: dict[str, Any] | None = None,
        title: str = "",
        job_title: str = "",
    ) -> str:
        """Ensure cached cloud wordbook markdown is parseable by ``hr_job.parse``."""
        import hr_job

        cfg = config_json if isinstance(config_json, dict) else {}
        norm_lf = hr_job.extract_wordbook_list_filters(cfg)
        lf_comment = f"<!-- boss_list_filters: {json.dumps(norm_lf, ensure_ascii=False, sort_keys=True)} -->"

        raw = str(markdown or "").strip()
        if raw and hr_job.is_hr(raw):
            try:
                hr_job.parse(raw)
                # A stale cached comment must not supersede the effective cloud region.
                if isinstance(cfg.get("list_filters"), dict):
                    raw = hr_job._LIST_FILTERS_COMMENT_RE.sub("", raw).rstrip()
                if "<!-- boss_list_filters:" not in raw:
                    return f"{raw}\n\n{lf_comment}\n"
                return raw
            except Exception:
                pass
        meta = cfg.get("meta") if isinstance(cfg.get("meta"), dict) else {}
        card = cfg.get("card_screening") if isinstance(cfg.get("card_screening"), dict) else {}
        resume = cfg.get("resume_screening") if isinstance(cfg.get("resume_screening"), dict) else {}
        runtime = cfg.get("runtime_rules") if isinstance(cfg.get("runtime_rules"), dict) else {}
        ai_cfg = cfg.get("ai_review") if isinstance(cfg.get("ai_review"), dict) else {}

        _TOGGLE_PLACEHOLDERS = frozenset({"开", "关", "（无）", "(无)", "无", "none", "null", "-"})

        def _extract_kw_list(values: Any) -> list[str]:
            if isinstance(values, str):
                raw_items = [x.strip() for x in re.split(r"[、，,；;\n]+", values) if x.strip()]
            elif isinstance(values, list):
                raw_items = values
            else:
                return []
            cleaned: list[str] = []
            for v in raw_items:
                if isinstance(v, dict):
                    kw = str(v.get("keyword") or v.get("word") or v.get("text") or "").strip()
                else:
                    kw = str(v or "").strip()
                if kw and kw.lower() not in _TOGGLE_PLACEHOLDERS:
                    cleaned.append(kw)
            return list(dict.fromkeys(cleaned))

        def _join_kw(values: Any) -> str:
            return "、".join(_extract_kw_list(values))

        heading = (
            str(job_title or meta.get("job_title") or title or "").strip()
            or "云端岗位词库"
        )
        card_inc = _join_kw(card.get("include_keywords"))
        card_veto = _join_kw(card.get("veto_keywords"))

        ab = resume.get("ab_groups") if isinstance(resume.get("ab_groups"), dict) else {}
        resume_lines: list[str] = []
        non_empty_groups: list[str] = []
        for group_key in sorted(ab.keys()):
            joined = _join_kw(ab.get(group_key))
            if joined:
                norm_key = str(group_key).strip().upper()
                if re.fullmatch(r"[A-Z][0-9]*", norm_key):
                    resume_lines.append(f"{norm_key}：{joined}")
                    non_empty_groups.append(norm_key)
        # Support A1+B1/B2 formula convention when B1 and B2 are both present alongside A1
        if len(non_empty_groups) >= 2:
            if set(non_empty_groups) == {"A1", "B1", "B2"}:
                resume_lines.append("匹配方式：A1+B1/B2")
            elif "A1" in non_empty_groups and any(k.startswith("B") for k in non_empty_groups):
                b_keys = [k for k in non_empty_groups if k.startswith("B")]
                other_keys = [k for k in non_empty_groups if k != "A1" and not k.startswith("B")]
                parts = ["A1", "/".join(b_keys)] + other_keys
                resume_lines.append(f"匹配方式：{'+'.join(parts)}")
        if not resume_lines:
            plain_inc = _join_kw(resume.get("include_keywords"))
            if plain_inc:
                resume_lines.append(plain_inc)
        deduct_list = _extract_kw_list(resume.get("deduct_keywords"))
        veto_list = _extract_kw_list(resume.get("veto_keywords"))
        resume_deduct = "、".join(dict.fromkeys(deduct_list + veto_list))

        view_sec = max(0, int(runtime.get("resume_view_seconds_min", 8) or 0))
        rest_sec = max(0, int(runtime.get("rest_seconds", 30) or 0))
        coworker_days = max(0, int(runtime.get("coworker_days", 7) or 0))
        triple_str = "开" if runtime.get("three_sentence_enabled", False) else "关"
        ai_enabled = bool(ai_cfg.get("enabled", False))
        ai_str = "开" if ai_enabled else "关"
        ai_on_pass_str = "开" if bool(ai_cfg.get("review_on_pass", False)) else "关"

        raw_locs = _extract_kw_list(meta.get("location_preferences"))
        loc_enabled = bool(raw_locs)
        loc_str = "开" if loc_enabled else "关"

        other_lines = [
            f"- 单简历查看时间不低于：{view_sec} 秒",
            f"- 连续招呼五次后额外休息：{rest_sec} 秒",
            f"- 同事几天以上可打招呼（填 0 为不判断同事）：{coworker_days} 天",
            f"- 三句招呼（关闭为单句）：{triple_str}",
            f"- 减分至合格线后AI整体复盘：{ai_str}",
            f"- 过及格线就进行AI整体复盘：{ai_on_pass_str}",
            f"- 偏好地点筛选：{loc_str}",
        ]
        try:
            comm_min = float(meta.get("communication_rate_min") or 0)
            if 0 < comm_min <= 100:
                other_lines.append(f"- 沟通Boss门槛：{int(comm_min) if comm_min.is_integer() else comm_min}%")
        except (TypeError, ValueError):
            pass

        extra_sections: list[str] = []
        persona_prompt = str(ai_cfg.get("persona_prompt") or "").strip()
        if persona_prompt:
            extra_sections.extend(["", "## AI整体复盘规则", persona_prompt])
        if raw_locs:
            extra_sections.extend(["", "## 偏好地点筛选", "、".join(raw_locs)])

        compiled = "\n".join(
            [
                f"# {heading}",
                "",
                "## 一、列表卡片",
                "",
                "### 1. 初筛词库",
                card_inc,
                "",
                "### 2. 否决词库",
                card_veto,
                "",
                "## 二、电子简历",
                "",
                "### 1. 初筛词库",
                "\n".join(resume_lines),
                "",
                "### 2. 减分词库",
                resume_deduct,
                "",
                "### 3. 误判复诊",
                "关",
                "",
                "## 三、其他配置",
                *other_lines,
                *extra_sections,
                "",
                lf_comment,
                "",
            ]
        )
        hr_job.parse(compiled)
        return compiled

    def fetch_effective_wordbook_markdown(
        self,
        *,
        job_id: int | None = None,
        wordbook_id: int | None = None,
        cache_dir: Path | str | None = None,
        ensure_hr_format: bool = False,
        startup: bool = False,
    ) -> dict[str, Any]:
        """Fetch live cloud wordbook markdown for the mapped job (personal draft > team published vN)
        and cache it to ``%LOCALAPPDATA%\\BossHostingDesktop\\cloud_wordbooks\\job_<id>.md``.
        """
        with self._lock:
            active_map = dict(self._active_mapping) if self._active_mapping else {}
        resolved_job_id = int(job_id) if job_id is not None else (
            int(active_map["job_id"]) if active_map.get("job_id") is not None else None
        )
        resolved_wb_id = int(wordbook_id) if wordbook_id is not None else (
            int(active_map["wordbook_id"]) if active_map.get("wordbook_id") is not None
            and (job_id is None or str(active_map.get("job_id")) == str(resolved_job_id)) else None
        )
        if resolved_job_id is None and resolved_wb_id is None:
            raise ValueError("job_id_or_wordbook_id_required")

        matched: dict[str, Any] | None = None

        # A slow alternate endpoint must not multiply the startup delay.
        deadline = time.monotonic() + 6 if startup else None

        def request(method, path, **kwargs):
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PlatformClientError("云端词库读取超时", code="network_error", retryable=True)
                kwargs["timeout_seconds"] = min(remaining, self.timeout_seconds, 4)
            return self._request_json(method, path, **kwargs)

        # 1. Prefer direct detail endpoint when wordbook_id is known (returns both my_override & published)
        if resolved_wb_id is not None:
            try:
                detail = request("GET", f"/wordbooks/{resolved_wb_id}", auth_required=True)
                if isinstance(detail, dict) and (
                    detail.get("id") is not None
                    or detail.get("wordbook_id") is not None
                    or detail.get("rendered_markdown")
                    or detail.get("effective_markdown")
                    or detail.get("personal_override")
                    or detail.get("my_override")
                ):
                    matched = detail
            except PlatformClientError as exc:
                if exc.status_code not in (403, 404):
                    raise

        # 2. Fallback / primary lookup via /wordbooks/effective
        if matched is None:
            try:
                eff_resp = request("GET", "/wordbooks/effective", auth_required=True)
                eff_items = eff_resp.get("items") if isinstance(eff_resp.get("items"), list) else []
                for item in eff_items:
                    if not isinstance(item, dict):
                        continue
                    item_wb_id = item.get("wordbook_id") if item.get("wordbook_id") is not None else item.get("id")
                    item_job_id = item.get("job_id")
                    if resolved_wb_id is not None and item_wb_id is not None and int(item_wb_id) == resolved_wb_id:
                        matched = item
                        break
                    if resolved_job_id is not None and item_job_id is not None and int(item_job_id) == resolved_job_id:
                        matched = item
                        break
            except PlatformClientError as exc:
                if exc.status_code not in (403, 404):
                    raise

        # 3. Fallback via GET /wordbooks?job_id=<id> -> optional detail fetch for personal override
        if matched is None and resolved_job_id is not None:
            list_resp = request(
                "GET",
                "/wordbooks",
                query={"job_id": resolved_job_id},
                auth_required=True,
            )
            list_items = list_resp.get("items") if isinstance(list_resp.get("items"), list) else []
            for item in list_items:
                if not isinstance(item, dict):
                    continue
                if item.get("job_id") is None or int(item["job_id"]) == resolved_job_id:
                    matched = item
                    cand_wb_id = item.get("id") or item.get("wordbook_id")
                    if cand_wb_id is not None:
                        resolved_wb_id = int(cand_wb_id)
                        try:
                            detail = request("GET", f"/wordbooks/{resolved_wb_id}", auth_required=True)
                            if isinstance(detail, dict) and detail:
                                matched = detail
                        except PlatformClientError as exc:
                            if startup and exc.status_code not in (403, 404):
                                raise
                    break

        if matched is not None and resolved_job_id is not None and matched.get("job_id") is not None:
            if str(matched["job_id"]) != str(resolved_job_id):
                raise PlatformClientError("云端词库与当前岗位不一致，请重新核对映射",
                                          status_code=409, code="wordbook_job_mismatch")
        if matched is None:
            raise PlatformClientError(
                "云端未找到该映射岗位对应的实时词库",
                status_code=404,
                code="wordbook_not_found",
                retryable=False,
            )

        (
            markdown,
            is_personal,
            published_version,
            override_base_version,
            has_newer_team_version,
            override_note,
            cfg_json,
        ) = self._extract_wordbook_markdown_and_source(matched)

        if not markdown and not cfg_json:
            raise PlatformClientError(
                "云端词库内容为空，请先在平台维护并保存词库",
                status_code=422,
                code="wordbook_empty",
                retryable=False,
            )

        final_wb_id = (
            int(matched.get("wordbook_id") or matched.get("id"))
            if (matched.get("wordbook_id") or matched.get("id")) is not None
            else resolved_wb_id
        )
        final_job_id = (
            int(matched["job_id"])
            if matched.get("job_id") is not None
            else resolved_job_id
        )
        wb_title = str(matched.get("title") or "").strip()
        company_name = str(matched.get("company_name") or "").strip()
        job_title = str(matched.get("job_title") or active_map.get("boss_published_title") or wb_title).strip()

        import hr_job as _hr_job_mod

        resolved_list_filters = _hr_job_mod.extract_wordbook_list_filters(
            {
                "list_filters": matched.get("list_filters") if isinstance(matched.get("list_filters"), dict) else None,
                "config": matched.get("config") if isinstance(matched.get("config"), dict) else None,
                "config_json": cfg_json,
            }
        )
        cfg_with_filters = dict(cfg_json) if isinstance(cfg_json, dict) else {}
        cfg_with_filters["list_filters"] = resolved_list_filters
        lf_comment = f"<!-- boss_list_filters: {json.dumps(resolved_list_filters, ensure_ascii=False, sort_keys=True)} -->"

        if ensure_hr_format:
            text_to_write = self._compile_hr_compatible_markdown(
                markdown,
                config_json=cfg_with_filters,
                title=wb_title,
                job_title=job_title,
            )
        else:
            text_to_write = markdown
            if text_to_write and "<!-- boss_list_filters:" not in text_to_write:
                text_to_write = f"{text_to_write.rstrip()}\n\n{lf_comment}\n"

        target_dir = Path(cache_dir) if cache_dir is not None else state_paths.cloud_wordbooks_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        filename = f"job_{final_job_id}.md" if final_job_id is not None else f"wordbook_{final_wb_id}.md"
        cache_path = target_dir / filename
        tmp_path = cache_path.with_suffix(".md.tmp")
        tmp_path.write_text(text_to_write, encoding="utf-8")
        os.replace(tmp_path, cache_path)

        pub_ver_int, version_label = _extract_wordbook_version_meta(
            {**matched, "published_version": published_version}
        )
        base_label = _wordbook_override_base_label(matched, override_base_version)
        if not base_label and (override_base_version is None or override_base_version == pub_ver_int):
            base_label = version_label
        if is_personal:
            personal_text = f"个人草稿 · 基 {base_label}" if base_label else "个人草稿"
        else:
            personal_text = ""
        display_label = (
            f"云端实时词库（{personal_text}）"
            if is_personal
            else (
                f"云端实时词库（正式版 {version_label}）"
                if version_label
                else "云端实时词库（正式版）"
            )
        )
        ver_check = self._record_and_check_wordbook_version(
            wordbook_id=final_wb_id,
            job_id=final_job_id,
            published_version=pub_ver_int,
            version_label=version_label,
        )
        effective_has_newer = bool(
            has_newer_team_version
            or (is_personal and override_base_version is not None and pub_ver_int > int(override_base_version))
        )
        summary_meta = {
            "job_id": final_job_id,
            "wordbook_id": final_wb_id,
            "title": wb_title,
            "company_name": company_name,
            "job_title": job_title,
            "source": "personal_override" if is_personal else "team_published",
            "effective_source": "personal_override" if is_personal else "team_published",
            "is_personal_override": is_personal,
            "has_personal_override": is_personal,
            "published_version": pub_ver_int,
            "version_label": version_label,
            "active_version": version_label,
            "previous_published_version": ver_check["previous_published_version"],
            "previous_version_label": ver_check["previous_version_label"],
            "version_changed": bool(ver_check["version_changed"]),
            "override_base_version": override_base_version,
            "override_base_version_label": base_label,
            "has_newer_team_version": effective_has_newer,
            "override_note": override_note,
            "display_label": display_label,
            "list_filters": resolved_list_filters,
            "cache_path": str(cache_path),
            "fetched_at": _utc_now_iso(),
        }
        with self._lock:
            self._active_wordbook = dict(summary_meta)
        return {
            "ok": True,
            **summary_meta,
            "markdown": text_to_write,
        }

    def query_knowledge(
        self,
        question: str,
        *,
        job_id: int | None = None,
        company_id: int | None = None,
        scope: str = "job",
        identity_id: str = "hr-sim",
        conversation: Any = None,
        limit: int = 6,
        channel: str = "external",
        include_internal: bool = False,
        timeout_seconds: float | None = None,
        candidate_owner: str | None = None,
    ) -> dict[str, Any]:
        """Query the Unified Recruiting Platform SQL Knowledge Base (``POST /api/v1/knowledge/query``).

        Hard guard: ``channel="external"`` (default) ALWAYS forces ``include_internal=False``
        and strips any internal-marked sources returned by the server so candidate-facing
        replies can never leak internal company memos or red-line notes.
        """
        qtext = str(question or "").strip()
        if not qtext:
            raise ValueError("question_required")

        resolved_channel = str(channel or "external").strip().lower() or "external"
        if resolved_channel not in ("external", "internal"):
            resolved_channel = "external"
        # Hard guard: external channel MUST NEVER request or accept internal documents.
        resolved_include_internal = bool(include_internal) if resolved_channel == "internal" else False

        with self._lock:
            if candidate_owner is None:
                candidate_owner = self.candidate_name_scope()
            self._check_candidate_owner(candidate_owner)
            active_map = dict(self._active_mapping) if self._active_mapping else {}
        resolved_job_id = int(job_id) if job_id is not None else (
            int(active_map["job_id"]) if active_map.get("job_id") is not None else None
        )
        resolved_company_id = int(company_id) if company_id is not None else (
            int(active_map["company_id"]) if active_map.get("company_id") is not None else None
        )

        body: dict[str, Any] = {
            "question": qtext,
            "scope": str(scope or "job").strip() or "job",
            "identity_id": str(identity_id or "hr-sim").strip() or "hr-sim",
            "limit": max(1, min(int(limit), 20)),
            "channel": resolved_channel,
            "include_internal": resolved_include_internal,
        }
        if resolved_job_id is not None:
            body["job_id"] = resolved_job_id
        if resolved_company_id is not None:
            body["company_id"] = resolved_company_id
        if conversation is not None:
            body["conversation"] = conversation

        resp = self._request_json(
            "POST",
            "/knowledge/query",
            body=body,
            auth_required=True,
            timeout_seconds=float(timeout_seconds or self.ai_timeout_seconds),
            candidate_owner=candidate_owner,
        )
        raw_sources = resp.get("sources") if isinstance(resp.get("sources"), list) else []
        filtered_sources: list[dict[str, Any]] = []
        source_tracks: list[str] = []
        blocked_internal_sources = 0

        for src in raw_sources:
            if isinstance(src, dict):
                if not resolved_include_internal and _is_internal_knowledge_source(src):
                    blocked_internal_sources += 1
                    continue
                item = dict(src)
                track = _normalize_knowledge_track(item)
                if track != "unknown":
                    item.setdefault("track", track)
                    if track not in source_tracks:
                        source_tracks.append(track)
                filtered_sources.append(item)
            else:
                filtered_sources.append(src)

        for top_key in ("source_tracks", "hit_tracks", "tracks"):
            raw_top_tracks = resp.get(top_key)
            if isinstance(raw_top_tracks, list):
                for raw_t in raw_top_tracks:
                    norm_t = _normalize_knowledge_track({"track": raw_t})
                    if norm_t in VALID_KNOWLEDGE_TRACKS and norm_t not in source_tracks:
                        source_tracks.append(norm_t)

        return {
            "ok": bool(resp.get("ok", True)),
            "reply": resp.get("reply"),
            "replies": resp.get("replies"),
            "styles": resp.get("styles") if isinstance(resp.get("styles"), list) else [],
            "needs_verification": bool(resp.get("needs_verification", False)),
            "sources": filtered_sources,
            "source_tracks": source_tracks,
            "channel": resolved_channel,
            "include_internal": resolved_include_internal,
            "blocked_internal_sources": blocked_internal_sources,
            "scope": resp.get("scope") or body["scope"],
            "identity_id": resp.get("identity_id") or body["identity_id"],
            "topic_category": str(resp.get("topic_category") or "general"),
            "job_id": resp.get("job_id", resolved_job_id),
            "company_id": resp.get("company_id", resolved_company_id),
            "raw": resp,
        }

    # ------------------------------------------------------------------ Telemetry, Candidates, Assets, Chats, Unanswered

    def queue_verified_download(self, prepared: dict[str, Any]) -> None:
        """Queue once per verified stable transfer. No file paths, URLs or device IDs."""
        if (not prepared.get("ready_to_restart") or prepared.get("channel") != "stable"
                or not self.is_authenticated or self.is_guest):
            return
        owner = self.candidate_name_scope()
        if not owner:
            return
        payload = {"event_id": str(uuid.uuid4()), "version": prepared["version"],
                   "sha256": prepared["sha256"]}
        self._enqueue_retry("verified_download", payload, "", candidate_owner=owner)

    def start_telemetry_session(
        self,
        *,
        session_uid: str | None = None,
        device_id: str = "",
        started_at: str | None = None,
        status: str = "running",
    ) -> dict[str, Any]:
        uid = str(session_uid or f"desktop-{uuid.uuid4().hex[:16]}").strip()
        body: dict[str, Any] = {
            "session_uid": uid,
            "device_id": str(device_id or socket.gethostname() or "desktop").strip()[:128],
            "status": status if status in ("running", "paused", "stopped") else "running",
        }
        if started_at:
            body["started_at"] = started_at
        return self._request_json("POST", "/telemetry/sessions", body=body, auth_required=True)

    def upload_telemetry_events(
        self,
        events: list[dict[str, Any]],
        *,
        enqueue_on_failure: bool = True,
    ) -> dict[str, Any]:
        if not events:
            return {"ok": True, "inserted": 0, "duplicated": 0, "queued": False}
        normalized: list[dict[str, Any]] = []
        for ev in events:
            item = dict(ev)
            item.setdefault("client_event_id", f"ev-{uuid.uuid4().hex[:20]}")
            item.setdefault("event_time", _utc_now_iso())
            normalized.append(item)
        body = {"events": normalized}
        owner = self.candidate_name_scope()
        try:
            resp = self._request_json("POST", "/telemetry/events/batch", body=body, auth_required=True, candidate_owner=owner or None)
            return {"ok": True, "queued": False, **resp}
        except PlatformClientError as exc:
            if enqueue_on_failure and exc.retryable:
                self._enqueue_retry("telemetry_events", body, str(exc), candidate_owner=owner)
                return {"ok": False, "queued": True, "error": str(exc), "code": exc.code}
            raise

    def _connect_telemetry(self) -> sqlite3.Connection:
        assert self._telemetry_db is not None
        self._telemetry_db.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self._telemetry_db, timeout=2)
        try:
            db.execute(
                "CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                "owner TEXT NOT NULL, body TEXT NOT NULL)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS events_owner ON events(owner, seq)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS dead_letter_events (seq INTEGER PRIMARY KEY, "
                "status_code INTEGER NOT NULL, error_code TEXT NOT NULL, rejected_at TEXT NOT NULL)"
            )
        except sqlite3.Error:
            db.close()
            raise
        return db

    def _queue_run_telemetry(self, payload: dict[str, Any]) -> None:
        if self._telemetry_db is None:
            with self._lock:
                self._telemetry_events.append(payload)
            return
        with self._telemetry_write_lock:
            self._telemetry_pending_writes.append(payload)
            try:
                self._persist_run_telemetry_locked()
            except (sqlite3.Error, OSError):
                # The next event or periodic flush retries the captured payloads in order.
                pass

    def _persist_run_telemetry_locked(self) -> None:
        path = self._telemetry_pending_path
        if path is None:
            return
        pending = self._telemetry_pending_writes
        try:
            spilled = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            spilled = []
        if not spilled and not pending:
            return

        # A previous commit may have succeeded before the spill file was removed.
        # Keep its original event IDs and order on either side of that boundary.
        events = {item["event"]["client_event_id"]: item for item in (*spilled, *pending)}
        rows = [(item["owner"], json.dumps(item)) for item in events.values()]
        try:
            with closing(self._connect_telemetry()) as db, db:
                if spilled:
                    db.executemany(
                        "INSERT INTO events(owner, body) SELECT ?, ? "
                        "WHERE NOT EXISTS (SELECT 1 FROM events WHERE owner=? AND body=?)",
                        [(*row, *row) for row in rows],
                    )
                else:
                    db.executemany("INSERT INTO events(owner, body) VALUES (?, ?)", rows)
        except (sqlite3.Error, OSError):
            if pending:
                _atomic_write_json_bytes(path, json.dumps(list(events.values())).encode("utf-8"))
                pending.clear()
            raise
        if spilled:
            path.unlink()
        pending.clear()

    def flush_run_telemetry(
        self, *, max_items: int = 20, on_rejected: Callable[[str], None] | None = None,
    ) -> None:
        warn = on_rejected or logging.getLogger(__name__).warning
        with self._telemetry_flush_lock:
            with self._telemetry_write_lock:
                self._persist_run_telemetry_locked()
                owner = self._performance_owner()
                if not owner or self.offline_mode:
                    return
                if self._telemetry_db is None:
                    with self._lock:
                        rows = [(None, item) for item in self._telemetry_events if item["owner"] == owner][:max_items]
                elif self._telemetry_db.is_file():
                    with closing(self._connect_telemetry()) as db:
                        rows = [(row[0], json.loads(row[1])) for row in db.execute(
                            "SELECT seq, body FROM events WHERE owner=? ORDER BY seq LIMIT ?", (owner, max_items),
                        )]
                else:
                    return
            # Only group adjacent events for the same run. Keep replay order across runs.
            for _, group in groupby(rows, key=lambda row: row[1]["session"]["session_uid"]):
                batch = list(group)
                session = batch[0][1]["session"]
                session_id = self._ensure_run_telemetry_session(owner, session)
                self._flush_run_telemetry_batch(batch, owner, session["session_uid"], session_id, warn)

    def _ensure_run_telemetry_session(self, owner: str, session: dict[str, Any]) -> int:
        uid = session["session_uid"]
        cached = self._telemetry_session
        if cached is None or cached[:2] != (owner, uid):
            row = self._request_json("POST", "/telemetry/sessions", body=session, telemetry_owner=owner)
            session_id = row.get("id")
            if not isinstance(session_id, int):
                raise PlatformClientError("telemetry_session_id_missing", code="telemetry_session_id_missing")
            cached = self._telemetry_session = (owner, uid, session_id)
        return cached[2]

    def _flush_run_telemetry_batch(
        self, rows: list[tuple[int | None, dict[str, Any]]], owner: str, uid: str, session_id: int,
        warn: Callable[[str], None],
    ) -> None:
        events = [
            {**payload["event"], "session_id": session_id, "session_uid": uid}
            for _, payload in rows
        ]
        rejected_status = None
        try:
            self._request_json(
                "POST", "/telemetry/events/batch", body={"events": events}, telemetry_owner=owner,
            )
        except PlatformClientError as exc:
            if exc.status_code not in _TELEMETRY_VALIDATION_STATUSES:
                raise
            if len(rows) > 1:
                mid = len(rows) // 2
                self._flush_run_telemetry_batch(rows[:mid], owner, uid, session_id, warn)
                self._flush_run_telemetry_batch(rows[mid:], owner, uid, session_id, warn)
                return
            rejected_status = exc.status_code

        if self._telemetry_db is None:
            with self._lock:
                for _, payload in rows:
                    self._telemetry_events.remove(payload)
        else:
            with closing(self._connect_telemetry()) as db, db:
                if rejected_status is not None:
                    db.execute(
                        "INSERT INTO dead_letter_events(seq, status_code, error_code, rejected_at) VALUES (?, ?, ?, ?)",
                        (rows[0][0], rejected_status, f"http_{rejected_status}", _utc_now_iso()),
                    )
                db.executemany("DELETE FROM events WHERE seq=?", ((seq,) for seq, _ in rows))
        if rejected_status is not None:
            try:
                warn(f"run_telemetry_event_rejected seq={rows[0][0]} "
                     f"status_code={rejected_status} error_code=http_{rejected_status}")
            except Exception:
                pass

    def get_candidate_resume_status(
        self,
        *,
        candidate_uid: str = "",
        candidate_name: str = "",
        job_id: int | None = None,
        boss_job_title: str = "",
        candidate_owner: str | None = None,
    ) -> dict[str, Any]:
        """Query ``GET /api/v1/desktop/candidate-resume-status`` with graceful 404/501/network degradation."""
        if candidate_owner is None:
            candidate_owner = self.candidate_name_scope()
        query: dict[str, Any] = {}
        clean_uid = str(candidate_uid or "").strip()[:96]
        clean_name = str(candidate_name or "").strip()[:128]
        clean_title = str(boss_job_title or "").strip()[:160]
        if clean_uid:
            query["candidate_uid"] = clean_uid
        if clean_name:
            query["candidate_name"] = clean_name
        if job_id is not None:
            try:
                query["job_id"] = int(job_id)
            except (TypeError, ValueError):
                pass
        if clean_title:
            query["boss_job_title"] = clean_title
        try:
            resp = self._request_json(
                "GET",
                "/desktop/candidate-resume-status",
                query=query,
                auth_required=True,
                candidate_owner=candidate_owner,
                timeout_seconds=6.0,
            )
            data = resp if isinstance(resp, dict) else {}
            return {
                "ok": True,
                "degraded": False,
                "found": bool(data.get("found")),
                "has_electronic_resume": bool(data.get("has_electronic_resume")),
                "has_resume_image": bool(data.get("has_resume_image")),
                "candidate_master_id": (
                    int(data["candidate_master_id"])
                    if data.get("candidate_master_id") is not None
                    else None
                ),
                "candidate_uid": str(data.get("candidate_uid") or clean_uid or "") or None,
                "reason": str(data.get("reason") or "ok"),
            }
        except PlatformClientError as exc:
            if exc.status_code in (404, 405, 501) or exc.retryable:
                return {
                    "ok": False,
                    "degraded": True,
                    "status_code": exc.status_code,
                    "found": False,
                    "has_electronic_resume": False,
                    "has_resume_image": False,
                    "candidate_master_id": None,
                    "candidate_uid": clean_uid or None,
                    "reason": (
                        f"degraded_http_{exc.status_code}"
                        if exc.status_code
                        else f"degraded_{exc.code or 'network'}"
                    ),
                }
            raise

    def upload_candidates_batch(
        self,
        records: list[dict[str, Any]],
        *,
        enqueue_on_failure: bool = True,
        candidate_owner: str | None = None,
    ) -> dict[str, Any]:
        if candidate_owner is None:
            candidate_owner = self.candidate_name_scope()
        if not records:
            return {"ok": True, "inserted": 0, "duplicated": 0, "record_ids": [], "queued": False}
        normalized_records: list[dict[str, Any]] = []
        for raw in records:
            rec = dict(raw)
            if not rec.get("candidate_name"):
                rec["candidate_name"] = str(rec.get("candidate_uid") or "候选人")[:128]
            if not rec.get("client_record_id"):
                seed = f"{rec.get('session_id')}:{rec.get('candidate_uid')}:{rec.get('greet_status')}:{rec.get('greeted_at')}"
                rec["client_record_id"] = "rec-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
            timings = rec.get("stage_timings")
            if isinstance(timings, list):
                clean_timings = []
                for t in timings:
                    if not isinstance(t, dict):
                        continue
                    sname = str(t.get("stage_name") or "").strip()
                    if sname not in VALID_STAGE_NAMES:
                        continue
                    clean_timings.append(
                        {
                            "session_id": t.get("session_id") or rec.get("session_id"),
                            "candidate_uid": str(t.get("candidate_uid") or rec.get("candidate_uid") or ""),
                            "stage_name": sname,
                            "started_at": t.get("started_at"),
                            "ended_at": t.get("ended_at"),
                            "duration_ms": max(0, int(t.get("duration_ms") or 0)),
                        }
                    )
                rec["stage_timings"] = clean_timings
            normalized_records.append(rec)

        body = {"records": normalized_records}
        try:
            resp = self._request_json("POST", _CANDIDATES_BATCH_PATH, body=body, auth_required=True,
                                      candidate_owner=candidate_owner)
            return {"ok": True, "queued": False, **resp}
        except PlatformClientError as exc:
            if enqueue_on_failure and exc.retryable:
                self._enqueue_retry("candidates_batch", body, str(exc), candidate_owner=candidate_owner)
                return {"ok": False, "queued": True, "error": str(exc), "code": exc.code}
            raise

    def upload_resume_asset(
        self,
        candidate_uid: str,
        capture_frame: tuple[bytes, int, int],
        *,
        candidate_record_id: int | None = None,
        candidate_owner: str | None = None,
        asset_purpose: str = "talent_archive",
        retention_days: int = 0,
        resume_highlights: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Upload one WebP resume screenshot for permanent talent-pool archiving."""
        if candidate_owner is None:
            candidate_owner = self.candidate_name_scope()
        raw, mime, ext = encode_review_image(*capture_frame)
        fields = {
            "candidate_uid": candidate_uid,
            "asset_kind": "original_image",
            "asset_purpose": str(asset_purpose or "talent_archive"),
            "retention_days": str(max(0, int(retention_days))),
        }
        if candidate_record_id is not None:
            fields["candidate_record_id"] = str(candidate_record_id)
        if isinstance(resume_highlights, dict):
            fields["resume_highlights"] = json.dumps(resume_highlights, ensure_ascii=False)
        try:
            response = self._request_multipart(
                "/telemetry/assets/upload",
                fields=fields,
                file_field="file",
                filename=f"resume.{ext}",
                content_type=mime,
                file_bytes=raw,
                candidate_owner=candidate_owner,
            )
        except PlatformClientError as exc:
            if exc.status_code == 507 or exc.code == _DISK_IMAGE_PAUSED:
                return {"ok": False, "skipped": True, "code": _DISK_IMAGE_PAUSED}
            raise
        return {"ok": True, **response}

    def upload_candidate_asset(
        self,
        candidate_uid: str,
        asset_kind: str,
        image_bytes: bytes,
        *,
        filename: str | None = None,
        mime_type: str = "image/png",
        candidate_record_id: int | None = None,
        candidate_name: str = "",
        enqueue_on_failure: bool = True,
        candidate_owner: str | None = None,
    ) -> dict[str, Any]:
        if candidate_owner is None:
            candidate_owner = self.candidate_name_scope()
        uid = str(candidate_uid or "").strip()
        if not uid:
            raise ValueError("candidate_uid_required")
        if asset_kind not in VALID_ASSET_KINDS:
            raise ValueError(f"invalid_asset_kind:{asset_kind}")
        raw = bytes(image_bytes or b"")
        if not raw:
            raise ValueError("empty_asset_bytes")

        resolved_filename = filename or (f"{asset_kind}.png" if mime_type == "image/png" else f"{asset_kind}.bin")
        fields: dict[str, str] = {
            "asset_kind": asset_kind,
            "candidate_name": str(candidate_name or ""),
        }
        if candidate_record_id is not None:
            fields["candidate_record_id"] = str(int(candidate_record_id))

        quoted_uid = urllib.parse.quote(uid, safe="")
        try:
            resp = self._request_multipart(
                f"/candidates/{quoted_uid}/assets",
                fields=fields,
                file_field="file",
                filename=resolved_filename,
                content_type=mime_type,
                file_bytes=raw,
                candidate_owner=candidate_owner,
            )
            return {"ok": True, "queued": False, **resp}
        except PlatformClientError as exc:
            if enqueue_on_failure and exc.retryable:
                self._enqueue_retry(
                    "candidate_asset",
                    {
                        "candidate_uid": uid,
                        "asset_kind": asset_kind,
                        "image_bytes": raw,
                        "filename": resolved_filename,
                        "mime_type": mime_type,
                        "candidate_record_id": candidate_record_id,
                        "candidate_name": candidate_name,
                    },
                    str(exc),
                    candidate_owner=candidate_owner,
                )
                return {"ok": False, "queued": True, "error": str(exc), "code": exc.code}
            raise

    def _check_candidate_owner(self, owner: str | None) -> None:
        if owner is not None and (not owner or owner != self.candidate_name_scope()):
            raise PlatformClientError("candidate_owner_changed", code="candidate_owner_changed",
                                      retryable=bool(owner))

    def reply_session_stamp(self) -> tuple[str, int]:
        """Identify the current reply session without exposing its credentials."""
        with self._lock:
            return self.candidate_name_scope(), self._reply_session_revision

    def operation_person_stamp(self) -> tuple[str, int]:
        with self._lock:
            user = self._user or {}
            owner = ""
            if self._access_token and not self._offline_mode and user.get("is_active", True) and (
                user.get("role") != "guest" and user.get("id")
            ):
                owner = archive_id("desktop-operation-person", self._base_url, str(user["id"]))
            return owner, self._reply_session_revision

    @staticmethod
    def _performance_timeout(deadline):
        # Self-check shares one network budget across all job scopes and the
        # optional daily report. A pending batch will be retried by the owner.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PlatformClientError("performance_upload_deferred", code="upload_budget", retryable=True)
        return min(2.0, remaining)

    def _performance_request(self, method, path, *, deadline=None, **kwargs):
        # Keep the original person and telemetry guards on both attempts.
        kwargs["renew_on_expiry"] = False
        if deadline is not None:
            kwargs["timeout_seconds"] = self._performance_timeout(deadline)
            return self._request_json(method, path, **kwargs)
        with self._lock:
            stamp = self.reply_session_stamp()
            token = self._access_token
        try:
            return self._request_json(method, path, **kwargs)
        except PlatformClientError as exc:
            if exc.status_code != 401 or exc.code != "session_expired":
                raise
            with self._lock:
                renewed = stamp == self.reply_session_stamp() and token != self._access_token
            if not renewed and not self._renew_desktop(stamp, token):
                raise
            with self._lock:
                if self.reply_session_stamp() != stamp:
                    raise
            return self._request_json(method, path, **kwargs)

    def current_performance_request(self, person, method, path, body=None):
        return self._performance_request(method, "/performance/current-session/" + path, body=body,
                                  operation_person=person, timeout_seconds=3)

    def candidate_name_scope(self) -> str:
        with self._lock:
            user = self._user or {}
            if self._access_token and not self._offline_mode and user.get("id") and user.get("role") != "guest":
                return archive_id("platform-chat-owner", self._base_url, str(user["id"]))
            return ""

    def _notice_event(self, reason: str) -> None:
        if self.notice_log:
            self.notice_log(reason)

    def _renew_desktop(self, stamp, previous_token) -> bool:
        # Renew a validated aging session or an explicit expiry. Logout, server
        # change or change of account must never be undone by a background task.
        with self._renew_lock:
            with self._lock:
                if self._logging_out or self.reply_session_stamp() != stamp or not stamp[0]:
                    return False
                if self._access_token != previous_token:
                    return True
                if (not self._user.get("is_active", True) or not self._remember_password or not self._saved_password
                        or not self._saved_username or self._saved_username != self._user.get("username")
                        or time.monotonic() < self._renew_after):
                    return False
                base, uid = self._base_url, self._user["id"]
                credentials = dict(username=self._saved_username, password=self._saved_password, client_type="desktop")
            try:
                result = self._request_json("POST", "/auth/login", body=credentials,
                                            auth_required=False, base_url_override=base, timeout_seconds=8)
            except PlatformClientError as exc:
                with self._lock:
                    if self.reply_session_stamp() == stamp:
                        self._renew_after = time.monotonic() + 5 if exc.retryable else float("inf")
                raise
            user = result.get("user") or {}
            token = result.get("access_token") or result.get("token")
            with self._lock:
                if (self._logging_out or self.reply_session_stamp() != stamp or base != self._base_url
                        or not self._remember_password or self._saved_password != credentials["password"]
                        or not isinstance(user, dict) or not user.get("is_active", True)
                        or user.get("id") != uid or user.get("username") != credentials["username"]
                        or user.get("role") != self._user.get("role")
                        or not isinstance(token, str) or not token.strip()):
                    return False
                self._access_token = token
                self._login_time = time.monotonic()
                self._renew_after = 0.0
            self._notice_event("session_renewed")
            return True

    def hosting_request(self, method, path, *, candidate_owner, body=None, timeout_seconds=5):
        with self._lock:
            stamp = self.reply_session_stamp()
            self._check_candidate_owner(candidate_owner)
            token = self._access_token

        def send():
            return self._request_json(method, path, body=body, candidate_owner=candidate_owner, renew_on_expiry=False,
                                      timeout_seconds=timeout_seconds)
        try:
            return send()
        except PlatformClientError as exc:
            if exc.status_code != 401 or exc.code != "session_expired":
                raise
            with self._lock:
                already_renewed = self.reply_session_stamp() == stamp and token != self._access_token
            if not already_renewed and not self._renew_desktop(stamp, token):
                raise
            return send()

    def _send_notice(self, payload, owner):
        result = self.hosting_request("POST", "/xiaoba/exchange", body=payload, candidate_owner=owner)
        reason = result.get("reason")
        if result.get("queued"):
            self._notice_event("queued")
            return True
        self._notice_event(reason if reason in ("unbound", "disabled", "duplicate", "stale", "no_contact")
                           else "rejected")
        return reason == "duplicate"

    def send_log_feedback(self, payload, *, person):
        """Only an explicit desktop submission can enqueue a feedback message."""
        if not person or not person[0] or self.operation_person_stamp() != person:
            raise PlatformClientError("operation_person_changed", code="operation_person_changed")
        # No background retries. The UI resubmits the same id if needed.
        return self._request_json("POST", "/xiaoba/feedback", body=payload, operation_person=person,
                                  expected_revision=person[1], timeout_seconds=12, renew_on_expiry=False)

    def notify_xiaoba(self, dialog, details, *, candidate_owner: str) -> None:
        import time
        if not candidate_owner or candidate_owner != self.candidate_name_scope():
            return
        phone = str(details.get("exchanged_phone") or "").strip()[:64]
        wechat = str(details.get("exchanged_wechat") or "").strip()[:128]
        if not phone and not wechat:
            return
        payload = {
            "candidate": str(dialog.get("source_candidate_name") or dialog.get("candidate_name") or "候选人")[:80],
            "job": str(dialog.get("source_job_title") or dialog.get("job_title") or "")[:120],
            "phone": phone, "wechat": wechat, "observed": int(time.time()),
        }
        recent = dialog.get("messages") or dialog.get("all_messages") or []
        lines = [str(item.get("text") or "").strip() for item in recent if isinstance(item, dict)
                 and item.get("role") == "candidate" and (item.get("kind") or "text") == "text"]
        payload["note"] = "；".join(s[:90] for s in lines[-2:] if s)[:180]
        stamp = time.monotonic()
        key = hashlib.sha256(json.dumps([candidate_owner, phone, wechat]).encode()).hexdigest()
        with self._lock:
            self._xiaoba_seen = {k: t for k, t in self._xiaoba_seen.items() if stamp - t < 300}
            if key in self._xiaoba_seen:
                return
            self._xiaoba_seen[key] = stamp

        def deliver():
            retained = False
            try:
                retained = self._send_notice(payload, candidate_owner)
            except PlatformClientError as exc:
                if exc.retryable or exc.status_code == 401:
                    self._enqueue_retry("xiaoba", payload, "xiaoba_unavailable", candidate_owner=candidate_owner)
                    retained = True
                    self._notice_event("login_required" if exc.status_code == 401 else "retry_queued")
                else:
                    self._notice_event("request_rejected")
            except Exception:
                self._notice_event("request_error")
            finally:
                if not retained:
                    with self._lock:
                        self._xiaoba_seen.pop(key, None)

        threading.Thread(target=deliver, daemon=True, name="xiaoba-contact").start()

    def chat_archive_scope(self) -> str:
        with self._lock:
            user = self._user or {}
            if (
                not self._access_token or self._offline_mode or user.get("role") == "guest"
                or not user.get("id") or user.get("desktop_chat_sync_v1") is not True
            ):
                return ""
            return archive_id("platform-chat-owner", self._base_url, str(user["id"]))

    def chat_metadata_enabled(self) -> bool:
        with self._lock:
            user = self._user or {}
            return (
                bool(self._access_token)
                and not self._offline_mode
                and user.get("role") != "guest"
                and bool(user.get("id"))
                and user.get("desktop_chat_sync_v1") is True
                and user.get("desktop_chat_metadata_v1") is True
            )

    def capture_chat_archive(self, scope, dialog, *, automatic_ids=(), auto_text_matcher=None) -> int:
        if not scope or self._chat_archive is None or scope != self.chat_archive_scope():
            return 0
        return self._chat_archive.capture(
            scope,
            dialog,
            automatic_ids=automatic_ids,
            auto_text_matcher=auto_text_matcher,
            metadata_enabled=self.chat_metadata_enabled(),
        )

    def flush_chat_archive(self) -> int:
        scope = self.chat_archive_scope()
        if not scope or self._chat_archive is None or not self._chat_archive_flush_lock.acquire(blocking=False):
            return 0
        metadata_enabled = self.chat_metadata_enabled()
        try:
            if metadata_enabled:
                self._chat_archive.flush_metadata(
                    scope,
                    lambda conversations: self._request_json(
                        "POST", "/desktop/chat-sync/v1/conversations",
                        body={"conversations": conversations},
                        chat_archive_scope=scope, timeout_seconds=5,
                    ),
                )
            return self._chat_archive.flush(
                scope,
                lambda messages: self._request_json(
                    "POST", "/desktop/chat-sync/v1/messages", body={"messages": messages},
                    chat_archive_scope=scope, timeout_seconds=5,
                ),
                include_metadata=metadata_enabled,
            )
        finally:
            self._chat_archive_flush_lock.release()

    def ingest_chat(
        self,
        candidate_name: str,
        messages: list[dict[str, Any]],
        *,
        candidate_uid: str | None = None,
        candidate_hash: str | None = None,
        company_id: int | None = None,
        job_id: int | None = None,
        job_title: str = "",
        wechat_exchanged: bool | None = None,
        phone_exchanged: bool | None = None,
        resume_exchanged: bool | None = None,
        exchanged_wechat: str | None = None,
        exchanged_phone: str | None = None,
        exchanged_resume: str | None = None,
        followup_day: str | None = None,
        timeout_seconds: float | None = None,
        enqueue_on_failure: bool = True,
        candidate_owner: str | None = None,
    ) -> dict[str, Any]:
        if candidate_owner is None:
            candidate_owner = self.candidate_name_scope()
        cname = str(candidate_name or "").strip()[:128]
        if not cname or not messages:
            raise ValueError("candidate_name_and_messages_required")
        valid_directions = ("candidate", "recruiter", "system")
        valid_sources = ("auto_rag", "manual", "fallback", "greeting")
        valid_sent_statuses = ("sent", "delivered", "failed", "received")
        normalized_msgs: list[dict[str, Any]] = []
        for idx, m in enumerate(messages):
            if not isinstance(m, dict) or not str(m.get("content") or "").strip():
                continue
            item = dict(m)
            raw_dir = str(item.get("direction") or "candidate").strip().lower()
            item["direction"] = raw_dir if raw_dir in valid_directions else "candidate"
            raw_src = str(item.get("source") or "manual").strip().lower()
            if item["direction"] == "candidate":
                # Candidate messages must NEVER be tagged as manual_takeover
                item["source"] = "manual"
                if str(item.get("reply_source") or "").strip().lower() == "manual_takeover":
                    item.pop("reply_source", None)
            elif raw_src in ("auto_followup", "auto"):
                item["source"] = "auto_rag"
            else:
                item["source"] = raw_src if raw_src in valid_sources else "manual"
            raw_status = str(item.get("sent_status") or "").strip().lower()
            if item["direction"] == "candidate":
                raw_status = "received"
            elif raw_status not in valid_sent_statuses:
                raw_status = "sent"
            item["sent_status"] = raw_status
            explicit_time = str(item.get("message_time") or item.get("sent_at") or item.get("sent_at_text") or "").strip()
            item.setdefault("message_time", _utc_now_iso())
            if not item.get("client_message_id"):
                seed = f"{candidate_uid or cname}:{idx}:{item['direction']}:{item['content']}:{explicit_time}"
                item["client_message_id"] = "msg-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
            else:
                item["client_message_id"] = str(item["client_message_id"])[:128]
            normalized_msgs.append(item)
        if not normalized_msgs:
            raise ValueError("messages_required")

        clean_uid = str(candidate_uid).strip()[:96] if candidate_uid else None
        clean_hash = str(candidate_hash).strip()[:96] if candidate_hash else None
        body: dict[str, Any] = {
            "candidate_uid": clean_uid,
            "candidate_name": cname,
            "candidate_hash": clean_hash,
            "company_id": company_id,
            "job_id": job_id,
            "job_title": str(job_title or "")[:160],
            "messages": normalized_msgs,
        }
        extra_exchange_keys: list[str] = []
        if followup_day:
            body["followup_day"] = followup_day
            extra_exchange_keys.append("followup_day")
        for b_key, b_val in (
            ("wechat_exchanged", wechat_exchanged),
            ("phone_exchanged", phone_exchanged),
            ("resume_exchanged", resume_exchanged),
        ):
            if b_val is not None:
                body[b_key] = bool(b_val)
                extra_exchange_keys.append(b_key)
        for s_key, s_val in (
            ("exchanged_wechat", exchanged_wechat),
            ("exchanged_phone", exchanged_phone),
            ("exchanged_resume", exchanged_resume),
        ):
            clean_s = str(s_val or "").strip()[:160]
            if clean_s:
                body[s_key] = clean_s
                extra_exchange_keys.append(s_key)
        try:
            resp = self._request_json("POST", "/chats/ingest", body=body, auth_required=True, timeout_seconds=timeout_seconds,
                                      candidate_owner=candidate_owner)
            return {"ok": True, "queued": False, **resp}
        except PlatformClientError as exc:
            if exc.status_code == 422 and extra_exchange_keys and "extra" in str(exc.detail or "").lower():
                stripped_body = {k: v for k, v in body.items() if k not in extra_exchange_keys}
                resp = self._request_json("POST", "/chats/ingest", body=stripped_body, auth_required=True, timeout_seconds=timeout_seconds,
                                          candidate_owner=candidate_owner)
                return {"ok": True, "queued": False, **resp}
            if enqueue_on_failure and exc.retryable:
                self._enqueue_retry("chat_ingest", body, str(exc), candidate_owner=candidate_owner)
                return {"ok": False, "queued": True, "error": str(exc), "code": exc.code}
            raise

    def fetch_candidate_chat_history(
        self,
        *,
        candidate_uid: str = "",
        candidate_name: str = "",
        conversation_key: str = "",
        job_title: str = "",
        limit: int = 120,
        timeout_seconds: float = 4.0,
        candidate_owner: str | None = None,
    ) -> dict[str, Any]:
        """Read-only fetch of cloud chat history for a candidate with graceful degradation.

        Never raises on 404/405/501/timeout/offline so local full-history modal never stalls.
        """
        if not self.is_authenticated or self.offline_mode or self.is_guest:
            return {"ok": False, "degraded": True, "messages": [], "reason": "not_authenticated"}
        if candidate_owner is None:
            candidate_owner = self.candidate_name_scope()
        query: dict[str, Any] = {"limit": max(1, min(300, int(limit or 120)))}
        if str(candidate_uid or "").strip():
            query["candidate_uid"] = str(candidate_uid).strip()[:96]
        if str(conversation_key or "").strip():
            query["conversation_key"] = str(conversation_key).strip()[:128]
        if str(candidate_name or "").strip():
            query["candidate_name"] = str(candidate_name).strip()[:128]
        if str(job_title or "").strip():
            query["job_title"] = str(job_title).strip()[:160]
        if len(query) <= 1:
            return {"ok": False, "degraded": True, "messages": [], "reason": "missing_lookup_key"}
        try:
            resp = self._request_json(
                "GET",
                "/chats/history",
                query=query,
                auth_required=True,
                candidate_owner=candidate_owner,
                timeout_seconds=max(1.0, float(timeout_seconds)),
            )
            data = resp if isinstance(resp, dict) else {}
            raw_msgs = data.get("messages") or data.get("items") or []
            if not isinstance(raw_msgs, list):
                raw_msgs = []
            normalized: list[dict[str, Any]] = []
            for idx, m in enumerate(raw_msgs):
                if not isinstance(m, dict):
                    continue
                content = str(m.get("content") or m.get("text") or "").strip()
                if not content:
                    continue
                raw_dir = str(m.get("direction") or m.get("role") or "candidate").strip().lower()
                if raw_dir not in ("candidate", "recruiter", "system"):
                    raw_dir = "candidate"
                raw_src = str(m.get("reply_source") or m.get("source") or "").strip().lower()
                if raw_dir == "candidate":
                    reply_source = "candidate"
                elif raw_src in ("auto_rag", "auto", "auto_followup", "fallback", "greeting", "hosting"):
                    reply_source = raw_src
                else:
                    reply_source = "manual"
                sent_at = str(m.get("sent_at") or m.get("message_time") or m.get("created_at") or "").strip() or None
                normalized.append(
                    {
                        "client_message_id": str(m.get("client_message_id") or m.get("id") or f"cloud-{idx}"),
                        "direction": raw_dir,
                        "kind": str(m.get("kind") or m.get("message_type") or "text"),
                        "reply_source": reply_source,
                        "content": content,
                        "sent_at": sent_at,
                        "sent_at_text": str(m.get("sent_at_text") or "").strip() or None,
                        "observed_at": str(m.get("observed_at") or "").strip() or sent_at,
                        "source_kind": "cloud",
                    }
                )
            return {
                "ok": True,
                "degraded": False,
                "messages": normalized,
                "resume_image_url": str(data.get("resume_image_url") or "").strip() or None,
                "candidate_master_id": data.get("candidate_master_id"),
                "exchanged_wechat": data.get("exchanged_wechat"),
                "exchanged_phone": data.get("exchanged_phone"),
                "exchanged_resume": data.get("exchanged_resume"),
                "wechat_exchanged": data.get("wechat_exchanged"),
                "phone_exchanged": data.get("phone_exchanged"),
                "resume_exchanged": data.get("resume_exchanged"),
            }
        except PlatformClientError as exc:
            return {
                "ok": False,
                "degraded": True,
                "messages": [],
                "status_code": exc.status_code,
                "reason": f"cloud_http_{exc.status_code}" if exc.status_code else f"cloud_{exc.code or 'network'}",
            }
        except Exception as exc:
            return {
                "ok": False,
                "degraded": True,
                "messages": [],
                "reason": f"cloud_error_{type(exc).__name__}",
            }

    def report_unanswered_question(
        self,
        question_text: str,
        *,
        company_id: int | None = None,
        job_id: int | None = None,
        conversation_id: int | None = None,
        candidate_uid: str = "",
        assigned_sales_bd_id: int | None = None,
        topic_category: str = "general",
        context_messages: list[dict[str, Any]] | None = None,
        enqueue_on_failure: bool = True,
        candidate_owner: str | None = None,
    ) -> dict[str, Any]:
        if candidate_owner is None:
            candidate_owner = self.candidate_name_scope()
        qtext = str(question_text or "").strip()
        if not qtext:
            raise ValueError("question_text_required")
        body: dict[str, Any] = {
            "company_id": company_id,
            "job_id": job_id,
            "conversation_id": conversation_id,
            "candidate_uid": str(candidate_uid or "").strip(),
            "assigned_sales_bd_id": assigned_sales_bd_id,
            "question_text": qtext,
            "topic_category": str(topic_category or "general").strip(),
            "context_messages": list(context_messages or []),
        }
        try:
            resp = self._request_json("POST", "/unanswered-questions", body=body, auth_required=True,
                                      candidate_owner=candidate_owner)
            return {"ok": True, "queued": False, **resp}
        except PlatformClientError as exc:
            if enqueue_on_failure and exc.retryable:
                self._enqueue_retry("unanswered_question", body, str(exc), candidate_owner=candidate_owner)
                return {"ok": False, "queued": True, "error": str(exc), "code": exc.code}
            raise

    def submit_error_report(self, payload: dict[str, Any], *, candidate_owner=None) -> dict[str, Any]:
        """Submit a strictly sanitized error report to ``POST /api/v1/error-reports``."""
        if not isinstance(payload, dict) or not str(payload.get("title") or "").strip():
            raise ValueError("error_report_title_required")
        return self._request_json("POST", "/error-reports", body=payload, auth_required=True,
                                  candidate_owner=candidate_owner)

    @staticmethod
    def _sanitize_boss_history_error_detail(exc: PlatformClientError) -> str:
        """Return a short, PII-free, credential-free diagnostic token for history upload errors."""
        return sanitize_platform_error_detail(exc)

    @staticmethod
    def _normalize_boss_history_body(kind: str, body: dict[str, Any]) -> dict[str, Any]:
        """Whitelist fields strictly matching OpenAPI BossOpenJobBatch / BossMonthlyBatch."""
        label = str(body.get("boss_account_label") or "").strip()[:128]
        out: dict[str, Any] = {"boss_account_label": label}
        account_id = str(body.get("boss_account_id") or "").strip()[:180]
        if account_id:
            out["boss_account_id"] = account_id
        if kind == "open-jobs":
            allowed_item_keys = (
                "boss_job_id",
                "boss_job_title",
                "company_name",
                "city",
                "salary",
                "status",
                "viewed_me_count",
                "chatted_count",
                "interested_count",
            )
            items_out: list[dict[str, Any]] = []
            for raw in body.get("items") or ():
                if not isinstance(raw, dict):
                    continue
                item = {k: raw[k] for k in allowed_item_keys if k in raw and raw[k] is not None}
                if "boss_job_id" in item and not str(item["boss_job_id"]).strip():
                    item.pop("boss_job_id", None)
                items_out.append(item)
            out["items"] = items_out
        else:
            job_id = str(body.get("boss_job_id") or "").strip()[:180]
            job_title = str(body.get("boss_job_title") or "").strip()[:180]
            if job_id:
                out["boss_job_id"] = job_id
            if job_title:
                out["boss_job_title"] = job_title
            allowed_item_keys = ("stat_date", *_BOSS_MONTHLY_METRICS)
            items_out = [
                {k: raw[k] for k in allowed_item_keys if k in raw}
                for raw in (body.get("items") or ())
                if isinstance(raw, dict)
            ]
            out["items"] = items_out
        return out

    def _monthly_increment(self, action, payload, expected_person, deadline):
        """Bind both ends of the request to one live session. Never enqueue legacy ingest."""
        def budget():
            if deadline is not None and not (
                type(deadline) in (int, float) and time.monotonic() < deadline < float("inf")
            ):
                raise PlatformClientError("upload_budget", code="upload_budget", retryable=True)

        with self._lock:
            owner = self._performance_owner()
            person = self.operation_person_stamp()
            if not owner or not person[0] or self.offline_mode or self.is_guest:
                raise PlatformClientError("local_only", code="local_only")
            if expected_person != person or type(expected_person[1]) is not int:
                raise PlatformClientError("performance_owner_changed", code="performance_owner_changed")
        budget()
        try:
            result = self._performance_request(
                "POST", "/performance/boss/monthly/" + action, body=payload,
                operation_person=person, telemetry_owner=owner, expected_revision=person[1],
                timeout_seconds=5, deadline=deadline,
            )
        except (PlatformClientError, OSError) as exc:
            status = getattr(exc, "status_code", None)
            if status in (404, 405):
                code = "endpoint_unavailable"
            elif getattr(exc, "code", None) in ("operation_person_changed", "session_changed", "telemetry_owner_changed"):
                code = "performance_owner_changed"
            elif getattr(exc, "code", None) == "upload_budget":
                code = "upload_budget"
            else:
                code = "missing_query_failed" if action == "missing" else "upload_failed"
            raise PlatformClientError(code, code=code, status_code=status if type(status) is int else None,
                                      retryable=bool(getattr(exc, "retryable", False))) from None
        with self._lock:
            if self.operation_person_stamp() != person or self._performance_owner() != owner:
                raise PlatformClientError("performance_owner_changed", code="performance_owner_changed")
        budget()
        return result

    def boss_monthly_missing(self, date_from, date_to, *, account_label, account_id, scopes,
                             expected_person, deadline=None) -> list[list[str]]:
        """Return one strictly ordered missing-day list for every requested scope."""
        today = _china_today_iso()
        first, last = (_closed_monthly_date(value, today) for value in (date_from, date_to))
        days = (last - first).days + 1
        if not 1 <= days <= 366 or not isinstance(scopes, (list, tuple)) or not 1 <= len(scopes) <= 500:
            raise ValueError("invalid_monthly_range_or_scopes")
        payload = _monthly_fields({"boss_account_label": account_label, "boss_account_id": account_id}, account=True)
        payload.update(date_from=date_from, date_to=date_to, scopes=[_monthly_fields(scope) for scope in scopes])
        count = len(payload["scopes"])
        result = self._monthly_increment("missing", payload, expected_person, deadline)
        rows = result.get("scopes") if isinstance(result, dict) else None
        if (not isinstance(rows, list) or len(rows) != count or result.get("ok", True) is not True
                or result.get("date_from") != date_from or result.get("date_to") != date_to):
            raise PlatformClientError("missing_unverified", code="missing_unverified")
        allowed = {(first + timedelta(days=i)).isoformat() for i in range(days)}
        missing = []
        for i, row in enumerate(rows):
            values = row.get("missing_dates") if isinstance(row, dict) else None
            if (not isinstance(values, list) or len(values) > days
                    or type(row.get("index")) is not int or row["index"] != i
                    or any(not isinstance(value, str) or value not in allowed for value in values)
                    or any(a >= b for a, b in zip(values, values[1:]))):
                raise PlatformClientError("missing_unverified", code="missing_unverified")
            missing.append(list(values))
        return missing

    def ingest_boss_monthly_missing(self, body, *, expected_person, deadline=None) -> dict[str, Any]:
        """Insert closed days only. A failed or ambiguous receipt must never schedule an overwrite."""
        items = body.get("items") if isinstance(body, dict) else None
        if not isinstance(items, list) or not 1 <= len(items) <= 31:
            return {"ok": False, "code": "invalid_monthly_batch"}
        today = _china_today_iso()
        try:
            payload = _monthly_fields({k: body.get(k) for k in ("boss_account_label", "boss_account_id")}, account=True)
            payload.update(_monthly_fields({k: body.get(k) for k in ("boss_job_title", "boss_job_id")}))
            records, seen = [], set()
            for row in items:
                day = _closed_monthly_date(row.get("stat_date") if isinstance(row, dict) else None, today)
                if day in seen or any(type(row.get(k)) is not int or row[k] < 0 for k in _BOSS_MONTHLY_METRICS):
                    return {"ok": False, "code": "invalid_monthly_batch"}
                seen.add(day)
                records.append({key: row[key] for key in ("stat_date", *_BOSS_MONTHLY_METRICS)})
            payload["items"] = records
            result = self._monthly_increment("ingest-missing", payload, expected_person, deadline)
        except ValueError:
            return {"ok": False, "code": "invalid_monthly_batch"}
        except PlatformClientError as exc:
            failure = {"ok": False, "code": exc.code}
            if type(exc.status_code) is int and 100 <= exc.status_code <= 599:
                failure["status_code"] = exc.status_code
            return failure
        if isinstance(result, dict) and result.get("ok", True) is True:
            saved, existing = result.get("saved_count"), result.get("existing_count")
            if (type(saved) is int and type(existing) is int and min(saved, existing) >= 0
                    and saved + existing == len(seen)):
                return {"ok": True, "saved_count": saved, "existing_count": existing}
        return {"ok": False, "code": "receipt_unverified"}

    def boss_monthly_day(self, day, *, account_label, account_id, expected_person):
        """Look up only the closed all-jobs day under the same owner as monthly ingest."""
        query = {"date_from": day, "date_to": day, "boss_account_label": account_label.strip()[:128]}
        if account_id:
            query["boss_account_id"] = account_id.strip()[:180]
        # An unknown response is never proof of a gap.
        data = self._request_json(
            "GET", "/performance/boss/monthly", query=query, operation_person=expected_person,
            expected_revision=expected_person[1], renew_on_expiry=False, timeout_seconds=1.5,
        )
        rows = data.get("items") if isinstance(data, dict) else None
        if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict):
            if rows[0].get("stat_date") == day:
                return rows[0]
        if rows == []:
            return None
        raise ValueError("unverified monthly day")

    def ingest_boss_history(self, kind: str, body: dict[str, Any], *, expected_person,
                            deadline=None) -> dict[str, Any]:
        """Submit a verified BOSS history batch and recognize older platform deployments."""
        if kind not in ("open-jobs", "monthly"):
            raise ValueError("invalid BOSS history kind")
        owner = self._performance_owner()
        if self.offline_mode or self.is_guest or not owner:
            return {"ok": False, "code": "local_only"}
        if expected_person != self.operation_person_stamp():
            return {"ok": False, "code": "performance_owner_changed"}
        payload = PlatformClient._normalize_boss_history_body(kind, body)
        try:
            result = self._performance_request(
                "POST", f"/performance/boss/{kind}/ingest", body=payload,
                telemetry_owner=owner, operation_person=expected_person, timeout_seconds=5,
                **({"deadline": deadline} if deadline is not None else {}),
            )
        except PlatformClientError as exc:
            code = "endpoint_unavailable" if exc.status_code in (404, 405) else "upload_failed"
            detail = PlatformClient._sanitize_boss_history_error_detail(exc)
            return {
                "ok": False,
                "code": code,
                "status_code": exc.status_code,
                "detail": detail,
            }
        count = result.get("saved_count") if isinstance(result, dict) else None
        if type(count) is not int or count != len(payload["items"]) or result.get("ok") is False:
            return {"ok": False, "code": "receipt_unverified"}
        return {"ok": True, "saved_count": count}

    def ingest_daily_performance(
        self,
        *,
        stat_date: str,
        boss_account_label: str,
        records: list[dict[str, Any]],
        captured_stat_date: str | None = None,
        boss_account_id: str | None = None,
        enqueue_on_failure: bool = True,
        expected_person: tuple[str, int] | None = None,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        """Idempotently ingest yesterday's BOSS performance KPIs to ``POST /api/v1/performance/daily/ingest``."""
        clean_date = str(stat_date or "").strip()
        if not clean_date:
            raise ValueError("stat_date_required")
        clean_label = str(boss_account_label or "").strip() or "当前BOSS账号"
        if captured_stat_date and captured_stat_date != clean_date:
            return {"ok": False, "queued": False, "code": "performance_date_mismatch"}
        extended = bool(captured_stat_date or boss_account_id or any(
            isinstance(item, dict) and "collection_status" in item for item in records
        ))
        normalized_records = []
        for raw in records:
            if not isinstance(raw, dict) or raw.get("scope_type") not in ("all_jobs", "per_job"):
                return {"ok": False, "queued": False, "code": "performance_invalid_scope"}
            status = raw.get("collection_status", "success")
            if status not in ("success", "partial", "failed"):
                return {"ok": False, "queued": False, "code": "performance_invalid_status"}
            if extended and status != "failed" and not captured_stat_date:
                return {"ok": False, "queued": False, "code": "performance_captured_date_required"}
            job_id = raw.get("boss_job_id")
            job_title = str(raw.get("boss_job_title") or "").strip()
            if raw["scope_type"] == "per_job" and not (job_id or job_title):
                return {"ok": False, "queued": False, "code": "performance_invalid_scope"}
            reported_states = raw.get("metric_status") or {}
            metrics = {
                key: raw[key] for key in _PERFORMANCE_COUNTS
                if status != "failed" and type(raw.get(key)) is int and 0 <= raw[key] <= 2147483647
                and reported_states.get(key, "observed") == "observed"
            }
            if status == "success" and len(metrics) != len(_PERFORMANCE_COUNTS):
                return {"ok": False, "queued": False, "code": "performance_metrics_incomplete"}
            raw_metrics = raw.get("raw_metrics") or {}
            item = {
                "scope_type": raw["scope_type"],
                "boss_job_title": job_title,
                "unified_company_id": raw.get("unified_company_id"),
                "unified_job_id": raw.get("unified_job_id"),
                **metrics,
                "raw_metrics": {key: raw_metrics[key] for key in metrics if key in raw_metrics},
            }
            if extended:
                item["collection_status"] = status
                item["metric_status"] = {
                    key: "observed" if key in metrics else "unreadable" if (
                        reported_states.get(key) in ("observed", "unreadable")
                    ) else "missing" for key in _PERFORMANCE_COUNTS
                }
                if raw["scope_type"] == "per_job" and isinstance(job_id, str) and job_id.strip():
                    item["boss_job_id"] = job_id.strip()
            normalized_records.append(item)
        if not normalized_records:
            return {"ok": False, "queued": False, "code": "performance_metrics_incomplete"}
        body = {"stat_date": clean_date, "boss_account_label": clean_label, "records": normalized_records}
        if extended:
            body["captured_stat_date"] = captured_stat_date
            if isinstance(boss_account_id, str) and boss_account_id.strip():
                body["boss_account_id"] = boss_account_id.strip()
        if not self._performance_ingest_lock.acquire(blocking=deadline is None):
            return {"ok": False, "queued": False, "code": "performance_busy"}
        try:
            with self._lock:
                if expected_person is not None and expected_person != self.operation_person_stamp():
                    return {"ok": False, "queued": False, "code": "performance_owner_changed"}
                owner = self._performance_owner()
            if not owner:
                return {"ok": False, "queued": False, "code": "performance_owner_unverified"}
            with self._lock:
                pending = any(
                    task.kind == "performance_daily_ingest"
                    and task.payload.get("owner") == owner
                    and task.payload.get("body", {}).get("stat_date") == clean_date
                    and task.payload.get("body", {}).get("boss_account_label") == clean_label
                    and (not extended or task.payload.get("body") == body)
                    for task in self._retry_queue
                )
            if pending:
                return {"ok": False, "queued": True, "code": "performance_retry_pending"}
            try:
                result = self._post_performance(owner, body, expected_person=expected_person, deadline=deadline)
                if result.get("ok") and not result.get("skipped_duplicate"):
                    with self._lock:
                        self._persist_retry_queue()
                return result
            except PlatformClientError as exc:
                if enqueue_on_failure and exc.retryable:
                    payload = {"owner": owner, "body": body}
                    if extended:
                        payload["body_sha256"] = self._performance_body_digest(body)
                    self._enqueue_retry("performance_daily_ingest", payload, str(exc))
                    return {"ok": False, "queued": True, "error": str(exc), "code": exc.code}
                raise
        finally:
            self._performance_ingest_lock.release()

    @staticmethod
    def _complete_performance_record(raw: Any) -> bool:
        return (
            isinstance(raw, dict) and raw.get("scope_type") in ("all_jobs", "per_job")
            and (raw["scope_type"] == "all_jobs" or bool(str(raw.get("boss_job_title") or "").strip()))
            and all(type(raw.get(key)) is int and raw[key] >= 0 for key in _PERFORMANCE_COUNTS)
        )

    @staticmethod
    def _performance_body_digest(body: dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def _performance_owner(self) -> str:
        with self._lock:
            user = self._user or {}
            identity = user.get("id") or user.get("username")
            if not identity or not self._access_token:
                return ""
            identity_parts = (self._base_url, str(identity))
        return hashlib.sha256(json.dumps(identity_parts).encode()).hexdigest()

    def _supports_performance_collection_status(self, deadline=None) -> bool:
        # The platform has no capability endpoint. Inspect the actual request schema before
        # sending reports that a legacy API could interpret as zero-filled KPI rows.
        try:
            spec = self._request_json("GET", "/openapi.json", auth_required=False,
                                      **({"timeout_seconds": self._performance_timeout(deadline)} if deadline is not None else {}))
        except PlatformClientError as exc:
            if exc.retryable:
                raise
            return False
        components = spec.get("components") if isinstance(spec.get("components"), dict) else {}
        schemas = components.get("schemas") if isinstance(components.get("schemas"), dict) else {}
        request_schema = schemas.get("PerformanceIngestRequest") if isinstance(
            schemas.get("PerformanceIngestRequest"), dict) else {}
        record_schema = schemas.get("PerformanceRecordIn") if isinstance(
            schemas.get("PerformanceRecordIn"), dict) else {}
        request = request_schema.get("properties") if isinstance(request_schema.get("properties"), dict) else {}
        record = record_schema.get("properties") if isinstance(record_schema.get("properties"), dict) else {}
        paths = spec.get("paths") if isinstance(spec.get("paths"), dict) else {}
        route: dict[str, Any] = {}
        for path_key, path_value in paths.items():
            if not isinstance(path_key, str) or not isinstance(path_value, dict):
                continue
            clean_path = path_key.rstrip("/")
            if clean_path == "/api/v1/performance/daily/ingest" or clean_path.endswith(
                "/api/v1/performance/daily/ingest"
            ):
                route = path_value
                break
        return ("post" in route and {"boss_account_id", "captured_stat_date"} <= request.keys()
                and {"boss_job_id", "collection_status", "metric_status"} <= record.keys())

    def _post_performance(self, owner: str, body: dict[str, Any], *, expected_person=None,
                          deadline=None) -> dict[str, Any]:
        if owner != self._performance_owner():
            return {"ok": False, "queued": False, "code": "performance_owner_changed"}
        records = body.get("records")
        if not isinstance(records, list) or not records:
            return {"ok": False, "queued": False, "code": "performance_metrics_incomplete"}
        extended = "captured_stat_date" in body
        opts = {"deadline": deadline} if deadline is not None else {}
        if extended and self._supports_performance_collection_status(**opts):
            if owner != self._performance_owner():
                return {"ok": False, "queued": False, "code": "performance_owner_changed"}
            response = self._performance_request("POST", "/performance/daily/ingest", body=body, telemetry_owner=owner,
                                          operation_person=expected_person, **opts)
            results = response.get("results")
            if (response.get("ok") is False or not isinstance(results, list) or len(results) != len(records)
                    or any(not isinstance(item, dict) or item.get("result") not in ("written", "already_exists")
                           for item in results)):
                return {"ok": False, "queued": False, "code": "performance_receipt_unverified"}
            return {**response, "ok": True, "queued": False, "ingested": len(results)}
        legacy_skipped = 0
        if extended:
            original_count = len(records)
            records = [
                {key: value for key, value in item.items()
                 if key not in ("collection_status", "metric_status", "boss_job_id")}
                for item in records
                if item.get("collection_status") == "success" and self._complete_performance_record(item)
                and body.get("captured_stat_date") == body["stat_date"]
            ]
            if not records:
                return {"ok": False, "queued": False, "code": "performance_extended_protocol_unavailable"}
            legacy_skipped = original_count - len(records)
            body = {"stat_date": body["stat_date"], "boss_account_label": body["boss_account_label"],
                    "records": records}
        if any(not self._complete_performance_record(item) for item in records):
            return {"ok": False, "queued": False, "code": "performance_metrics_incomplete"}
        unsent: dict[str, dict[str, Any]] = {}
        for item in records:
            identity = (owner, body["stat_date"], body["boss_account_label"],
                        item["scope_type"], item["boss_job_title"] if item["scope_type"] == "per_job" else "")
            key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
            if key not in self._performance_receipts:
                unsent.setdefault(key, item)
        if not unsent:
            return {"ok": True, "queued": False, "ingested": 0, "skipped_duplicate": True,
                    "legacy_skipped_records": legacy_skipped}
        response = self._performance_request(
            "POST", "/performance/daily/ingest", body={**body, "records": list(unsent.values())},
            telemetry_owner=owner, operation_person=expected_person, **opts,
        )
        if response.get("ok") is False:
            return {**response, "queued": False}
        if deadline is not None and (response.get("ok") is not True or (
                "ingested" in response and (type(response["ingested"]) is not int or response["ingested"] != len(unsent)))):
            return {"ok": False, "queued": False, "code": "performance_receipt_unverified"}
        with self._lock:
            self._performance_receipts.update(dict.fromkeys(unsent))
            self._performance_receipts = dict(list(self._performance_receipts.items())[-2048:])
        return {"ok": True, "queued": False, "ingested": len(unsent),
                "legacy_skipped_records": legacy_skipped, **response}

    def get_latest_desktop_update(
        self,
        *,
        channel: str = "stable",
        current_version: str = "1.6.1-beta.4",
    ) -> dict[str, Any]:
        """Query ``GET /api/v1/desktop/updates/latest`` for desktop release metadata."""
        ch = "beta" if str(channel or "").strip().lower() == "beta" else "stable"
        return self._request_json(
            "GET",
            "/desktop/updates/latest",
            query={"channel": ch, "current_version": str(current_version or "1.6.1-beta.4").strip()},
            auth_required=False,
        )

    # ------------------------------------------------------------------ Wordbook Version Tracking

    @staticmethod
    def _wordbook_version_key(wordbook_id: int | None, job_id: int | None) -> str:
        if wordbook_id is not None:
            return f"wb:{int(wordbook_id)}"
        if job_id is not None:
            return f"job:{int(job_id)}"
        return ""

    def _load_wordbook_versions(self) -> None:
        if self._wordbook_versions_path is None or not self._wordbook_versions_path.is_file():
            return
        try:
            raw = json.loads(self._wordbook_versions_path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                loaded: dict[str, dict[str, Any]] = {}
                for k, v in raw.items():
                    if isinstance(k, str) and isinstance(v, dict):
                        loaded[k] = {
                            "published_version": int(v.get("published_version") or 1),
                            # Older builds persisted the integer revision as ``v<n>``; drop it
                            # so it is never shown or compared as a real web label.
                            "version_label": normalize_wordbook_version_label(v.get("version_label")),
                            "updated_at": str(v.get("updated_at") or ""),
                        }
                with self._lock:
                    self._wordbook_versions = loaded
        except (OSError, ValueError, TypeError):
            pass

    def _persist_wordbook_versions(self) -> None:
        if self._wordbook_versions_path is None:
            return
        try:
            with self._lock:
                snapshot = dict(self._wordbook_versions)
            encoded = (json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            _atomic_write_json_bytes(self._wordbook_versions_path, encoded, prefix=".wbver-")
        except OSError:
            pass

    def _record_and_check_wordbook_version(
        self,
        *,
        wordbook_id: int | None,
        job_id: int | None,
        published_version: int,
        version_label: str,
    ) -> dict[str, Any]:
        key = self._wordbook_version_key(wordbook_id, job_id)
        if not key:
            return {
                "version_changed": False,
                "previous_published_version": None,
                "previous_version_label": "",
            }
        with self._lock:
            prev = self._wordbook_versions.get(key)
            prev_ver = int(prev["published_version"]) if isinstance(prev, dict) and prev.get("published_version") is not None else None
            prev_label = str(prev.get("version_label") or "") if isinstance(prev, dict) else ""
            changed = _is_version_upgraded(prev_ver, prev_label, published_version, version_label)
            should_save = prev is None or changed or prev_ver != published_version or prev_label != version_label
            if should_save:
                self._wordbook_versions[key] = {
                    "published_version": int(published_version),
                    "version_label": str(version_label),
                    "updated_at": _utc_now_iso(),
                }
        if should_save:
            self._persist_wordbook_versions()
        return {
            "version_changed": changed,
            "previous_published_version": prev_ver,
            "previous_version_label": prev_label,
        }

    # ------------------------------------------------------------------ Local Retry Queue (Persistent & Idempotent)

    def _serialize_retry_task_for_disk(self, task: _RetryTask) -> dict[str, Any]:
        kind = str(task.kind or "")
        raw_payload = task.payload if isinstance(task.payload, dict) else {}
        if kind == "candidate_asset":
            disk_payload: dict[str, Any] = {}
            for k, v in raw_payload.items():
                if k == "image_bytes":
                    continue
                if _is_sensitive_retry_key(k):
                    continue
                disk_payload[str(k)] = _sanitize_retry_value(v)
            img_raw = raw_payload.get("image_bytes")
            if isinstance(img_raw, (bytes, bytearray)) and img_raw:
                blob = bytes(img_raw)
                is_large_image = len(blob) > self._max_asset_persist_bytes
                if is_large_image:
                    disk_payload["binary_omitted"] = True
                    disk_payload["binary_size_bytes"] = len(blob)
                    disk_payload["binary_sha256_prefix"] = hashlib.sha256(blob).hexdigest()[:16]
                else:
                    disk_payload["image_bytes_b64"] = base64.b64encode(blob).decode("ascii")
            elif raw_payload.get("binary_omitted"):
                disk_payload["binary_omitted"] = True
                if "binary_size_bytes" in raw_payload:
                    disk_payload["binary_size_bytes"] = int(raw_payload["binary_size_bytes"] or 0)
        else:
            disk_payload = _sanitize_retry_value(raw_payload)
            if not isinstance(disk_payload, dict):
                disk_payload = {}

        has_omitted_binary = _contains_omitted_binary(disk_payload)
        entry: dict[str, Any] = {
            "kind": kind,
            "attempts": max(0, int(task.attempts)),
            "created_at": float(task.created_at),
            "next_retry_at": float(task.next_retry_at),
            "last_error": _scrub_retry_text(task.last_error, max_length=300),
        }
        if task.candidate_owner:
            entry["candidate_owner"] = task.candidate_owner
        if has_omitted_binary:
            entry["binary_omitted"] = True

        # Encrypt retry payload (including chat_ingest / unanswered_question candidate PII & messages) via DPAPI
        encrypted_b64: str | None = None
        if self._retry_cipher is not None:
            try:
                raw_json = json.dumps(disk_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                ct = self._retry_cipher.protect(raw_json)
                encrypted_b64 = base64.b64encode(ct).decode("ascii")
            except Exception:
                encrypted_b64 = None

        if encrypted_b64 is not None:
            entry["scheme"] = "dpapi-current-user"
            entry["payload_dpapi"] = encrypted_b64
        else:
            if kind == "xiaoba":
                entry["scheme"] = "memory-only"
                return entry
            # Safe non-Windows fallback: never persist unredacted candidate chat PII in plaintext
            entry["scheme"] = "redacted-fallback"
            fallback_payload = _redact_retry_pii_fallback(disk_payload)
            entry["payload"] = fallback_payload if isinstance(fallback_payload, dict) else {}

        return entry

    def _deserialize_retry_task_from_disk(self, raw: Any) -> _RetryTask | None:
        if not isinstance(raw, dict):
            return None
        kind = str(raw.get("kind") or "").strip()
        if not kind:
            return None

        payload: Any = None
        if kind == "xiaoba" and not raw.get("payload_dpapi"):
            return None
        enc_b64 = raw.get("payload_dpapi")
        if isinstance(enc_b64, str) and enc_b64:
            if self._retry_cipher is None:
                return None
            try:
                plaintext = self._retry_cipher.unprotect(base64.b64decode(enc_b64))
                payload = json.loads(plaintext.decode("utf-8"))
            except Exception:
                return None
        else:
            payload = raw.get("payload")

        if not isinstance(payload, dict):
            return None
        restored_payload = dict(payload)
        if kind == "candidate_asset" and isinstance(restored_payload.get("image_bytes_b64"), str):
            try:
                restored_payload["image_bytes"] = base64.b64decode(restored_payload.pop("image_bytes_b64"))
            except Exception:
                restored_payload.pop("image_bytes_b64", None)
                restored_payload["binary_omitted"] = True
        return _RetryTask(
            kind=kind,
            payload=restored_payload,
            candidate_owner=str(raw.get("candidate_owner") or ""),
            attempts=max(0, int(raw.get("attempts") or 0)),
            created_at=float(raw.get("created_at") or time.time()),
            next_retry_at=float(raw.get("next_retry_at") or 0.0),
            last_error=str(raw.get("last_error") or "")[:300],
        )

    def _load_persisted_retry_queue(self) -> None:
        if self._retry_queue_path is None or not self._retry_queue_path.is_file():
            return
        try:
            raw_text = self._retry_queue_path.read_text(encoding="utf-8-sig")
            parsed = json.loads(raw_text)
        except (OSError, ValueError):
            return
        if isinstance(parsed, dict):
            receipts = parsed.get("performance_receipts")
            if isinstance(receipts, list):
                self._performance_receipts = {
                    key: None for key in receipts[-2048:]
                    if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key)
                }
        items = parsed.get("items") if isinstance(parsed, dict) else parsed
        if not isinstance(items, list):
            return
        restored: list[_RetryTask] = []
        for entry in items[-self._max_retry_queue :]:
            task = self._deserialize_retry_task_from_disk(entry)
            if task is not None:
                restored.append(task)
        with self._lock:
            self._retry_queue = deque(restored, maxlen=self._max_retry_queue)

    def _persist_retry_queue(self) -> None:
        if self._retry_queue_path is None:
            return
        with self._lock:
            tasks_snapshot = list(self._retry_queue)[-self._max_retry_queue :]
            serialized = [self._serialize_retry_task_for_disk(t) for t in tasks_snapshot]

            def _encode(entries: list[dict[str, Any]]) -> bytes:
                receipt_limit = min(2048, self._max_retry_queue_bytes // 270)
                wrapper = {"version": 2, "items": entries,
                           "performance_receipts": list(self._performance_receipts)[-receipt_limit:]}
                return (json.dumps(wrapper, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

            encoded = _encode(serialized)
            trimmed = False
            while len(encoded) > self._max_retry_queue_bytes and serialized:
                serialized.pop(0)
                if self._retry_queue:
                    self._retry_queue.popleft()
                trimmed = True
                encoded = _encode(serialized)

            if len(encoded) > self._max_retry_queue_bytes:
                serialized = []
                self._retry_queue.clear()
                encoded = _encode(serialized)
            elif trimmed and len(self._retry_queue) > len(serialized):
                while len(self._retry_queue) > len(serialized):
                    self._retry_queue.popleft()

        try:
            _atomic_write_json_bytes(self._retry_queue_path, encoded, prefix=".retryq-")
        except OSError:
            pass

    def _enqueue_retry(self, kind: str, payload: dict[str, Any], error: str, *, candidate_owner: str | None = None) -> None:
        clean_error = _scrub_retry_text(error, max_length=300)
        with self._lock:
            if candidate_owner is None and kind in ("daily_mapping", "daily_mappings_batch", "telemetry_events"):
                candidate_owner = self.candidate_name_scope()
            if kind == "candidate_asset":
                size = len(payload.get("image_bytes") or b"")
                used = sum(len(t.payload.get("image_bytes") or b"") for t in self._retry_queue
                           if t.kind == "candidate_asset")
                if used + size > 16 * 1024 * 1024:
                    raise PlatformClientError("离线截图达到 16 MiB 上限，已保留结构化记录",
                                              code="asset_queue_full")
            self._retry_queue.append(
                _RetryTask(
                    kind=kind,
                    payload=payload,
                    attempts=1,
                    next_retry_at=0.0,
                    last_error=clean_error,
                    candidate_owner=candidate_owner or "",
                )
            )
            self._persist_retry_queue()

    def flush_retry_queue(
        self,
        *,
        max_items: int | None = None,
        ignore_backoff: bool = False,
    ) -> dict[str, Any]:
        """Replay queued telemetry/candidate/asset/chat/mapping/unanswered/performance items idempotently."""
        with self._performance_ingest_lock:
            return self._flush_retry_queue(max_items=max_items, ignore_backoff=ignore_backoff)

    def _flush_retry_queue(self, *, max_items: int | None, ignore_backoff: bool) -> dict[str, Any]:
        succeeded = 0
        requeued = 0
        dropped = 0
        deferred = 0

        with self._lock:
            initial_len = len(self._retry_queue)
            if not self._access_token:
                return {
                    "succeeded": 0,
                    "requeued": 0,
                    "dropped": 0,
                    "deferred": initial_len,
                    "remaining": initial_len,
                }
        limit = initial_len if max_items is None else min(initial_len, max(0, int(max_items)))
        if limit <= 0:
            return {
                "succeeded": 0,
                "requeued": 0,
                "dropped": 0,
                "deferred": 0,
                "remaining": self.pending_queue_size,
            }

        processed = 0
        scanned = 0
        now_ts = time.time()
        deferred_tasks: list[_RetryTask] = []

        try:
            while processed < limit and scanned < initial_len:
                with self._lock:
                    if not self._retry_queue:
                        break
                    task = self._retry_queue.popleft()
                scanned += 1

                if task.kind == "performance_daily_ingest":
                    owner = task.payload.get("owner")
                    performance_body = task.payload.get("body")
                    if (not owner or not isinstance(performance_body, dict)
                            or ("captured_stat_date" in performance_body
                                and task.payload.get("body_sha256") != self._performance_body_digest(performance_body))):
                        # Discard unverified old payloads and snapshots altered during persistence.
                        dropped += 1
                        processed += 1
                        continue
                    if owner != self._performance_owner():
                        deferred_tasks.append(task)
                        deferred += 1
                        continue

                    yesterday = (date.fromisoformat(_china_today_iso()) - timedelta(days=1)).isoformat()
                    if performance_body.get("stat_date") != yesterday:
                        # An old daily snapshot must not repopulate a historical gap.
                        if self._retry_queue_path is not None:
                            try:
                                data = json.dumps(self._serialize_retry_task_for_disk(task)).encode()
                                key = hashlib.sha256(data).hexdigest()
                                _atomic_write_json_bytes(self._retry_queue_path.with_name(f"daily-{key}.expired"),
                                                         data, prefix=".daily-")
                            except OSError:
                                deferred_tasks.append(task)
                                deferred += 1
                                continue
                        dropped += 1
                        processed += 1
                        continue

                if task.kind == "candidate_asset" and (
                    task.payload.get("asset_kind") not in VALID_ASSET_KINDS
                    or not isinstance(task.payload.get("image_bytes"), (bytes, bytearray))
                    or not task.payload["image_bytes"]
                ):
                    # Old screenshot formats and omitted binaries cannot be replayed.
                    dropped += 1
                    processed += 1
                    continue
                if task.kind == "xiaoba" and int(task.payload.get("observed") or 0) <= time.time() - 1800:
                    self._notice_event("stale")
                    dropped += 1
                    continue
                if task.kind in ("daily_mapping", "daily_mappings_batch", "telemetry_events") and not task.candidate_owner:
                    # Legacy records have no provable owner. Never upload them as a different user.
                    dropped += 1
                    continue
                if task.kind in ("verified_download", "telemetry_events", "candidates_batch", "candidate_asset", "chat_ingest", "unanswered_question", "xiaoba", "semantic_receipt",
                                 "daily_mapping", "daily_mappings_batch"):
                    if not task.candidate_owner or task.candidate_owner != self.candidate_name_scope():
                        deferred_tasks.append(task)
                        deferred += 1
                        continue

                if not ignore_backoff and task.next_retry_at > now_ts:
                    deferred_tasks.append(task)
                    deferred += 1
                    continue

                processed += 1
                try:
                    if task.kind == "verified_download":
                        self._request_json("POST", "/desktop/updates/download-completed", body=task.payload,
                                           auth_required=True, candidate_owner=task.candidate_owner, timeout_seconds=5)
                    elif task.kind == "telemetry_events":
                        self._request_json("POST", "/telemetry/events/batch", body=task.payload, auth_required=True, candidate_owner=task.candidate_owner)
                    elif task.kind == "candidates_batch":
                        self.upload_candidates_batch(task.payload["records"], enqueue_on_failure=False,
                                                     candidate_owner=task.candidate_owner)
                    elif task.kind == "candidate_asset":
                        p = task.payload
                        self.upload_candidate_asset(
                            p["candidate_uid"],
                            p["asset_kind"],
                            bytes(p["image_bytes"]),
                            filename=p.get("filename"),
                            mime_type=p.get("mime_type", "image/png"),
                            candidate_record_id=p.get("candidate_record_id"),
                            candidate_name=p.get("candidate_name", ""),
                            enqueue_on_failure=False,
                            candidate_owner=task.candidate_owner,
                        )
                    elif task.kind == "semantic_receipt":
                        self.hosting_request("POST", "/knowledge/semantic-fallbacks/receipt",
                                             candidate_owner=task.candidate_owner, body=task.payload)
                    elif task.kind == "xiaoba":
                        self._send_notice(task.payload, task.candidate_owner)
                    elif task.kind == "chat_ingest":
                        self._request_json("POST", "/chats/ingest", body=task.payload,
                                           auth_required=True, candidate_owner=task.candidate_owner)
                    elif task.kind == "unanswered_question":
                        self._request_json("POST", "/unanswered-questions", body=task.payload,
                                           auth_required=True, candidate_owner=task.candidate_owner)
                    elif task.kind == "performance_daily_ingest":
                        if not self._post_performance(task.payload["owner"], task.payload["body"]).get("ok"):
                            dropped += 1
                            continue
                    elif task.kind == "daily_mappings_batch":
                        self._request_json("POST", "/mappings/batch", body=task.payload, auth_required=True, candidate_owner=task.candidate_owner)
                    elif task.kind == "daily_mapping":
                        try:
                            self._request_json("POST", "/mappings/daily", body=task.payload, auth_required=True, candidate_owner=task.candidate_owner)
                        except PlatformClientError as map_exc:
                            if map_exc.status_code in (404, 405):
                                self._request_json("POST", "/mappings", body=task.payload, auth_required=True, candidate_owner=task.candidate_owner)
                            else:
                                raise
                    else:
                        dropped += 1
                        continue
                    succeeded += 1
                except PlatformClientError as exc:
                    if exc.code == "candidate_owner_changed":
                        deferred_tasks.append(task)
                        deferred += 1
                    elif exc.status_code == 401:
                        # Authentication failures do not consume data upload attempts.
                        deferred_tasks.append(task)
                        deferred += 1
                        task.next_retry_at = time.time() + 60
                        break
                    elif exc.retryable:
                        task.attempts += 1
                        task.last_error = _scrub_retry_text(str(exc), max_length=300)
                        if task.attempts <= DEFAULT_MAX_RETRY_ATTEMPTS:
                            backoff_s = min(300.0, 2.0 * (2 ** min(task.attempts - 1, 7)))
                            task.next_retry_at = time.time() + backoff_s
                            with self._lock:
                                self._retry_queue.append(task)
                            requeued += 1
                        else:
                            dropped += 1
                        # Stop early on network outage so we don't spin through every queued item
                        if exc.code == "network_error":
                            break
                    else:
                        dropped += 1
                except Exception:
                    dropped += 1
        finally:
            with self._lock:
                for dt in reversed(deferred_tasks):
                    self._retry_queue.appendleft(dt)
                self._persist_retry_queue()

        return {
            "succeeded": succeeded,
            "requeued": requeued,
            "dropped": dropped,
            "deferred": deferred,
            "remaining": self.pending_queue_size,
        }


class PlatformTelemetryReporter:
    """Non-blocking background telemetry/candidate/asset reporter hook for ElectronGreetingLoop.

    Candidate uploads use a bounded daemon queue. Run telemetry is committed locally
    before the background worker can upload it.
    """

    def __init__(
        self,
        client: PlatformClient,
        *,
        company_id: int | None = None,
        job_id: int | None = None,
        device_id: str = "",
        max_pending: int = 256,
        on_error: Callable[[str], None] | None = None,
        on_warning: Callable[[str], None] | None = None,
        candidate_owner: str | None = None,
    ) -> None:
        self.client = client
        mapping = client.active_mapping or {}
        self.company_id = company_id if company_id is not None else mapping.get("company_id")
        self.job_id = job_id if job_id is not None else mapping.get("job_id")
        self.device_id = str(device_id or socket.gethostname() or "desktop")[:128]
        self._on_error = on_error
        self._on_warning = on_warning
        self._session_uid: str | None = None
        self._session: dict[str, Any] | None = None
        self._owner = ""
        candidate_scope = getattr(client, "candidate_name_scope", None)
        self._candidate_owner = (
            candidate_owner if candidate_owner is not None else (candidate_scope() if candidate_scope else "")
        )
        self._frame_lock = threading.Lock()
        self._pending_frame_bytes = 0
        self._clock_lock = threading.Lock()
        self._running_since: float | None = None
        self._whole_seconds = 0
        self._fractional_seconds = 0.0
        self._stopped = False
        self._flush_requested = threading.Event()
        self._queue: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue(maxsize=max(16, int(max_pending)))
        self._closed = threading.Event()
        self._worker = threading.Thread(
            target=self._run_worker,
            name="platform-telemetry-reporter",
            daemon=True,
        )
        self._worker.start()

    def _enqueue(self, action: str, payload: dict[str, Any]) -> bool:
        if self._closed.is_set() or not self.client.is_authenticated or self.client.offline_mode:
            return False
        frame = payload.get("capture_frame")
        size = len(frame[0]) if frame else 0
        with self._frame_lock:
            stripped = self._pending_frame_bytes + size > 48 * 1024 * 1024
            if stripped:
                payload = {**payload, "capture_frame": None}
                size = 0
            try:
                self._queue.put_nowait((action, payload))
                self._pending_frame_bytes += size
            except queue.Full:
                return False
        if stripped and self._on_warning:
            self._on_warning("截图待上传量超过 48 MiB，本条保留结构化简历和判定，不追加截图")
        return True

    def start_session(self, *, run_id: str, position: str = "", now: float | None = None,
                      running: bool = True) -> bool:
        self._session_uid = f"run-{run_id[:24]}"
        self._owner = "" if self.client.offline_mode else self.client._performance_owner()
        self._session = {
            "session_uid": self._session_uid,
            "device_id": self.device_id,
            "started_at": _utc_now_iso(),
            "status": "running",
        }
        with self._clock_lock:
            if self._stopped:
                return False
            if running:
                self._running_since = time.monotonic() if now is None else now
            return self.report_event("start")

    def update_duration(self, now: float, event_type: str = "heartbeat", *, reason: str = "") -> None:
        with self._clock_lock:
            if self._stopped:
                return
            if event_type == "resume":
                if self._running_since is None:
                    self._running_since = now
                    self.report_event("resume")
                return
            since = self._running_since
            if event_type == "heartbeat" and (since is None or now - since < 30):
                return
            if since is None and event_type != "stop":
                return
            total = self._fractional_seconds + (max(0.0, now - since) if since is not None else 0.0)
            seconds = int(total)
            self._whole_seconds += seconds
            self._fractional_seconds = total - seconds
            self._running_since = now if event_type == "heartbeat" else None
            self._stopped = event_type == "stop"
            # Preserve the elapsed time across long scheduling gaps within the platform's per-event limit.
            while seconds > _MAX_TELEMETRY_DURATION_SECONDS:
                self.report_event("heartbeat", duration_delta_seconds=_MAX_TELEMETRY_DURATION_SECONDS)
                seconds -= _MAX_TELEMETRY_DURATION_SECONDS
            self.report_event(
                event_type, duration_delta_seconds=seconds,
                payload={"pause_reason": reason} if reason else None,
            )

    def active_seconds(self, now: float) -> int:
        with self._clock_lock:
            active = 0.0 if self._running_since is None else max(0.0, now - self._running_since)
            return self._whole_seconds + int(self._fractional_seconds + active)

    def report_candidate(
        self,
        record: dict[str, Any],
        *,
        capture_frame: tuple[bytes, int, int] | None = None,
    ) -> bool:
        rec = dict(record)
        if rec.get("company_id") is None and self.company_id is not None:
            rec["company_id"] = self.company_id
        if rec.get("job_id") is None and self.job_id is not None:
            rec["job_id"] = self.job_id
        owner = self._candidate_owner
        if not owner or self._closed.is_set():
            return False
        if owner == self.client.candidate_name_scope() and self._enqueue(
            "candidate", {"record": rec, "capture_frame": capture_frame, "owner": owner},
        ):
            return True
        self.client._enqueue_retry(
            "candidates_batch", {"records": [rec]}, "candidate_worker_deferred", candidate_owner=owner,
        )
        return True

    def report_event(
        self,
        event_type: str,
        *,
        duration_delta_seconds: int = 0,
        payload: dict[str, Any] | None = None,
    ) -> bool:
        if not self._owner or self._session is None:
            return False
        self.client._queue_run_telemetry({
            "owner": self._owner,
            "session": self._session,
            "event": {
                "client_event_id": f"ev-{uuid.uuid4().hex[:20]}",
                "event_type": event_type,
                "event_time": _utc_now_iso(),
                "duration_delta_seconds": max(0, int(duration_delta_seconds)),
                "payload": dict(payload or {}),
            },
        })
        self._flush_requested.set()
        return True

    def report_unanswered_question(
        self,
        question_text: str,
        *,
        candidate_uid: str = "",
        topic_category: str = "general",
        context_messages: list[dict[str, Any]] | None = None,
    ) -> bool:
        return self._enqueue(
            "unanswered_question",
            {
                "question_text": question_text,
                "owner": self._candidate_owner,
                "candidate_uid": candidate_uid,
                "topic_category": topic_category,
                "context_messages": list(context_messages or []),
            },
        )

    def finish_session(self, summary: dict[str, Any] | None = None, *, flush_timeout_s: float = 3.0,
                       now: float | None = None) -> None:
        self.update_duration(time.monotonic() if now is None else now, "stop")
        self.close(timeout_s=flush_timeout_s)

    def close(self, *, timeout_s: float = 3.0) -> None:
        if not self._closed.is_set():
            self._closed.set()
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
        if self._worker.is_alive() and self._worker is not threading.current_thread():
            self._worker.join(timeout=max(0.1, float(timeout_s)))

    def _run_worker(self) -> None:
        # Retry the persisted event batch, never recreate the event or block the
        # UI/record queue in a sleep. Shutdown leaves unsent rows in the ledger.
        retry_at = 0.0
        failures = 0
        while True:
            now = time.monotonic()
            if (not retry_at and self._flush_requested.is_set()) or (retry_at and now >= retry_at):
                self._flush_requested.clear()
                retry_at = 0.0
                try:
                    self.client.flush_run_telemetry(on_rejected=self._on_warning)
                    failures = 0
                except Exception as exc:
                    if isinstance(exc, (TimeoutError, ConnectionError)) or (
                        isinstance(exc, PlatformClientError) and exc.status_code not in (401, 403)
                        and (exc.retryable or exc.code == "network_error")
                    ):
                        failures += 1
                        retry_at = time.monotonic() + min(30, 2 ** min(failures, 5))
                    else:
                        failures = 0
                    if self._on_error is not None:
                        try:
                            self._on_error(f"run_telemetry:flush_failed {telemetry_error_summary(exc)}")
                        except Exception:
                            pass
            try:
                item = self._queue.get(timeout=0.25)
            except queue.Empty:
                if self._closed.is_set():
                    break
                continue
            if item is None:
                self._queue.task_done()
                continue
            action, payload = item
            try:
                self._handle_task(action, payload)
            except Exception as exc:
                if self._on_error is not None:
                    try:
                        self._on_error(f"{action} {format_platform_error_diag(exc)}")
                    except Exception:
                        pass
            finally:
                if payload.get("capture_frame"):
                    with self._frame_lock:
                        self._pending_frame_bytes -= len(payload["capture_frame"][0])
                self._queue.task_done()
                del item, payload

    def _handle_task(self, action: str, payload: dict[str, Any]) -> None:
        if action == "candidate":
            rec = dict(payload["record"])
            owner = payload["owner"]
            if owner != self.client.candidate_name_scope():
                self.client._enqueue_retry(
                    "candidates_batch", {"records": [rec]}, "candidate_owner_changed", candidate_owner=owner,
                )
                return
            cached = self.client._telemetry_session
            if rec.get("session_id") is None and cached and cached[:2] == (self._owner, self._session_uid):
                rec["session_id"] = cached[2]
            result = self.client.upload_candidates_batch([rec], enqueue_on_failure=True, candidate_owner=owner)
            frame = payload.get("capture_frame")
            uid = str(rec.get("candidate_uid") or rec.get("candidate_hash") or "").strip()
            highlights = rec.get("resume_highlights") if isinstance(rec.get("resume_highlights"), dict) else None
            if result.get("ok") and uid and frame is not None:
                ids = result.get("record_ids") or []
                record_id = ids[0] if ids and isinstance(ids[0], int) else None
                upload_kwargs: dict[str, Any] = {
                    "candidate_record_id": record_id,
                    "candidate_owner": owner,
                    "asset_purpose": "talent_archive",
                    "retention_days": 0,
                }
                if highlights is not None:
                    upload_kwargs["resume_highlights"] = highlights
                try:
                    try:
                        asset = self.client.upload_resume_asset(uid, frame, **upload_kwargs)
                    except TypeError:
                        upload_kwargs.pop("resume_highlights", None)
                        upload_kwargs.pop("asset_purpose", None)
                        upload_kwargs.pop("retention_days", None)
                        asset = self.client.upload_resume_asset(uid, frame, **upload_kwargs)
                    if isinstance(asset, dict) and asset.get("code") == _DISK_IMAGE_PAUSED and self._on_warning is not None:
                        self._on_warning(f"{_DISK_IMAGE_PAUSED} (HTTP 507)，已跳过复核截图，候选人 JSON 已上报")
                except Exception as exc:
                    if self._on_error is not None:
                        try:
                            self._on_error(f"resume_asset_upload {format_platform_error_diag(exc)}")
                        except Exception:
                            pass

            # Opportunistically drain any previously queued retry items.
            if self.client.pending_queue_size > 0:
                self.client.flush_retry_queue(max_items=5)
            return

        if action == "unanswered_question":
            try:
                self.client.report_unanswered_question(
                    payload["question_text"],
                    company_id=self.company_id,
                    job_id=self.job_id,
                    candidate_uid=payload.get("candidate_uid", ""),
                    topic_category=payload.get("topic_category", "general"),
                    context_messages=payload.get("context_messages") or [],
                    candidate_owner=payload["owner"],
                    enqueue_on_failure=True,
                )
            except PlatformClientError:
                pass
