"""Account-scoped semantic catalog and anonymous, verified WeChat attribution."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time

API = '/knowledge/semantic-fallbacks'


def validated(data):
    if not isinstance(data, dict) or type(data.get('revision')) is not int or data['revision'] < 0:
        raise ValueError('invalid_fallback_revision')
    rows = data.get('items')
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError('invalid_fallback_items')
    clean = []
    seen = set()
    for item in rows:
        if not isinstance(item, dict) or item.get('enabled') is not True or 'job_id' not in item:
            raise ValueError('invalid_fallback_item')
        job = item['job_id']
        if job is not None and (type(job) is not int or job <= 0):
            raise ValueError('invalid_fallback_scope')
        key = item.get('id')
        if (not isinstance(key, str) or not re.fullmatch(r'[a-z0-9_-]{1,40}', key) or key in seen
                or item.get('stage') not in ('before', 'after')):
            raise ValueError('invalid_semantic_id')
        seen.add(key)
        for name, limit in [('name',36),('intent',240)]:
            text = item.get(name)
            if (not isinstance(text, str) or not 0 < len(text.strip()) <= limit
                    or re.search(r'[\x00-\x1f\x7f\u2028\u2029]|https?://|1[3-9]\d{9}', text)):
                raise ValueError('invalid_semantic_text')
        optimize = item.get('optimize', True)
        if type(optimize) is not bool:
            raise ValueError('invalid_optimization_flag')
        clean.append(dict({k:item[k] for k in ('id','job_id','stage','intent','name','enabled')},
                          optimize=optimize))
    return {'revision': data['revision'], 'items': clean}


class FallbackCache:
    def __init__(self, client, folder: Path | None):
        self.client = client
        self.folder = folder
        self.lock = threading.Lock()
        self.stamp = None
        self.snapshot = None
        self.due = 0
        self.retry_write = False

    def monitor(self, stop):
        while not stop.is_set():
            self.get()
            stop.wait(5)

    def _file(self, owner):
        if self.folder is not None:
            key = hashlib.sha256(owner.encode('utf-8')).hexdigest()
            return self.folder / ('sentence-pool-' + key + '.json')

    @staticmethod
    def _save(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            try:
                json.dump(data, f, ensure_ascii=False)
                f.close()
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)

    def get(self, owner=None):
        """None means no usable sync yet. An empty list explicitly disables all defaults."""
        with self.lock:
            stamp = self.client.reply_session_stamp()
            if not stamp[0] or (owner is not None and stamp[0] != owner):
                return None
            path = self._file(stamp[0])
            if self.stamp != stamp:
                self.stamp, self.snapshot, self.due = stamp, None, 0
                if path:
                    try:
                        if path.stat().st_size <= 512000:
                            self.snapshot = validated(json.loads(path.read_text(encoding='utf-8')))
                    except (OSError, ValueError, RecursionError):
                        pass
            if time.monotonic() >= self.due:
                self.due = time.monotonic() + 30
                try:
                    raw = self.client.hosting_request('GET', API,
                                                      candidate_owner=stamp[0], timeout_seconds=3)
                    data = validated(raw)
                except (OSError, RuntimeError, ValueError, RecursionError):
                    data = None
                if stamp != self.client.reply_session_stamp():
                    return None
                if data is not None and (self.snapshot is None or data['revision'] >= self.snapshot['revision']):
                    self.due = time.monotonic() + 300
                    if self.snapshot != data or self.retry_write:
                        self.snapshot = data
                        self.retry_write = False
                        if path:
                            try:
                                self._save(path, data)
                            except OSError:
                                self.retry_write = True
                                self.due = time.monotonic() + 30
            if stamp != self.client.reply_session_stamp() or self.snapshot is None:
                return None
            return self.snapshot['items']

    def remember(self, owner, conversation_key, *, sent=None, exchanged=False, phone=False, with_wechat=False):
        """Persist only an anonymous key, a confirmed invitation and its conversion state."""
        if not self.folder or not owner or not conversation_key or owner != self.client.candidate_name_scope():
            return (False, False, False) if with_wechat else (False, False)
        subject = hashlib.sha256(('fallback:' + owner + ':' + conversation_key).encode()).hexdigest()
        now = int(time.time())
        self.folder.mkdir(parents=True, exist_ok=True)
        pending = []
        db = sqlite3.connect(self.folder / 'outcomes.sqlite3', timeout=1)
        try:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS contacts (subject TEXT PRIMARY KEY, rule TEXT, '
                           'sent INTEGER, wx INTEGER DEFAULT 0, phone INTEGER DEFAULT 0)')
                if exchanged or phone or (sent and sent['invited']):
                    db.execute('INSERT OR IGNORE INTO contacts(subject) VALUES (?)', (subject,))
                rec = db.execute('SELECT rule,sent,wx,phone FROM contacts WHERE subject=?', (subject,)).fetchone()
                key, stamp, wx, tel = rec or (None, None, 0, 0)
                if sent:
                    if sent['invited'] and not (key or wx or tel):
                        key, stamp = sent['id'], now
                        db.execute('UPDATE contacts SET rule=?,sent=? WHERE subject=?', (key, stamp, subject))
                    pending.append(dict(sent, conversation=subject, sent_at=now))
                if exchanged and not wx and key and now - stamp <= 30 * 86400:
                    pending.append(dict(conversation=subject, id=key, stage='before', invited=True,
                                        sent_at=stamp, exchanged_at=max(now,stamp)))
                if (exchanged and not wx) or (phone and not tel):
                    db.execute('UPDATE contacts SET wx=?,phone=? WHERE subject=?',
                               (int(wx or exchanged),int(tel or phone),subject))
                for event in pending:
                    self.client._enqueue_retry('semantic_receipt', event, 'awaiting_sync', candidate_owner=owner)
                status = bool(key), bool(wx or tel or exchanged or phone)
                return (*status, bool(wx or exchanged)) if with_wechat else status
        finally:
            db.close()
