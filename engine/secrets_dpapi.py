"""Windows DPAPI encrypted credential store for Boss Hosting Desktop.

Stores all sensitive credentials (LLM API key, RAG API key, RAG Base URL,
RAG username) encrypted for the current Windows user at
``%LOCALAPPDATA%\\BossHostingDesktop\\secrets.dpapi`` using
``CryptProtectData`` / ``CryptUnprotectData`` with ``CRYPTPROTECT_UI_FORBIDDEN``.

No plaintext credential copy is ever written to the state directory or logs.
"""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import tempfile
import time
import threading
from contextlib import contextmanager
from typing import Any, Callable, Protocol
import urllib.parse

import state_paths

CRYPTPROTECT_UI_FORBIDDEN = 0x1
DPAPI_DESCRIPTION = "BossHostingDesktop Secrets"
SECRET_FIELDS = (
    "llm_api_key",
    "rag_api_key",
    "rag_base_url",
    "rag_username",
    "rag_console_url",
)
STORE_VERSION = 1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


class SecretCipher(Protocol):
    """Protocol allowing DPAPI or pure in-memory ciphers in tests."""

    def protect(self, plaintext: bytes) -> bytes: ...
    def unprotect(self, ciphertext: bytes) -> bytes: ...


class WindowsDpapiCipher:
    """User-bound Windows DPAPI cipher (CRYPTPROTECT_UI_FORBIDDEN)."""

    def __init__(self, description: str = DPAPI_DESCRIPTION):
        self.description = description

    def protect(self, plaintext: bytes) -> bytes:
        return dpapi_protect(plaintext, description=self.description)

    def unprotect(self, ciphertext: bytes) -> bytes:
        return dpapi_unprotect(ciphertext)


class InMemoryMockCipher:
    """Deterministic reversible cipher for pure in-memory / non-Windows tests."""

    PREFIX = b"MOCKDPAPI:v1:"

    def protect(self, plaintext: bytes) -> bytes:
        return self.PREFIX + base64.b64encode(plaintext)

    def unprotect(self, ciphertext: bytes) -> bytes:
        if not ciphertext.startswith(self.PREFIX):
            raise ValueError("invalid_mock_dpapi_blob")
        return base64.b64decode(ciphertext[len(self.PREFIX):])


def dpapi_protect(plaintext: bytes, *, description: str = DPAPI_DESCRIPTION) -> bytes:
    """Encrypt bytes with Windows DPAPI (current user scope, UI forbidden)."""
    if os.name != "nt":
        raise OSError("Windows DPAPI is only available on Windows")
    if not isinstance(plaintext, (bytes, bytearray)):
        raise TypeError("plaintext_must_be_bytes")
    raw = bytes(plaintext)
    buf = (ctypes.c_ubyte * max(1, len(raw)))()
    if raw:
        ctypes.memmove(buf, raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DATA_BLOB()

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL

    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        description,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(ciphertext: bytes) -> bytes:
    """Decrypt bytes with Windows DPAPI (current user scope, UI forbidden)."""
    if os.name != "nt":
        raise OSError("Windows DPAPI is only available on Windows")
    if not isinstance(ciphertext, (bytes, bytearray)) or not ciphertext:
        raise ValueError("invalid_dpapi_ciphertext")
    raw = bytes(ciphertext)
    buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DATA_BLOB()

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def mask_secret(value: str | None) -> str:
    """Return a safe masked representation (e.g. ``sk-****1234``), never plaintext."""
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) <= 4:
        return "****"
    if len(text) <= 8:
        return text[:1] + "****" + text[-2:]
    for prefix in ("sk-", "rag_", "ghp_", "gho_", "github_pat_"):
        if text.startswith(prefix):
            return f"{prefix}****{text[-4:]}"
    return f"{text[:3]}****{text[-4:]}"


