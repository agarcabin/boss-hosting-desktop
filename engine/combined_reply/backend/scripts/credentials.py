"""User-bound Windows DPAPI storage for the knowledge API key (no bundled plaintext)."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sys

_ENGINE_ROOT = str(Path(__file__).resolve().parents[3])
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)

import secrets_dpapi  # noqa: E402
import state_paths  # noqa: E402


def _crypt(data, decrypt=False):
    if decrypt:
        return secrets_dpapi.dpapi_unprotect(data)
    return secrets_dpapi.dpapi_protect(data, description="BOSS knowledge API")


def save_key(path, token):
    if not isinstance(token, str) or not token.startswith("rag_") or len(token) < 24:
        raise ValueError("invalid_cloud_api_key")
    path = Path(path)
    encrypted = base64.b64encode(_crypt(token.encode())).decode("ascii")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"version": 1, "dpapi": encrypted}), encoding="utf-8")
    os.replace(temporary, path)


ALLOWED_IMPORT_CLIENTS = ("boss-hosting-desktop", "boss-hosting", "boss-auto-reply", "boss-recruiting")


def read_bundled_record(path):
    """Read an explicitly provided local import file (never bundled inside the repo)."""
    try:
        record = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, OSError, ValueError, TypeError):
        return {}
    if not isinstance(record, dict):
        return {}
    client = record.get("client")
    if client is not None and client not in ALLOWED_IMPORT_CLIENTS:
        return {}
    return record


def read_bundled_key(path):
    """Parse an explicitly provided local credential JSON file."""
    record = read_bundled_record(path)
    if not record:
        return ""
    token = record.get("token") or record.get("rag_api_key")
    if not isinstance(token, str) or not token.startswith("rag_") or len(token) < 24:
        raise ValueError("invalid_bundled_cloud_api_key")
    return token


def _load_platform_rag_runtime():
    """Load platform-delivered cloud RAG credentials from encrypted session when logged in."""
    try:
        session_path = state_paths.platform_session_path()
        if not session_path.is_file():
            return {}
        data = secrets_dpapi.SecretsStore(session_path).load()
        if not str(data.get("platform_access_token") or "").strip():
            return {}
        if str(data.get("platform_offline_mode") or "").strip() == "1":
            return {}
        raw_rt = str(data.get("platform_rag_runtime_json") or "").strip()
        if not raw_rt:
            return {}
        parsed = json.loads(raw_rt)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def load_bundled_setting(*keys):
    """Load non-empty RAG setting, prioritizing platform-delivered defaults over local DPAPI overrides."""
    alias_map = {
        "cloud_url": "rag_base_url",
        "base_url": "rag_base_url",
        "rag_base_url": "rag_base_url",
        "cloud_console_url": "rag_console_url",
        "console_url": "rag_console_url",
        "rag_console_url": "rag_console_url",
        "cloud_username": "rag_username",
        "username": "rag_username",
        "rag_username": "rag_username",
    }
    platform_rt = _load_platform_rag_runtime()
    if platform_rt:
        for key in keys:
            mapped = alias_map.get(key, key)
            value = str(platform_rt.get(mapped) or "").strip()
            if value:
                return value
    try:
        stored = secrets_dpapi.default_store().load()
    except Exception:
        return ""
    for key in keys:
        mapped = alias_map.get(key, key)
        value = str(stored.get(mapped) or "").strip()
        if value:
            return value
    return ""


def load_key(cfg):
    if os.environ.get("BOSS_KB_API_KEY"):
        return os.environ["BOSS_KB_API_KEY"].strip()
    platform_rt = _load_platform_rag_runtime()
    platform_token = str(platform_rt.get("rag_api_key") or "").strip()
    if platform_token:
        return platform_token
    try:
        token = secrets_dpapi.default_store().get("rag_api_key", "")
        if token:
            return token
    except Exception:
        pass
    location = (cfg or {}).get("cloud_api_key_file")
    if not location:
        return ""
    path = Path(location)
    value = path.read_text(encoding="utf-8-sig").strip()
    if value.startswith("{"):
        record = json.loads(value)
        if record.get("dpapi"):
            return _crypt(base64.b64decode(record["dpapi"]), decrypt=True).decode("utf-8")
        return str(record.get("token") or record.get("api_key") or "").strip()
    return value
