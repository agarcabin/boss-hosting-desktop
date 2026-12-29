"""Account-scoped, encrypted outbox for observed BOSS chat bubbles and metadata."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import time


LEGACY_MESSAGE_FIELDS = (
    "client_message_id",
    "account_key",
    "conversation_key",
    "direction",
    "kind",
    "source",
    "history_scope",
    "source_sequence",
    "previous_client_message_id",
    "next_client_message_id",
    "content",
)
_PLACEHOLDER_NAMES = frozenset({"当前候选人", "候选人", "未知候选人"})
_PLACEHOLDER_JOB_TITLES = frozenset({"当前岗位", "未知岗位", "未映射岗位"})


def archive_id(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


def can_archive_chat_dialog(dialog) -> bool:
    return bool(
        dialog.get("ok") and not dialog.get("native_identity_conflict")
        and dialog.get("native_account_id") and dialog.get("native_conversation_id")
    )


def chat_archive_keys(scope: str, native_account_id: str, native_conversation_id: str) -> tuple[str, str]:
    account_key = archive_id("boss-account", scope, native_account_id)
    conversation_key = archive_id("boss-conversation", account_key, native_conversation_id)
    return account_key, conversation_key


def chat_candidate_uid(account_key: str, native_candidate_token: str) -> str:
    return archive_id("boss-candidate", account_key, native_candidate_token)


def _clean_source_text(raw, limit: int) -> str | None:
    if raw is None:
        return None
    text = str(raw).replace("\x00", " ")
    text = "".join(ch if (ch >= " " and ch != "\x7f") else " " for ch in text)
    text = " ".join(text.split()).strip()
    if not text:
        return None
    return text[:limit].strip() or None


def _now_iso() -> str:
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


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
        db.execute("""CREATE TABLE IF NOT EXISTS conversations (
            scope TEXT NOT NULL, id TEXT NOT NULL, payload BLOB, digest TEXT,
            attempts INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (scope, id)
        )""")
        db.execute(
            "CREATE INDEX IF NOT EXISTS conversations_due ON conversations(scope, due) "
            "WHERE payload IS NOT NULL"
        )
        return db

    def capture(
        self,
        scope,
        dialog,
        *,
        automatic_ids=(),
        auto_text_matcher=None,
        captured_at=None,
        metadata_enabled=True,
    ):
        if not can_archive_chat_dialog(dialog):
            return 0
        account_key, conversation_key = chat_archive_keys(scope, dialog["native_account_id"], dialog["native_conversation_id"])
        captured_iso = captured_at or _now_iso()
        bubbles = dialog.get("archive_messages") or []
        ids = [
            archive_id("boss-bubble", conversation_key, m["native_id"]) if m.get("native_id") else None
            for m in bubbles
        ]
        # A repeated native ID on different visible containers is ambiguous.
        counts = Counter(ids)
        ids = [msg_id if counts[msg_id] == 1 else None for msg_id in ids]
        if not any(ids):
            if metadata_enabled:
                self.capture_metadata(scope, dialog, captured_at=captured_iso)
            return 0
        auto_id_set = set(automatic_ids or ())
        records = []
        for index, (bubble, msg_id) in enumerate(zip(bubbles, ids)):
            if msg_id is None:
                continue
            observed_at = bubble.get("observed_at") or captured_iso
            is_auto = bool(
                bubble["native_id"] in auto_id_set
                or (
                    bubble.get("role") == "recruiter"
                    and bubble.get("kind") == "text"
                    and callable(auto_text_matcher)
                    and auto_text_matcher(str(bubble.get("text") or ""), str(bubble.get("native_id") or ""))
                )
            )
            record = {
                "client_message_id": msg_id,
                "account_key": account_key,
                "conversation_key": conversation_key,
                "direction": bubble["role"],
                "kind": bubble["kind"],
                "source": "auto" if is_auto else "observed",
                "history_scope": "visible_window",
                "source_sequence": bubble.get("source_sequence"),
                "previous_client_message_id": ids[index - 1] if index else None,
                "next_client_message_id": ids[index + 1] if index + 1 < len(ids) else None,
                "sent_at_text": bubble.get("sent_at_text"),
                "sent_at": bubble.get("sent_at"),
                "sent_at_precision": bubble.get("sent_at_precision") or "unknown",
                "sent_time_state": bubble.get("sent_time_state")
                or ("observed_only" if observed_at else "unknown"),
                "observed_at": observed_at,
            }
            if record["kind"] == "text":
                record["content"] = bubble["text"]
            blob = self.cipher.protect(json.dumps(record, ensure_ascii=False).encode("utf-8"))
            records.append((scope, msg_id, blob))
        with closing(self._connect()) as db, db:
            before = db.total_changes
            db.executemany("INSERT OR IGNORE INTO bubbles(scope, id, payload) VALUES (?, ?, ?)", records)
            inserted = db.total_changes - before
        if metadata_enabled:
            self.capture_metadata(scope, dialog, captured_at=captured_iso)
        return inserted

    def _build_metadata_record(self, scope, dialog, captured_at):
        if not can_archive_chat_dialog(dialog):
            return None
        account_key, conversation_key = chat_archive_keys(scope, dialog["native_account_id"], dialog["native_conversation_id"])
        if "source_candidate_name" in dialog:
            source_name = _clean_source_text(dialog.get("source_candidate_name"), 128)
        else:
            source_name = _clean_source_text(dialog.get("candidate_name"), 128)
        if source_name in _PLACEHOLDER_NAMES:
            source_name = None
        if source_name is None:
            source_name_masked = None
        elif "source_name_masked" in dialog:
            raw_masked = dialog.get("source_name_masked")
            source_name_masked = raw_masked if isinstance(raw_masked, bool) else None
        else:
            source_name_masked = ("*" in source_name or "＊" in source_name)
        if "source_job_title" in dialog:
            source_job = _clean_source_text(dialog.get("source_job_title"), 160)
        else:
            source_job = _clean_source_text(dialog.get("job_title"), 160)
        if source_job in _PLACEHOLDER_JOB_TITLES:
            source_job = None
        native_candidate = str(dialog.get("native_candidate_id") or "").strip()
        if native_candidate:
            candidate_uid = chat_candidate_uid(account_key, native_candidate)
        else:
            explicit_uid = dialog.get("candidate_uid")
            explicit_uid = explicit_uid.strip() if isinstance(explicit_uid, str) else ""
            candidate_uid = explicit_uid if 2 <= len(explicit_uid) <= 96 else None
        return {
            "account_key": account_key,
            "conversation_key": conversation_key,
            **({"followup_day": dialog["_followup_day"]} if dialog.get("_followup_day") else {}),
            **{k: True for k in ("wechat_exchanged", "phone_exchanged", "resume_exchanged")
               if (dialog.get("_exchange_flags") or {}).get(k)},
            "source_candidate_name": source_name,
            "source_name_masked": source_name_masked,
            "source_job_title": source_job,
            "candidate_uid": candidate_uid,
            "history_scope": "visible_window",
            "captured_at": captured_at or _now_iso(),
        }

    def capture_metadata(self, scope, dialog, *, captured_at=None):
        record = self._build_metadata_record(scope, dialog, captured_at)
        if record is None:
            return 0
        conversation_key = record["conversation_key"]
        with closing(self._connect()) as db, db:
            row = db.execute(
                "SELECT digest, payload FROM conversations WHERE scope=? AND id=?", (scope, conversation_key),
            ).fetchone()
            # A later capture must not erase unacknowledged evidence from the same account.
            if row and row[1]:
                pending = json.loads(self.cipher.unprotect(row[1]))
                for key in ("followup_day", "wechat_exchanged", "phone_exchanged", "resume_exchanged"):
                    if pending.get(key):
                        record[key] = pending[key]
            semantic = {k: v for k, v in record.items() if k != "captured_at"}
            digest = hashlib.sha256(
                json.dumps(semantic, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            if row is not None and row[0] == digest:
                return 0
            blob = self.cipher.protect(json.dumps(record, ensure_ascii=False).encode("utf-8"))
            db.execute(
                """INSERT INTO conversations(scope, id, payload, digest, attempts, due)
                   VALUES (?, ?, ?, ?, 0, 0)
                   ON CONFLICT(scope, id) DO UPDATE SET
                       payload=excluded.payload, digest=excluded.digest, attempts=0, due=0""",
                (scope, conversation_key, blob, digest),
            )
            return 1

    def flush(self, scope, upload, *, now=None, limit=50, include_metadata=True):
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
            messages = []
            for _, blob, _ in rows:
                record = json.loads(self.cipher.unprotect(blob))
                if not include_metadata:
                    record = {key: record[key] for key in LEGACY_MESSAGE_FIELDS if key in record}
                messages.append(record)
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

    def flush_metadata(self, scope, upload, *, now=None, limit=50):
        if not self.path.exists():
            return 0
        now = time.time() if now is None else now
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT id, payload, attempts FROM conversations
                   WHERE scope=? AND payload IS NOT NULL AND due<=?
                   ORDER BY due, rowid LIMIT ?""", (scope, now, limit),
            ).fetchall()
            if not rows:
                return 0
            conversations = [json.loads(self.cipher.unprotect(blob)) for _, blob, _ in rows]
            try:
                response = upload(conversations)
                accepted = response.get("acknowledged_conversation_keys")
                acknowledged = set(accepted) if isinstance(accepted, list) and all(
                    isinstance(item, str) for item in accepted
                ) else set()
            except Exception:
                acknowledged = set()
            delivered = 0
            with db:
                for conv_id, blob, attempts in rows:
                    if conv_id in acknowledged:
                        db.execute(
                            "UPDATE conversations SET payload=NULL WHERE scope=? AND id=? AND payload=?",
                            (scope, conv_id, blob),
                        )
                        delivered += 1
                    else:
                        db.execute(
                            "UPDATE conversations SET attempts=?, due=? "
                            "WHERE scope=? AND id=? AND payload IS NOT NULL",
                            (attempts + 1, now + min(600, 5 * 2 ** min(attempts, 7)), scope, conv_id),
                        )
            return delivered

    def read_conversation_messages(self, scope: str, conversation_key: str) -> list[dict]:
        """Read-only lookup of locally stored bubbles for a given scope + conversation_key."""
        if not scope or not conversation_key or not self.path.exists():
            return []
        try:
            with closing(sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=1.5)) as db:
                rows = db.execute(
                    "SELECT id, payload FROM bubbles WHERE scope=? AND payload IS NOT NULL ORDER BY rowid ASC",
                    (scope,),
                ).fetchall()
        except sqlite3.Error:
            return []
        matched: list[dict] = []
        for msg_id, blob in rows:
            try:
                rec = json.loads(self.cipher.unprotect(blob))
            except Exception:
                continue
            if not isinstance(rec, dict) or rec.get("conversation_key") != conversation_key:
                continue
            content = str(rec.get("content") or "").strip()
            if not content and rec.get("kind") != "text":
                kind_lbl = str(rec.get("kind") or "消息")
                content = f"[{kind_lbl}]"
            if not content:
                continue
            matched.append(
                {
                    "client_message_id": str(rec.get("client_message_id") or msg_id),
                    "direction": str(rec.get("direction") or "candidate"),
                    "kind": str(rec.get("kind") or "text"),
                    "reply_source": (
                        "auto_rag"
                        if rec.get("source") == "auto"
                        else ("candidate" if rec.get("direction") == "candidate" else "manual")
                    ),
                    "content": content,
                    "sent_at": rec.get("sent_at"),
                    "sent_at_text": rec.get("sent_at_text"),
                    "observed_at": rec.get("observed_at"),
                    "source_sequence": rec.get("source_sequence"),
                    "source_kind": "chat_archive",
                }
            )
        return matched
