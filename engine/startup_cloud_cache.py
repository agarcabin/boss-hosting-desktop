"""Encrypted, display-only snapshots of verified cloud mappings.

The key is the daily self-check's (China date, platform person, BOSS identity).
The person already binds the platform URL and user ID. Never deserialize this
preview into live job configuration, catalog, wordbooks or permissions.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

import secrets_dpapi


_CHINA = timezone(timedelta(hours=8))
_VERSION = 1
_LIMIT = 2_000_000
_FIELDS = ("boss_published_title", "company_name", "job_title")


def _scope(directory, key, today):
    if (not isinstance(key, (tuple, list)) or len(key) != 3 or key[0] != today
            or not all(isinstance(v, str) and v.strip() for v in key)
            or key[2].strip() == "workbench:"):
        raise ValueError("unverified_scope")
    # Rotate a single file for ephemeral workbench identities, but require the
    # exact protected key on read. No account labels in filenames or logs.
    account = "workbench:" if key[2].startswith("workbench:") else key[2]
    ident = hashlib.sha256(json.dumps([key[1], account]).encode()).hexdigest()
    binding = hashlib.sha256(json.dumps(key).encode()).hexdigest()
    return Path(directory) / f"startup-cloud-{ident}.bin", binding


def _id(value):
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        number = int(value)
        if number > 0:
            return number
    raise ValueError("invalid_id")


def _title(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError("invalid_title")
    return value.strip()


def _preview(catalog, mappings, today):
    if (mappings.get("source") != "cloud" or mappings.get("mapping_date") != today
            or not isinstance(catalog.get("items"), list) or not isinstance(mappings.get("items"), list)
            or any(obj.get("read_only") or obj.get("ok") is False for obj in (catalog, mappings))):
        raise ValueError("unverified_cloud")
    jobs = {}
    for company in catalog["items"]:
        if company.get("status", "active") != "active":
            continue
        for job in company["jobs"]:
            if job.get("status", "active") not in ("active", "paused"):
                continue
            ident = _id(job["job_id"])
            if ident in jobs:
                raise ValueError("ambiguous_job")
            jobs[ident] = (_id(company["company_id"]), company["company_name"], job["title"])
    items = []
    for row in mappings["items"]:
        if row.get("mapping_invalid") or row.get("mapping_date", today) != today:
            continue
        job_id = row.get("job_id") or row.get("cloud_job_id")
        if not job_id:
            continue
        job_id = _id(job_id)
        match = jobs.get(job_id)
        if not match or (row.get("company_id") is not None and _id(row["company_id"]) != match[0]):
            continue
        if row.get("cloud_job_id") is not None and _id(row["cloud_job_id"]) != job_id:
            continue
        items.append({"boss_published_title": _title(row["boss_published_title"]),
                      "company_name": _title(match[1]), "job_title": _title(match[2])})
    return items


def save(directory, key, catalog, mappings) -> bool:
    """Write only the three display labels. A confirmed empty result supersedes old rows."""
    try:
        now = datetime.now(_CHINA)
        today = now.date().isoformat()
        path, binding = _scope(directory, key, today)
        payload = {"version": _VERSION, "key": binding, "saved_at": now.isoformat(timespec="seconds"),
                   "items": _preview(catalog, mappings, today)}
        plain = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if len(plain) > _LIMIT:
            return False
        encrypted = secrets_dpapi.dpapi_protect(plain)
        if not encrypted or len(encrypted) > _LIMIT or datetime.now(_CHINA).date() != now.date():
            return False
        secrets_dpapi._atomic_write_bytes(path, encrypted)
        return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, OverflowError):
        return False


def load(directory, key) -> dict | None:
    """Fail closed if protection, identity, date, shape or schema version changed."""
    try:
        now = datetime.now(_CHINA)
        path, binding = _scope(directory, key, now.date().isoformat())
        with path.open("rb") as stream:
            blob = stream.read(_LIMIT + 1)
        if not blob or len(blob) > _LIMIT:
            return None
        data = json.loads(secrets_dpapi.dpapi_unprotect(blob))
        if data["version"] != _VERSION or data["key"] != binding or not isinstance(data["items"], list):
            return None
        saved = datetime.fromisoformat(data["saved_at"])
        if saved.tzinfo != _CHINA or saved.date() != now.date() or saved > now:
            return None
        items = [{k: _title(row[k]) for k in _FIELDS} for row in data["items"]]
        return {"read_only": True, "saved_at": saved.isoformat(timespec="seconds"), "items": items}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, OverflowError):
        return None
