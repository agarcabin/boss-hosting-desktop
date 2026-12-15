"""Account-scoped, encrypted outbox for observed BOSS chat bubbles."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import time


def archive_id(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


class ChatArchive:
    def __init__(self, path: Path, cipher):
        self.path = path
        self.cipher = cipher

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=1)
        db.execute("""CREATE TABLE IF NOT EXISTS bubbles (
            scope TEXT NOT NULL, id TEXT PRIMARY KEY, payload BLOB,
            attempts INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL DEFAULT 0
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS bubbles_due ON bubbles(scope, due) WHERE payload IS NOT NULL")
        return db

    def capture(self, scope, dialog, *, automatic_ids=()):
        account = dialog.get("native_account_id")
        conversation = dialog.get("native_conversation_id")
        if not dialog.get("ok") or not account or not conversation:
            return 0
        account_key = archive_id("boss-account", scope, account)
        conversation_key = archive_id("boss-conversation", account_key, conversation)
        bubbles = dialog.get("archive_messages") or []
        ids = [
            archive_id("boss-bubble", conversation_key, m["native_id"]) if m.get("native_id") else None
            for m in bubbles
        ]
        # A repeated native ID on different visible containers is ambiguous.
        counts = Counter(ids)
        ids = [msg_id if counts[msg_id] == 1 else None for msg_id in ids]
        if not any(ids):
            return 0
        records = []
        for index, (bubble, msg_id) in enumerate(zip(bubbles, ids)):
            if msg_id is None:
                continue
            record = {
                "client_message_id": msg_id,
                "account_key": account_key,
                "conversation_key": conversation_key,
                "direction": bubble["role"],
                "kind": bubble["kind"],
                "source": "auto" if bubble["native_id"] in automatic_ids else "observed",
                "history_scope": "visible_window",
                "source_sequence": bubble.get("source_sequence"),
                "previous_client_message_id": ids[index - 1] if index else None,
                "next_client_message_id": ids[index + 1] if index + 1 < len(ids) else None,
            }
            if record["kind"] == "text":
                record["content"] = bubble["text"]
            blob = self.cipher.protect(json.dumps(record, ensure_ascii=False).encode("utf-8"))
            records.append((scope, msg_id, blob))
        with closing(self._connect()) as db, db:
            before = db.total_changes
            db.executemany("INSERT OR IGNORE INTO bubbles(scope, id, payload) VALUES (?, ?, ?)", records)
            return db.total_changes - before

    def flush(self, scope, upload, *, now=None, limit=50):
        if not self.path.exists():
            return 0
        now = time.time() if now is None else now
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT id, payload, attempts FROM bubbles
                   WHERE scope=? AND payload IS NOT NULL AND due<=?
                   ORDER BY due, rowid LIMIT ?""", (scope, now, limit),
            ).fetchall()
            if not rows:
                return 0
            messages = [json.loads(self.cipher.unprotect(blob)) for _, blob, _ in rows]
            try:
                response = upload(messages)
                accepted = response.get("acknowledged_client_message_ids")
                acknowledged = set(accepted) if isinstance(accepted, list) and all(
                    isinstance(item, str) for item in accepted
                ) else set()
            except Exception:
                acknowledged = set()
            delivered = 0
            with db:
                for msg_id, _, attempts in rows:
                    if msg_id in acknowledged:
                        db.execute("UPDATE bubbles SET payload=NULL WHERE scope=? AND id=?", (scope, msg_id))
                        delivered += 1
                    else:
                        db.execute(
                            "UPDATE bubbles SET attempts=?, due=? WHERE scope=? AND id=? AND payload IS NOT NULL",
                            (attempts + 1, now + min(600, 5 * 2 ** min(attempts, 7)), scope, msg_id),
                        )
            return delivered
