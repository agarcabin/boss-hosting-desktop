"""Read the two BOSS unread badges without opening messages or taking focus."""
from __future__ import annotations

import json
import os
import subprocess
import argparse
import contextlib
from pathlib import Path

import display_switch
import powershell_host
from windows_process import hidden_options


def observe(db, run_id):
    binding_path, _ = display_switch.saved_binding(db, run_id)
    if os.environ.get('BOSS_UIA_BACKEND','uia3').strip().lower()!='uia2':
        root=Path(__file__).resolve().parent.parent
        command=[str(root/'runtime'/'win-x64'/'python'/'python.exe'),
                 str(Path(__file__).with_name('uia3_engine.py')),'message-badge']
    else:
        command = powershell_host.command(Path(__file__).with_name('message-badge.ps1'))
    done = subprocess.run(command, capture_output=True, timeout=12,
                          env={**os.environ, 'BOSS_BROWSER_BINDING': str(binding_path)},
                          **hidden_options())
    if done.returncode:
        raise RuntimeError(done.stderr.decode('utf-8', errors='replace')[-500:])
    observed = json.loads(done.stdout.decode('utf-8-sig', errors='replace'))
    if observed.get('state') != 'read' or type(observed.get('count')) is not int:
        raise ValueError('message_badge_unreadable')
    count = observed['count']
    if count < 0:
        raise ValueError('message_badge_negative')
    return count


def poll(db, run_id):
    count = observe(db, run_id)
    key = 'message_badge/' + run_id
    row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    previous = json.loads(row[0])['count'] if row else None
    db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',
               (key, json.dumps({'count': count}, ensure_ascii=False)))
    if previous is not None and count > previous:
        notice_key = 'message_notice/' + run_id
        db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',
                   (notice_key, json.dumps({'pending': True, 'previous': previous,
                                            'count': count, 'message': '您有新的候选人留言，请到移动端查看回复。'},
                                           ensure_ascii=False)))
    db.commit()
    return {'state': 'baseline' if previous is None else 'increase' if count > previous else 'unchanged',
            'count': count, 'previous': previous}


def acknowledge(db, run_id, count):
    key = 'message_notice/' + run_id
    row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    if not row:
        return False
    notice = json.loads(row[0])
    if notice.get('count') != count or notice.get('pending') is not True:
        return False
    notice['pending'] = False
    db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',
               (key, json.dumps(notice, ensure_ascii=False)))
    db.commit()
    return True


def main():
    import ledger
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--ack-count', type=int)
    parser.add_argument('--poll', action='store_true')
    args = parser.parse_args()
    if (args.ack_count is None) == (not args.poll):
        parser.error('choose exactly one of --poll or --ack-count')
    with contextlib.closing(ledger.connect(ledger.DEFAULT_DB)) as db:
        result = poll(db, args.run) if args.poll else {'acknowledged': acknowledge(db, args.run, args.ack_count)}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
