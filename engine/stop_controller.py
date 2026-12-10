"""Independent, idempotent run termination; never relies on the interrupted agent."""
from __future__ import annotations
import workspace_paths
import argparse
import contextlib
import io
import json
import os
import sqlite3
import subprocess
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path
import ledger
import run_safety
import powershell_host
from windows_process import hidden_options

AUTO_COMPLETE_REASONS={'run_target_reached','run_view_limit_reached','quantity_complete'}

def load_binding(path):
    binding=json.loads(path.read_text(encoding='utf-8-sig'))
    if binding.get('kind') not in ('uia','app_server','desktop_sidecar'): raise ValueError('invalid_stop_binding_kind')
    return binding

def binding_action(binding,stop=False):
    if binding.get('kind')=='desktop_sidecar':
        return dict(state='interrupted' if stop else 'idle', transport='desktop_sidecar')
    if binding.get('kind')=='uia':
        return dict(state='idle', reason='codex_stop_removed_use_desktop_sidecar')
    with tempfile.TemporaryDirectory(prefix='desktop-stop-') as directory:
        source=Path(directory)/'binding.json'
        source.write_text(json.dumps(binding,ensure_ascii=False),encoding='utf-8')
        result=subprocess.run(powershell_host.command(Path(__file__).with_name('app-server-stop.ps1'),'-Binding',source,'-Action','Stop' if stop else 'Probe'),capture_output=True,timeout=6,**hidden_options())
        if result.returncode: raise RuntimeError('app_server_stop_failed: '+result.stderr.decode('utf-8',errors='replace')[-1200:])
        return json.loads(result.stdout.decode('utf-8-sig'))


def probe_binding(binding): return binding_action(binding)


def bind_run(db,run_id,chat_title=None):
    run=ledger.run_row(db,run_id)
    existing=json.loads(run['stop_binding']) if run['stop_binding'] else None
    if existing:
        return existing
    binding=dict(kind='desktop_sidecar',run_id=run_id)
    db.execute('UPDATE runs SET stop_binding=? WHERE run_id=?',(json.dumps(binding,ensure_ascii=False),run_id))
    return binding


def interrupt_run(db,run_id):
    try:
        binding=bind_run(db,run_id)
        receipt=binding_action(binding,True)
        status=receipt['state']
        if status not in ('interrupted','idle','unconfirmed'):raise RuntimeError('unexpected_interrupt_state: '+status)
    except Exception as exc:
        import error_alert
        error_alert.play()
        status='failed: '+str(exc)
        receipt=dict(state=status,reason=str(exc))
    db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',
               ('interrupt_receipt/'+run_id,json.dumps(receipt,ensure_ascii=False)))
    db.execute('UPDATE runs SET interrupt_status=? WHERE run_id=?',(status,run_id))
    return status

def affected_dates(db,run_id):
    import report_store
    run=ledger.run_row(db,run_id)
    dates={report_store.day(run['started_at']):run['started_at']}
    for table in ('assessments','candidate_progress'):
        for row in db.execute('SELECT started_at FROM '+table+' WHERE run_id=?',(run_id,)):
            dates[report_store.day(row[0])]=row[0]
    return dates

def final_report(db,run_id,root):
    import candidate_log,report_store,report_layout
    run=ledger.run_row(db,run_id)
    report_store.backfill(db)
    dates=affected_dates(db,run_id)
    paths=[]
    for date,stamp in sorted(dates.items()):
        path=candidate_log.workbook(db,root,stamp,profile_path=run['profile_path'])
        report_layout.verify(db,path,stamp,run['profile_path'])
        report_layout.cleanup(db,path,stamp,run['profile_path'])
        paths.append(path)
    return paths[-1]

