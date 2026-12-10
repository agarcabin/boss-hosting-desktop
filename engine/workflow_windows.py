"""Windows UIA adapter for the continuous scheduler; no CUA/DOM or model API."""
from pathlib import Path
import hashlib,json,os,subprocess,time,uuid
import ledger,powershell_host,safe_action,ui_features,capture_resume,card_observation,fast_assessment,recruiting_rules,focus_trace
from windows_process import hidden_options
from workflow_paths import workflow_dir
import focus_guard


def uia_backend():
    return os.environ.get('BOSS_UIA_BACKEND','uia3').strip().lower()


def uia3_runtime():
    return Path(__file__).resolve().parent.parent/'runtime'/'win-x64'/'python'/'python.exe'


def resume_full_text(data, ocr_text=''):
    """Keep all candidate sections, even when the main body is empty."""
    parts=[ocr_text]+[data.get(key,'') for key in (
        'keyword_text','resume_text','overview_text','expectation_text',
        'advantage_text','experience_text','education_text','project_text')]
    return '\n'.join(dict.fromkeys(part.strip() for part in parts if isinstance(part,str) and part.strip()))


class CandidateBoundaryBlocked(RuntimeError):
    """The UI has not reached a verified handoff point."""


class WindowsAdapter:
    def __init__(self,db,run,root,hwnd=None,allow_ocr=True):
        self.db,self.run,self.root,self.hwnd=db,run,Path(root),hwnd
        self.processed=[]
        self.allow_ocr=allow_ocr;self.observations={};self.detail_open=False
        self.folder=workflow_dir(run)

    def operation_timeout(self,default):
        deadline=getattr(self,'operation_deadline',None)
        if deadline is None:return default
        remaining=deadline-time.monotonic()
        if remaining<=0:raise subprocess.TimeoutExpired('coworker_check',10)
        return min(default,remaining)

    def operation_sleep(self,seconds):
        if self.operation_timeout(seconds)<seconds:
            raise subprocess.TimeoutExpired('coworker_check',10)
        time.sleep(seconds)

    def ps(self,name,*args):
        command=powershell_host.command(Path(__file__).with_name(name),*args)
        done=subprocess.run(command,capture_output=True,text=True,encoding='utf-8-sig',errors='replace',timeout=self.operation_timeout(15),**hidden_options())
        if done.returncode and name=='workflow-uia.ps1' and 'boss_document_unavailable' in done.stderr:
            self.operation_sleep(.2)
            done=subprocess.run(command,capture_output=True,text=True,encoding='utf-8-sig',errors='replace',timeout=self.operation_timeout(15),**hidden_options())
        if done.returncode:
            focus_guard.raise_if_resume_scroll_deferred(done.stderr)
            raise RuntimeError(done.stderr[-1800:])
        return json.loads(done.stdout)

    def uia3(self,*args,timeout=20):
        command=[str(uia3_runtime()),str(Path(__file__).with_name('uia3_engine.py')),*[str(value) for value in args]]
        done=subprocess.run(command,capture_output=True,text=True,encoding='utf-8',errors='replace',
                            timeout=self.operation_timeout(timeout),**hidden_options())
        if done.returncode:
            focus_guard.raise_if_resume_scroll_deferred(done.stderr)
            raise RuntimeError(done.stderr[-1800:])
        return json.loads(done.stdout)

    def query(self,action,candidate=None,processed=None):
        with focus_trace.select_step("query", action=action):
            return self._query(action,candidate,processed)

    def _query(self,action,candidate=None,processed=None):
        if action not in ('HandoffState', 'GreetingReceipt') and not getattr(self, 'recommendation_ready', False):
            self._open_recommendations()
        if uia_backend()!='uia2':
            args=['query','--action',action]
            if self.hwnd:args+=['--hwnd',str(self.hwnd)]
            if candidate:args+=['--card-runtime',candidate['card_runtime']]
            if processed is not None:
                path=self.folder/'cursor.json';path.write_text(json.dumps(processed),encoding='utf-8')
                args+=['--skip-file',str(path)]
            try:
                return self.uia3(*args)
            except RuntimeError as exc:
                if action=='Select' and 'boss_document_unavailable' in str(exc):
                    self.operation_sleep(.2)
                    return self.uia3(*args)
                raise
        args=['-Action',action]
        if self.hwnd:args+=['-WindowHandle',str(self.hwnd)]
        if candidate:args+=['-CardRuntime',candidate['card_runtime']]
        if processed is not None:
            path=self.folder/'cursor.json';path.write_text(json.dumps(processed),encoding='utf-8')
            args+=['-SkipFile',str(path)]
        return self.ps('workflow-uia.ps1',*args)

    def _open_recommendations(self):
        if uia_backend() != 'uia2':
            with focus_trace.select_step('ensure_recommendation'):
                ready = self.uia3('ensure-recommendation')
        else:
            ready = self.ps('ensure-recommendation.ps1')
        if ready.get('state') != 'ready':
            raise CandidateBoundaryBlocked('无法核验推荐牛人页面')
        self.recommendation_ready = True

    def restore_recommendations(self):
        """Use the bound BOSS document and recheck the previous recommendation context."""
        self.recommendation_ready = False
        try:
            self._open_recommendations()
        except RuntimeError as exc:
            if 'codex_iab_document_lost_rebind_required' not in str(exc) or not self._rebind_boss():
                raise
            self._open_recommendations()
        self.close_for_handoff()
        job = self.db.execute('SELECT value FROM settings WHERE key=?',
                              ('boss_page_job/'+self.run,)).fetchone()
        if job:
            previous = json.loads(job[0]).get('display_name')
            if previous and self.query('PageJob').get('display_name') != previous:
                raise CandidateBoundaryBlocked('回到推荐页后岗位选择已变化，请核对岗位')
        saved = self.db.execute('SELECT payload FROM workflow_state WHERE run_id=?',
                                (self.run,)).fetchone()
        signature = json.loads(saved[0]).get('filter_signature') if saved else None
        old_filter = json.loads(signature) if signature else {}
        if old_filter.get('state') == 'read':
            current = self.query('FilterState')
            if current != old_filter:
                raise CandidateBoundaryBlocked('回到推荐页后筛选条件读数已变化，请核对筛选条件')
        return {'state': 'ready'}

    def invoke(self,target,action='Invoke',key=None):
        with focus_trace.select_step("invoke", action=action, target_class=target.get("class_name")):
            return self._invoke(target,action,key)

    def _invoke(self,target,action='Invoke',key=None):
        path=self.folder/('target-'+uuid.uuid4().hex+'.json');path.write_text(json.dumps(target,ensure_ascii=False),encoding='utf-8')
        try:
            if uia_backend()!='uia2':
                command=[str(uia3_runtime()),str(Path(__file__).with_name('uia3_engine.py')),'act','--target',str(path),'--action',action]
                if key:command+=['--key',key]
            else:
                command=powershell_host.command(Path(__file__).with_name('guarded-uia-action.ps1'),'-Target',path,'-Action',action)
                if key:command+=['-Key',key]
            try:
                if getattr(self,'operation_deadline',None) is not None:
                    result=safe_action.dispatch(self.db,self.run,None,command,timeout=self.operation_timeout(8))
                else:
                    result=safe_action.dispatch(self.db,self.run,None,command)
            except RuntimeError as exc:
                stale=('target_outside_bound_codex_iab','codex_iab_document_lost_rebind_required',
                       'stale_boss_browser_target_rebind_required','codex_iab_chat_changed','codex_iab_window_changed')
                if not any(key in str(exc) for key in stale) or not self._rebind_boss():
                    raise
                if getattr(self,'operation_deadline',None) is not None:
                    result=safe_action.dispatch(self.db,self.run,None,command,timeout=self.operation_timeout(8))
                else:
                    result=safe_action.dispatch(self.db,self.run,None,command)
            receipt={}
            if isinstance(result,dict):
                try:receipt=json.loads(result.get('output') or '{}')
                except (TypeError,ValueError):receipt={}
            if receipt.get('transport')=='msaa':
                self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",('msaa_notice/'+self.run,
                    json.dumps(dict(at=ledger.iso(ledger.now()),msaa_error=receipt.get('msaa_error')),ensure_ascii=False)))
                self.db.commit()
            return result
        finally:path.unlink(missing_ok=True)

    def _rebind_boss(self):
        """Re-bind the same chat/window after Chromium recreates its document."""
        path=os.environ.get('BOSS_BROWSER_BINDING')
        if not path or not Path(path).exists():
            return False
        try:
            binding=json.loads(Path(path).read_text(encoding='utf-8-sig'))
            if uia_backend()!='uia2':
                command=[str(uia3_runtime()),str(Path(__file__).with_name('uia3_engine.py')),'bind',
                         '--hwnd',str(binding['hwnd']),'--chat-title',binding['chat_title'],'--output-file',path]
            else:
                command=powershell_host.command(Path(__file__).with_name('bind-boss-browser.ps1'),
                    '-WindowHandle',str(binding['hwnd']),'-ChatTitle',binding['chat_title'],'-OutputFile',path)
            done=subprocess.run(command,capture_output=True,text=True,encoding='utf-8-sig',
                                errors='replace',timeout=20,**hidden_options())
            if done.returncode:
                return False
            data=json.loads(Path(path).read_text(encoding='utf-8-sig'))
            data['binding_id']=binding.get('binding_id') or data.get('binding_id')
            Path(path).write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
            return True
        except (OSError,ValueError,KeyError,subprocess.SubprocessError):
            return False

    def dismiss_related(self):
        for attempt in range(2):
            popup=self.query('RelatedClose')
            if popup.get('state')!='found':return
            with focus_trace.select_step('close_related_popup'):
                self.invoke(popup['match']['target'])
            time.sleep(.2)
        if self.query('RelatedClose').get('state')=='found':
            raise ValueError('related_recommendations_popup_not_closed')

    @focus_trace.traced("select")
    def select(self,processed,*,stable=False):
        focus_trace.checkpoint("select_start")
        rules=recruiting_rules.run_rules(ledger.run_row(self.db,self.run))
        if rules.get('release_policy') == 1410 and self.allow_ocr and not getattr(self,'runtime_checked',False):
            import sys
            checked=subprocess.run([sys.executable,'-I','-c','import cv2,numpy,rapidocr,onnxruntime'],
                capture_output=True,timeout=20,**hidden_options())
            if checked.returncode:
                raise RuntimeError('ocr_runtime_not_ready: '+checked.stderr.decode('utf-8',errors='replace')[-800:])
            self.runtime_checked=True
        self.dismiss_related()
        focus_trace.checkpoint("dismiss_related_done")
        if rules.get('page_layout_policy'):
            import page_layout
            focus_trace.checkpoint("page_layout_start")
            page_layout.prepare(self)
            focus_trace.checkpoint("page_layout_done")
        self.processed=processed
        self.recommendation_exhausted=False
        if not getattr(self,'page_job_recorded',False):
            observed=self.query('PageJob')
            _,_,fields=ledger.profile_check(Path(ledger.run_row(self.db,self.run)['profile_path']))
            display=observed.get('display_name')
            observed['name_mismatch']=bool(display and not all(fields[k] in display for k in ('company','position')))
            target=f"{fields['company']} {fields['position']}"
            observed['warning']=(
                f"🔴注意：BOSS右上角显示“{display}”，与本轮目标“{target}”不一致。"
                if observed['name_mismatch'] else None
            )
            self.db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',('boss_page_job/'+self.run,json.dumps(observed,ensure_ascii=False)))
            self.page_job_recorded=True
        end_seen=False
        for attempt in range(12):
            focus_trace.checkpoint("select_query_start",attempt=attempt)
            result=self.query('Select',processed=processed)
            focus_trace.checkpoint("select_query_done",attempt=attempt,state=result.get('state'))
            if result['state']=='candidate':
                import card_layout
                candidates=[card for card in result.get('candidates',[result['candidate']]) if not card_layout.promo(card)]
                if stable or rules.get('page_layout_policy'):
                    visible=[card for card in candidates if card.get('fully_visible',True)]
                    candidate=card_layout.choose(visible or candidates,processed)
                    if candidate and not candidate.get('fully_visible',True):
                        focus_trace.checkpoint("reveal_candidate_start")
                        self.invoke(candidate['card_target'],'Reveal')
                        focus_trace.checkpoint("reveal_candidate_done")
                        time.sleep(.5)
                        continue
                    if candidate:
                        self.hwnd=candidate['hwnd']
                        focus_trace.checkpoint("candidate_chosen",candidate=candidate.get('candidate_name'))
                        return candidate
                else:
                    candidate=candidates[0] if candidates else None
                    if candidate:
                        self.hwnd=candidate['hwnd']
                        focus_trace.checkpoint("candidate_chosen",candidate=candidate.get('candidate_name'))
                        return candidate
            if result.get('scroll_target'):
                end_seen=False
                focus_trace.checkpoint("scroll_list_start")
                self.invoke(result['scroll_target'],'ScrollIntoView')
                focus_trace.checkpoint("scroll_list_done")
                time.sleep(.5)
            elif result.get('reveal_target'):
                end_seen=False
                focus_trace.checkpoint("reveal_list_start")
                self.invoke(result['reveal_target'],'Reveal')
                focus_trace.checkpoint("reveal_list_done")
                time.sleep(.5)
            elif stable and result.get('end_of_list'):
                if end_seen:
                    self.recommendation_exhausted=True
                    return None
                end_seen=True
                time.sleep(.5)
            elif attempt<2:
                end_seen=False
                time.sleep(.5)
            else:return None
        return None

    def filter_state(self):
        return self.query('FilterState')

    @focus_trace.traced("open")
    def open(self,candidate,mode):
        focus_trace.checkpoint("open_start")
        self.hwnd=candidate.get('hwnd',self.hwnd)
        if mode in ('resume','worker_resume'):
            self.dismiss_related()
            for opening in range(2):
                if opening:
                    fresh=self.query('CardOpen',candidate)
                    if fresh.get('state')!='found':break
                    candidate=dict(candidate,open_target=fresh['match']['target'],already_open=False)
                if not candidate.get('already_open'):
                    if not candidate.get('open_target'):raise ValueError('resume_open_control_not_available')
                    focus_trace.checkpoint("resume_open_click_start")
                    self.invoke(candidate['open_target'])
                    focus_trace.checkpoint("resume_open_click_done")
                self.detail_open=True
                for attempt in range(5):
                    if self.query('ResumePresence').get('document_target'):
                        focus_trace.checkpoint("resume_open_confirmed")
                        return
                    time.sleep(.2)
            raise ValueError('resume_not_opened')

    def colleague(self,candidate,mode):
        previous=getattr(self,'operation_deadline',None)
        started=time.monotonic()
        self.operation_deadline=started+5
        try:
            result=self._colleague(candidate,mode)
            if time.monotonic()>=self.operation_deadline:
                raise subprocess.TimeoutExpired('coworker_check',5)
            return dict(result,elapsed_seconds=round(time.monotonic()-started,3))
        except subprocess.TimeoutExpired:
            return dict(state='unavailable',lookup_completed=False,
                evidence='coworker_timeout_5s',timeout_seconds=5,
                elapsed_seconds=round(time.monotonic()-started,3))
        except (OSError,RuntimeError,ValueError):
            elapsed=time.monotonic()-started
            if elapsed>=5:
                return dict(state='unavailable',lookup_completed=False,
                    evidence='coworker_timeout_5s',timeout_seconds=5,
                    elapsed_seconds=round(elapsed,3))
            raise
        finally:
            self.operation_deadline=previous

    def _colleague(self,candidate,mode):
        if mode=='card':
            folder=self.folder/('card-'+uuid.uuid4().hex)
            if uia_backend()!='uia2':
                args=['capture-card','--hwnd',str(self.hwnd),'--candidate-name',candidate['candidate_name'],
                      '--card-runtime',candidate['card_runtime'],'--output-directory',str(folder)]
                try:observation=self.uia3(*args)
                except RuntimeError as exc:
                    if not any(word in str(exc) for word in ('capture_window_not_visible','capture_region_occluded','card_occluded_or_target_mismatch')):raise
                    observation=self.uia3(*args,'--no-image')
            else:
                args=['-WindowHandle',str(self.hwnd),'-CandidateName',candidate['candidate_name'],'-CardRuntime',candidate['card_runtime'],'-OutputDirectory',str(folder)]
                try:observation=self.ps('capture-card.ps1',*args)
                except RuntimeError as exc:
                    if not any(word in str(exc) for word in ('boss_window_not_foreground','card_occluded_or_target_mismatch')):raise
                    observation=self.ps('capture-card.ps1',*args,'-NoImage')
            self.observations[candidate['candidate_id']]=(observation,folder/'card.uia.json',folder/'card.png')
            return dict(observation['card']['coworker_contact'],image=str(folder/'card.png'),uia_json=str(folder/'card.uia.json'),image_saved=observation.get('image_saved',False))
        observation=dict(state='unavailable',evidence='coworker_tab_not_confirmed')
        for attempt in range(2):
            tab=self.query('CoworkerTab')
            if tab.get('state')!='found':
                observation=dict(state='unavailable',evidence='coworker_header_not_found')
            if tab['state']=='found' and not tab['match']['selected'] and tab['match'].get('target'):
                self.invoke(tab['match']['target']);self.operation_sleep(.25);tab=self.query('CoworkerTab')
            if tab['state']=='found' and tab['match']['selected']:
                if uia_backend()!='uia2':
                    observation=self.uia3('coworker','--hwnd',str(self.hwnd),'--confirmed')
                else:
                    observation=self.ps('read-coworker-progress.ps1','-WindowHandle',str(self.hwnd),'-CoworkerTabConfirmed')
            if observation.get('state') in ('empty','records','first_record'):break
            if attempt == 0:self.operation_sleep(.3)
        return observation

    def complete_visual(self,candidate,answer):
        observation,path,image=self.observations.get(candidate['candidate_id'],(None,None,None))
        if observation is None:
            # Worker may have restarted while waiting for the local visual response.
            self.colleague(candidate,'card');observation,path,image=self.observations[candidate['candidate_id']]
        if answer['state']=='unknown':
            verified=dict(observation)
            verified['card']=dict(observation['card'],coworker_contact=dict(state='unknown',lookup_completed=False,evidence=answer['evidence']))
        else:verified=card_observation.complete(observation,answer['state'],answer['evidence'],image)
        path.write_text(json.dumps(verified,ensure_ascii=False,indent=2),encoding='utf-8')
        self.observations[candidate['candidate_id']]=(verified,path,image)
        return verified['card']['coworker_contact']

    def skip_evidence(self,candidate,mode):
        if mode!='card':return {}
        observation,path,image=self.observations[candidate['candidate_id']]
        return dict(card=observation['card'],card_evidence=dict(image=str(image),uia_json=str(path)))

    def platform_contact_state(self,candidate,mode):
        found=self.query('Greeting',candidate if mode=='card' else None)
        label=(found.get('match') or {}).get('label')
        return dict(already_contacted=found.get('state')=='found' and label in ('继续沟通','继续打招呼'),label=label)

    @focus_trace.traced("read")
    def read(self,candidate,mode):
        if mode=='card':
            observation,path,image=self.observations[candidate['candidate_id']]
            return dict(card=observation['card'],card_evidence=dict(image=str(image),uia_json=str(path)))
        self.dismiss_related()
        rules=recruiting_rules.run_rules(ledger.run_row(self.db,self.run))
        data=None;warning=None
        for attempt in range(2):
            try:
                data=self.query('ResumeFull' if rules.get('list_prefilter') or mode=='worker_resume' or recruiting_rules.is_domain(rules) else 'Resume');break
            except focus_guard.ResumeScrollDeferred:
                raise
            except (RuntimeError,subprocess.TimeoutExpired) as exc:
                # Origin/binding failures require rebind, never classify as a bad resume.
                if any(code in str(exc) for code in ('codex_iab','external_browser','target_outside','boss_document_unavailable')):raise
                if not isinstance(exc,subprocess.TimeoutExpired) and not any(code in str(exc) for code in ('resume_scroll_scope_ambiguous','resume_scroll','ElementNotAvailable','element is not available','Scroll','SetScrollPercent')):raise
                warning=str(exc)
                if attempt==0:time.sleep(.2)
        if data is None:
            presence=self.query('ResumePresence') # Do not hide a lost binding.
            if rules.get('list_prefilter') and self.allow_ocr and presence.get('document_target'):
                data=dict(keyword_text='',resume_text='',overview_text='',read_complete=False)
            else:
                return dict(keyword_text='',read_complete=False,read_warning=warning or '正文采集失败')
        text=resume_full_text(data)
        result=dict(keyword_text=text,read_source=data.get('source','directed_resume_uia'),read_complete=data.get('read_complete',False))
        if warning:result['uia_read_warning']=warning
        if not rules.get('list_prefilter') and not recruiting_rules.is_domain(rules) and fast_assessment.evaluate(rules,result,recruiting_rules.positive_hits):
            result['resume_save_note']='关键词直接通道使用UIA正文，未执行可选长图/OCR采集，因此没有简历图片文件。'
            return result
        result['resume_save_note']=('本轮关闭了可选OCR（--no-ocr），未采集简历长图。' if not self.allow_ocr else
                                    '已通过UIA读取正文，本次未执行可选长图/OCR采集。')
        # New list-prefilter runs read the resume body through scrolling capture/OCR.
        if (rules.get('list_prefilter') or not result['read_complete']) and self.allow_ocr:
            if rules.get('current_rules'):
                import candidate_checks
                candidate_checks.require_resume(self.db,self.run,candidate['candidate_id'])
            if rules.get('list_prefilter'):
                result['read_complete']=False
            folder=self.folder/('resume-'+uuid.uuid4().hex)
            try:
                try:
                    captured=capture_resume.capture(self.db,self.run,candidate['candidate_id'],self.hwnd,folder)
                except (OSError,ValueError,subprocess.SubprocessError) as first:
                    if not rules.get('release_policy') or 'c_resume_document_missing' not in str(first) and 'c_resume_document_missing' not in str(getattr(first,'stderr','')):
                        raise
                    # Recovery is allowed only while the original list card is
                    # still uniquely exposed. Never open a next-person arrow.
                    same=self.query('CardOpen',candidate)
                    if same.get('state')!='found':raise
                    self.close()
                    retry=dict(candidate,open_target=same['match']['target'],already_open=False)
                    self.open(retry,mode)
                    folder=self.folder/('resume-retry-'+uuid.uuid4().hex)
                    captured=capture_resume.capture(self.db,self.run,candidate['candidate_id'],self.hwnd,folder)
                result['resume_evidence']=captured['resume_evidence']
                result.pop('resume_save_note',None)
                ocr_text=Path(captured['resume_evidence']['ocr_text']).read_text(encoding='utf-8-sig')
                result['keyword_text']=resume_full_text(data,ocr_text)
                result['read_source']='local_ocr_and_full_resume_uia'
                result['read_complete']=True
            except (OSError,ValueError,subprocess.SubprocessError) as exc:
                import resume_diagnostics
                result['read_warning']=str(exc)
                result['resume_save_error']=resume_diagnostics.reason(exc)
                result.pop('resume_save_note',None)
        result['readable']=bool(result.get('keyword_text','').strip())
        if rules.get('review_policy_version', 0) >= 151 and rules['hr_job_config'].get('preferred_locations') and rules['hr_job_config'].get('preferred_location_filter_enabled', True) is not False:
            try:
                observation = self.query('PreferredLocation')
            except (RuntimeError, subprocess.TimeoutExpired) as exc:
                observation = dict(state='unknown', reason=str(exc))
            evidence_path = self.folder/('preferred-location-'+uuid.uuid4().hex+'.json')
            evidence_path.write_text(json.dumps(observation, ensure_ascii=False), encoding='utf-8')
            result['preferred_location_observation'] = dict(observation, evidence_file=str(evidence_path), evidence_sha256=hashlib.sha256(evidence_path.read_bytes()).hexdigest())
        # Full raw evidence remains local; requests contain facts once per visit.
        return result

    @focus_trace.traced("send")
    def send(self,candidate,mode,*,check_control=False,receipt_document=None):
        focus_trace.checkpoint("send_start")
        found=self.query('Greeting',candidate if mode=='card' else None)
        focus_trace.checkpoint("send_greeting_query_done",state=found.get('state'))
        if found['state']!='found':return dict(state='not-sent',reason='greeting_control_unavailable')
        if found['match']['label']!='打招呼':return dict(state='not-sent',reason='platform_already_contacted')
        if check_control:
            if mode!='card' and self.receipt_document()!=receipt_document:
                return dict(state='not-sent',reason='resume_changed_before_greeting')
            if ledger.control_state(self.db,self.run)!='running':
                return dict(state='not-sent',reason='control_changed_before_greeting')
        focus_trace.checkpoint("send_click_start")
        self.invoke(found['match']['target'])
        focus_trace.checkpoint("send_click_done")
        for attempt in range(3):
            focus_trace.checkpoint("send_verify_start",attempt=attempt)
            result=(self.verify(candidate,mode,current_only=True,receipt_document=receipt_document)
                    if check_control else self.verify(candidate,mode))
            focus_trace.checkpoint("send_verify_done",attempt=attempt,state=result.get('state'))
            if result['state']=='sent':return result
            time.sleep(.2)
        return dict(state='unknown')

    def receipt_document(self):
        state=self.query('HandoffState')
        if state.get('state') != 'recommendation' or state.get('resume_count') != 1:
            raise CandidateBoundaryBlocked('无法核验当前电子简历的发送回执范围')
        document=state.get('resume_document') or {}
        fields=('browser_binding_id','runtime_id','document_url')
        if not all(document.get(key) for key in fields):
            raise CandidateBoundaryBlocked('电子简历的回执范围信息不完整')
        return {key:document[key] for key in fields}

    def verify(self,candidate,mode,*,current_only=False,receipt_document=None):
        if current_only:
            if mode=='card':
                if not candidate.get('card_runtime') or self.query('HandoffState').get('state') != 'recommendation':
                    return dict(state='unknown')
            elif not receipt_document or self.receipt_document() != receipt_document:
                return dict(state='unknown')
        found=self.query('GreetingReceipt' if current_only else 'Greeting',candidate if mode=='card' else None)
        if found['state']=='found':
            if found['match']['label'] in ('继续沟通','继续打招呼'):return dict(state='sent')
            return dict(state='not-sent',may_retry=True)
        return dict(state='unknown')

    @focus_trace.traced("favorite")
    def favorite(self,candidate,mode):
        focus_trace.checkpoint("favorite_start")
        if not ui_features.favorite_eligible(self.db,self.run,ledger.run_candidate_hash(self.db,self.run,candidate['candidate_id'])):
            return dict(state='not_applicable')
        if mode=='card' and not self.detail_open:
            if not candidate.get('open_target'):return dict(state='pending',reason='resume_open_control_unavailable')
            self.invoke(candidate['open_target']);self.detail_open=True
        return ui_features.favorite(self.db,self.run,candidate['candidate_id'],self.hwnd)

    @focus_trace.traced("close")
    def close(self):
        focus_trace.checkpoint("close_start")
        self.detail_open=bool(self.query('ResumePresence').get('document_target'))
        focus_trace.checkpoint("close_presence_done",open=self.detail_open)
        if not self.detail_open:return
        found=self.query('Close')
        focus_trace.checkpoint("close_control_query_done",state=found.get('state'))
        if found['state']=='found':
            focus_trace.checkpoint("close_click_start")
            self.invoke(found['match']['target'])
            focus_trace.checkpoint("close_click_done")
        else:
            document=self.query('ResumePresence').get('document_target')
            if not document:raise ValueError('resume_close_control_unavailable')
            self.invoke(document,'Key','Escape')
        self.detail_open=False
        focus_trace.checkpoint("close_done")

    def close_for_handoff(self):
        """Close only identified recruiting surfaces, then confirm the stable list."""
        closed_resume = False
        closed_related = False
        clear_reads = 0
        for _ in range(8):
            try:
                state = self.query('HandoffState')
                if state.get('state') != 'recommendation':
                    raise CandidateBoundaryBlocked('当前页面不是已绑定的推荐牛人页')
                self.recommendation_ready = True
                resume_count = state['resume_count']
                related = state['related']
                if resume_count > 1 or related.get('count', 0) > 1:
                    raise CandidateBoundaryBlocked('有多个简历或推荐弹层，无法确认关闭目标')
                if resume_count:
                    clear_reads = 0
                    if not closed_resume:
                        target = self.query('Close')
                        if target.get('state') != 'found':
                            raise CandidateBoundaryBlocked('未定位到电子简历的关闭按钮')
                        self.invoke(target['match']['target'])
                        closed_resume = True
                elif state['resume_layer']:
                    clear_reads = 0
                elif related.get('state') == 'found' or state['related_open']:
                    clear_reads = 0
                    if related.get('state') == 'found' and not closed_related:
                        self.invoke(related['match']['target'])
                        closed_related = True
                else:
                    clear_reads += 1
                    if clear_reads == 2:
                        self.detail_open = False
                        return
            except (OSError, subprocess.TimeoutExpired, KeyError) as exc:
                raise CandidateBoundaryBlocked('无法核验简历关闭和推荐列表状态') from exc
            except RuntimeError as exc:
                if isinstance(exc, CandidateBoundaryBlocked):
                    raise
                raise CandidateBoundaryBlocked(str(exc)) from exc
            time.sleep(.2)
        raise CandidateBoundaryBlocked('电子简历或相关推荐弹层未确认关闭')

    def prefilter(self,candidate):
        folder=self.folder/('prefilter-'+uuid.uuid4().hex)
        text=(candidate.get('readable_text') or candidate.get('summary') or '').strip()
        if text:
            folder.mkdir(parents=True,exist_ok=True)
            evidence=folder/'prefilter.uia.json'
            evidence.write_text(json.dumps(candidate,ensure_ascii=False,indent=2),encoding='utf-8')
            return dict(card=dict(readable_text=text),raw_text=text,worker_stage='list',
                        card_evidence=dict(uia_json=str(evidence)))
        if uia_backend()!='uia2':
            result=self.uia3('capture-card','--hwnd',str(self.hwnd),'--candidate-name',candidate['candidate_name'],
                             '--card-runtime',candidate['card_runtime'],'--output-directory',str(folder),'--no-image')
        else:
            result=self.ps('capture-card.ps1','-WindowHandle',str(self.hwnd),'-CandidateName',candidate['candidate_name'],'-CardRuntime',candidate['card_runtime'],'-OutputDirectory',str(folder),'-NoImage')
        return dict(card=result['card'],raw_text=result['card'].get('readable_text',result.get('raw_text','')),worker_stage='list',card_evidence=dict(uia_json=str(folder/'card.uia.json')))

    @focus_trace.traced("next")
    def next(self,candidate,mode):
        focus_trace.checkpoint("next_start",mode=mode)
        if mode=='worker_resume':self.detail_open=bool(self.query('ResumePresence').get('document_target'))
        if mode=='worker_resume' and self.detail_open:
            before=self.query('Resume');arrow=self.query('Next')
            if arrow.get('state')=='found':
                self.invoke(arrow['match']['target'])
                for attempt in range(5):
                    after=self.query('Resume')
                    if after.get('candidate_id') and after.get('candidate_id')!=before.get('candidate_id'):
                        return dict(next_candidate=dict(candidate_id=after['candidate_id'],candidate_name=after.get('candidate_name') or '姓名未暴露',hwnd=self.hwnd,already_open=True))
                    time.sleep(.2)
            focus_trace.checkpoint("next_close_start")
            self.close()
            focus_trace.checkpoint("next_close_done")
            return dict(returned_to_list=True)
        # Prefer the existing next arrow only for the immediate list successor.
        if mode=='resume' and self.detail_open:
            selection=self.query('Select',processed=self.processed+[candidate['card_runtime']])
            ordered=selection.get('ordered_runtime_ids',[])
            index=ordered.index(candidate['card_runtime']) if candidate['card_runtime'] in ordered else -1
            successor=selection.get('candidate')
            immediate=index>=0 and index+1<len(ordered) and successor and ordered[index+1]==successor['card_runtime']
            if immediate:
                before=self.query('ResumePresence');arrow=self.query('Next')
                if arrow['state']=='found' and before.get('view_signature'):
                    self.invoke(arrow['match']['target'])
                    for attempt in range(5):
                        after=self.query('ResumePresence')
                        if after.get('document_target') and after!=before:
                            return dict(next_candidate=successor)
                        time.sleep(.2)
        focus_trace.checkpoint("next_fallback_close_start")
        self.close()
        focus_trace.checkpoint("next_fallback_close_done")
