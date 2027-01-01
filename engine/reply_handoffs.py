"""Account-scoped handoff state. A muted reminder is distinct from a resolved task."""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
import time
import uuid
from pathlib import Path

MAPPING = ("job_not_mapped", "ambiguous_job_title")
RECEIPT = "reply_receipt_unconfirmed"
PERSISTENT = (*MAPPING, RECEIPT)


def digest(parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, default=str).encode()).hexdigest()


def valid_token(value):
    return isinstance(value, str) and bool(re.fullmatch("[a-f0-9]{32}", value))


def thread_key(owner, row):
    native = str(row.get("native_account_id") or "")
    thread = str(row.get("native_conversation_id") or row.get("conversation_id") or "")
    return digest((owner, native, thread)) if thread and thread != "conv-unknown" else ""


def receipt_key(owner, token):
    return "handoff-receipt-" + digest((owner, token))


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS handoff_issues(
        conversation TEXT PRIMARY KEY, owner TEXT NOT NULL, turn TEXT NOT NULL,
        issue_kind TEXT NOT NULL, token TEXT UNIQUE NOT NULL, receipt_token TEXT,
        conversation_key TEXT, first_seen REAL NOT NULL, last_seen REAL NOT NULL,
        hits INTEGER NOT NULL, resolved_at REAL)""")
    db.execute("""CREATE INDEX IF NOT EXISTS handoff_issues_by_owner
                  ON handoff_issues(owner, resolved_at, issue_kind)""")
    db.execute("""CREATE TABLE IF NOT EXISTS handoff_owners(
                  conversation TEXT PRIMARY KEY, owner TEXT NOT NULL)""")
    cols = {r[1] for r in db.execute("PRAGMA table_info(handoffs)")}
    if "candidate_name" not in cols:
        db.execute("ALTER TABLE handoffs ADD COLUMN candidate_name TEXT")
    if "cleared_at" not in cols:
        db.execute("ALTER TABLE handoffs ADD COLUMN cleared_at REAL")


def adopt_legacy(path, labels):
    """Index outstanding mapped-owner reminders without reviving old, cleared chats."""
    if not path.is_file():
        return
    with contextlib.closing(sqlite3.connect(path, timeout=.05)) as db, db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"handoff_owners", "handoffs"} <= tables:
            return
        cols = {r[1] for r in db.execute("PRAGMA table_info(handoffs)")}
        if not {"conversation", "reason", "request", "updated"} <= cols:
            return
        uncleared = "(h.cleared_at IS NULL OR h.updated>h.cleared_at)" if "cleared_at" in cols else "1"
        unseen = ("NOT EXISTS (SELECT 1 FROM handoff_issues i WHERE i.conversation=h.conversation)"
                  if "handoff_issues" in tables else "1")
        kinds = {labels[k]: k for k in PERSISTENT}
        query = f"""SELECT h.conversation, o.owner, h.request, h.reason, h.updated
                    FROM handoffs h JOIN handoff_owners o USING (conversation)
                    WHERE h.conversation LIKE 'handoff-skip-%' AND o.owner<>'' AND h.request<>''
                      AND {uncleared} AND {unseen} AND h.reason IN (?,?,?)"""
        if not db.execute(query, tuple(kinds)).fetchone():
            return
        db.execute("BEGIN IMMEDIATE")
        _schema(db)
        for key, owner, turn, reason, stamp in db.execute(query, tuple(kinds)).fetchall():
            db.execute("""INSERT OR IGNORE INTO handoff_issues(
                conversation,owner,turn,issue_kind,token,first_seen,last_seen,hits)
                VALUES(?,?,?,?,?,?,?,1)""", (key, owner, turn, kinds[reason], uuid.uuid4().hex, stamp, stamp))


def record(db, owner, key, turn, name, job, label, kind, *, chat_key=None, receipt_token=None):
    """Called inside BEGIN IMMEDIATE. Preserve mute on repeats, rotate token on a new turn."""
    _schema(db)
    prior = db.execute("""
        SELECT h.request,h.updated,h.cleared_at,i.first_seen,i.resolved_at,i.hits,i.token
        FROM handoffs h LEFT JOIN handoff_issues i
          ON h.conversation=i.conversation AND i.owner=? AND i.turn=h.request
        WHERE h.conversation=?""", (owner, key)).fetchone()
    now = time.time()
    if prior and prior[0] == turn and prior[6]:
        if prior[4] is not None:
            return "resolved"
        db.execute("""UPDATE handoff_issues SET last_seen=?,hits=hits+1,
                      conversation_key=COALESCE(conversation_key,?) WHERE owner=? AND token=?""",
                   (now, chat_key, owner, prior[6]))
        if kind == "ambiguous_job_title":
            db.execute("UPDATE handoffs SET reason=? WHERE conversation=? AND request=?", (label, key, turn))
        return "repeated"
    # If upgrading an existing unchanged, muted reminder, keep its original
    # notification timestamp. last_seen tracks later observations independently.
    same = bool(prior and prior[0] == turn)
    if not same:
        db.execute("""
            INSERT INTO handoffs(conversation, reason, source, request, created, updated, candidate_name)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(conversation) DO UPDATE SET
            reason=excluded.reason, source=excluded.source, request=excluded.request,
            updated=excluded.updated, candidate_name=excluded.candidate_name, cleared_at=NULL""",
            (key, label, job, turn, now, now, name))
    db.execute("INSERT OR REPLACE INTO handoff_owners(conversation,owner) VALUES(?,?)", (key, owner))
    continuing = bool(prior and prior[4] is None)
    db.execute("""
        INSERT OR REPLACE INTO handoff_issues(
          conversation,owner,turn,issue_kind,token,receipt_token,conversation_key,first_seen,last_seen,hits)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (key, owner, turn, kind, uuid.uuid4().hex, receipt_token, chat_key,
         (prior[3] or prior[1]) if continuing else now, now, (prior[5] or 1) + 1 if continuing else 1))
    if same:
        return "repeated"
    return "updated" if continuing and prior[2] is None else "created"