def finalize(db,run_id,root,interrupt=True,opener=None):
    import candidate_log
    try:
        import virtual_display
        virtual_display.release_all()
    except Exception:
        pass
    candidate_log.table(db)
    with run_safety.action_lock(db):
        run=ledger.run_row(db,run_id)
        if run['finalized_at']:
            # A resumed/reconciled run refreshes its one final workbook in place.
            db.execute('UPDATE runs SET finalized_at=NULL,finalizer_owner=NULL WHERE run_id=?',(run_id,))
            run=ledger.run_row(db,run_id)
        if not run['stop_reason']: raise ValueError('stop_must_precede_finalize')
        if run['finalizer_owner']:
            parts=run['finalizer_owner'].split(':')
            if len(parts)!=3: raise ValueError('unrecognized_finalizer_owner_requires_manual_recovery')
            try:
                if abs(run_safety.process_birth(int(parts[0]))-float(parts[1]))<.0001: return None
            except (ProcessLookupError,OSError): pass
        owner=f'{os.getpid()}:{run_safety.process_birth(os.getpid()):.9f}:{uuid.uuid4().hex}'
        db.execute('UPDATE runs SET finalizer_owner=?,finalizer_claimed_at=? WHERE run_id=?',(owner,ledger.iso(ledger.now()),run_id))
    try:
        if interrupt:
            current=ledger.run_row(db,run_id)
            if current['stop_reason'] in AUTO_COMPLETE_REASONS:
                db.execute('UPDATE runs SET interrupt_status=? WHERE run_id=?',('not_required_auto_complete',run_id))
            else:
                interrupt_run(db,run_id)
        # Cancel only registered helper processes whose creation time still matches.
        until=time.monotonic()+5
        for row in db.execute('SELECT pid,created_at FROM run_helpers WHERE run_id=?',(run_id,)):
            try:
                if time.monotonic()>=until: break
                run_safety.process_birth(row['pid'],terminate=True,expected=row['created_at'])
            except (ProcessLookupError,OSError,ValueError): pass
        with run_safety.action_lock(db):
            at=ledger.iso(ledger.now())
            db.execute("UPDATE message_attempts SET status='unknown',updated_at=? WHERE run_id=? AND status IN ('pending','dispatching')",(at,run_id))
            db.execute("UPDATE candidates SET status='unknown',updated_at=? WHERE run_id=? AND status='pending'",(at,run_id))
            db.execute("UPDATE assessments SET send_status=COALESCE((SELECT status FROM candidates c WHERE c.candidate_hash=assessments.candidate_hash AND c.run_id=assessments.run_id),send_status) WHERE run_id=?",(run_id,))
            report=final_report(db,run_id,root)
            db.execute('UPDATE runs SET finalized_at=?,report_path=?,finalizer_owner=NULL WHERE run_id=?',(at,str(report),run_id))
            db.execute('DELETE FROM settings WHERE key=?',('close_report_pending/'+run_id,))
        import report_store
        is_pending=report_status(db,run_id)['report_pending']
        if not is_pending and report.is_file():
            if opener is not None: opener(str(report))
            # Background finalization must not bypass the overlay's Yes/No choice.
        return report
    except Exception:
        db.execute('UPDATE runs SET finalizer_owner=NULL WHERE run_id=? AND finalized_at IS NULL AND finalizer_owner=?',(run_id,owner))
        raise

def poll(db,run_id,root,interrupt=True,opener=None):
    from combined_run import is_enabled
    run=ledger.run_row(db,run_id)
    reason=run['stop_reason']
    if (not reason and not is_enabled(db,run_id)
            and run_safety.quantity_reason(db,run_id) and ledger.active_progress(db,run_id) is None):
        reason=run_safety.quantity_reason(db,run_id)
    if reason:
        run_safety.request_stop(db,run_id,reason)
        return finalize(db,run_id,root,interrupt,opener)
    return None

def report_status(db,run_id):
    import report_store
    identity=report_store.for_run(db,run_id)
    rows=db.execute('SELECT day,path,pending,error FROM report_destinations WHERE job=? ORDER BY day',(identity['job'],)).fetchall()
    dates=affected_dates(db,run_id);rows=[r for r in rows if r['day'] in dates]
    reports=[dict(r) for r in rows]
    has_sync=db.execute("SELECT 1 FROM sqlite_master WHERE name='report_sync'").fetchone()
    if has_sync:
        for item in reports:
            sync=db.execute('SELECT data_pending,viewer_pending,data_error,viewer_error,batch FROM report_sync WHERE day=? AND job=?',(item['day'],identity['job'])).fetchone()
            if sync:item.update(dict(sync))
    return dict(run_id=run_id,report_pending=any(r['pending'] for r in rows),report_paths=[r['path'] for r in rows],reports=reports,
                )

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--db',type=Path,default=ledger.DEFAULT_DB)
    p.add_argument('--run',required=True);p.add_argument('--output-root',type=Path,default=workspace_paths.desktop_dir())
    p.add_argument('--stop',action='store_true');a=p.parse_args()
    with contextlib.closing(ledger.connect(a.db)) as db:
        if a.stop: run_safety.request_stop(db,a.run,'manual_stop')
        while not poll(db,a.run,a.output_root): time.sleep(1)
        print(json.dumps(report_status(db,a.run),ensure_ascii=False))
if __name__=='__main__': main()
