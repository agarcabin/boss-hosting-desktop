"""Local business names. Keep these values out of status events and diagnostics."""

import contextlib
import sqlite3

from chat_archive import archive_id


def full_name(value):
    name = " ".join(str(value or "").split())
    if (
        not name or len(name) > 128
        or any(char in name for char in "*＊•…")
        or name.endswith(("...", "先生", "女士", "同学", "师傅"))
        or name.startswith(("候选人", "历史记录", "姓名未", "未知", "未识别"))
    ):
        return ""
    return name


class CandidateNames:
    """Encrypted source observations indexed by exact record and scoped native identity."""

    def __init__(self, path, cipher):
        self.path = path
        self.cipher = cipher

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path)
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS names (
                owner TEXT NOT NULL, record TEXT NOT NULL, identity TEXT NOT NULL,
                conflict INTEGER NOT NULL, name BLOB,
                PRIMARY KEY(owner, record))""")
            db.execute("""CREATE TABLE IF NOT EXISTS name_accounts (
                owner TEXT NOT NULL, record TEXT NOT NULL, account TEXT NOT NULL,
                PRIMARY KEY(owner, record))""")
            db.execute("CREATE INDEX IF NOT EXISTS names_identity ON names(owner, identity)")
        except Exception:
            db.close()
            raise
        return db

    def observe(self, owner, record, name, *, account="", geek_id=""):
        if not owner or not record:
            return
        name = full_name(name)
        identity = archive_id("candidate-name-geek", account, geek_id) if account and geek_id else ""
        if not name and not identity:
            return
        try:
            encrypted = self.cipher.protect(name.encode("utf-8")) if name else None
            with contextlib.closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT identity, conflict, name FROM names WHERE owner=? AND record=?",
                                 (owner, record)).fetchone()
                conflict = False
                previous_account = db.execute(
                    "SELECT account FROM name_accounts WHERE owner=? AND record=?", (owner, record),
                ).fetchone()
                account_key = archive_id("boss-account", owner, account) if account else ""
                if old and ((previous_account and previous_account[0] != account_key)
                            or (not previous_account and account_key and (not identity or old[0] != identity))):
                    # An earlier observation for this record cannot establish ownership.
                    return
                if old:
                    old_identity, conflict, old_name = old
                    conflict = conflict or bool(identity and old_identity and identity != old_identity)
                    conflict = conflict or bool(name and old_name and self.cipher.unprotect(old_name).decode("utf-8") != name)
                    identity = old_identity or identity
                    encrypted = old_name or encrypted
                db.execute("""INSERT INTO names VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(owner, record) DO UPDATE SET
                    identity=excluded.identity, conflict=excluded.conflict, name=excluded.name""",
                    (owner, record, identity, conflict, None if conflict else encrypted))
                if account_key:
                    db.execute("INSERT OR IGNORE INTO name_accounts VALUES (?, ?, ?)",
                               (owner, record, account_key))
        except (OSError, ValueError, sqlite3.Error):
            return

    def lookup(self, owner, record, *, account_key=None):
        if not owner or not record or not self.path.is_file():
            return ""
        try:
            with contextlib.closing(self._connect()) as db:
                row = db.execute("""SELECT names.identity, names.conflict, names.name
                    FROM names LEFT JOIN name_accounts USING (owner, record)
                    WHERE names.owner=? AND names.record=? AND (? IS NULL OR account=?)""",
                    (owner, record, account_key, account_key)).fetchone()
                if not row or row[1]:
                    return ""
                identity, _, encrypted = row
                if not encrypted and identity:
                    name = ""
                    for conflict, other in db.execute("""SELECT conflict, name FROM names
                            WHERE owner=? AND identity=? AND (conflict=1 OR name IS NOT NULL)""",
                            (owner, identity)):
                        if conflict:
                            return ""
                        observed = self.cipher.unprotect(other).decode("utf-8")
                        if name and name != observed:
                            return ""
                        name = observed
                    return name
                return self.cipher.unprotect(encrypted).decode("utf-8") if encrypted else ""
        except (OSError, ValueError, sqlite3.Error):
            return ""

    def conversation(self, owner, record, *, account_key=None):
        if not owner or not record or not self.path.is_file():
            return ""
        try:
            with contextlib.closing(self._connect()) as db:
                rows = db.execute("""SELECT chat.record FROM names AS item JOIN names AS chat
                    ON item.owner=chat.owner AND item.identity=chat.identity
                    LEFT JOIN name_accounts AS bound
                    ON bound.owner=item.owner AND bound.record=item.record
                    WHERE item.owner=? AND item.record=? AND item.identity <> ''
                    AND (? IS NULL OR bound.account=?)
                    AND item.conflict=0 AND chat.conflict=0 AND chat.record LIKE 'chat:%'
                    LIMIT 2""", (owner, record, account_key, account_key)).fetchall()
                return rows[0][0].removeprefix("chat:") if len(rows) == 1 else ""
        except (OSError, sqlite3.Error):
            return ""
