"""Persistent daily greeting goals and dispatch receipts."""

from contextlib import closing, contextmanager
from datetime import date, datetime
import hashlib
import json
import sqlite3
from uuid import uuid4


def account_key(base_url, user):
    if not user:
        return "local"
    user_id = user.get("id")
    identity = ("id", str(user_id)) if user_id not in (None, "") else ("username", user.get("username"))
    if not identity[1]:
        raise ValueError("quota_account_unavailable")
    return hashlib.sha256(json.dumps([base_url, *identity], ensure_ascii=False).encode()).hexdigest()


class GreetingQuotas:
    def __init__(self, path, local_day=date.today):
        self.path = path
        self.local_day = local_day

    @contextmanager
    def transaction(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS goals (
                    account TEXT, job TEXT, target INTEGER NOT NULL,
                    PRIMARY KEY(account, job)
                );
                CREATE TABLE IF NOT EXISTS job_aliases (
                    account TEXT, alias TEXT, publication TEXT, job TEXT NOT NULL,
                    PRIMARY KEY(account, alias)
                );
                CREATE TABLE IF NOT EXISTS publication_keys (
                    account TEXT, publication TEXT, job TEXT NOT NULL,
                    PRIMARY KEY(account, publication)
                );
                CREATE TABLE IF NOT EXISTS receipts (
                    token TEXT PRIMARY KEY, account TEXT, job TEXT, day TEXT,
                    candidate TEXT, status TEXT NOT NULL, opened_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS receipt_scope
                    ON receipts(account, day, job, status);
            """)
            db.execute("BEGIN IMMEDIATE")
            yield db

    def job_key(self, account, alias, publication, *, legacy=None):
        """Remember the native ID across restarts and retain any pre-discovery goal."""
        with self.transaction() as db:
            previous = db.execute(
                "SELECT publication, job FROM job_aliases WHERE account=? AND alias=?", (account, alias),
            ).fetchone()
            if legacy and not previous:
                # Prefer existing platform goals. Reuse a placeholder key only for
                # this account and the same listing, keeping its dispatch receipts.
                old_alias, old_publication = legacy
                old = db.execute("SELECT publication, job FROM job_aliases WHERE account=? AND alias=?",
                                 (account, old_alias)).fetchone()
                if old_publication:
                    known_old = db.execute("SELECT job FROM publication_keys WHERE account=? AND publication=?",
                                           (account, old_publication)).fetchone()
                    old_job = known_old[0] if known_old else None if old else old_alias
                else:
                    old_job = old[1] if old else old_alias
                if old_job and db.execute(
                    "SELECT 1 FROM goals WHERE account=? AND job=? "
                    "AND NOT EXISTS (SELECT 1 FROM goals WHERE account=? AND job=?) "
                    "AND NOT EXISTS (SELECT 1 FROM publication_keys WHERE account=? AND publication=?)",
                    (account, old_job, account, alias, account, publication),
                ).fetchone():
                    if publication:
                        db.execute("INSERT INTO publication_keys VALUES (?, ?, ?)", (account, publication, old_job))
                    db.execute("INSERT INTO job_aliases VALUES (?, ?, ?, ?)", (account, alias, publication, old_job))
                    return old_job
            if not publication or (previous and previous[0] == publication):
                return previous[1] if previous else alias
            known = db.execute(
                "SELECT job FROM publication_keys WHERE account=? AND publication=?", (account, publication),
            ).fetchone()
            has_goal = db.execute(
                "SELECT 1 FROM goals WHERE account=? AND job=?", (account, alias),
            ).fetchone()
            job = known[0] if known else alias if not previous and has_goal else publication
            db.execute("INSERT OR IGNORE INTO publication_keys VALUES (?, ?, ?)", (account, publication, job))
            db.execute("INSERT OR REPLACE INTO job_aliases VALUES (?, ?, ?, ?)", (account, alias, publication, job))
            return job

    @staticmethod
    def _snapshot(db, account, job, day):
        goal = db.execute("SELECT target FROM goals WHERE account=? AND job=?", (account, job)).fetchone()
        completed = db.execute(
            "SELECT count(*) FROM receipts WHERE account=? AND job=? AND day=? AND status='sent'",
            (account, job, day),
        ).fetchone()[0]
        pending = db.execute(
            "SELECT token, day, opened_at FROM receipts WHERE account=? AND job=? AND status='pending' LIMIT 1",
            (account, job),
        ).fetchone()
        held = db.execute(
            "SELECT count(*) FROM receipts WHERE account=? AND job=? AND day=? AND status IN ('pending','dispatching')",
            (account, job, day),
        ).fetchone()[0]
        target = goal[0] if goal else 0
        return dict(target=target, completed=completed, held=held, remaining=max(0, target - completed - held), day=day,
                    pending=dict(token=pending[0], day=pending[1], opened_at=pending[2]) if pending else None)

    def snapshot(self, account, job):
        with self.transaction() as db:
            return self._snapshot(db, account, job, self.local_day().isoformat())

    def set_target(self, account, job, target):
        if type(target) is not int or not 0 <= target <= 500:
            raise ValueError("invalid_daily_target")
        with self.transaction() as db:
            db.execute("INSERT INTO goals VALUES (?, ?, ?) ON CONFLICT(account, job) DO UPDATE SET target=excluded.target",
                       (account, job, target))
            return self._snapshot(db, account, job, self.local_day().isoformat())

    def recover_unsent_reservations(self):
        """Release undispatched reservations left behind by the previous sidecar."""
        with self.transaction() as db:
            db.execute("UPDATE receipts SET status='not-sent' WHERE status='reserved'")
            db.execute("UPDATE receipts SET status='pending' WHERE status='dispatching'")

    def defer_receipt(self, account, token):
        with self.transaction() as db:
            db.execute("UPDATE receipts SET status='pending' WHERE account=? AND token=? AND status='dispatching'",
                       (account, token))

    def refresh_blocker(self, account, prior_pending):
        """A list reload never clears a receipt or grants permission to send."""
        with self.transaction() as db:
            rows = db.execute(
                "SELECT token,status FROM receipts WHERE account=? AND status IN ('reserved','dispatching','pending')",
                (account,),
            ).fetchall()
        if any(status != "pending" for _, status in rows):
            return "dispatch_in_progress"
        if any(token not in prior_pending for token, _ in rows):
            return "current_run_receipt"
        return ""

    def pending_candidates(self, account, job, confirmed_ids=()):
        """Reconcile only stable, positively greeted identities on the same publication."""
        with self.transaction() as db:
            if not db.execute(
                "SELECT 1 FROM receipts WHERE account=? AND status='pending' LIMIT 1", (account,),
            ).fetchone():
                return set(), 0
            confirmed = 0
            for candidate_id in set(confirmed_ids):
                candidate = hashlib.sha256(candidate_id.encode()).hexdigest()
                confirmed += db.execute(
                    "UPDATE receipts SET status='sent' WHERE account=? AND job=? AND candidate=? AND status='pending'",
                    (account, job, candidate),
                ).rowcount
            blocked = {row[0] for row in db.execute(
                "SELECT candidate FROM receipts WHERE account=? AND status='pending'", (account,),
            )}
            return blocked, confirmed

    def reserve(self, account, job, candidate_id, *, defer_dispatch=False):
        candidate = hashlib.sha256(candidate_id.encode()).hexdigest()
        with self.transaction() as db:
            day = self.local_day().isoformat()
            current = self._snapshot(db, account, job, day)
            if db.execute(
                "SELECT 1 FROM receipts WHERE account=? AND status IN ('reserved','dispatching') LIMIT 1", (account,),
            ).fetchone():
                return None, "greeting_dispatch_busy"
            if db.execute(
                "SELECT 1 FROM receipts WHERE account=? AND candidate=? AND status='pending' LIMIT 1",
                (account, candidate),
            ).fetchone():
                return None, "greeting_receipt_pending"
            if not current["remaining"]:
                return None, "job_quota_reached"
            if db.execute(
                "SELECT 1 FROM receipts WHERE account=? AND job=? AND candidate=? AND status='sent'",
                (account, job, candidate),
            ).fetchone():
                return None, "already_greeted"
            token = uuid4().hex
            db.execute(
                "INSERT INTO receipts VALUES (?, ?, ?, ?, ?, ?, ?)",
                (token, account, job, day, candidate, "reserved" if defer_dispatch else "pending",
                 datetime.now().astimezone().isoformat()),
            )
            return token, None

    def authorize_dispatch(self, account, token):
        """Recheck a reservation at the dispatch boundary after a concurrent goal edit."""
        with self.transaction() as db:
            row = db.execute(
                "SELECT job, day FROM receipts WHERE account=? AND token=? AND status='reserved'",
                (account, token),
            ).fetchone()
            if row is None:
                return "greeting_receipt_pending"
            job, reserved_day = row
            day = self.local_day().isoformat()
            if reserved_day == day and self._snapshot(db, account, job, day)["remaining"]:
                db.execute("UPDATE receipts SET status='dispatching' WHERE token=?", (token,))
                return None
            db.execute("UPDATE receipts SET status='not-sent' WHERE token=?", (token,))
            return "job_quota_reached" if reserved_day == day else "quota_day_changed"

    def resolve(self, account, token, status):
        if status not in ("sent", "not-sent"):
            raise ValueError("invalid_greeting_receipt")
        with self.transaction() as db:
            row = db.execute("SELECT status FROM receipts WHERE account=? AND token=?", (account, token)).fetchone()
            allowed = ("pending", "dispatching", status) + (("reserved",) if status == "not-sent" else ())
            if row is None or row[0] not in allowed:
                raise ValueError("greeting_receipt_conflict")
            if row[0] == status:
                return False
            db.execute("UPDATE receipts SET status=? WHERE token=?", (status, token))
            return True

    def list_pending(self, account):
        """Return all pending greeting dispatch receipts for an account (newest first)."""
        with self.transaction() as db:
            rows = db.execute(
                "SELECT token, job, day, opened_at FROM receipts WHERE account=? AND status='pending' ORDER BY opened_at DESC",
                (account,),
            ).fetchall()
        return [
            dict(token=row[0], job=row[1], day=row[2], opened_at=row[3])
            for row in rows
        ]

    def resolve_pending(self, account, status, *, token=None):
        """Never apply one manual decision to more than one candidate."""
        if status not in ("sent", "not-sent"):
            raise ValueError("invalid_greeting_receipt")
        token_str = str(token or "").strip()
        resolved_tokens = []
        if token_str:
            self.resolve(account, token_str, status)
            resolved_tokens.append(token_str)
        else:
            items = self.list_pending(account)
            if len(items) > 1:
                raise ValueError("greeting_receipt_token_required")
            for item in items:
                t = str(item["token"])
                self.resolve(account, t, status)
                resolved_tokens.append(t)
        remaining = self.list_pending(account)
        return dict(
            resolved_tokens=resolved_tokens,
            resolved_count=len(resolved_tokens),
            pending_count=len(remaining),
        )
