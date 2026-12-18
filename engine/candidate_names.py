"""Local business names. Keep these values out of status events and diagnostics."""

import contextlib
import re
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


def _masked_prefix(value):
    match = re.fullmatch(r"([^*＊•…]+?)(?:[*＊•…]+|先生|女士|同学|师傅)", value or "")
    return match[1] if match else ""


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

    def observe(self, owner, record, name, *, account="", geek_id="", account_key=""):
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
                account_key = account_key or (archive_id("boss-account", owner, account) if account else "")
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

    def lookup(self, owner, record, *, account_key=None, source_name="", account="", geek_id=""):
        identity = archive_id("candidate-name-geek", account, geek_id) if account and geek_id else ""
        with candidate_name_reader(self, owner, account_key) as reader:
            return reader.resolve(record, source_name=source_name, expected_identity=identity)[0] if reader else ""

    def conversation(self, owner, record, *, account_key=None):
        with candidate_name_reader(self, owner, account_key) as reader:
            return reader.resolve(record)[1] if reader else ""


@contextlib.contextmanager
def candidate_name_reader(store, owner, account_key):
    """Use one optional, account-bound snapshot for the entire records request."""
    reader = None
    with contextlib.ExitStack() as stack:
        if store and owner and account_key:
            try:
                uri = store.path.absolute().as_uri() + "?mode=ro"
                db = stack.enter_context(contextlib.closing(sqlite3.connect(uri, uri=True, timeout=0)))
                db.execute("BEGIN")
                # Acquire the snapshot once. A busy or pre-ownership database cannot enrich this page.
                db.execute("SELECT 1 FROM name_accounts LIMIT 1").fetchone()
                reader = _CandidateNameReader(db, store.cipher, owner, account_key)
            except (OSError, sqlite3.Error):
                pass
        yield reader


class _CandidateNameReader:
    def __init__(self, db, cipher, owner, account_key):
        self.db = db
        self.cipher = cipher
        self.owner = owner
        self.account_key = account_key
        self._platform_wide = bool(owner and account_key == archive_id("boss-account", owner, ""))

    def _observation(self, record):
        if self._platform_wide:
            return self.db.execute("""SELECT record, identity, conflict, name
                FROM names JOIN name_accounts USING (owner, record)
                WHERE owner=? AND record=?""",
                (self.owner, record)).fetchone()
        return self.db.execute("""SELECT record, identity, conflict, name
            FROM names JOIN name_accounts USING (owner, record)
            WHERE owner=? AND record=? AND account=?""",
            (self.owner, record, self.account_key)).fetchone()

    def resolve(self, record, *, source_name="", alias="", conversation_key="", allow_record=True, expected_identity=""):
        """Resolve a row's name and optional chat link from the same verified observations."""
        try:
            # A row's exact chat identifies the current candidate even when an
            # imported record ID points to a different person in this account.
            chat = self._observation("chat:" + conversation_key) if conversation_key else None
            by_id = self._observation(record) if chat or allow_record else None
            observation = chat or by_id
            if not observation or observation[2]:
                return "", ""
            identity = observation[1]
            if expected_identity and identity != expected_identity:
                return "", ""
            evidence = (observation,)
            if identity:
                if self._platform_wide:
                    evidence = self.db.execute("""SELECT record, identity, conflict, name
                        FROM names JOIN name_accounts USING (owner, record)
                        WHERE owner=? AND identity=?""", (self.owner, identity))
                else:
                    evidence = self.db.execute("""SELECT record, identity, conflict, name
                        FROM names JOIN name_accounts USING (owner, record)
                        WHERE owner=? AND account=? AND identity=?""", (self.owner, self.account_key, identity))
            name = ""
            chats = set()
            for key, _, conflict, encrypted in evidence:
                if conflict:
                    return "", ""
                if encrypted:
                    observed = self.cipher.unprotect(encrypted).decode("utf-8")
                    if name and observed != name:
                        return "", ""
                    name = observed
                if key.startswith("chat:"):
                    chats.add(key[5:])
            if conversation_key and chats and conversation_key not in chats:
                return "", ""
            inline = full_name(source_name)
            if inline and inline != name:
                return "", ""
            if chat and by_id and not inline:
                # Neither key alone settles a disagreement between two locally
                # observed candidates. Require the row's independent source name.
                if by_id[2] or (identity and by_id[1] and by_id[1] != identity):
                    return "", ""
                if by_id[3] and self.cipher.unprotect(by_id[3]).decode("utf-8") != name:
                    return "", ""
            if any(not name.startswith(_masked_prefix(label)) for label in (source_name, alias)):
                return "", ""
            return name, next(iter(chats)) if len(chats) == 1 else ""
        except (OSError, ValueError, sqlite3.Error):
            return "", ""