def resolve(path, owner, *, token=None, receipt_token=None, mapping_key=None, current=None):
    """A stale UI token cannot resolve a newer turn. Receipt locks belong to the receipt controller."""
    if not owner or not Path(path).is_file():
        return False
    if valid_token(token):
        sql, arg = "i.token=? AND i.receipt_token IS NULL", token
    elif valid_token(receipt_token):
        sql, arg = "i.receipt_token=? AND i.issue_kind='reply_receipt_unconfirmed'", receipt_token
    elif mapping_key:
        sql, arg = "i.conversation=? AND i.issue_kind IN ('job_not_mapped','ambiguous_job_title')", mapping_key
    else:
        return False
    with contextlib.closing(sqlite3.connect(path, timeout=.25)) as db, db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='handoff_issues'").fetchone():
            return False
        db.execute("BEGIN IMMEDIATE")
        result = db.execute(f"""
            SELECT i.conversation FROM handoff_issues i
            JOIN handoff_owners o ON o.owner=i.owner AND o.conversation=i.conversation
            JOIN handoffs h ON h.conversation=i.conversation AND h.request=i.turn
            WHERE i.owner=? AND i.resolved_at IS NULL AND {sql}""", (owner, arg)).fetchone()
        if not result or (current and not current()):
            return False
        now = time.time()
        db.execute("UPDATE handoff_issues SET resolved_at=? WHERE conversation=? AND owner=?",
                   (now, result[0], owner))
        db.execute("UPDATE handoffs SET cleared_at=? WHERE conversation=?", (now, result[0]))
        return True


def open_mappings(path, owner):
    """Only opaque conversation keys and titles. Never return handles or stored message text."""
    if not owner or not Path(path).is_file():
        return {}
    with contextlib.closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=.1)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='handoff_issues'").fetchone():
            return {}
        return dict(db.execute("""
            SELECT i.conversation,h.source FROM handoff_issues i
            JOIN handoffs h ON i.conversation=h.conversation AND i.turn=h.request
            JOIN handoff_owners o ON o.conversation=i.conversation AND o.owner=i.owner
            WHERE i.owner=? AND i.resolved_at IS NULL AND i.issue_kind IN ('job_not_mapped','ambiguous_job_title')
            ORDER BY i.last_seen DESC""", (owner,)))
