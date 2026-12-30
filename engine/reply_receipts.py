"""Durable desktop reply receipts. A recheck cannot navigate, type, click or send."""
from __future__ import annotations

from contextlib import closing, suppress
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time

import secrets_dpapi

_FIELDS = ("native_account_id", "native_conversation_id", "native_candidate_id", "native_geek_id",
           "candidate_name", "job_title", "conversation_id", "selected_row_id")
_LABELS = {
    "submitted": "已提交，等待核对", "read_failed": "暂时无法读取原聊天",
    "identity": "请在 BOSS 打开原账号的原会话", "anchor": "原消息或历史锚点不完整",
    "missing": "未找到可核实的新发消息", "draft": "输入框仍有草稿",
    "unstable": "两次读取结果不一致", "ambiguous": "无法区分重复或并发消息",
    "partial": "已有部分消息确认，后续段未发送", "unverified": "提交后暂未确认",
    "manual_only": "无法自动核对，请在原会话中核对。",
}


def _hash(*values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _id(item):
    aid = str(item.get("id") or "")
    return str(item.get("native_id") or (aid if aid.startswith("aid:") else ""))


def _events(dialog):
    return dialog.get("all_messages") or dialog.get("archive_messages") or dialog.get("messages") or []


def _normalize(body):
    from adapters.boss_electron import _normalize_chat_editor_text
    return _normalize_chat_editor_text(str(body or ""))


def _signature(item):
    return _hash(_id(item), item.get("role"), item.get("kind") or "text", item.get("exchange_state"),
                 _normalize(item.get("card_text") or item.get("text")))


def lock_key(dialog, ack=False):
    """No message text in an index. A new native inbound event starts a different turn."""
    thread = dialog.get("native_conversation_id") or dialog.get("conversation_id")
    last = next((m for m in reversed(_events(dialog))
                 if (m.get("kind") == "contact_exchange" and m.get("exchange_state") == "exchanged"
                     if ack else m.get("role") == "candidate")), {})
    return _hash(dialog.get("native_account_id"), thread, ack, _signature(last))


def snapshot(dialog, text):
    events = _events(dialog)
    ids = [_id(m) for m in events if _id(m)]
    anchor = events[-1] if events else {}
    return {
        "identity": {key: str(dialog.get(key) or "") for key in _FIELDS},
        "history": [_signature(m) for m in events[-3:]],
        "ids": [_hash(i) for i in ids],
        "anchored": bool(_id(anchor) and ids.count(_id(anchor)) == 1),
        "target": _hash(_normalize(text)),
    }


def eligible(proof):
    identity = proof["identity"]
    return bool(proof["anchored"] and all(identity.get(k) for k in (
        "native_account_id", "native_conversation_id", "candidate_name", "job_title")))


def evidence(proof, live):
    """Only one unambiguous new recruiter bubble after the original native anchor qualifies."""
    if (not eligible(proof) or not live.get("ok") or live.get("closed")
            or live.get("identity_ambiguous") or live.get("native_identity_conflict")
            or any(value and value != live.get(field) for field, value in proof["identity"].items()
                   if field not in ("selected_row_id", "conversation_id"))):
        return "identity", None
    if live.get("draft_conflict") or str(live.get("draft") or "").strip():
        return "draft", None
    events, history = _events(live), proof["history"]
    hashes = [_signature(item) for item in events]
    positions = [i for i, value in enumerate(hashes) if value == history[-1]]
    if len(positions) != 1:
        return "anchor", None
    end = positions[0] + 1
    if end < len(history) or hashes[end-len(history):end] != history:
        return "anchor", None
    if len(events) == end:
        return "missing", None
    if len(events) != end + 1:
        return "ambiguous", None
    new = events[-1]
    if (new.get("role") != "recruiter" or new.get("kind", "text") != "text"
            or not _id(new) or _hash(_id(new)) in proof["ids"]
            or sum(_id(m) == _id(new) for m in events) != 1):
        return "ambiguous", None
    text = _normalize(new.get("text"))
    variants = [text]
    if "\n" in text:
        variants.extend(("".join(s.strip() for s in text.splitlines()), " ".join(text.split())))
    if proof["target"] not in {_hash(v) for v in variants}:
        return "missing", None
    return "sent", hashes[-1]


def _probe(proof):
    from adapters import boss_electron as be
    adapter = be.BossElectronAdapter().monitor_view()
    previous = None
    for _ in range(2):
        state = adapter.detect_state(ax_timeout_s=.2)
        if (state.get("state") != "workbench_ready" or be._detect_state_chat_abort_reason(state)
                or adapter.detect_boss_app_error_window()):
            return "read_failed"
        if "account" in proof:
            if not proof["account"] or adapter.read_bound_native_account_id() != proof["account"]:
                return "identity"
            if previous:
                return "account"
            previous = True
            time.sleep(.1)
            continue
        result, current = evidence(proof, adapter.read_current_chat_dialog())
        if result != "sent":
            return result
        if previous:
            return "sent" if current == previous else "unstable"
        previous = current
        time.sleep(.15)
    return "unstable"


def recheck(proof):
    """Bound slow providers in a disposable process. Only a fixed code leaves it."""
    root = str(Path(__file__).resolve().parent)
    code = ("import sys,json;sys.path.insert(0,sys.argv[1]);from reply_receipts import _probe;"
            "print(_probe(json.load(sys.stdin)))")
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-c", code, root], cwd=root,
            input=json.dumps(proof).encode("ascii"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=4, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        value = result.stdout.strip().decode("ascii")
        if not result.returncode and (value in _LABELS or value in ("sent", "account")):
            return value
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return "read_failed"


def _iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).astimezone().isoformat(timespec="seconds") if timestamp else ""


class ReceiptBook:
    """One encrypted row per submission, owned by one platform account. Tokens are also count IDs."""
    def __init__(self, path, controller=None):
        self.path = Path(path)
        self.controller = controller
        self.lock = threading.RLock()
        self.timer = None
        self.inflight = set()
        self.auto = False

    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=2)
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS reply_receipts (
            token TEXT PRIMARY KEY, owner TEXT NOT NULL, turn TEXT NOT NULL, status TEXT NOT NULL,
            created REAL NOT NULL, attempts INTEGER NOT NULL, checked REAL, detail TEXT NOT NULL,
            payload BLOB NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS receipt_turn ON reply_receipts(owner, turn)")
        return db

    @staticmethod
    def unpack(row):
        return json.loads(secrets_dpapi.dpapi_unprotect(row["payload"]))

    def put(self, owner, token, dialog, text, *, confirmed=(), total=1, source="auto_rag", ack=False,
            fp="", run_id=None, row=None, created=None, detail="submitted", question="", person=""):
        record = dict(proof=snapshot(dialog, text), text=text, confirmed=list(confirmed), total=total,
                      source=source, ack=ack, fp=fp, run_id=run_id, question=question, person=person,
                      row={k: str((row or dialog).get(k) or "") for k in _FIELDS[:2]+("conversation_id",)})
        encrypted = secrets_dpapi.dpapi_protect(json.dumps(record).encode())
        with self.lock, closing(self._db()) as db, db:
            db.execute("""INSERT INTO reply_receipts VALUES(?,?,?,'pending',?,0,NULL,?,?)
                ON CONFLICT(token) DO UPDATE SET created=excluded.created, detail=excluded.detail,
                payload=excluded.payload WHERE status='pending' AND owner=excluded.owner""",
                       (token, owner, lock_key(dialog, ack), created or time.time(), detail, encrypted))

    def finish(self, owner, token, detail=None):
        with self.lock, closing(self._db()) as db, db:
            if detail:
                db.execute("UPDATE reply_receipts SET detail=? WHERE owner=? AND token=? AND status='pending'",
                           (detail, owner, token))
            else:
                db.execute("DELETE FROM reply_receipts WHERE owner=? AND token=? AND status='pending'", (owner, token))

    def blocked(self, owner, dialog, ack=False):
        if not owner or not self.path.exists():
            return ""
        with closing(self._db()) as db:
            match = db.execute("SELECT token,status FROM reply_receipts WHERE owner=? AND turn=? LIMIT 1",
                               (owner, lock_key(dialog, ack))).fetchone()
            return (match[0] if match[1] == "pending" else "resolved") if match else ""

    def rows(self, owner):
        if not owner or not self.path.exists():
            return []
        with closing(self._db()) as db:
            return [r for r in db.execute(
                "SELECT * FROM reply_receipts WHERE owner=? AND status='pending' ORDER BY created DESC",
                (owner,)) if r["token"] not in self.inflight]

    def items(self, owner):
        result = []
        for row in self.rows(owner):
            try:
                entry = self.unpack(row)
                proof = entry["proof"]
            except Exception:
                result.append(dict(token=row["token"], candidate_name="", job_title="", state="pending",
                                   created_at=_iso(row["created"]), segments=0, confirmed=0, attempts=row["attempts"],
                                   can_verify=False, unavailable=True,
                                   detail="本机无法读取这条加密回执，已保留防重。请在原 Windows 用户下核对。"))
                continue
            result.append(dict(
                token=row["token"], receipt_token=row["token"], candidate_name=proof["identity"]["candidate_name"],
                preview=entry["text"], submitted=len(entry["confirmed"]) + int(bool(entry["text"])),
                job_title=proof["identity"]["job_title"], created_at=_iso(row["created"]),
                segments=entry["total"], confirmed=len(entry["confirmed"]),
                state="partial" if entry["confirmed"] else "pending",
                detail=(_LABELS.get(row["detail"], row["detail"]) if eligible(proof) or not entry["text"]
                        else "原会话缺少可核验的标识，请人工核对。"), attempts=row["attempts"],
                last_check_at=_iso(row["checked"]), can_verify=eligible(proof) and bool(entry["text"])))
        return result

    def _owner(self):
        ctrl = self.controller
        return ctrl._business_record_owner(ctrl._platform_reply_session()[0], None)

    def restore(self):
        """Recover a crash between submitting a segment and recording its handoff."""
        owner = self._owner()
        pending = self.rows(owner)
        if not pending:
            return
        session = self.controller._platform_reply_session()
        with closing(self._db()) as db:
            linked = set()
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='handoff_issues'").fetchone():
                linked = {r[0] for r in db.execute("SELECT receipt_token FROM handoff_issues WHERE owner=? "
                                                   "AND receipt_token IS NOT NULL AND resolved_at IS NULL", (owner,))}
        for row in pending:
            if row["token"] in linked or owner != self._owner():
                continue
            try:
                identity = self.unpack(row)["proof"]["identity"]
            except Exception:
                identity = {}
            self.controller._queue_skipped_handoff(dict(identity, _receipt_token=row["token"]),
                                                    session, "reply_receipt_unconfirmed")

    def schedule(self):
        if not self.auto:
            return
        with self.lock:
            if self.timer and self.timer.is_alive():
                return
            plans = [r["created"] + (10 if not r["attempts"] else 20)
                     for r in self.rows(self._owner()) if r["attempts"] < 2 and r["detail"] != "manual_only"]
            if not plans:
                return
            self.timer = threading.Timer(max(.1, min(plans)-time.time()), self._tick)
            self.timer.daemon = True
            self.timer.start()

    def _tick(self):
        with self.lock:
            self.timer = None
        stopped = getattr(self.controller, "hosting_stop_event", None)
        if stopped is not None and stopped.is_set():
            return
        try:
            owner = self._owner()
            for row in self.rows(owner):
                if (row["attempts"] < 2 and row["detail"] != "manual_only"
                        and row["created"] + (20 if row["attempts"] else 10) <= time.time()):
                    try:
                        self.resolve(owner, row["token"], "verify", automatic=True)
                    finally:
                        # An unreadable payload or stale person must not start a 100 ms retry loop.
                        with closing(self._db()) as db, db:
                            db.execute("""UPDATE reply_receipts SET detail='manual_only'
                                          WHERE owner=? AND token=? AND status='pending' AND attempts=?""",
                                       (owner, row["token"], row["attempts"]))
        except Exception as exc:
            self.controller._log("warning", f"receipt_recheck_error={type(exc).__name__}")
        finally:
            self.schedule()

    def resolve(self, owner, token, action, *, automatic=False, confirmed_live=False):
        def out(status, msg, ok=True):
            return dict(ok=ok, status=status, resolved=status in ("sent", "not_sent"), message=msg)
        unknown = out("unavailable", "回执已处理、正在核对或账号已变化。请刷新记录。", False)
        with self.lock:
            if (not owner or owner != self._owner() or token in self.inflight
                    or action not in ("verify", "sent", "not_sent")):
                return unknown
            row = next((r for r in self.rows(owner) if r["token"] == token), None)
            if not row:
                return unknown
            self.inflight.add(token)
        try:
            entry = self.unpack(row)
            proof = entry["proof"]
            status = action
            counts = self.controller.operation_counts
            person = counts.person() if counts else None
            if entry.get("person") and (not person or person[0] != entry["person"]):
                return unknown
            if action != "verify" and not confirmed_live:
                account = proof["identity"]["native_account_id"]
                # A manually attested, local correction can be made without
                # UIA when the original client exposed no native account ID.
                # It still requires the original authenticated person and token.
                if not account and not entry.get("person"):
                    return unknown
                if account and recheck({"account": account}) != "account":
                    return out("unavailable", "无法确认原 BOSS 账号，请切回原账号后再核对。", False)
            if action == "verify":
                if not eligible(proof) or not entry["text"]:
                    return out("partial" if entry["confirmed"] else "pending", "原会话缺少可核验的标识，请人工核对。")
                result = recheck(proof)
                if owner != self._owner():
                    return unknown
                with closing(self._db()) as db, db:
                    db.execute("""UPDATE reply_receipts SET checked=?, attempts=attempts+?, detail=?
                                  WHERE owner=? AND token=? AND status='pending'""",
                               (time.time(), int(automatic), result, owner, token))
                self.controller._log("info", f"receipt_recheck auto={automatic} status={result} "
                                             f"attempt={row['attempts']+1} confirmed={len(entry['confirmed'])}")
                if result != "sent":
                    return out("partial" if entry["confirmed"] else "pending",
                               _LABELS.get(result, "暂未确认") + "，未自动重发。")
                status = "sent"
            with self.lock:
                if owner != self._owner() or (counts and counts.person() != person):
                    return unknown
                if not self.controller._apply_receipt(owner, token, entry, row["created"], status):
                    return unknown
                with closing(self._db()) as db, db:
                    db.execute("""UPDATE reply_receipts SET status=?, payload=X'' WHERE owner=?
                                  AND token=? AND status='pending'""", (status, owner, token))
                self.controller._release_receipt(owner, token, entry, status)
            return out(status, "已按实际送达的段落补记，未重复发送。" if status == "sent" else
                       "已确认该段未发送，保留已确认的段落，不会自动重发。")
        finally:
            with self.lock:
                self.inflight.discard(token)


def submit(ctrl, boss, dialog, segments, *, token, fp, run_id, source, row, question, ack=False, **kwargs):
    """Journal the actual submit, not just the intent to generate or type a reply."""
    book = getattr(ctrl, "receipts", None)
    if not isinstance(book, ReceiptBook):
        return boss.send_chat_reply_segments(segments, **kwargs)
    session = ctrl._platform_reply_session()
    owner = ctrl._business_record_owner(session[0], dialog)
    if not owner:
        from adapters.boss_electron import BossElectronAdapter
        if type(boss) is BossElectronAdapter:
            return {"ok": False, "reason": "receipt_owner_unverified"}
        return boss.send_chat_reply_segments(segments, **kwargs)
    key = book.blocked(owner, dialog, ack)
    if key:
        return dict(ok=False, reason="pending_receipt_verification", receipt_token=key)
    person = ""
    if ctrl.operation_counts:
        stamp = ctrl.operation_counts.person()
        if isinstance(stamp, tuple) and isinstance(stamp[0], str):
            person = stamp[0]
    recorded = False
    booked = []
    submitted_turn = None

    def checkpoint(current, text, prior):
        nonlocal recorded, booked, submitted_turn
        if ctrl._platform_reply_session() != session:
            raise ValueError("account_changed")
        book.put(owner, token, current, text, confirmed=prior, total=len(segments), source=source, ack=ack,
                 fp=fp, run_id=run_id, row=row, question=question, person=person)
        recorded, booked = True, list(prior)
        # A candidate can append a question while the original draft is being
        # typed. Retain only the existing pane digest, never a live UIA node.
        tail = (_events(current) or [{}])[-1]
        submitted_turn = (ctrl._pane_turn(session, current)
                          if kwargs.get("allow_inbound_append") and tail.get("role") == "candidate"
                          and tail.get("kind", "text") == "text" else None)

    with book.lock:
        book.inflight.add(token)
    schedule = False
    try:
        try:
            result = boss.send_chat_reply_segments(segments, on_submitting=checkpoint, **kwargs)
        except Exception:
            if not recorded:
                raise
            result = dict(ok=False, reason="send_receipt_unconfirmed", pending_verification=True,
                          receipt_state="read_error", sent_texts=booked)
        prior = list(result.get("sent_texts") or [])
        ambiguous = not result.get("ok") and bool(result.get("pending_verification")
                     or result.get("submit_unconfirmed") or result.get("reason") == "send_receipt_unconfirmed")
        if result.get("confirmed_after_interrupt") and prior and len(prior) == len(segments):
            ambiguous = False
        if ambiguous:
            if not recorded:
                # A legacy adapter may report ambiguous sent_texts including
                # the last attempted segment. Do not promote that to success.
                known = prior[:max(0, len(segments)-1)]
                checkpoint(dialog, segments[len(known)], known)
            from electron_auto_reply import RECEIPT_DETAILS, _receipt_detail
            code = _receipt_detail(result)
            book.finish(owner, token, RECEIPT_DETAILS.get(code, "unverified"))
            result["receipt_token"] = token
            result["pending_verification"] = True
            conv = dialog.get("selected_row_id") or dialog.get("conversation_id")
            ctrl._receipt_pending_locks[token] = (ctrl._manual_key(dialog), ctrl._inbound_key(dialog), conv)
            schedule = True
        elif not result.get("ok") and prior:
            # A later gate failed after a verified bubble. Record only those
            # bubbles; no request was made for the remainder.
            book.put(owner, token, dialog, "", confirmed=prior, total=len(segments), source=source, ack=ack,
                     fp=fp, run_id=run_id, row=row, question=question, person=person, detail="partial")
            ctrl._receipt_pending_locks[token] = (ctrl._manual_key(dialog), ctrl._inbound_key(dialog), "")
            with book.lock:
                book.inflight.discard(token)
            result["confirmed_only"] = (ctrl._platform_reply_session() == session
                                        and book.resolve(owner, token, "sent", confirmed_live=True)["resolved"])
            result["pending_verification"] = not result["confirmed_only"]
            if result["pending_verification"]:
                result["receipt_token"] = token
        elif recorded:
            book.finish(owner, token)
        # Cover a stale pre-receipt snapshot of the appended text only when
        # this exact segment was confirmed. Keep post-reply questions eligible.
        if (submitted_turn and len(prior) > len(booked) and not ambiguous
                and (result.get("ok") or result.get("confirmed_only"))
                and ctrl._platform_reply_session() == session):
            ctrl._remember_pane_turn(submitted_turn)
        stage = ("pending" if ambiguous else "confirmed" if result.get("ok") else
                 "confirmed_before_interrupt" if prior else "not_submitted")
        ctrl._log("info" if result.get("ok") else "warning",
                  f"reply_receipt stage={stage} segments={len(segments)} confirmed={len(prior)} "
                  f"polls={result.get('receipt_polls', 0)} elapsed_ms={result.get('receipt_ms', 0)}",
                  update_activity=False)
        return result
    finally:
        with book.lock:
            book.inflight.discard(token)
        if schedule:
            book.schedule()
