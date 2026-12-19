"""Persistent per-account manual-reminder clear watermarks.

Clearing reminders NEVER deletes historical ``assessments``, ``sent_replies``, or chat archive
records. Instead, it persists per-account timestamps (``greeting_review_cleared_at`` and
``reply_takeover_cleared_at``) so reminder badges and pending reminder counts drop to 0 across
restarts and automatically resume counting for any new events occurring afterward.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any

CN_TZ = timezone(timedelta(hours=8))
DEFAULT_ACCOUNT_KEY = "__default__"


class ManualReminderStore:
    """Thread-safe atomic JSON store for manual-review / takeover clear watermarks."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"version": 1, "accounts": {}}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("accounts"), dict):
                return raw
        except Exception:
            pass
        return {"version": 1, "accounts": {}}

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._data, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix=".rem-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    @staticmethod
    def _acct(account_key: str | None) -> str:
        text = str(account_key or "").strip()
        return text or DEFAULT_ACCOUNT_KEY

    def get_watermarks(self, account_key: str | None = None) -> dict[str, Any]:
        acct = self._acct(account_key)
        with self._lock:
            entry = self._data.get("accounts", {}).get(acct)
            if not isinstance(entry, dict):
                return {
                    "greeting_review_cleared_at": 0.0,
                    "greeting_review_cleared_at_iso": None,
                    "reply_takeover_cleared_at": 0.0,
                    "reply_takeover_cleared_at_iso": None,
                }
            return {
                "greeting_review_cleared_at": float(entry.get("greeting_review_cleared_at") or 0.0),
                "greeting_review_cleared_at_iso": entry.get("greeting_review_cleared_at_iso"),
                "reply_takeover_cleared_at": float(entry.get("reply_takeover_cleared_at") or 0.0),
                "reply_takeover_cleared_at_iso": entry.get("reply_takeover_cleared_at_iso"),
            }

    def record_clear(
        self,
        account_key: str | None,
        *,
        scope: str = "all",
        cleared_at_ts: float | None = None,
    ) -> dict[str, Any]:
        norm_scope = str(scope or "all").strip().lower()
        if norm_scope not in ("all", "greeting", "reply"):
            norm_scope = "all"
        now_ts = float(cleared_at_ts if cleared_at_ts is not None else time.time())
        now_iso = datetime.fromtimestamp(now_ts, tz=CN_TZ).replace(microsecond=0).isoformat()
        acct = self._acct(account_key)
        with self._lock:
            accounts = self._data.setdefault("accounts", {})
            entry = dict(accounts.get(acct)) if isinstance(accounts.get(acct), dict) else {}
            if norm_scope in ("all", "greeting"):
                prev_g = float(entry.get("greeting_review_cleared_at") or 0.0)
                entry["greeting_review_cleared_at"] = max(prev_g, now_ts)
                entry["greeting_review_cleared_at_iso"] = now_iso
            if norm_scope in ("all", "reply"):
                prev_r = float(entry.get("reply_takeover_cleared_at") or 0.0)
                entry["reply_takeover_cleared_at"] = max(prev_r, now_ts)
                entry["reply_takeover_cleared_at_iso"] = now_iso
            accounts[acct] = entry
            self._save_locked()
            return self.get_watermarks(acct)
