"""One persistent recruiting scheduler; model handoffs are local files, not user prompts."""
from __future__ import annotations
import workspace_paths
import argparse,contextlib,io,json,os,subprocess,time
from pathlib import Path
from argparse import Namespace
import ledger,candidate_log,candidate_checks,coworker_progress,recruiting_rules
import fast_assessment,report_batch,run_safety
import capture_control
import foreground_lock
import focus_guard
import ui_features,short_view_wait,greeting_rate
from workflow_paths import workflow_dir


AI_HANDOFFS={'assessment','misjudgment_review','summary','followups','overall_review'}
WAIT_STATES={'paused','login_required','needs_page','rate_limited','short_view_wait','notice_wait',focus_guard.RESUME_IME_WAIT}


def phase_activity(phase,data):
    """Classify each persisted slice for later process/time review."""
    scheduler=data.get('scheduler_state')
    if scheduler in WAIT_STATES or str(scheduler).startswith('combined_'):
        return dict(actor='wait',activity=scheduler,requires_thinking=False)
    handoff=data.get('handoff_kind')
    if phase=='summarize':handoff='summary'
    elif phase=='followups':handoff='followups'
    if handoff in AI_HANDOFFS:
        return dict(actor='ai',activity=handoff,requires_thinking=handoff in {'assessment','misjudgment_review','summary','followups','overall_review'})
    if handoff in ('filter_notice','coworker_notice'):
        return dict(actor='ai',activity=handoff,requires_thinking=False)
    if phase in ('filter_notice','coworker_notice'):
        return dict(actor='ai',activity=phase,requires_thinking=False)
    return dict(actor='script',activity=phase,requires_thinking=False)


def call(fn,db,**values):
    out=io.StringIO()
    with contextlib.redirect_stdout(out):fn(db,Namespace(**values))
    result=json.loads(out.getvalue())
    if result.get('state') in ('error','blocked'):raise ValueError(result.get('reason',result['state']))
    return result


def finalize_combined_stop(db,run_id,output_root,worker_closed):
    """Finalize only after a combined run's reply worker has fenced page access."""
    if not worker_closed or ledger.control_state(db,run_id)!='stopped':
        return None
    current=ledger.run_row(db,run_id)
    if current['finalized_at']:
        return None
    import stop_controller
    return stop_controller.finalize(db,run_id,output_root,interrupt=False)