def mask_url(url: str | None) -> str:
    """Return a masked URL safe for UI status display without leaking full private host."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlparse(raw)
    if not parsed.scheme or not parsed.hostname:
        return mask_secret(raw)
    host = parsed.hostname
    if len(host) > 6:
        host_masked = f"{host[:2]}***{host[-4:]}"
    else:
        host_masked = "***"
    path = parsed.path or ""
    return f"{parsed.scheme}://{host_masked}{path}"


def validate_https_url(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlparse(raw)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("invalid_https_url")
    return raw.rstrip("/") + "/"


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".secrets-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        for delay in (0.03, 0.08, 0.2, None):
            try:
                os.replace(tmp_name, path)
                break
            except PermissionError:
                if delay is None:
                    raise
                time.sleep(delay)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


_write_lock = threading.RLock()


@contextmanager
def _update_guard(path):
    with _write_lock:
        if os.name != "nt" or path is None:
            yield
            return
        import msvcrt
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_name(path.name + ".lock").open("a+b") as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


class SecretsStore:
    """Encrypted credential store backed by DPAPI (or in-memory storage for tests)."""

    def __init__(
        self,
        path: Path | str | None = None,
        *,
        cipher: SecretCipher | None = None,
        in_memory: bool = False,
    ):
        self.path = Path(path) if path is not None else state_paths.secrets_path()
        self.cipher: SecretCipher = cipher or (InMemoryMockCipher() if in_memory else WindowsDpapiCipher())
        self.in_memory = in_memory
        self._mem_blob: bytes | None = None

    def _read_raw(self) -> bytes | None:
        if self.in_memory:
            return self._mem_blob
        if not self.path.is_file():
            return None
        return self.path.read_bytes()

    def _write_raw(self, data: bytes) -> None:
        if self.in_memory:
            self._mem_blob = data
            return
        _atomic_write_bytes(self.path, data)

    def load(self) -> dict[str, str]:
        raw = self._read_raw()
        if not raw:
            return {field: "" for field in SECRET_FIELDS}
        envelope = json.loads(raw.decode("utf-8"))
        if not isinstance(envelope, dict) or envelope.get("version") != STORE_VERSION:
            raise ValueError("invalid_secrets_store_envelope")
        b64 = envelope.get("dpapi")
        if not isinstance(b64, str) or not b64:
            raise ValueError("invalid_secrets_store_payload")
        plaintext = self.cipher.unprotect(base64.b64decode(b64))
        payload = json.loads(plaintext.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("invalid_secrets_store_data")
        result = {field: "" for field in SECRET_FIELDS}
        for key, value in payload.items():
            if isinstance(key, str) and value is not None:
                result[key] = str(value) if key == "platform_saved_password" else str(value).strip()
        return result

    def save(self, secrets: dict[str, Any]) -> dict[str, Any]:
        """Encrypt and persist the full secrets dictionary (never plaintext on disk)."""
        if not isinstance(secrets, dict):
            raise ValueError("secrets_must_be_dict")
        normalized = {field: "" for field in SECRET_FIELDS}
        for key, value in secrets.items():
            if not isinstance(key, str):
                continue
            text = "" if value is None else str(value)
            if key != "platform_saved_password":
                text = text.strip()
            if key in ("rag_base_url", "rag_console_url") and text:
                text = validate_https_url(text)
            normalized[key] = text
        raw_json = json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode("utf-8")
        encrypted = base64.b64encode(self.cipher.protect(raw_json)).decode("ascii")
        envelope = {
            "version": STORE_VERSION,
            "scheme": "dpapi-current-user",
            "dpapi": encrypted,
        }
        self._write_raw(json.dumps(envelope, ensure_ascii=False, indent=2).encode("utf-8"))
        return self.masked_summary(normalized)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Merge non-None keys from ``patch`` into stored secrets and persist encrypted."""
        with _update_guard(None if self.in_memory else self.path):
            current = self.load()
            for key, value in (patch or {}).items():
                if value is None:
                    continue
                current[key] = str(value)
            return self.save(current)

    def clear_field(self, field: str) -> dict[str, Any]:
        current = self.load()
        current[field] = ""
        return self.save(current)

    def get(self, field: str, default: str = "") -> str:
        return self.load().get(field, default)

    def masked_summary(self, secrets: dict[str, str] | None = None) -> dict[str, Any]:
        data = secrets if secrets is not None else self.load()
        return {
            "llm_api_key_configured": bool(data.get("llm_api_key")),
            "llm_api_key_masked": mask_secret(data.get("llm_api_key")),
            "rag_api_key_configured": bool(data.get("rag_api_key")),
            "rag_api_key_masked": mask_secret(data.get("rag_api_key")),
            "rag_base_url_configured": bool(data.get("rag_base_url")),
            "rag_base_url_masked": mask_url(data.get("rag_base_url")),
            "rag_username_configured": bool(data.get("rag_username")),
            "rag_username_masked": mask_secret(data.get("rag_username")),
            "rag_console_url_configured": bool(data.get("rag_console_url")),
            "rag_console_url_masked": mask_url(data.get("rag_console_url")),
        }

    def import_rag_json_file(
        self,
        source_path: Path | str,
        *,
        delete_source: bool = False,
    ) -> dict[str, Any]:
        """Import a local RAG JSON config directly into DPAPI without keeping any plaintext copy."""
        src = Path(source_path).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"rag_config_file_not_found:{src}")
        raw_text = src.read_text(encoding="utf-8-sig")
        record = json.loads(raw_text)
        if not isinstance(record, dict):
            raise ValueError("rag_config_invalid_json_object")

        token = str(
            record.get("rag_api_key")
            or record.get("token")
            or record.get("api_key")
            or ""
        ).strip()
        base_url = str(
            record.get("rag_base_url")
            or record.get("cloud_url")
            or record.get("base_url")
            or ""
        ).strip()
        username = str(
            record.get("rag_username")
            or record.get("cloud_username")
            or record.get("username")
            or ""
        ).strip()
        console_url = str(
            record.get("rag_console_url")
            or record.get("cloud_console_url")
            or record.get("console_url")
            or ""
        ).strip()

        patch: dict[str, str] = {}
        if token:
            if not token.startswith("rag_") or len(token) < 16:
                raise ValueError("invalid_rag_api_key")
            patch["rag_api_key"] = token
        if base_url:
            patch["rag_base_url"] = validate_https_url(base_url)
        if username:
            patch["rag_username"] = username
        if console_url:
            patch["rag_console_url"] = validate_https_url(console_url)

        if not patch:
            raise ValueError("rag_config_contains_no_supported_fields")

        summary = self.update(patch)
        deleted = False
        if delete_source:
            try:
                src.unlink()
                deleted = True
            except OSError:
                deleted = False

        return {
            "imported_fields": sorted(patch.keys()),
            "source_deleted": deleted,
            "plaintext_copied": False,
            "secrets": summary,
        }


def default_store() -> SecretsStore:
    return SecretsStore(state_paths.secrets_path())