class Runner:
    def __init__(self,db,run_id,adapter,root,llm_client=None,anomaly_monitor=None):
        self.db,self.run,self.adapter,self.root=db,run_id,adapter,Path(root)
        self.llm_client=llm_client
        self.anomaly_monitor=anomaly_monitor
        self.combined=None
        candidate_log.table(db)
        db.execute('''CREATE TABLE IF NOT EXISTS workflow_state(run_id TEXT PRIMARY KEY,
            phase TEXT NOT NULL,payload TEXT NOT NULL,updated_at TEXT NOT NULL)''')
        db.execute('''CREATE TABLE IF NOT EXISTS workflow_phase_events(
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT NOT NULL,candidate_hash TEXT,
            phase TEXT NOT NULL,actor TEXT NOT NULL,activity TEXT NOT NULL,requires_thinking INTEGER NOT NULL,
            started_at TEXT NOT NULL,started_active_seconds INTEGER NOT NULL,ended_at TEXT,
            ended_active_seconds INTEGER,active_seconds INTEGER)''')
        db.execute('CREATE INDEX IF NOT EXISTS workflow_phase_run ON workflow_phase_events(run_id,event_id)')
        row=db.execute('SELECT * FROM workflow_state WHERE run_id=?',(run_id,)).fetchone()
        self.phase=row['phase'] if row else 'select'
        self.data=json.loads(row['payload']) if row else dict(processed=[],visits=0)
        self._saved=(row['phase'],row['payload']) if row else None
        self.resume_ime_quiet_since=None
        self.folder=workflow_dir(run_id)
        self.save()

    def save(self):
        previous_phase=self._saved[0] if self._saved else None
        active=ledger.active_elapsed_seconds(self.db,self.run)
        if previous_phase != self.phase or 'phase_started_elapsed' not in self.data:
            self.data['phase_started_elapsed']=active
        payload=json.dumps(self.data,ensure_ascii=False)
        self._record_phase_event(active)
        if self._saved==(self.phase,payload):return
        self.db.execute('INSERT INTO workflow_state VALUES (?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET phase=excluded.phase,payload=excluded.payload,updated_at=excluded.updated_at',
                        (self.run,self.phase,payload,ledger.iso(ledger.now())))
        self._saved=(self.phase,payload)

    def _record_phase_event(self,active):
        at=ledger.iso(ledger.now());activity=phase_activity(self.phase,self.data)
        candidate_hash=self.data.get('visit_hash')
        open_event=self.db.execute('SELECT * FROM workflow_phase_events WHERE run_id=? AND ended_at IS NULL ORDER BY event_id DESC LIMIT 1',(self.run,)).fetchone()
        same=(open_event and open_event['phase']==self.phase and open_event['candidate_hash']==candidate_hash
              and open_event['actor']==activity['actor'] and open_event['activity']==activity['activity']
              and bool(open_event['requires_thinking'])==activity['requires_thinking'])
        if same:return
        if open_event:
            seconds=max(0,active-open_event['started_active_seconds'])
            self.db.execute('UPDATE workflow_phase_events SET ended_at=?,ended_active_seconds=?,active_seconds=? WHERE event_id=?',
                            (at,active,seconds,open_event['event_id']))
        if self.phase=='complete' or ledger.control_state(self.db,self.run)=='stopped':return
        self.db.execute('''INSERT INTO workflow_phase_events
            (run_id,candidate_hash,phase,actor,activity,requires_thinking,started_at,started_active_seconds)
            VALUES (?,?,?,?,?,?,?,?)''',(self.run,candidate_hash,self.phase,activity['actor'],activity['activity'],
                int(activity['requires_thinking']),at,active))


    def status(self,state=None):
        page_job=self.db.execute('SELECT value FROM settings WHERE key=?',('boss_page_job/'+self.run,)).fetchone()
        lock=self.db.execute('SELECT value FROM settings WHERE key=?',('foreground_lock/state/'+self.run,)).fetchone()
        if state is None:
            control=ledger.control_state(self.db,self.run)
            cached=self.data.get('scheduler_state',self.phase)
            state=control if control!='running' else self.phase if cached in ('paused','login_required','stopped') else cached
        return dict(state=state,phase=self.phase,run_id=self.run,page_job=json.loads(page_job[0]) if page_job else None,
                    candidate=self.data.get('candidate'),request_file=self.data.get('request_file'),
                    response_file=self.data.get('response_file'),visits=self.data.get('visits',0),
                    warnings=self.data.get('warnings',[]),error=self.data.get('error'),
                    rate_limit=self.data.get('rate_limit'),short_view_wait=self.data.get('short_view_wait'),notice_wait=self.data.get('notice_wait'),
                    last_result=self.data.get('last_result'),exports=self.data.get('exports',[]),
                    foreground_lock=json.loads(lock[0]) if lock else None,
                    health_alert=self.data.get('health_alert'))

    def handoff(self,kind,payload):
        # Filter notices precede the creation of a candidate visit.
        request_key=payload['notice_id'] if kind=='filter_notice' else self.data['visit_hash']
        path=self.folder/(request_key+'-'+kind+'.json')
        response=path.with_suffix('.response.json')
        request=dict(kind=kind,candidate=self.data['candidate'],evidence=payload)
        previous=json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else None
        if previous!=request:
            # A recovered capture can change the evidence for the same visit.
            # Never pair the new score with an answer written for old evidence.
            response.unlink(missing_ok=True)
            temporary=path.with_suffix('.tmp')
            temporary.write_text(json.dumps(request,ensure_ascii=False,indent=2),encoding='utf-8')
            os.replace(temporary,path)
        self.data.update(request_file=str(path),response_file=str(response),handoff_kind=kind)
        return self.status('needs_'+kind)

    def response(self):
        path=self.data.get('response_file')
        if path and Path(path).is_file():return json.loads(Path(path).read_text(encoding='utf-8-sig'))
        return None

    def _write_response(self,answer):
        path=Path(self.data['response_file'])
        temporary=path.with_suffix('.tmp')
        temporary.write_text(json.dumps(answer,ensure_ascii=False,indent=2),encoding='utf-8')
        os.replace(temporary,path)
        return answer

    def _handle_llm_circuit_open(self,exc):
        self.data['health_alert']=exc.alert
        self.data['error']=str(exc)
        self.db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',
                        ('llm_health_alert/'+self.run,json.dumps(exc.alert,ensure_ascii=False)))
        if ledger.control_state(self.db,self.run)=='running':
            call(ledger.control,self.db,run=self.run,action='pause')
        return self.status('paused')

    def _run_llm_handoff(self,kind,payload):
        """Resolve an AI handoff via LLMClient when configured, without Codex chat."""
        if getattr(self,'llm_client',None) is None:
            return None
        import llm_client as _llm
        self.handoff(kind,payload)
        try:
            outcome=self.llm_client.resolve_handoff(kind,payload)
        except _llm.LLMCircuitOpenError as exc:
            return dict(state='circuit_open',status=self._handle_llm_circuit_open(exc))
        if outcome.ok:
            self._write_response(outcome.data)
            return dict(state='ok',outcome=outcome)
        return dict(state='degraded',outcome=outcome)

    def record_payload(self,payload):
        candidate=self.data['candidate']
        common=dict(candidate_id=candidate['candidate_id'],candidate_name=candidate['candidate_name'],
                    started_at=self.data['started_at'],coworker_progress=self.data.get('coworker'))
        common.update(payload)
        common.update(candidate_id=candidate['candidate_id'],candidate_name=candidate['candidate_name'])
        result=call(lambda db,args:candidate_log.record(db,args,common),self.db,run=self.run,output_root=self.root)
        self.data['decision']=result['decision']
        self.data.setdefault('warnings',[]).extend(result.get('warnings',[]))
        return result

    def worker_skip(self,decision,reason,score):
        facts=self.data.get('facts',{})
        checked=self.data.get('coworker') if recruiting_rules.worker_v2(recruiting_rules.run_rules(ledger.run_row(self.db,self.run))) else None
        self.record_payload(dict(facts,decision=decision,overall_score=score,electronic_resume_enabled=False,hard_requirements=False,pros=reason,cons='同事已检查' if checked else '同事记录未检查',coworker_progress=checked))

    def wait_for_resume_ime(self):
        if focus_guard.composition_visible():
            self.resume_ime_quiet_since=None
            return self.status(focus_guard.RESUME_IME_WAIT)
        now=time.monotonic()
        if self.resume_ime_quiet_since is None:
            self.resume_ime_quiet_since=now
        if now-self.resume_ime_quiet_since<focus_guard.RESUME_IME_QUIET_SECONDS:
            return self.status(focus_guard.RESUME_IME_WAIT)
        self.resume_ime_quiet_since=None
        self.data.pop('resume_ime_pending',None)
        self.data.pop('scheduler_state',None)
        self.data.pop('phase_started_elapsed',None)
        self.save()
        return None

    def combined_boundary(self, state):
        """Retain candidate ownership until its checkpoint is safe to yield."""
        if state == 'running':
            if self.data.get('prefetched'):
                # Older runs could enter select with the next resume already open.
                self.adapter.close_for_handoff()
                self.data.pop('prefetched')
                self.save()
            if self.phase == 'select':
                reason = run_safety.quantity_reason(self.db, self.run)
                if reason:
                    self.phase = 'complete'
                    self.data['completion_reason'] = reason
                    self.save()
            if self.phase == 'complete' and not self.data.get('greeting_report_finalized'):
                if self.data.get('last_result') and not self.data.get('combined_checkpoint'):
                    self.adapter.close_for_handoff()
                self.data['combined_checkpoint'] = True
                import stop_controller
                try:
                    report = stop_controller.final_report(self.db, self.run, self.root)
                    self.data.setdefault('exports', []).append(str(report))
                except (OSError, RuntimeError, ValueError) as exc:
                    self.data.setdefault('warnings', []).append('招呼记录待补写：'+str(exc))
                self.data['greeting_report_finalized'] = True
                self.save()
        status = self.combined.tick(greeting_finished=self.phase == 'complete')
        if status:
            return self.status(status['state'])
        if state != 'running':
            return self.status(state)
        if self.phase == 'complete':
            return self.status('combined_listening')
        return None

    def finish_combined_candidate(self, processed, visits, result, reason):
        self.adapter.close_for_handoff()
        self.data = dict(processed=processed, visits=visits, last_result=result,
                         filter_signature=self.data.get('filter_signature'),
                         page_job_notice_done=self.data.get('page_job_notice_done'),
                         combined_checkpoint=True)
        if reason:
            self.phase = 'complete'
            self.data['completion_reason'] = reason
        else:
            self.phase = 'select'
        # Save the result and UI checkpoint before the reply scheduler can take over.
        self.save()

    def defer_combined_candidate(self):
        facts = dict(self.data.get('facts', {}))
        facts.update(decision='review', overall_score=0, hard_requirements=False,
                     electronic_resume_enabled=False,
                     pros='判断阶段超时，材料待复核', cons='保留已读取材料，等待人工核对')
        self.record_payload(facts)
        for key in ('request_file','response_file','handoff_kind'):
            self.data.pop(key,None)
        self.phase='finish'

    def read_combined_receipt(self):
        result=self.data.get('send_result') or {}
        if result.get('state','unknown')!='unknown' or self.data.get('read_only_receipt_checked'):
            return
        candidate=self.data['candidate']
        mode=ledger.run_row(self.db,self.run)['evaluation_mode']
        try:
            result=self.adapter.verify(candidate,mode,current_only=True,
                                       receipt_document=self.data.get('receipt_document'))
        except (OSError,RuntimeError,ValueError,subprocess.TimeoutExpired):
            result=dict(state='unknown')
        actual=result.get('state','unknown')
        call(ledger.resolve,self.db,token=self.data['token'],
             result=actual if actual in ('sent','not-sent') else 'unknown')
        self.data['send_result']=result
        self.data['read_only_receipt_checked']=True

    def step(self):
        state=ledger.control_state(self.db,self.run)
        if state=='running' and getattr(self,'anomaly_monitor',None) is not None:
            inspection=self.anomaly_monitor.inspect_once(run_id=self.run)
            if inspection.anomaly_detected and inspection.alert is not None:
                alert_dict=inspection.alert.to_dict()
                self.data['health_alert']=alert_dict
                self.data['error']=alert_dict.get('code')
                if ledger.control_state(self.db,self.run)=='running':
                    call(ledger.control,self.db,run=self.run,action='pause',reason=alert_dict.get('code'))
                return self.status(ledger.control_state(self.db,self.run))
        combined=getattr(self,'combined',None)
        if combined and self.phase in ('select','complete'):
            blocked=self.combined_boundary(state)
            if blocked:
                return blocked
            # A control command or the reply worker can change the run during handoff.
            state=ledger.control_state(self.db,self.run)
        elif combined and state=='running':
            blocked=combined.guard_candidate()
            if blocked:
                if self.phase=='verify':
                    self.read_combined_receipt()
                if (self.phase not in ('verify','followups','favorite','finish','next')
                        or not combined.may_close_candidate()):
                    return self.status(blocked['state'])
                if self.phase=='verify':
                    call(candidate_log.sync,self.db,run=self.run,
                         candidate_id=self.data['candidate']['candidate_id'],output_root=self.root)
                    self.data['sent']=(self.data.get('send_result',{}).get('state')=='sent')
                if self.phase in ('verify','followups','favorite'):
                    self.phase='finish'
                    return None
        if state!='running':
            self.resume_ime_quiet_since=None
            if combined and self.phase=='verify':
                # After a click, collect the receipt even when no further send can start.
                self.read_combined_receipt()
            return self.status(state)
        self.data.pop('read_only_receipt_checked',None)
        if self.data.get('resume_ime_pending'):
            waiting=self.wait_for_resume_ime()
            if waiting:
                return waiting
        run=ledger.run_row(self.db,self.run);mode=run['evaluation_mode']
        candidate=self.data.get('candidate',{});cid=candidate.get('candidate_id')
        phase=self.phase
        if (combined and phase in ('read','worker_read','assess','summarize')
                and self.data.get('visit_hash') and self.data.get('handoff_kind') in AI_HANDOFFS
                and ledger.active_elapsed_seconds(self.db,self.run)-
                    self.data.get('phase_started_elapsed',0)>=60):
            self.defer_combined_candidate()
            return None
        hr_timing = 'hr_job_config' in recruiting_rules.run_rules(run)
        worker_v2=recruiting_rules.worker_v2(recruiting_rules.run_rules(run))
        timing_policy = recruiting_rules.run_rules(run).get('view_wait_policy')
        modern_timing = timing_policy in (2, 3)
        if phase=='select':
            reason=run_safety.quantity_reason(self.db,self.run)
            if reason:
                self.phase='complete';self.data['completion_reason']=reason
                return None if combined else self.status('complete')
            if recruiting_rules.run_rules(run).get('list_prefilter'):
                self.adapter.close()
                self.data.pop('prefetched',None)
            candidate=self.data.pop('prefetched',None)
            if not candidate:
                if combined:
                    candidate=self.adapter.select(self.data.get('processed',[]),stable=True)
                else:
                    candidate=self.adapter.select(self.data.get('processed',[]))
            if candidate is None:
                if combined and getattr(self.adapter,'recommendation_exhausted',False):
                    self.phase='complete';self.data['completion_reason']='recommendations_exhausted'
                    return None
                return self.status('needs_page')
            self.data.pop('combined_checkpoint',None)
            self.data.update(candidate=candidate,warnings=[],attempts=0)
            messages=[]
            adjustment=False
            job=self.db.execute('SELECT value FROM settings WHERE key=?',('boss_page_job/'+self.run,)).fetchone()
            if job and not self.data.get('page_job_notice_done'):
                job=json.loads(job[0])
                if job.get('name_mismatch'):
                    messages.append(job['warning'])
                    adjustment=True
                    self.data['page_job_notice_done']=True
            if recruiting_rules.run_rules(run).get('page_layout_policy') and hasattr(self.adapter,'filter_state'):
                observed=self.adapter.filter_state()
                signature=json.dumps(observed,ensure_ascii=False,sort_keys=True)
                if signature != self.data.get('filter_signature'):
                    self.data['filter_signature']=signature
                    message=('🔴注意：还没有进行筛选。' if observed.get('state')=='read' and observed.get('count',0)==0
                             else '无法确认筛选状态，请查看当前BOSS页面。' if observed.get('state')!='read' else None)
                    if message:
                        messages.append(message)
                        adjustment=adjustment or (observed.get('state')=='read' and observed.get('count')==0)
            if messages:
                import hashlib,notice_wait
                message='\n'.join(messages+([notice_wait.MESSAGE] if adjustment else []))
                notice_id=hashlib.sha256((self.run+message+str(self.data.get('filter_signature'))).encode()).hexdigest()
                self.data['filter_notice']=dict(message=message,notice_id=notice_id,wait_seconds=30 if adjustment else 0,
                    instruction='在当前对话实际输出完整message后返回notice_id和displayed:true；程序从展示回执开始等待30秒，收到继续时调用ledger control --action resume跳过等待，无需确认。')
                if adjustment:notice_wait.prepare(self.db,self.run,notice_id)
                self.phase='filter_notice'
                return self.handoff('filter_notice',self.data['filter_notice'])
            self.phase='open';return None
        if phase=='filter_notice':
            pending=self.handoff('filter_notice',self.data['filter_notice'])
            answer=self.response()
            if not answer:return pending
            if answer.get('notice_id')!=self.data['filter_notice']['notice_id'] or answer.get('displayed') is not True:
                raise ValueError('filter_notice_not_displayed')
            notice=self.data['filter_notice']
            for key in ('request_file','response_file','handoff_kind','filter_notice'):self.data.pop(key,None)
            if notice.get('wait_seconds'):
                self.data['notice_wait']=dict(notice_id=notice['notice_id'])
                self.phase='notice_wait'
                return None
            self.phase='open';return None
        if phase=='notice_wait':
            import notice_wait
            seconds=notice_wait.remaining(self.db,self.run,self.data['notice_wait']['notice_id'])
            self.data['notice_wait']['remaining_seconds']=seconds
            if seconds:return self.status('notice_wait')
            self.data.pop('notice_wait',None)
            self.data.pop('candidate',None)
            self.data.pop('prefetched',None)
            self.adapter.page_job_recorded=False
            self.phase='select';return None
        if phase=='open':
            list_filter=bool(recruiting_rules.run_rules(run).get('list_prefilter'))
            if mode!='worker_resume' and not list_filter:self.adapter.open(candidate,mode)
            if worker_v2 and candidate.get('already_open'):
                self.adapter.open(candidate,mode)
            active=ledger.ensure_candidate(self.db,self.run,cid,new_visit=True)
            self.data.update(visit_hash=active['candidate_hash'],started_at=active['started_at'])
            self.data['visit_started_active']=short_view_wait.active_clock(self.db,self.run)
            self.data['excluded_wait_seconds']=0
            if mode=='resume' and not list_filter or worker_v2 and candidate.get('already_open'):
                call(ledger.electronic_opened,self.db,run=self.run,candidate_id=cid)
                if hr_timing or modern_timing:self.data['resume_started_active']=short_view_wait.active_clock(self.db,self.run)
            if list_filter:
                if candidate.get('already_open'):raise ValueError('list_prefilter_requires_visible_card')
                self.phase='list_prefilter'
                return None
            if worker_v2 and candidate.get('already_open'):
                candidate_checks.mark_resume_opened(self.db,self.run,cid)
                self.data['resume_started_active']=short_view_wait.active_clock(self.db,self.run)
                self.phase='coworker'
            else:
                self.phase=('worker_read' if candidate.get('already_open') else 'worker_list') if mode=='worker_resume' else 'coworker'
            return None
        if phase=='list_prefilter':
            rules=recruiting_rules.run_rules(run)
            facts=self.adapter.prefilter(candidate)
            facts.update(evaluation_stage='list',worker_stage='list')
            self.data['facts']=facts
            matched=recruiting_rules.list_match(rules,facts)
            if not matched['configured']:raise ValueError('list_prefilter_vocabulary_not_configured')
            recorded=self.db.execute('INSERT OR IGNORE INTO list_judgments VALUES (?,?,?)',
                (self.run,self.data['visit_hash'],self.data['started_at']))
            if recorded.rowcount:
                candidate_log.workbook(self.db,self.root,self.data['started_at'],profile_path=run['profile_path'])
                report_batch.flush_now(self.db)
            if not matched['eligible']:
                self.record_payload(dict(facts,decision='skip' if matched['readable'] else 'review',overall_score=0,
                    electronic_resume_enabled=False,hard_requirements=False,
                    pros=('列表命中否决词，未打开简历：'+'、'.join(h['word'] for h in matched['negative_hits'])) if matched.get('vetoed') else ('列表命中跳过词：'+'、'.join(h['word'] for h in matched['negative_hits'])) if matched.get('negative_hits') else ('列表未命中岗位词库，未打开简历' if matched['readable'] else '列表卡片不可读，未作岗位评估'),
                    cons='未读取电子简历，优缺点未评估'))
                self.phase='finish';return None
            self.phase='list_open';return None
        if phase=='list_open':
            try:self.adapter.open(candidate,mode)
            except ValueError as exc:
                if str(exc) not in ('resume_not_opened','resume_open_control_not_available'):raise
                self.record_payload(dict(self.data['facts'],decision='review',overall_score=0,
                    electronic_resume_enabled=False,hard_requirements=False,
                    pros='电子简历未成功打开，未作岗位评估',cons=str(exc)))
                self.phase='finish';return None
            call(ledger.electronic_opened,self.db,run=self.run,candidate_id=cid)
            if hr_timing or modern_timing:self.data['resume_started_active']=short_view_wait.active_clock(self.db,self.run)
            if recruiting_rules.run_rules(run).get('current_rules') and hasattr(self.adapter,'platform_contact_state'):
                contact=self.adapter.platform_contact_state(candidate,mode)
                if isinstance(contact,dict) and contact.get('already_contacted') is True:
                    self.record_payload(dict(self.data['facts'],decision='skip',overall_score=0,
                        electronic_resume_enabled=False,hard_requirements=False,
                        pros='未生成AI优缺点',cons='平台按钮为继续沟通，已招呼，跳过'))
                    self.phase='finish';return None
            if worker_v2:
                candidate_checks.mark_resume_opened(self.db,self.run,cid)
                self.data['resume_started_active']=short_view_wait.active_clock(self.db,self.run)
            self.phase='coworker';return None
        if phase=='worker_list':
            facts=self.adapter.prefilter(candidate);self.data['facts']=facts
            match=recruiting_rules.worker_match(recruiting_rules.run_rules(run),facts)
            if not match['eligible']:
                self.worker_skip('skip','列表未命中关键词',match['score']);self.phase='finish';return None
            self.phase='worker_open';return None
        if phase=='worker_open':
            self.adapter.open(candidate,'worker_resume')
            call(ledger.electronic_opened,self.db,run=self.run,candidate_id=cid)
            if hr_timing or modern_timing:self.data['resume_started_active']=short_view_wait.active_clock(self.db,self.run)
            if worker_v2:
                candidate_checks.mark_resume_opened(self.db,self.run,cid)
                self.data['resume_started_active']=short_view_wait.active_clock(self.db,self.run)
            self.phase='coworker' if worker_v2 else 'worker_read';return None
        if phase=='worker_read':
            facts=self.adapter.read(candidate,'worker_resume');facts['worker_stage']='resume';self.data['facts']=facts
            if worker_v2:
                if not facts.get('keyword_text','').strip() or facts.get('read_complete') is not True:
                    self.worker_skip('review','正文不可读，未判断关键词',0);self.phase='finish';return None
                self.phase='assess';return None
            match=recruiting_rules.worker_match(recruiting_rules.run_rules(run),facts)
            browse=self.data.setdefault('worker_browse',dict(misses=0,seen=[]))
            if not facts.get('keyword_text','').strip() or facts.get('read_complete') is False:
                self.worker_skip('review','正文不可读，未判断关键词',0);self.phase='finish';return None
            if not match['eligible']:
                browse['misses']+=1
                self.worker_skip('skip','电子简历全文未命中关键词',match['score']);self.phase='finish';return None
            browse['misses']=0;self.phase='coworker';return None
        if phase=='coworker':
            observation=self.data.get('coworker')
            if coworker_progress.disabled(recruiting_rules.run_rules(run)):
                observation=dict(state='disabled',evidence='同事配置为0天，未判断同事沟通')
            if observation is None:
                observation=self.adapter.colleague(candidate,mode)
                if worker_v2:candidate_checks.record_resume_attempt(self.db,self.run,cid,observation)
            self.data['coworker']=observation
            if mode=='card' and observation.get('state')=='unknown' and not recruiting_rules.run_rules(run).get('coworker_notice_policy'):
                answer=self.response()
                if answer:
                    observation=self.adapter.complete_visual(candidate,answer)
                    self.data.pop('request_file',None);self.data.pop('response_file',None)
                    self.data.pop('handoff_kind',None)
                else:return self.handoff('card_visual',observation)
            result=candidate_checks.record(self.db,self.run,cid,observation,'card' if mode=='card' else 'resume')
            self.data['coworker']=observation
            self.data['coworker_result']=result
            if result.get('notice_required') and not result.get('notice_confirmed'):
                notice = dict(notice_id=candidate_checks.notice_id(self.db,self.run,cid,observation),
                    message='同事沟通记录判断超过5秒，已跳过该判断' if observation.get('evidence')=='coworker_timeout_5s' else '跳过了同事沟通记录判断', candidate=candidate,
                    reason=observation.get('evidence') if observation.get('evidence')=='coworker_timeout_5s' else result.get('unreadable_reason', observation.get('evidence')),
                    instruction='先在当前对话逐人输出message、候选人及简短原因，再返回notice_id和displayed:true；不需要用户再次许可。')
                pending = self.handoff('coworker_notice', notice)
                answer = self.response()
                if not answer:return pending
                candidate_checks.acknowledge_notice(self.db,self.run,cid,observation,answer)
                result = candidate_checks.record(self.db,self.run,cid,observation,'card' if mode=='card' else 'resume')
                self.data['coworker_result'] = result
                for key in ('request_file','response_file','handoff_kind'):self.data.pop(key,None)
            if not result['may_continue']:
                evidence=self.adapter.skip_evidence(candidate,mode) if hasattr(self.adapter,'skip_evidence') else {}
                payload=dict(decision='skip' if result.get('skip') else 'review',overall_score=0,
                    electronic_resume_enabled=False,hard_requirements=False,
                    card=dict(coworker_contact=observation),pros='同事检查先处理，未作岗位评估',cons=str(result.get('reason',result['action'])))
                if mode=='worker_resume':payload.update(self.data.get('facts',{}))
                payload.update(evidence);self.record_payload(payload)
                self.phase='finish';return None
            self.phase=('worker_read' if worker_v2 else 'assess') if mode=='worker_resume' else 'read';return None
        if phase=='read':
            facts=self.adapter.read(candidate,mode)
            self.data['facts']=facts;self.phase='assess';return None
        if phase=='assess':
            facts=dict(self.data['facts'])
            rules=recruiting_rules.run_rules(run)
            if (recruiting_rules.is_domain(rules) or rules.get('list_prefilter')) and facts.get('read_complete') is not True:
                detail=facts.get('resume_save_error') or facts.get('read_warning') or facts.get('uia_read_warning') or '采集结果未确认完整，需重新读取'
                if 'resume_scroll_target_missing_after_layer_fallbacks' in str(detail):detail='未找到简历正文的可滚动区域，无法完成全文采集'
                self.record_payload(dict(facts,decision='review',overall_score=0,electronic_resume_enabled=False,hard_requirements=False,pros='正文未完整读取，尚未完成评分',cons='保留实际材料，未发送；原因：'+str(detail)))
                self.phase='finish';return None
            if hr_timing:
                result=recruiting_rules.evaluate(rules,facts,run['min_score'])
                payload=fast_assessment.fill(facts,result)
            elif self.data.get('handoff_kind')=='assessment':
                answer=self.response()
                if not answer:return self.status('needs_assessment')
                payload=dict(facts,**answer)
            elif mode=='worker_resume':
                result=recruiting_rules.worker_match(rules,facts)
                payload=dict(facts,decision='greet' if result['eligible'] else 'skip',overall_score=result['score'],electronic_resume_enabled=True,hard_requirements=False,electronic=dict(score=result['score'],evidence='电子简历全文关键词判断'),pros='命中普工关键词' if result['hits'] else '电子简历全文未命中关键词',cons='未读取字段保持未知')
            elif mode=='card':
                result=recruiting_rules.evaluate(rules,facts,run['min_score'])
                payload=dict(facts,decision='greet' if result['eligible'] else 'skip',overall_score=result['score'],
                             electronic_resume_enabled=False,hard_requirements=False,pros='列表关键词判断',cons='未读取的字段记未知')
            else:
                result=(
                    recruiting_rules.domain_group_score(rules,facts,run['min_score'])
                    if recruiting_rules.is_domain(rules)
                    else fast_assessment.evaluate(rules,facts,recruiting_rules.positive_hits)
                    if recruiting_rules.direct_fast_scoring_enabled(rules)
                    else None
                )
                if result and not result.get('scoring_complete',True):result=None
                if result:
                    result.setdefault('score_before_experience',result['score'])
                    payload=fast_assessment.fill(facts,result)
                else:
                    answer=self.response()
                    if answer:payload=dict(facts,**answer)
                    elif getattr(self,'llm_client',None) is not None:
                        llm_res=self._run_llm_handoff('assessment',facts)
                        if llm_res['state']=='circuit_open':return llm_res['status']
                        outcome=llm_res['outcome']
                        if llm_res['state']=='degraded':
                            self.data.setdefault('warnings',[]).append('AI评估降级为review：'+outcome.reason)
                        payload=dict(facts,**outcome.data)
                    else:return self.handoff('assessment',facts)
            import overall_review
            overall = overall_review.request(rules, facts)
            if overall:
                answer = self.response()
                if not answer and getattr(self,'llm_client',None) is not None:
                    llm_res = self._run_llm_handoff('overall_review', overall)
                    if llm_res['state'] == 'circuit_open':
                        return llm_res['status']
                    if llm_res['state'] == 'degraded':
                        outcome = llm_res['outcome']
                        self.data.setdefault('warnings', []).append('AI整体复盘降级为review：' + outcome.reason)
                        self.record_payload(dict(facts, decision='review', overall_score=0,
                            electronic_resume_enabled=False, hard_requirements=False,
                            pros=outcome.data.get('pros', 'AI整体复盘降级，请人工复核'),
                            cons=outcome.data.get('cons', outcome.reason)))
                        for key in ('request_file','response_file','handoff_kind'):self.data.pop(key,None)
                        self.phase='finish';return None
                    answer = llm_res['outcome'].data
                elif not answer:
                    pending = self.handoff('overall_review', overall)
                    answer = self.response()
                    if not answer:return pending
                answer = overall_review.validate(answer, overall)
                facts = dict(facts, overall_review=answer)
                self.data['facts'] = facts
                result = recruiting_rules.evaluate(rules, facts, run['min_score'])
                payload = dict(fast_assessment.fill(facts,result),pros=answer['pros'],cons=answer['cons'])
                self.db.execute('INSERT INTO run_audit(run_id,at,event,detail) VALUES (?,?,?,?)',
                    (self.run,ledger.iso(ledger.now()),'overall_review',json.dumps(dict(request_id=overall['request_id'],candidate_hash=self.data['visit_hash'],answer=answer),ensure_ascii=False)))
                for key in ('request_file','response_file','handoff_kind'):self.data.pop(key,None)
            import misjudgment_review
            review = None if rules.get('current_rules') else misjudgment_review.request(rules, facts, run['min_score'])
            if review and self.data.get('review_completed') != review['request_id']:
                answer = self.response()
                if not answer and getattr(self,'llm_client',None) is not None:
                    llm_res = self._run_llm_handoff('misjudgment_review', review)
                    if llm_res['state'] == 'circuit_open':
                        return llm_res['status']
                    if llm_res['state'] == 'degraded':
                        self.data.setdefault('warnings', []).append('AI误判复诊降级跳过：' + llm_res['outcome'].reason)
                        self.data['review_completed'] = review['request_id']
                        for key in ('request_file','response_file','handoff_kind'):
                            self.data.pop(key, None)
                        answer = None
                    else:
                        answer = llm_res['outcome'].data
                elif not answer:
                    pending = self.handoff('misjudgment_review', review)
                    answer = self.response()
                    if not answer:
                        return pending
                if answer is not None:
                    items = misjudgment_review.validate(answer, review)
                    words = [i['word'] for i in items if i['verdict'] == 'unnecessary']
                    if words:
                        try:
                            misjudgment_review.annotate(run['profile_path'], words, run['profile_hash'])
                        except (OSError, ValueError) as exc:
                            self.data.setdefault('warnings', []).append('误判复诊建议未写入岗位文档：' + str(exc))
                    self.db.execute('INSERT INTO run_audit(run_id,at,event,detail) VALUES (?,?,?,?)',
                        (self.run, ledger.iso(ledger.now()), 'misjudgment_review', json.dumps(dict(request_id=review['request_id'], candidate_hash=self.data['visit_hash'], reviews=items), ensure_ascii=False)))
                    self.data['review_completed'] = review['request_id']
                    for key in ('request_file','response_file','handoff_kind'):
                        self.data.pop(key, None)
            summarize = not rules.get('current_rules') or (result['eligible'] and not overall)
            if rules.get('ai_pros_cons') and summarize and self.data.get('handoff_kind')!='assessment':
                summary_req = dict(facts=facts,scoring=payload,instruction='根据已读资料分别总结优点、缺点；不复述命中词，不编造，缺失信息注明待核实。只返回pros和cons。')
                if getattr(self,'llm_client',None) is not None:
                    llm_res = self._run_llm_handoff('summary', summary_req)
                    if llm_res['state'] == 'circuit_open':
                        return llm_res['status']
                    outcome = llm_res['outcome']
                    if llm_res['state'] == 'degraded':
                        self.data.setdefault('warnings', []).append('AI优缺点摘要降级：' + outcome.reason)
                    payload = dict(payload, pros=outcome.data['pros'].strip(), cons=outcome.data['cons'].strip())
                    for key in ('request_file','response_file','handoff_kind'):self.data.pop(key,None)
                else:
                    self.data['assessed_payload']=payload
                    self.phase='summarize'
                    return self.handoff('summary',summary_req)
            if rules.get('current_rules') and not overall and not result['eligible']:
                payload.update(pros='未生成AI优缺点',cons=result['summary'])
            self.record_payload(payload)
            self.data.pop('request_file',None);self.data.pop('response_file',None)
            self.data.pop('handoff_kind',None)
            self.phase='send' if self.data['decision']=='greet' else 'favorite';return None
        if phase=='summarize':
            answer=self.response()
            if not answer:return self.status('needs_summary')
            if not all(isinstance(answer.get(k),str) and answer[k].strip() for k in ('pros','cons')):
                raise ValueError('summary_requires_evidence_based_pros_and_cons')
            payload=dict(self.data['assessed_payload'],pros=answer['pros'].strip(),cons=answer['cons'].strip())
            self.record_payload(payload)
            self.data.pop('assessed_payload',None)
            for key in ('request_file','response_file','handoff_kind'):self.data.pop(key,None)
            self.phase='send' if self.data['decision']=='greet' else 'favorite';return None
        if phase=='send':
            if combined and mode!='card':
                self.data['receipt_document']=self.adapter.receipt_document()
            reservation=call(ledger.reserve,self.db,run=self.run,candidate_id=cid)
            if reservation['state']=='rate_limited':
                self.data.setdefault('rate_wait_started',short_view_wait.active_clock(self.db,self.run))
                self.data['rate_limit']=reservation
                return self.status('rate_limited')
            if self.data.get('rate_wait_started') is not None:
                self.data['excluded_wait_seconds']=self.data.get('excluded_wait_seconds',0)+max(0,short_view_wait.active_clock(self.db,self.run)-self.data.pop('rate_wait_started'))
            self.data.pop('rate_limit',None)
            if reservation['state']=='already_sent':self.phase='favorite';return None
            self.data['token']=reservation['token'];self.data['attempts']+=1
            # Persist before dispatch: a restarted worker verifies, it does not blindly resend.
            self.phase='verify';self.save()
            try:
                result=(self.adapter.send(candidate,mode,check_control=True,
                                          receipt_document=self.data.get('receipt_document')) if combined
                        else self.adapter.send(candidate,mode))
            except (OSError,RuntimeError,ValueError) as exc:result=dict(state='unknown',error=str(exc))
            except subprocess.TimeoutExpired as exc:
                if not combined:
                    raise
                result=dict(state='unknown',error=str(exc))
            if combined and result.get('reason')=='control_changed_before_greeting':
                call(ledger.resolve,self.db,token=self.data['token'],result='not-sent')
                self.phase='send';self.data['attempts']-=1
                return self.status(ledger.control_state(self.db,self.run))
            if result.get('state')=='rate_limited':
                self.data.setdefault('rate_wait_started',short_view_wait.active_clock(self.db,self.run))
                self.phase='send';self.data['rate_limit']=result;self.data['attempts']-=1
                return self.status('rate_limited')
            call(ledger.resolve,self.db,token=self.data['token'],result=result.get('state','unknown'))
            self.data['send_result']=result
            return None
        if phase=='verify':
            result=self.data.get('send_result')
            if not result or result.get('state')=='unknown':
                result=(self.adapter.verify(candidate,mode,current_only=True,
                                             receipt_document=self.data.get('receipt_document'))
                        if combined else self.adapter.verify(candidate,mode))
                actual=result.get('state','unknown')
                call(ledger.resolve,self.db,token=self.data['token'],result=actual if actual in ('sent','not-sent') else 'unknown')
            if result and result.get('may_retry') and self.data['attempts']<2:
                self.phase='send';self.data.pop('send_result',None);return None
            call(candidate_log.sync,self.db,run=self.run,candidate_id=cid,output_root=self.root)
            first=self.db.execute('SELECT status FROM candidates WHERE candidate_hash=?',(self.data['visit_hash'],)).fetchone()
            self.data['sent']=bool(first and first['status']=='sent')
            if self.data['sent'] and recruiting_rules.run_greeting_mode(run)=='triple':self.phase='followups'
            else:self.phase='favorite'
            return None
        if phase=='followups':
            answer=self.response()
            if not answer and self.llm_client is not None:
                followup_req = dict(first_sent=True,mode='triple',candidate=candidate,facts=self.data.get('facts',{}))
                llm_res = self._run_llm_handoff('followups', followup_req)
                if llm_res['state'] == 'circuit_open':
                    return llm_res['status']
                if llm_res['state'] == 'degraded':
                    self.data.setdefault('warnings', []).append('三句跟进话术降级跳过：' + llm_res['outcome'].reason)
                answer = llm_res['outcome'].data
            elif not answer:
                return self.handoff('followups',dict(first_sent=True,mode='triple'))
            self.data['followups']=answer
            for key in ('request_file','response_file','handoff_kind'):self.data.pop(key,None)
            self.phase='favorite';return None
        if phase=='favorite':
            if ui_features.favorite_eligible(self.db,self.run,self.data['visit_hash']):
                try:self.data['favorite']=self.adapter.favorite(candidate,mode)
                except (OSError,RuntimeError,ValueError) as exc:self.data.setdefault('warnings',[]).append('收藏待补：'+str(exc))
            self.phase='finish';return None
        if phase=='finish':
            row=self.db.execute('SELECT decision FROM assessments WHERE run_id=? AND candidate_hash=?',(self.run,self.data['visit_hash'])).fetchone()
            has_record=self.db.execute('SELECT 1 FROM candidates WHERE candidate_hash=?',(self.data['visit_hash'],)).fetchone()
            if row and row['decision']!='greet' and not has_record:
                call(ledger.note,self.db,run=self.run,candidate_id=cid,result='review' if row['decision']=='review' else 'skipped')
                call(candidate_log.sync,self.db,run=self.run,candidate_id=cid,output_root=self.root)
            stamp=ledger.iso(ledger.now())
            call(candidate_log.finalize_timing,self.db,run=self.run,candidate_id=cid,ended_at=stamp,output_root=self.root)
            call(ledger.candidate_finish,self.db,run=self.run,candidate_id=cid,ended_at=stamp)
            self.phase='next';return None
        if phase=='next':
            report_batch.flush_now(self.db)
            import card_layout
            receipt = card_layout.receipt(candidate) if combined or recruiting_rules.run_rules(run).get('page_layout_policy') else candidate.get('card_runtime')
            processed=self.data.get('processed',[])+([receipt] if candidate.get('card_runtime') else [])
            count=self.data.get('visits',0)+1
            reason=run_safety.quantity_reason(self.db,self.run)
            completed=dict(candidate=candidate,sent=self.data.get('sent',False),favorite=self.data.get('favorite'),warnings=self.data.get('warnings',[]))
            if reason and ((modern_timing and timing_policy != 3) or not hr_timing):
                if combined:
                    self.finish_combined_candidate(processed,count,completed,reason)
                    return None
                self.data=dict(processed=processed,visits=count,last_result=completed)
                self.phase='complete';self.data['completion_reason']=reason
                return self.status('complete')
            if worker_v2 and self.data.get('resume_started_active') is not None and not self.data.get('worker_streak_counted'):
                browse=self.data.setdefault('worker_browse',dict(misses=0,seen=[]))
                sent=self.db.execute('SELECT status FROM candidates WHERE candidate_hash=?',(self.data['visit_hash'],)).fetchone()
                browse['misses']=0 if sent and sent['status']=='sent' else browse['misses']+1
                self.data['worker_streak_counted']=True
            if timing_policy == 3:
                import greeting_view_wait
                wait=greeting_view_wait.runner_wait(self,run,recruiting_rules.run_rules(run))
            elif modern_timing:
                import minimum_view_wait
                wait=minimum_view_wait.runner_wait(self,run,recruiting_rules.run_rules(run))
            elif hr_timing:
                import hr_view_wait
                wait=hr_view_wait.runner_wait(self,run)
            else:
                clock_key='resume_started_active' if worker_v2 else 'visit_started_active'
                elapsed=max(0,short_view_wait.active_clock(self.db,self.run)-self.data.get(clock_key,0)-self.data.get('excluded_wait_seconds',0))
                list_only=bool(recruiting_rules.run_rules(run).get('list_prefilter') and self.data.get('facts',{}).get('evaluation_stage')=='list' and self.phase=='next' and self.data.get('decision') in ('skip','review') and not self.data.get('coworker'))
                wait=(dict(state='ready',retry_after_seconds=0,seconds=0) if short_view_wait.coworker_exempt(recruiting_rules.run_rules(run), self.data.get('coworker_result'), self.data.get('decision')) or list_only or (worker_v2 and self.data.get(clock_key) is None)
                      else short_view_wait.plan(self.db,self.run,self.data['visit_hash'],elapsed))
            self.data['short_view_wait']=wait
            if combined:
                if wait['retry_after_seconds']:
                    return self.status('short_view_wait')
                self.finish_combined_candidate(processed,count,completed,reason)
                return None
            if reason and hr_timing:
                if wait['retry_after_seconds']:return self.status('short_view_wait')
                self.data=dict(processed=processed,visits=count,last_result=completed)
                self.phase='complete';self.data['completion_reason']=reason
                return self.status('complete')
            if wait['retry_after_seconds']:
                return self.status('short_view_wait')
            browse=self.data.get('worker_browse',dict(misses=0,seen=[]))
            if recruiting_rules.run_rules(run).get('list_prefilter'):
                self.adapter.close();navigation=dict(returned_to_list=True)
            elif mode=='worker_resume' and browse['misses']>=5:
                self.adapter.close();navigation=dict(returned_to_list=True)
            else:navigation=self.adapter.next(candidate,mode)
            if navigation and navigation.get('returned_to_list'):browse=dict(misses=0,seen=[])
            if mode=='worker_resume' and navigation and navigation.get('next_candidate'):
                key=navigation['next_candidate']['candidate_id']
                if key in browse['seen']:
                    self.adapter.close();navigation=None;browse=dict(misses=0,seen=[])
                else:browse['seen'].append(key)
            self.data=dict(processed=processed,visits=count,last_result=completed,worker_browse=browse,filter_signature=self.data.get('filter_signature'),page_job_notice_done=self.data.get('page_job_notice_done'))
            if navigation and navigation.get('next_candidate'):
                self.data['prefetched']=dict(navigation['next_candidate'],already_open=True)
            self.phase='select';return None
        return self.status()

    def advance(self):
        # A handoff may span invocations; only changes in this slice are exported.
        with report_batch.batch(self.db) as reports:
            while True:
                before=self.phase
                try:
                    result=self.step()
                    if ledger.control_state(self.db,self.run)=='running':
                        self.data.pop('error',None)
                        self.data.pop('foreground_required',None)
                except focus_guard.ResumeScrollDeferred:
                    self.resume_ime_quiet_since=None
                    self.data['resume_ime_pending']=True
                    result=self.status(focus_guard.RESUME_IME_WAIT)
                except capture_control.CaptureInterrupted as exc:
                    self.data['error']=str(exc)
                    self.data['foreground_required']=exc.foreground_required
                    candidate=self.data.get('candidate',{})
                    if candidate.get('candidate_id'):
                        import resume_diagnostics
                        resume_diagnostics.record(self.db,self.run,candidate['candidate_id'],'电子简历采集中断',exc,event='resume_interrupted')
                    if ledger.control_state(self.db,self.run)=='running':
                        call(ledger.control,self.db,run=self.run,action='pause')
                    result=self.status(ledger.control_state(self.db,self.run))
                except subprocess.TimeoutExpired:
                    if (not getattr(self,'combined',None) or self.phase not in ('read','worker_read')
                            or not self.data.get('visit_hash')):
                        raise
                    self.defer_combined_candidate()
                    result=None
                except (OSError,RuntimeError,ValueError) as exc:
                    import page_layout
                    self.data['error']=str(exc)
                    import resume_diagnostics
                    candidate=self.data.get('candidate',{})
                    resume_diagnostics.record(self.db,self.run,candidate.get('candidate_id') or 'run:'+self.run,'流程执行',exc,event='workflow_error')
                    boundary_blocked=False
                    if getattr(self,'combined',None):
                        from workflow_windows import CandidateBoundaryBlocked
                        boundary_blocked=isinstance(exc,CandidateBoundaryBlocked)
                    if isinstance(exc,page_layout.LayoutBlocked) or boundary_blocked:
                        call(ledger.control,self.db,run=self.run,action='pause')
                        result=self.status('paused')
                    else:
                        result=self.status('needs_attention')
                if self.phase!=before:self.data.pop('scheduler_state',None)
                self.save()
                if result or self.phase=='select':break
            self.data['scheduler_state']=result['state'] if result else 'candidate_complete'
            self.save()
            reports['flush']=self.phase in ('select','complete') or ledger.control_state(self.db,self.run)=='stopped'
        if reports['warnings']:
            self.data.setdefault('warnings',[]).extend(reports['warnings']);self.save()
        if reports['exports']:
            self.data['exports']=reports['exports'];self.save()
        return self.status(result['state'] if result else 'candidate_complete')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',type=Path,default=ledger.DEFAULT_DB);p.add_argument('--run',required=True)
    p.add_argument('--output-root',type=Path,default=workspace_paths.desktop_dir());p.add_argument('--hwnd',type=int)
    p.add_argument('--status',action='store_true');p.add_argument('--worker',action='store_true');p.add_argument('--launch',action='store_true')
    p.add_argument('--browser-binding',type=Path,help='BOSS Electron window binding JSON')
    p.add_argument('--no-ocr',action='store_true',help='Disable optional fallback OCR')
    p.add_argument('--use-llm',action='store_true',help='Resolve AI handoffs directly via configured OpenAI-compatible LLMClient')
    args=p.parse_args()
    if args.browser_binding:os.environ['BOSS_BROWSER_BINDING']=str(args.browser_binding.resolve())
    if not args.status and not os.environ.get('BOSS_BROWSER_BINDING'):p.error('boss_window_binding_required; bind BOSS Electron window first')
    if not args.status:
        import display_switch
        with contextlib.closing(ledger.connect(args.db)) as db:
            ledger.run_row(db,args.run)
            display_switch.remember_binding(db,args.run,os.environ['BOSS_BROWSER_BINDING'])
    if args.launch:
        from launch_progress import launch_process
        import sys
        pythonw=Path(sys.executable).with_name('pythonw.exe')
        command=[str(pythonw),'-X','utf8',__file__,'--db',str(args.db),'--run',args.run,'--output-root',str(args.output_root),'--worker']
        if args.hwnd:command+=['--hwnd',str(args.hwnd)]
        if args.no_ocr:command+=['--no-ocr']
        process=launch_process(command);print(json.dumps(dict(state='runner_started',pid=process.pid,run_id=args.run)));return
    with contextlib.closing(ledger.connect(args.db)) as db:
        from workflow_windows import WindowsAdapter
        adapter=WindowsAdapter(db,args.run,args.output_root,args.hwnd,allow_ocr=not args.no_ocr)
        llm=None
        if args.use_llm:
            import config_provider,llm_client
            llm=llm_client.LLMClient.from_config_provider(config_provider.LocalDesktopConfigProvider())
        runner=Runner(db,args.run,adapter,args.output_root,llm_client=llm)
        if args.status:print(json.dumps(runner.status(),ensure_ascii=False));return
        # One scheduler owns this run. No lock is acquired for individual UI actions.
        with run_safety.action_lock(db):
            table='workflow_owner'
            db.execute('CREATE TABLE IF NOT EXISTS workflow_owner(run_id TEXT PRIMARY KEY,pid INTEGER,birth REAL)')
            owner=db.execute('SELECT * FROM workflow_owner WHERE run_id=?',(args.run,)).fetchone()
            if owner:
                try:alive=abs(run_safety.process_birth(owner['pid'])-owner['birth'])<.0001
                except (OSError,ProcessLookupError):alive=False
                if alive:raise ValueError('runner_already_running')
            db.execute('INSERT OR REPLACE INTO workflow_owner VALUES (?,?,?)',(args.run,os.getpid(),run_safety.process_birth(os.getpid())))
        try:
            from combined_run import CombinedRun
            runner.combined=CombinedRun.create(db,args.run,adapter)
            if runner.combined and not args.worker:
                raise ValueError('combined_requires_background_worker')
            try:
                applied=foreground_lock.apply(db,args.run)
                db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',
                           ('foreground_lock/state/'+args.run,
                            json.dumps(dict(apply=applied),ensure_ascii=False)))
                db.commit()
            except Exception as exc:
                db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',
                           ('foreground_lock/state/'+args.run,
                            json.dumps(dict(state='failed',error=str(exc)),ensure_ascii=False)))
                db.commit()
            if runner.combined:
                runner.combined.start()
            page_retries=0
            while True:
                result=runner.advance()
                if result['state']=='complete' and not runner.combined:
                    run_safety.request_stop(db,args.run,runner.data.get('completion_reason','quantity_complete'))
                    import stop_controller
                    stop_controller.finalize(db,args.run,args.output_root,interrupt=False)
                    result.update(stop_controller.report_status(db,args.run))
                if not args.worker:print(json.dumps(result,ensure_ascii=False));break
                if result['state'] in ('complete','stopped','needs_attention'):break
                if result['state']=='needs_page':
                    page_retries+=1
                    if page_retries>3 and not runner.combined:break
                    time.sleep(1);continue
                page_retries=0
                time.sleep(1 if result['state']=='rate_limited' else .5 if result['state']!='candidate_complete' else 0)
        finally:
            try:
                combined_closed=True
                if runner.combined:
                    combined_closed=runner.combined.close()
                if runner.combined:
                    finalize_combined_stop(db,args.run,args.output_root,combined_closed)
            finally:
                db.execute('DELETE FROM workflow_owner WHERE run_id=? AND pid=?',(args.run,os.getpid()))


if __name__=='__main__':
    try:main()
    except Exception:
        import error_alert
        error_alert.play()
        raise
