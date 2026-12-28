"""Name-authenticated cloud knowledge client. Cookies stay in process memory."""
from __future__ import annotations

import hashlib
import http.cookiejar
import json
import logging
import os
from pathlib import Path
import random
import re
import sys
import threading
import time
from performance_log import emit, timed_phase
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from contextlib import nullcontext
from difflib import SequenceMatcher
from credentials import load_bundled_setting, load_key
from segmentation import WECHAT_INTENT_RE, balance_reply_segments, deduplicate_reply_segments, split_reply_text

_ENGINE_ROOT = str(Path(__file__).resolve().parents[3])
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)

_RAG_LOGGER = logging.getLogger('boss_hosting.cloud_reply')
_VALID_RAG_TRACKS = ('job_core', 'supplemental_qa', 'reference_doc')


def _normalize_rag_track_name(raw_value):
    val = str(raw_value or '').strip().lower()
    if not val:
        return ''
    if val in _VALID_RAG_TRACKS:
        return val
    if val in ('core', 'job_jd', 'jd', 'job_profile', 'job_info', 'position_core'):
        return 'job_core'
    if val in ('qa', 'faq', 'supplemental', 'unanswered_qa', 'qa_pair', 'qa_supplement'):
        return 'supplemental_qa'
    if val in ('reference', 'doc', 'document', 'company_doc', 'external_doc', 'ref_doc', 'reference_document'):
        return 'reference_doc'
    return ''


def _is_internal_rag_source(src):
    if not isinstance(src, dict):
        return False
    if src.get('is_internal') is True or src.get('internal') is True:
        return True
    for key in ('visibility', 'channel', 'audience', 'access_level', 'exposure'):
        val = str(src.get(key) or '').strip().lower()
        if val in ('internal', 'private', 'internal_only', 'staff_only'):
            return True
    return False


def _extract_rag_source_tracks(resp, sources):
    tracks = []
    if isinstance(resp, dict):
        for top_key in ('source_tracks', 'hit_tracks', 'tracks'):
            vals = resp.get(top_key)
            if isinstance(vals, list):
                for item in vals:
                    norm = _normalize_rag_track_name(item)
                    if norm and norm not in tracks:
                        tracks.append(norm)
    for src in sources or []:
        if not isinstance(src, dict):
            continue
        for field in ('track', 'source_track', 'track_type', 'source_type', 'doc_type', 'kind', 'layer', 'type'):
            norm = _normalize_rag_track_name(src.get(field))
            if norm:
                if norm not in tracks:
                    tracks.append(norm)
                break
    return tracks


def _resolve_platform_client(cfg, explicit_client=None):
    """Resolve an authenticated Unified Recruiting Platform client when available (never raises)."""
    if explicit_client is not None:
        return explicit_client
    if isinstance(cfg, dict) and cfg.get('platform_client') is not None:
        return cfg['platform_client']
    return None


REPLY_STYLES = ('自然亲切', '简洁直接', '耐心解释')
FALLBACK_REPLY_LIMIT = 120
RETRYABLE_CLOUD_ERRORS = frozenset(('cloud_unavailable', 'cloud_http_429', 'cloud_http_502',
                                    'cloud_http_503', 'cloud_http_504'))
# Pair each invitation with its in-chat wording for the same conversation.
FALLBACK_WITHOUT_INVITE = {
    '这个我帮您问问哈，咱们加个微信吧，问好了我直接微信跟您说': '这个我帮您问问哈，问好了跟您说',
    '我怕跟您说得不准，等我问清楚了微信上跟您说吧': '我怕跟您说得不准，等我问清楚了跟您说吧',
    '这个我去问问具体情况，您加我个微信呗，问好了我跟您说': '这个我去问问具体情况，问好了我跟您说',
    '这个我也得再问一下，要不咱们加个微信？省得您一直在这边等消息': '这个我也得再问一下，有消息了就回您',
    '这个我帮您问一下，方便加个微信吗？顺便把岗位的详细情况发您看看': '这个我帮您问一下，回头跟您说',
    '这个还真得问一下，咱俩加个微信呗，我问好了找您': '这个还真得问一下，我问好了找您',
    '这个我不太确定，怕说错了，要不加个微信，我问好了回您？': '这个我不太确定，怕说错了，我问好了回您',
}
DEFAULT_FALLBACK_REPLIES = tuple(FALLBACK_WITHOUT_INVITE)
# Recognize pre-upgrade settings and archived messages.
LEGACY_FALLBACK_REPLIES = (
    '这块我向经理确认一下，确认后第一时间跟您说',
    '您问的这个细节，我先跟经理核实一下，核实好再回复您',
    '我把您的问题记下了，跟经理确认清楚后再给您答复',
)
FALLBACK_SELECTOR = random.choice
CONTACT_REQUEST = re.compile(
    r'联系(?:方式|电话)|微信|微信号|企微|企业微信|绿泡泡|[vV]信|威信|薇信|'
    r'(?:加|换|留|发|给|走)(?:一下|个|下|我|我的|咱|咱们|你|您)?微(?![博软信度波笑妙粒])|'
    r'手机号|电话号码|留个?号|(?:加|换|留)(?:一下|个|下)?[vV][xX]?|'
    r'(?<![A-Za-z0-9])[vVwW][xX](?![A-Za-z0-9])|[vV]上(?:聊|联系|沟通|发)|'
    r'留.{0,4}电话|电话联系|交换电话|打个?电话|(?:加我|加个我|加下我)')
CONTACT_RECEIVED_ACK = '收到，那我们在v上继续联系'
RECRUITING_ASSISTANT = '我是这边的招聘助理，可以帮您核对岗位信息'
IDENTITY_QUESTION = re.compile(
    r'(?:请问[，, ]*)?(?:你们?|您)(?:到底|真的)?(?:是(?:不是)?|是不是)'
    r'(?:个|真的)?(?:人机|机器人|真人|人工智能|自动回复|人工|人|AI)(?:吗|么|嘛|啊|呀|吧)?[。！？!?\s]*',
    re.I)
IDENTITY_DISCLOSURE = re.compile(
    r'(?:不(?:是|算)|并非|(?:我|这边|本方)?是)(?:个|真的)?真人'
    r'|(?:^|我|这边|本方)(?:也|并)?(?:是|不是|就是|属于|为)?\s*(?:个|一名)?\s*'
    r'(?:机器人|人机|人工智能|自动回复|AI)(?:\b|[助招生回在为，,。！!?？])'
    r'|(?:^|我|这边)(?:不|并非)(?:是)?(?:活人|人类|人)(?:$|[，,。！!?？])', re.I)
REPLY_GUIDANCE = (
    '语气像真人一线招聘HR微信短句聊天，通常1-2条、至多3条短气泡（单条尽量10-28字），直答核心亮点或疑虑，禁长篇客套套话，同一轮严禁语义重复或重复引导加微。'
    '身份问题只说明是这边的招聘助理，负责核对岗位信息。'
    '追问工作地点只用岗位资料明确的区、县或县级市，未核实则改问其他筛选项。'
    '工作地点追问不要带公司名称。工作餐是否免费、每天供几顿、每餐价格和支付方式分别判断，'
    '每餐价格不能当作每天供餐次数，同一个已明确回答的问题不要再标待核实。')
RECRUITING_QUESTION = re.compile(
    r'(?:请问|想问一下|我想问一下)?[，,\s]*'
    r'(?:(?:咱们|你们)(?:这边)?|这边|(?:这个|该)(?:岗位|职位))?'
    r'(?:目前|现在|今天)?(?:还)?(?:在)?招(?:人|聘|工)?'
    r'(?:(?:吗|嘛|么|不|呢)[。！!？?]*|[？?])')
FACET_RULES = (
    ('工作时间', re.compile(r'工作时间|上班时间|几点上班|几点下班|班次|排班|作息|工时')),
    ('工作内容', re.compile(r'工作内容|工作职责|岗位职责|做什么|干什么|干啥|(?<!工作)内容')),
    ('工资', re.compile(r'工资|薪资|薪水|待遇|收入|时薪|月薪')),
    ('吃住', re.compile(r'吃住|包吃|管吃|包住|管住|住宿|宿舍|食堂|餐补')),
    ('地址', re.compile(r'地址|厂址|工作地点|上班地点|公司在哪')),
    ('要求', re.compile(r'要求|条件|年龄|学历|经验|需要什么')),
    ('社保', re.compile(r'五险一金|社保|公积金|保险')),
    ('发薪', re.compile(r'工资几号发|几号发(?:工资|薪)|发薪日')),
    ('面试', re.compile(r'面试|入职|报到')),
)
FACET_DEFAULT = {
    '工资': '多少',
    '地址': '在哪里',
    '面试': '怎么安排',
    '发薪': '是什么时候',
    '要求': '是什么',
}
COMPOUND_SURNAMES = ('欧阳', '司马', '上官', '诸葛', '司徒', '司空', '东方', '皇甫', '尉迟',
                     '公孙', '慕容', '令狐', '长孙', '宇文', '夏侯', '端木', '钟离', '独孤')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('cloud_redirect_rejected')


def validate_cloud_url(value):
    raw = str(value or '').strip()
    if not raw:
        return ''
    parsed = urllib.parse.urlparse(raw)
    if (parsed.scheme != 'https' or not parsed.hostname
            or parsed.username or parsed.password
            or parsed.query or parsed.fragment):
        raise ValueError('cloud_url_invalid: 请配置有效的 https:// 云端知识库地址')
    return raw.rstrip('/') + '/'


def resolve_cloud_url(cfg, *, platform_client=None):
    raw = (
        (cfg or {}).get('cloud_url')
        or os.environ.get('BOSS_KB_URL')
        or load_bundled_setting('rag_base_url', 'cloud_url', 'base_url', platform_client=platform_client)
    )
    url = validate_cloud_url(raw)
    if not url:
        raise ValueError(
            'cloud_url_required: 请在桌面端设置页配置云端知识库地址（DPAPI 加密保存），或设置环境变量 BOSS_KB_URL'
        )
    return url


def resolve_console_url(cfg, base_url=None, *, platform_client=None):
    raw = (
        (cfg or {}).get('cloud_console_url')
        or os.environ.get('BOSS_KB_CONSOLE_URL')
        or load_bundled_setting('rag_console_url', 'cloud_console_url', 'console_url', platform_client=platform_client)
    )
    if raw:
        return validate_cloud_url(raw)
    base = base_url or resolve_cloud_url(cfg, platform_client=platform_client)
    parsed = urllib.parse.urlparse(base)
    return f'{parsed.scheme}://{parsed.netloc}/console/'


def resolve_cloud_username(cfg, *, platform_client=None):
    username = str(
        (cfg or {}).get('cloud_username')
        or os.environ.get('BOSS_KB_USERNAME')
        or load_bundled_setting('rag_username', 'cloud_username', 'username', platform_client=platform_client)
        or ''
    ).strip()
    if not username:
        raise ValueError(
            'cloud_username_required: 请在桌面端设置页配置云端知识库账号（DPAPI 加密保存），或设置环境变量 BOSS_KB_USERNAME'
        )
    return username


class Cloud:
    def __init__(self, cfg, *, platform_client=None):
        self.cfg = cfg or {}
        self.platform_client = _resolve_platform_client(self.cfg, platform_client)
        self._hook_threads = []
        with getattr(self.platform_client, '_lock', nullcontext()):
            scope = getattr(self.platform_client, 'candidate_name_scope', None)
            self._candidate_owner = scope() if scope else ''
            self._configure_connection()
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPCookieProcessor(self.jar))
        self.logged_at = 0
        self.request_attempts = 4

    def _configure_connection(self):
        self._legacy_configured = False
        if self.use_platform_knowledge():
            try:
                self.base = resolve_cloud_url(self.cfg, platform_client=self.platform_client)
                self.console_base = resolve_console_url(self.cfg, self.base, platform_client=self.platform_client)
                self.username = resolve_cloud_username(self.cfg, platform_client=self.platform_client)
                self._legacy_configured = True
            except ValueError:
                self.base = self.platform_client.base_url.rstrip('/') + '/'
                self.console_base = self.base
                self.username = str((self.platform_client.user or {}).get('username') or 'platform')
        else:
            self.base = resolve_cloud_url(self.cfg, platform_client=self.platform_client)
            self.console_base = resolve_console_url(self.cfg, self.base, platform_client=self.platform_client)
            self.username = resolve_cloud_username(self.cfg, platform_client=self.platform_client)
            self._legacy_configured = True

    def use_platform_knowledge(self):
        client = self.platform_client
        return bool(
            client is not None
            and getattr(client, 'is_authenticated', False)
            and not getattr(client, 'offline_mode', False)
            and not getattr(client, 'is_guest', False)
        )

    def flush_platform_hooks(self, timeout=3.0):
        """Wait for any pending background chat-ingest / unanswered-question reporting threads."""
        pending = list(self._hook_threads)
        self._hook_threads = [t for t in pending if t.is_alive()]
        for thread in pending:
            if thread.is_alive():
                thread.join(timeout=max(0.05, float(timeout)))
        self._hook_threads = [t for t in self._hook_threads if t.is_alive()]

    def _spawn_platform_hook(self, name, fn):
        def _runner():
            try:
                fn()
            except Exception:
                pass

        thread = threading.Thread(target=_runner, name=name, daemon=True)
        self._hook_threads = [t for t in self._hook_threads if t.is_alive()]
        self._hook_threads.append(thread)
        thread.start()
        return thread

    def request(self, route, payload=None, api=False, attempts=None, *, candidate_owner=None):
        with timed_phase(self.cfg, 'cloud.request', route=route) as event:
            result = self._request(route, payload, api, attempts, candidate_owner=candidate_owner)
            elapsed = result.get('elapsed_ms')
            if type(elapsed) in (int, float):
                event['server_ms'] = elapsed
            return result

    def _request(self, route, payload, api, attempts, *, base=None, timeout=45, candidate_owner=None):
        attempts = self.request_attempts if attempts is None else attempts
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        client = self.platform_client
        with (client._lock if candidate_owner is not None else nullcontext()):
            self._check_legacy_owner(candidate_owner)
            if api:
                token = load_key(self.cfg, platform_client=client)
                if not token:
                    raise ValueError('cloud_api_key_required')
                headers['X-API-Key'] = token
        req = urllib.request.Request((base or self.base) + route, data=data, headers=headers)
        for attempt in range(max(1, int(attempts))):
            self._check_legacy_owner(candidate_owner)
            started = time.perf_counter()
            try:
                with self.opener.open(req, timeout=timeout) as response:
                    body = response.read(2_000_001)
                    if len(body) > 2_000_000:
                        raise ValueError('cloud_response_too_large')
                    result = json.loads(body)
                    if not isinstance(result, dict):
                        raise ValueError('cloud_response_invalid')
                    emit(self.cfg, 'cloud.attempt', started, route=route, attempt=attempt + 1, result='ok')
                    return result
            except urllib.error.HTTPError as exc:
                emit(self.cfg, 'cloud.attempt', started, route=route, attempt=attempt + 1, status=exc.code)
                if exc.code in (502, 503, 504) and attempt + 1 < attempts:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise ValueError('cloud_http_' + str(exc.code)) from None
            except (urllib.error.URLError, TimeoutError) as exc:
                emit(self.cfg, 'cloud.attempt', started, route=route, attempt=attempt + 1,
                     error_type=type(exc).__name__)
                if attempt + 1 < attempts:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise ValueError('cloud_unavailable') from None

    def _check_legacy_owner(self, owner):
        if owner is not None:
            if owner != self._candidate_owner:
                raise ValueError('candidate_owner_changed')
            self.platform_client._check_candidate_owner(owner)

    def request_knowledge(self, route, payload, snapshot, *, api=False):
        if getattr(self.platform_client, 'candidate_name_scope', None):
            owner = self._snapshot_owner(snapshot)
            return self.request(route, payload, api=api, candidate_owner=owner)
        return self.request(route, payload, api=api)

    def _snapshot_owner(self, snapshot):
        return snapshot.get('_candidate_owner', self._candidate_owner) or ''

    def login(self):
        if time.monotonic() - self.logged_at < 21600 and self.logged_at:
            return
        data = self.request('api/login', {'username': self.username})
        if not data.get('logged_in') or data.get('username') != self.username:
            raise ValueError('cloud_login_not_verified')
        self.logged_at = time.monotonic()

    def status(self):
        self.login()
        return self.request('api/status')

    def capabilities(self):
        if self.use_platform_knowledge():
            return {
                'stateless_hr_reply': 1,
                'external_api': True,
                'platform_knowledge': True,
                'version': 'platform-sql-v1',
                'hr_turn_items': 0,
            }
        data = self.request('api/v1')
        if 'POST /api/v1/reply' not in data.get('endpoints', {}):
            raise ValueError('cloud_independent_reply_api_missing')
        return {'stateless_hr_reply': 1, 'external_api': True, 'version': data.get('version'),
                'hr_turn_items': data.get('hr_turn_items')}

    def catalog(self):
        if self.use_platform_knowledge():
            cat = self.platform_client.get_selector_catalog(active_only=True)
            companies = []
            for comp in cat.get('items') or []:
                if not isinstance(comp, dict):
                    continue
                positions = [
                    str(j.get('title') or '').strip()
                    for j in (comp.get('jobs') or [])
                    if isinstance(j, dict) and str(j.get('title') or '').strip()
                ]
                companies.append({
                    'name': str(comp.get('company_name') or ''),
                    'chunks': sum(
                        int((j.get('rag_sync') or {}).get('active_slices') or 0)
                        for j in (comp.get('jobs') or [])
                        if isinstance(j, dict)
                    ),
                    'positions': positions,
                })
            return {
                'companies': companies,
                'total_companies': cat.get('company_count', len(companies)),
                'total_positions': cat.get('job_count', sum(len(c['positions']) for c in companies)),
            }
        return self.request('api/v1/catalog', api=True)

    def greeting_catalog(self):
        data = self._request('api/skill/job-catalog', None, True, 1,
                             base=self.console_base, timeout=9)
        companies = data.get('companies')
        if data.get('source') != '招呼配置' or not isinstance(companies, list):
            raise ValueError('greeting_catalog_invalid')
        return {item['name']: item['positions'] for item in companies
                if isinstance(item, dict) and isinstance(item.get('name'), str)
                and isinstance(item.get('positions'), list)}

    def health(self):
        if self.use_platform_knowledge():
            data = self.platform_client.health()
            return {'ok': bool(data.get('ok', True)), 'source': 'platform_sql_knowledge', **data}
        return self.request('api/v1/health', api=True)

    def identities(self):
        return self.request('api/v1/identities', api=True)

    def search(self, project, question):
        self._scope(project)
        self.login()
        data = self.request_knowledge('api/search', {'project': project, 'question': question[:2000], 'limit': 8}, {})
        # Existing search endpoint also returns internal records. Never feed them into candidate replies.
        return [s for s in data.get('results', [])
                if s.get('visibility') == 'public' and s.get('project') == project]

    def _scope(self, project):
        if project == '总库' or project not in self.cfg.get('allowed_jobs', []):
            raise ValueError('cloud_project_not_explicitly_allowed')

    def generate(self, request):
        messages = request['snapshot'].get('messages') or []
        if messages and messages[-1].get('platform') and is_contact_receipt(messages[-1]):
            text = CONTACT_RECEIVED_ACK
            return {'action': 'reply', 'text': text, 'segments': [text], 'sources': []}
        if not request.get('_single'):
            active = active_questions(request)
            burst = [message['text'] for message in active]
            if not burst and _burst_indices(request['snapshot']):
                return {'action': 'skip', 'reason': 'questions_already_handled'}
            closing = candidate_closing_reply(request['snapshot'], burst)
            if closing:
                if any(m.get('role') == 'recruiter' and m.get('text') == closing for m in messages[-8:]):
                    return {'action': 'skip', 'reason': 'conversation_already_closed'}
                result = {'action': 'reply', 'text': closing, 'segments': [closing], 'sources': []}
                if (closing.startswith(('不客气', '不辛苦'))
                        and not any(_defer_only(text) for text in burst)
                        and can_invite_contact(request, messages)):
                    if closing.startswith('不客气'):
                        result = dict(result, text='不客气的', segments=['不客气的'])
                    return dict(append_guidance(
                        result, '后面有想了解的，可以加一下微信，随时联系'), wechat_guided=True)
                return result
            if burst and all(_courtesy_only(text) or _greeting_only(text) or _defer_only(text)
                             for text in burst):
                return {'action': 'skip', 'reason': 'smalltalk_already_handled'}
            if burst and any(is_contact_card(text) for text in burst) and all(
                    is_contact_card(text) or _smalltalk(text) for text in burst):
                text = CONTACT_RECEIVED_ACK
                return {'action': 'reply', 'text': text, 'segments': [text], 'sources': []}
        if not request.get('_single') and burst:
            substantive = [text for text in burst if not _smalltalk(text)]
            local_intro = not substantive and any(_platform_intro(text) for text in burst)
            local_status = len(substantive) == 1 and RECRUITING_QUESTION.fullmatch(substantive[0].strip())
            if local_intro or local_status:
                if local_status and self.use_platform_knowledge():
                    company_id, job_id, _ = self._resolve_atomic_platform_scope(request, request['snapshot'])
                    if company_id is None or job_id is None:
                        return {'action': 'manual', 'text': '会话岗位映射未核实，请人工确认', 'sources': []}
                    message = next(message for message in active if message['text'] == substantive[0])
                    local = self.recruiting_reply(request['snapshot'], message)
                elif local_status and request.get('completed_questions'):
                    if request['snapshot'].get('job_recruiting_active') is not True:
                        return {'action': 'manual', 'text': '当天的岗位招聘状态未核实，请人工确认', 'sources': []}
                    local = {'action': 'reply', 'text': '这个岗位目前还在招',
                             'segments': ['这个岗位目前还在招'], 'sources': []}
                else:
                    local = self._generate(request)
                return finalize_reply(request['snapshot'], local) if local['action'] == 'reply' else local
            if substantive and all(IDENTITY_QUESTION.fullmatch(part)
                                   for text in substantive for part in decompose_question(text)):
                return finalize_reply(request['snapshot'], {
                    'action': 'reply', 'text': RECRUITING_ASSISTANT,
                    'segments': [RECRUITING_ASSISTANT], 'sources': []})
            if self.use_platform_knowledge():
                try:
                    return self._generate_via_platform_knowledge(request)
                except Exception as exc:
                    if getattr(exc, 'code', None) == 'candidate_owner_changed':
                        raise
                    if not self._legacy_configured:
                        raise ValueError('cloud_unavailable') from exc
            caps = self.capabilities()
            if caps.get('external_api') and caps.get('hr_turn_items') == 1:
                result = self.generate_turn(request)
                if result.get('action') == 'reply':
                    return add_reply_guidance(request, finalize_reply(request['snapshot'], result))
                return result
            if request.get('completed_questions'):
                replacements = {m['id']: m for m in active}
                original = request['snapshot']
                current_indices = set(_burst_indices(original))
                filtered = [replacements.get(m['id'], m) for index, m in enumerate(messages)
                            if index not in current_indices or m['id'] in replacements]
                request = dict(request, snapshot=dict(original, messages=filtered))
            request = dict(request, _capabilities=caps)
        if self.use_platform_knowledge():
            try:
                return self._generate_via_platform_knowledge(request)
            except Exception as exc:
                if getattr(exc, 'code', None) == 'candidate_owner_changed':
                    raise
                if not self._legacy_configured:
                    raise ValueError('cloud_unavailable') from exc
        result = self._generate(request)
        if request.get('_single') or result.get('action') != 'reply':
            return result
        return add_reply_guidance(request, finalize_reply(request['snapshot'], result))

    def _extract_platform_reply_segments(self, resp):
        """Parse styles / reply / replies from POST /api/v1/knowledge/query into safe reply segments."""
        style_name = self.cfg.get('reply_style', REPLY_STYLES[0])
        styles = resp.get('styles') if isinstance(resp.get('styles'), list) else []
        raw_replies = []
        if styles:
            chosen = [s for s in styles if isinstance(s, dict) and s.get('style') == style_name]
            selected = chosen[0] if chosen else next((s for s in styles if isinstance(s, dict)), None)
            if selected:
                if isinstance(selected.get('replies'), list):
                    raw_replies = [str(x).strip() for x in selected['replies'] if isinstance(x, str) and x.strip()]
                elif isinstance(selected.get('reply'), str) and selected['reply'].strip():
                    raw_replies = [selected['reply'].strip()]
                elif isinstance(selected.get('text'), str) and selected['text'].strip():
                    raw_replies = [selected['text'].strip()]
        if not raw_replies:
            if isinstance(resp.get('replies'), list):
                raw_replies = [str(x).strip() for x in resp['replies'] if isinstance(x, str) and x.strip()]
            elif isinstance(resp.get('reply'), str) and resp['reply'].strip():
                raw_replies = [resp['reply'].strip()]
            elif isinstance(resp.get('reply'), list):
                raw_replies = [str(x).strip() for x in resp['reply'] if isinstance(x, str) and x.strip()]
        if not raw_replies:
            return []
        return balance_reply_segments(safe_reply_segments(raw_replies), max_segments=3)

    def _dispatch_chat_ingest(
        self,
        *,
        snapshot,
        question,
        reply_text,
        reply_source,
        job_id,
        company_id,
        reply_segments=None,
    ):
        if not self.use_platform_knowledge():
            return
        client = self.platform_client
        candidate_name = str(
            snapshot.get('candidate_name')
            or snapshot.get('candidate')
            or snapshot.get('conversation_id')
            or '候选人'
        ).strip()
        candidate_uid = str(
            snapshot.get('candidate_uid')
            or snapshot.get('native_candidate_id')
            or snapshot.get('native_geek_id')
            or snapshot.get('conversation_id')
            or ''
        ).strip() or None
        job_title = str(snapshot.get('job_title') or '').strip()
        if not job_title and job_id is not None:
            active_map = client.active_mapping or {}
            if active_map.get('job_id') == job_id:
                job_title = str(active_map.get('boss_published_title') or '').strip()
        outbound_msgs = []
        if str(question or '').strip():
            outbound_msgs.append({
                'direction': 'candidate',
                'source': 'manual',
                'content': str(question).strip(),
                'sent_status': 'received',
            })
        norm_source = reply_source if reply_source in ('auto_rag', 'manual', 'fallback', 'greeting') else 'auto_rag'
        seg_list = [
            str(seg).strip()
            for seg in (reply_segments or [])
            if isinstance(seg, str) and str(seg).strip()
        ] if isinstance(reply_segments, (list, tuple)) else []
        if seg_list:
            for seg in seg_list:
                outbound_msgs.append({
                    'direction': 'recruiter',
                    'source': norm_source,
                    'content': seg,
                    'sent_status': 'sent',
                })
        elif str(reply_text or '').strip():
            outbound_msgs.append({
                'direction': 'recruiter',
                'source': norm_source,
                'content': str(reply_text).strip(),
                'sent_status': 'sent',
            })
        if not outbound_msgs:
            return

        def _send():
            client.ingest_chat(
                candidate_name,
                outbound_msgs,
                candidate_uid=candidate_uid,
                company_id=company_id,
                job_id=job_id,
                job_title=job_title,
                enqueue_on_failure=True,
                candidate_owner=self._snapshot_owner(snapshot),
            )

        self._spawn_platform_hook('platform-chat-ingest', _send)

    def _dispatch_unanswered_question(self, *, question, snapshot, dialogue, job_id, company_id, topic_category='general'):
        if not self.use_platform_knowledge() or not str(question or '').strip():
            return
        client = self.platform_client
        candidate_uid = str(
            snapshot.get('candidate_uid')
            or snapshot.get('conversation_id')
            or ''
        ).strip()
        context_msgs = [
            {'role': m.get('role', ''), 'text': str(m.get('text') or '')[:500]}
            for m in (dialogue or [])[-8:]
            if isinstance(m, dict) and str(m.get('text') or '').strip()
        ]

        def _send():
            client.report_unanswered_question(
                str(question).strip(),
                company_id=company_id,
                job_id=job_id,
                candidate_uid=candidate_uid,
                topic_category=str(topic_category or 'general').strip() or 'general',
                context_messages=context_msgs,
                enqueue_on_failure=True,
                candidate_owner=self._snapshot_owner(snapshot),
            )

        self._spawn_platform_hook('platform-unanswered-report', _send)

    def commit_deferred_side_effects(self, gen_result, *, sent_reply_text=None, sent_reply_segments=None):
        """Commit deferred chats/ingest(sent) and unanswered-question hooks ONLY after verified send receipt."""
        if not isinstance(gen_result, dict):
            return False
        eff = gen_result.get('deferred_platform_effects')
        if not isinstance(eff, dict):
            return False
        actual_segments = []
        if isinstance(sent_reply_segments, (list, tuple)):
            actual_segments = [str(s).strip() for s in sent_reply_segments if str(s or '').strip()]
        else:
            raw_gen_segs = gen_result.get('segments')
            if isinstance(raw_gen_segs, (list, tuple)):
                gen_segs = [str(s).strip() for s in raw_gen_segs if str(s or '').strip()]
                if sent_reply_text is None or str(sent_reply_text).strip() == ' '.join(gen_segs):
                    actual_segments = gen_segs
        actual_text = str(
            sent_reply_text if sent_reply_text is not None else (gen_result.get('text') or '')
        ).strip()
        if not actual_text and actual_segments:
            actual_text = ' '.join(actual_segments)
        question = str(eff.get('question') or '').strip()
        snapshot = eff.get('snapshot') if isinstance(eff.get('snapshot'), dict) else {}
        dialogue = eff.get('dialogue') if isinstance(eff.get('dialogue'), list) else []
        job_id = eff.get('job_id')
        company_id = eff.get('company_id')
        if eff.get('report_unanswered'):
            self._dispatch_unanswered_question(
                question=question,
                snapshot=snapshot,
                dialogue=dialogue,
                job_id=job_id,
                company_id=company_id,
                topic_category=eff.get('topic_category') or 'general',
            )
        if eff.get('ingest_chat', True) and (actual_segments or actual_text or question):
            self._dispatch_chat_ingest(
                snapshot=snapshot,
                question=question,
                reply_text=actual_text,
                reply_segments=actual_segments or None,
                reply_source=str(eff.get('reply_source') or 'auto_rag'),
                job_id=job_id,
                company_id=company_id,
            )
        return True

    def _resolve_atomic_platform_scope(self, request, snapshot):
        """Resolve ``(company_id, job_id, has_scope)`` as an atomic pair without cross-mapping splicing."""
        allow_active_fallback = bool(request.get('allow_active_mapping_fallback', True))

        def _lookup_company_for_same_job(target_jid):
            if target_jid is None or self.platform_client is None:
                return None
            try:
                target_int = int(target_jid)
            except (TypeError, ValueError):
                return None
            candidates = []
            active_m = getattr(self.platform_client, 'active_mapping', None)
            if isinstance(active_m, dict):
                candidates.append(active_m)
            daily_fn = getattr(self.platform_client, 'daily_mappings_list', None)
            if callable(daily_fn):
                try:
                    candidates.extend(m for m in (daily_fn() or []) if isinstance(m, dict))
                except Exception:
                    pass
            for m in candidates:
                try:
                    if m.get('job_id') is not None and int(m.get('job_id')) == target_int:
                        if m.get('company_id') is not None:
                            return int(m.get('company_id'))
                except (TypeError, ValueError):
                    continue
            return None

        req_has_pair = (
            request.get('platform_job_id') is not None
            or request.get('platform_company_id') is not None
        )
        snap_has_pair = (
            snapshot.get('platform_job_id') is not None
            or snapshot.get('platform_company_id') is not None
        )
        cfg_has_pair = (
            self.cfg.get('platform_job_id') is not None
            or self.cfg.get('platform_company_id') is not None
        )

        if req_has_pair:
            job_id = request.get('platform_job_id')
            company_id = request.get('platform_company_id')
            if job_id is not None and company_id is None:
                company_id = _lookup_company_for_same_job(job_id)
            return company_id, job_id, True

        if snap_has_pair:
            job_id = snapshot.get('platform_job_id')
            company_id = snapshot.get('platform_company_id')
            if job_id is not None and company_id is None:
                company_id = _lookup_company_for_same_job(job_id)
            return company_id, job_id, True

        if cfg_has_pair:
            job_id = self.cfg.get('platform_job_id')
            company_id = self.cfg.get('platform_company_id')
            if job_id is not None and company_id is None:
                company_id = _lookup_company_for_same_job(job_id)
            return company_id, job_id, True

        if allow_active_fallback:
            mapping = (self.platform_client.active_mapping or {}) if self.platform_client is not None else {}
            return mapping.get('company_id'), mapping.get('job_id'), True

        return None, None, False

    def _generate_via_platform_knowledge(self, request):
        """Primary cloud auto-reply path: query Unified Platform SQL Knowledge Base
        (``POST /api/v1/knowledge/query``), asynchronously archive chat turns to
        ``/api/v1/chats/ingest``, and report ``needs_verification=True`` items to
        ``/api/v1/unanswered-questions``.
        """
        snapshot = request['snapshot']
        dialogue = [m for m in (snapshot.get('messages') or []) if m.get('role') in ('candidate', 'recruiter')]
        if not dialogue:
            raise ValueError('no_readable_dialogue')
        forced = bool(request.get('force_reply'))
        if dialogue[-1]['role'] != 'candidate' and not forced:
            raise ValueError('latest_message_is_not_candidate')

        if request.get('_focus_text') and (dialogue[-1]['role'] == 'candidate' or forced):
            question = str(request['_focus_text']).strip()
        elif dialogue[-1]['role'] == 'candidate':
            boundary = len(dialogue) - 1
            while boundary > 0 and dialogue[boundary - 1]['role'] == 'candidate':
                boundary -= 1
            turn = [m['text'] for m in dialogue[boundary:]]
            substantive = [t for t in turn if not _smalltalk(t)]
            question = '\n'.join(substantive or turn)
            if not substantive and any(_platform_intro(t) for t in turn):
                text = '可以的，您想了解这个岗位的哪方面？'
                return {'action': 'reply', 'text': text, 'segments': [text], 'sources': [],
                        'knowledge_source': 'platform_sql_knowledge', 'needs_verification': False}
        else:
            idx = len(dialogue) - 1
            while idx >= 0 and dialogue[idx]['role'] != 'candidate':
                idx -= 1
            if idx >= 0:
                start = idx
                while start > 0 and dialogue[start - 1]['role'] == 'candidate':
                    start -= 1
                question = '\n'.join(m['text'] for m in dialogue[start:idx + 1])
            else:
                question = '请继续跟进这位候选人'

        question = question.strip() or '请继续跟进这位候选人'
        if len(question) > 2000:
            raise ValueError('candidate_question_too_long')

        preview_only = bool(request.get('preview_only'))
        defer_side_effects = bool(request.get('defer_side_effects') or preview_only)
        company_id, job_id, has_valid_scope = self._resolve_atomic_platform_scope(request, snapshot)
        if not has_valid_scope:
            return {
                'action': 'manual',
                'reason': 'job_mapping_required',
                'text': '会话岗位未匹配到明确云端映射，已转人工处理，避免串岗回复',
                'sources': [],
                'source_tracks': [],
                'rag_channel': 'external',
                'include_internal': False,
                'knowledge_source': 'platform_sql_knowledge',
                'needs_verification': False,
            }
        norm_job_id = int(job_id) if job_id is not None else None
        request = dict(request, _verified_fallback_job=norm_job_id)
        norm_company_id = int(company_id) if company_id is not None else None
        scope = 'job' if norm_job_id is not None else ('company' if norm_company_id is not None else 'global')
        identity_id = str(self.cfg.get('reply_identity') or 'hr-sim').strip() or 'hr-sim'
        conversation = [
            {'role': 'hr' if m['role'] == 'recruiter' else 'candidate', 'text': m['text']}
            for m in dialogue[-20:]
        ]

        started = time.perf_counter()
        resp = self.platform_client.query_knowledge(
            question,
            job_id=norm_job_id,
            company_id=norm_company_id,
            scope=scope,
            identity_id=identity_id,
            conversation=conversation,
            limit=6,
            channel='external',
            include_internal=False,
            candidate_owner=self._snapshot_owner(snapshot),
        )
        raw_sources = resp.get('sources') if isinstance(resp.get('sources'), list) else []
        leaked_internal_count = int(resp.get('blocked_internal_sources') or 0)
        sources = []
        for src in raw_sources:
            if _is_internal_rag_source(src):
                leaked_internal_count += 1
                continue
            if isinstance(src, dict):
                item = dict(src)
                for field in ('track', 'source_track', 'track_type', 'source_type', 'doc_type', 'kind', 'layer', 'type'):
                    norm = _normalize_rag_track_name(item.get(field))
                    if norm:
                        item.setdefault('track', norm)
                        break
                sources.append(item)
            else:
                sources.append(src)

        source_tracks = _extract_rag_source_tracks(resp, sources)
        tracks_csv = ','.join(source_tracks) if source_tracks else 'none'
        emit(
            self.cfg,
            'platform.knowledge_query',
            started,
            channel='external',
            include_internal=False,
            scope=scope,
            job_id=int(job_id) if job_id is not None else None,
            company_id=int(company_id) if company_id is not None else None,
            source_tracks=source_tracks,
            source_count=len(sources),
            blocked_internal_sources=leaked_internal_count,
            needs_verification=bool(resp.get('needs_verification')),
        )
        _RAG_LOGGER.info(
            'platform_rag_query channel=external include_internal=False scope=%s job_id=%s tracks=%s sources=%d blocked_internal=%d needs_verification=%s',
            scope,
            job_id,
            tracks_csv,
            len(sources),
            leaked_internal_count,
            bool(resp.get('needs_verification')),
        )

        if leaked_internal_count > 0:
            _RAG_LOGGER.warning(
                'platform_rag_internal_source_blocked channel=external job_id=%s blocked_internal=%d',
                job_id,
                leaked_internal_count,
            )
            return {
                'action': 'manual',
                'text': '命中内部参考文档，已拦截对外自动回复，请人工处理',
                'sources': sources,
                'source_tracks': source_tracks,
                'rag_channel': 'external',
                'include_internal': False,
                'blocked_internal_sources': leaked_internal_count,
                'knowledge_source': 'platform_sql_knowledge',
                'needs_verification': True,
            }

        if resp.get('needs_verification'):
            fallback_result = self.verification_reply(request, dialogue, question)
            fallback_result['knowledge_source'] = 'platform_sql_knowledge'
            fallback_result['needs_verification'] = True
            fallback_result['source_tracks'] = source_tracks
            fallback_result['rag_channel'] = 'external'
            fallback_result['include_internal'] = False
            if sources:
                fallback_result['sources'] = sources
            if not request.get('_single') and fallback_result.get('action') == 'reply':
                fallback_result = finalize_reply(snapshot, fallback_result)
            if not preview_only:
                if defer_side_effects:
                    fallback_result['deferred_platform_effects'] = {
                        'question': question,
                        'snapshot': snapshot,
                        'dialogue': dialogue,
                        'job_id': norm_job_id,
                        'company_id': norm_company_id,
                        'reply_source': 'fallback',
                        'report_unanswered': True,
                        'ingest_chat': fallback_result.get('action') == 'reply',
                        'topic_category': resp.get('topic_category') or 'general',
                    }
                else:
                    self._dispatch_unanswered_question(
                        question=question,
                        snapshot=snapshot,
                        dialogue=dialogue,
                        job_id=norm_job_id,
                        company_id=norm_company_id,
                        topic_category=resp.get('topic_category') or 'general',
                    )
                    self._dispatch_chat_ingest(
                        snapshot=snapshot,
                        question=question,
                        reply_text=fallback_result.get('text', '') if fallback_result.get('action') == 'reply' else '',
                        reply_segments=fallback_result.get('segments') if fallback_result.get('action') == 'reply' else None,
                        reply_source='fallback',
                        job_id=norm_job_id,
                        company_id=norm_company_id,
                    )
            return fallback_result

        segments = self._extract_platform_reply_segments(resp)
        if not segments:
            fallback_result = self.verification_reply(request, dialogue, question)
            fallback_result['knowledge_source'] = 'platform_sql_knowledge'
            fallback_result['needs_verification'] = True
            fallback_result['source_tracks'] = source_tracks
            fallback_result['rag_channel'] = 'external'
            fallback_result['include_internal'] = False
            if not preview_only:
                if defer_side_effects:
                    fallback_result['deferred_platform_effects'] = {
                        'question': question,
                        'snapshot': snapshot,
                        'dialogue': dialogue,
                        'job_id': norm_job_id,
                        'company_id': norm_company_id,
                        'reply_source': 'fallback',
                        'report_unanswered': True,
                        'ingest_chat': fallback_result.get('action') == 'reply',
                        'topic_category': resp.get('topic_category') or 'general',
                    }
                else:
                    self._dispatch_unanswered_question(
                        question=question,
                        snapshot=snapshot,
                        dialogue=dialogue,
                        job_id=norm_job_id,
                        company_id=norm_company_id,
                        topic_category=resp.get('topic_category') or 'general',
                    )
            return fallback_result

        text = ' '.join(segments)
        if re.search(r'\[\d+\]|知识库|检索|内部提醒', text):
            return {
                'action': 'manual',
                'text': '生成内容包含内部提示或引用标记，需要人工处理',
                'sources': sources,
                'source_tracks': source_tracks,
                'rag_channel': 'external',
                'include_internal': False,
                'knowledge_source': 'platform_sql_knowledge',
                'needs_verification': False,
            }

        result = {
            'action': 'reply',
            'text': text,
            'segments': segments,
            'sources': sources,
            'source_tracks': source_tracks,
            'rag_channel': 'external',
            'include_internal': False,
            'knowledge_source': 'platform_sql_knowledge',
            'needs_verification': False,
        }
        if not request.get('_single'):
            result = add_reply_guidance(request, finalize_reply(snapshot, result))
        if not preview_only:
            if defer_side_effects:
                result['deferred_platform_effects'] = {
                    'question': question,
                    'snapshot': snapshot,
                    'dialogue': dialogue,
                    'job_id': norm_job_id,
                    'company_id': norm_company_id,
                    'reply_source': 'auto_rag',
                    'report_unanswered': False,
                    'ingest_chat': True,
                    'topic_category': resp.get('topic_category') or 'general',
                }
            else:
                self._dispatch_chat_ingest(
                    snapshot=snapshot,
                    question=question,
                    reply_text=result.get('text', ''),
                    reply_segments=result.get('segments'),
                    reply_source='auto_rag',
                    job_id=norm_job_id,
                    company_id=norm_company_id,
                )
        return result

    def recruiting_reply(self, snapshot, message):
        if snapshot.get('job_recruiting_active') is True:
            text = '这个岗位目前还在招'
            return {'action': 'reply', 'text': text, 'segments': [text], 'sources': [],
                    'answered_questions': [{'question': message.get('text', ''),
                                             'message_id': message.get('id')}]}
        return {'action': 'manual', 'text': '当天的岗位招聘状态未核实，请人工确认', 'sources': []}

    def generate_turn(self, request):
        snapshot = request['snapshot']
        messages = snapshot['messages']
        burst = _burst_indices(snapshot)
        remaining = active_questions(request)
        active = [message for message in remaining if not _smalltalk(message.get('text', ''))]
        unique = {}
        for message in active:
            unique.setdefault(_question_key(message['text']), message)
        active = list(unique.values()) or remaining[-1:]
        project, position = snapshot['job_id'], snapshot.get('knowledge_position')
        self._scope(project)
        if not position:
            raise ValueError('cloud_position_mapping_required')
        # "还招人吗" is answered from today's verified job status. It stays local
        # even when the same burst also contains small talk or other questions.
        recruiting_positions = {
            position: message for position, message in enumerate(active)
            if RECRUITING_QUESTION.fullmatch(message['text'].strip())}
        recruiting_ids = {id(message) for message in recruiting_positions.values()}
        recruiting = [message for message in active if id(message) in recruiting_ids]
        if recruiting and len(recruiting) == len(active):
            return self.recruiting_reply(snapshot, recruiting[-1])
        cloud_questions = []
        local_identity = {}
        for original_position, message in enumerate(active):
            if id(message) in recruiting_ids:
                continue
            for question in decompose_question(message['text']):
                if IDENTITY_QUESTION.fullmatch(question):
                    local_identity.setdefault(original_position, []).append(
                        {'question': question, 'message_id': message['id']})
                else:
                    cloud_questions.append(dict(
                        message, text=question, original_position=original_position))
        history = [m for m in messages[max(0, burst[0] - 20):burst[0]]
                   if m['role'] in ('candidate', 'recruiter')]
        context = '\n'.join(('候选人：' if m['role'] == 'candidate' else '招聘方：') + m['text']
                            for m in history)
        context = ('本次招聘岗位：' + snapshot.get('job_title', '') + '\n' + context)[-6000:]
        context = (context + '\n回复要求：候选人问是/否、能不能、可不可以一类问题时，'
                   '先明确回答是的、不是、可以、不可以、有或没有，再补充解释；'
                   '一条消息包含多个问题时必须拆成多个独立问题回复。' + REPLY_GUIDANCE)[-6000:]
        raw_items, evidence = [], []
        if cloud_questions:
            result = self.request_knowledge('api/v1/reply', {
                'company': project, 'position': position, 'question': cloud_questions[-1]['text'],
                'turn_messages': [m['text'] for m in cloud_questions], 'background_context': context,
                'identity': self.cfg.get('reply_identity', 'hr-sim'), 'include_sources': True, 'limit': 8,
            }, snapshot, api=True)
            scope = result.get('scope') or {}
            if (result.get('ok') is not True or result.get('mode') != 'hr'
                    or scope.get('company') != project or scope.get('position') != position):
                raise ValueError('cloud_reply_target_mismatch')
            if result.get('context_scope') != 'request' or result.get('conversation_saved') is not False:
                raise ValueError('cloud_context_isolation_not_confirmed')
            raw_items, evidence = result.get('items'), result.get('sources')
            if (result.get('turn_items_version') != 1 or not isinstance(raw_items, list)
                    or not raw_items or not isinstance(evidence, list)):
                raise ValueError('cloud_turn_items_invalid')
        notes_by_position = {}
        groups_by_position = {
            index: [{'action': 'reply', 'text': RECRUITING_ASSISTANT,
                     'segments': [RECRUITING_ASSISTANT], 'sources': [], 'status': 'conversation',
                     'answered_questions': questions}]
            for index, questions in local_identity.items()}
        dialogue = [m for m in messages if m['role'] in ('candidate', 'recruiter')]
        for item_index, item in enumerate(raw_items):
            index, question = item.get('message_index'), item.get('question')
            status = item.get('status')
            if (type(index) is not int or not 0 <= index < len(cloud_questions)
                    or not isinstance(question, str) or not question.strip()
                    or status not in ('answer', 'conversation', 'clarify', 'needs_verification')):
                raise ValueError('cloud_turn_item_invalid')
            source_question = cloud_questions[index]
            original_position = source_question['original_position']
            if RECRUITING_QUESTION.fullmatch(question.strip()):
                local = self.recruiting_reply(snapshot, source_question)
                if local['action'] != 'reply':
                    return local
                groups_by_position.setdefault(original_position, []).append(local)
                continue
            if status == 'needs_verification':
                note = {'question': question, 'message_id': source_question['id'],
                        'item_index': item_index, 'source': 'knowledge_gap',
                        'reason': '本轮该事项需要人工核实'}
                notes_by_position.setdefault(original_position, []).append(note)
                continue
            style_name = self.cfg.get('reply_style', REPLY_STYLES[0])
            styles = [style for style in item.get('styles') or [] if style.get('style') == style_name]
            if len(styles) != 1:
                raise ValueError('cloud_style_not_unique')
            texts, ids = styles[0].get('replies'), styles[0].get('evidence_ids')
            if (not isinstance(texts, list) or not 1 <= len(texts) <= 3
                    or any(not isinstance(t, str) or not t.strip() or len(t) > 120
                           or re.search(r'\[\d+\]|知识库|检索|内部提醒', t) for t in texts)):
                raise ValueError('cloud_reply_text_invalid')
            if not isinstance(ids, list) or any(type(i) is not int or not 1 <= i <= len(evidence) for i in ids):
                raise ValueError('cloud_evidence_invalid')
            cited = [evidence[i-1] for i in ids]
            job_source = False
            for source in cited:
                if source.get('visibility') != 'public':
                    raise ValueError('cloud_evidence_scope_mismatch')
                if source.get('library') == 'hr-scripts':
                    continue
                if (source.get('library') != 'jobs' or source.get('company') != project
                        or position not in (source.get('positions') or [])):
                    raise ValueError('cloud_evidence_scope_mismatch')
                job_source = True
            if status == 'answer' and not job_source:
                raise ValueError('cloud_turn_answer_missing_job_evidence')
            segments = safe_reply_segments(texts)
            groups_by_position.setdefault(original_position, []).append({
                'action': 'reply', 'segments': segments, 'text': ' '.join(segments),
                'sources': cited, 'status': status,
                'answered_questions': [{'question': question, 'message_id': source_question['id']}]
                if status == 'answer' else []})
        for message in recruiting:
            local = self.recruiting_reply(snapshot, message)
            if local['action'] != 'reply':
                return local
            position = next(position for position, item in recruiting_positions.items()
                            if item is message)
            groups_by_position[position] = [local]
        groups = [group for position in sorted(groups_by_position)
                  for group in groups_by_position[position]]
        answered = {(question['message_id'], _question_key(question['question']))
                    for group in groups for question in group.get('answered_questions', [])}
        notes = [note for position in sorted(notes_by_position)
                 for note in notes_by_position[position]
                 if (note['message_id'], _question_key(note['question'])) not in answered]
        if notes:
            fallback_group = self.verification_reply(request, dialogue, notes[0]['question'])
            if fallback_group['action'] == 'reply':
                groups.append(dict(fallback_group, handoff=notes[0]))
            elif fallback_group['action'] == 'skip':
                notes = [dict(note, reason=fallback_group['handoff']['reason'], ignored=True)
                         for note in notes]
                if not groups:
                    return dict(fallback_group, handoff=notes[0], handoffs=notes)
        if not groups:
            return {'action': 'manual', 'text': '本轮事项需要人工回复',
                    'handoff': notes[0], 'handoffs': notes}
        segments = [segment for group in groups for segment in group['segments']]
        output = {'action': 'reply', 'items': groups, 'segments': segments, 'text': ' '.join(segments),
                  'sources': [source for group in groups for source in group.get('sources', [])]}
        if notes:
            output.update(handoff=notes[0], handoffs=notes)
        return output

    def _generate(self, request):
        snapshot = request['snapshot']
        if not request.get('_single'):
            burst = _burst_indices(snapshot)
            substantive = [
                index for index in burst
                if not _smalltalk(snapshot['messages'][index].get('text', ''))
            ]
            if len(substantive) >= 2:
                distinct = {}
                for index in substantive:
                    text = snapshot['messages'][index]['text']
                    distinct.setdefault(_question_key(text), index)
                duplicates = set(substantive) - set(distinct.values())
                dialogue = [message for message in snapshot['messages']
                            if message.get('role') in ('candidate', 'recruiter')]
                has_contact = request.get('_contact_available') or fallback_contact_available(dialogue)
                no_invite = (request.get('wechat_already_requested') or contact_already_available(dialogue)
                             or declined_contact(dialogue))
                results = []
                for index in list(distinct.values())[-3:]:
                    sub = dict(request, _single=True,
                               _focus_text=snapshot['messages'][index]['text'],
                               _contact_available=has_contact, wechat_already_requested=no_invite,
                               _contact_declined=request.get('_contact_declined') or declined_contact(dialogue),
                               snapshot=dict(snapshot, messages=[
                                   message for position, message in enumerate(snapshot['messages'][:index + 1])
                                   if position not in duplicates]))
                    try:
                        results.append(self.generate(sub))
                    except Exception as exc:
                        if str(exc) in RETRYABLE_CLOUD_ERRORS:
                            raise
                        results.append({
                            'action': 'manual', 'text': '', 'sources': [],
                        })
                items = []
                handoffs = [item['handoff'] for item in results if item.get('handoff')]
                used_fallback = False
                for item in results:
                    if item.get('action') != 'reply' or (used_fallback and item.get('handoff')):
                        continue
                    segments = [s for s in
                                (item.get('segments') or [item.get('text', '')])
                                if s]
                    if segments:
                        items.append(dict(item, segments=segments,
                                          text=' '.join(segments)))
                        used_fallback |= bool(item.get('handoff'))
                if items:
                    total = [s for item in items for s in item['segments']]
                    if not handoffs and any(
                            item.get('action') == 'manual' for item in results):
                        handoffs.append({
                            'reason': '部分候选人消息无法自动回答，需要人工补充',
                            'source': 'knowledge_gap',
                        })
                    output = {
                        'action': 'reply',
                        'text': ' '.join(total),
                        'segments': total,
                        'sources': [s for item in items
                                    for s in (item.get('sources') or [])],
                        'items': items,
                    }
                    if handoffs:
                        output['handoff'] = handoffs[0]
                        output['handoffs'] = handoffs
                    return output
                if results and all(item.get('action') == 'skip' for item in results):
                    return dict(results[0], handoff=handoffs[0], handoffs=handoffs) if handoffs else results[0]
                return {'action': 'manual', 'text': results[0].get('text') or
                        '这批问题需要人工核实后回复', 'sources': []}
        project = snapshot['job_id']
        self._scope(project)
        dialogue = [m for m in snapshot['messages'] if m['role'] in ('candidate', 'recruiter')]
        if not dialogue:
            raise ValueError('no_readable_dialogue')
        forced = bool(request.get('force_reply'))
        if dialogue[-1]['role'] != 'candidate' and not forced:
            raise ValueError('latest_message_is_not_candidate')
        if request.get('_focus_text') and dialogue[-1]['role'] == 'candidate':
            boundary = len(dialogue) - 1
            question = str(request['_focus_text']).strip()
        elif dialogue[-1]['role'] == 'candidate':
            # Latest consecutive candidate messages form one question; the rest is isolated context.
            boundary = len(dialogue) - 1
            while boundary > 0 and dialogue[boundary - 1]['role'] == 'candidate':
                boundary -= 1
            turn = [m['text'] for m in dialogue[boundary:]]
            substantive = [text for text in turn if not _smalltalk(text)]
            question = '\n'.join(substantive or turn)
            if not substantive and any(_platform_intro(text) for text in turn):
                text = '可以的，您想了解这个岗位的哪方面？'
                return {'action': 'reply', 'text': text, 'segments': [text], 'sources': []}
        else:
            # Explicit "reply now" after our own last message: anchor retrieval
            # on the most recent candidate turn and ask for a fresh follow-up.
            boundary = len(dialogue)
            index = len(dialogue) - 1
            while index >= 0 and dialogue[index]['role'] != 'candidate':
                index -= 1
            if index >= 0:
                start = index
                while start > 0 and dialogue[start - 1]['role'] == 'candidate':
                    start -= 1
                turn = [m['text'] for m in dialogue[start:index + 1]]
                question = '\n'.join(turn)
                if (all(_smalltalk(text) for text in turn)
                        and any(_platform_intro(text) for text in turn)):
                    text = '可以的，您想了解这个岗位的哪方面？'
                    return {'action': 'reply', 'text': text, 'segments': [text], 'sources': []}
            else:
                question = '请继续跟进这位候选人'
        if not question.strip():
            question = '请继续跟进这位候选人'
        if len(question) > 2000:
            raise ValueError('candidate_question_too_long')
        if IDENTITY_QUESTION.fullmatch(question):
            return {'action': 'reply', 'text': RECRUITING_ASSISTANT,
                    'segments': [RECRUITING_ASSISTANT], 'sources': []}
        if dialogue[-1]['role'] == 'candidate' and RECRUITING_QUESTION.fullmatch(question.strip()):
            return self.recruiting_reply(snapshot, dialogue[-1])
        caps = request.get('_capabilities') or self.capabilities()
        if caps.get('stateless_hr_reply') != 1:
            raise ValueError('cloud_stateless_reply_upgrade_required')
        context = '\n'.join(('候选人：' if m['role'] == 'candidate' else '招聘方：') + m['text']
                            for m in dialogue[max(0, boundary - 20):boundary])[-5500:]
        context = ('本次招聘岗位：' + snapshot.get('job_title', '') + '\n' + context)[-6000:]
        if forced and dialogue[-1]['role'] != 'candidate':
            context += ('\n本次为招聘方主动补发：上一条是我方消息，'
                        '请基于上下文生成一条新的、自然简短、不重复的跟进消息')
            context = context[-6000:]
        context = (context + '\n回复要求：只补充候选人的新问题，不重复之前已说明的信息，'
                   '不反复确认已收到的微信；是/否、能不能、可不可以一类问题先给出明确结论，再解释。'
                   + REPLY_GUIDANCE)[-6000:]
        if caps.get('external_api'):
            position = snapshot.get('knowledge_position')
            if not position:
                raise ValueError('cloud_position_mapping_required')
            result = self.request_knowledge('api/v1/reply', {'company': project, 'position': position,
                'question': question, 'conversation': context, 'identity': self.cfg.get('reply_identity', 'hr-sim'),
                'include_sources': True, 'limit': 8}, snapshot, api=True)
            scope = result.get('scope', {})
            if (not result.get('ok') or result.get('mode') != 'hr' or
                    scope.get('company') != project or scope.get('position') != position):
                raise ValueError('cloud_reply_target_mismatch')
        else:
            # Compatibility only for an explicitly capability-verified isolated legacy service.
            result = self.request_knowledge('api/hr-reply', {'project': project, 'question': question,
                                  'conversation': context, 'stateless': True, 'limit': 8}, snapshot)
        if result.get('context_scope') != 'request' or result.get('conversation_saved') is not False:
            raise ValueError('cloud_context_isolation_not_confirmed')
        if result.get('needs_verification') is not False:
            return self.verification_reply(request, dialogue, question)
        styles = result.get('styles')
        if not isinstance(styles, list):
            raise ValueError('cloud_styles_missing')
        chosen = [s for s in styles if s.get('style') == self.cfg.get('reply_style', REPLY_STYLES[0])]
        if len(chosen) != 1:
            raise ValueError('cloud_style_not_unique')
        chosen = chosen[0]
        replies = chosen.get('replies', [])
        if not isinstance(replies, list) or not 1 <= len(replies) <= 3 or any(
                not isinstance(x, str) or not x.strip() or len(x) > 120 for x in replies):
            raise ValueError('cloud_reply_text_invalid')
        evidence = result.get('sources', [])
        indices = chosen.get('evidence_ids', [])
        if not isinstance(indices, list) or any(type(i) is not int or not 1 <= i <= len(evidence) for i in indices):
            raise ValueError('cloud_evidence_invalid')
        greeting = re.fullmatch(r'(你好[呀啊]?|您好|在吗|你好在吗|嗨|hello|hi)[！!？?。\s]*', question.strip(), re.I)
        if not greeting and not indices:
            if forced:
                text = '您看还有哪方面想了解的，我再详细跟您说'
                return {
                    'action': 'reply',
                    'text': text,
                    'segments': [text],
                    'sources': [],
                }
            return self.verification_reply(request, dialogue, question)
        sources = [evidence[i - 1] for i in indices]
        if caps.get('external_api'):
            if any(s.get('company') != project for s in sources):
                raise ValueError('cloud_evidence_scope_mismatch')
        elif any(s.get('visibility') != 'public' or s.get('project') != project for s in sources):
            raise ValueError('cloud_evidence_scope_mismatch')
        segments = safe_reply_segments(replies)
        text = ' '.join(segments)
        if re.search(r'\[\d+\]|知识库|检索|内部提醒', text):
            return {
                'action': 'manual',
                'text': '生成内容包含内部提示或引用标记，需要人工处理',
                'sources': sources,
            }
        return {'action': 'reply', 'text': text, 'segments': segments, 'sources': sources}

    def _semantic_reply(self, request, dialogue, question, cache, rows):
        owner = self._snapshot_owner(request.get('snapshot') or {})
        job = request.get('_verified_fallback_job')
        wx = bool(request.get('_wechat_available') or fallback_contact_available(dialogue, wechat_only=True))
        exchanged = bool(wx or request.get('_contact_available') or fallback_contact_available(dialogue))
        declined = request.get('_contact_declined') or declined_contact(dialogue)
        # Pool choice never establishes that the invitation was accepted.
        invited = request.get('wechat_already_requested') or contact_already_available(dialogue)
        stage = 'after' if exchanged or invited or declined else 'before'
        continue_wx = wx and not declined
        invite = stage == 'before'
        texts = [m['text'] for m in dialogue if m['role'] == 'recruiter']
        history = ''.join(_fallback_key(t) for t in texts)
        metadata = {}
        text = ''
        if rows is not None:
            eligible = [r for r in rows if r['stage'] == stage]
            scoped = [r for r in eligible if job and r['job_id'] == job]
            pool = scoped or [r for r in eligible if r['job_id'] is None]
            if not pool:
                return {'action': 'manual', 'text': '当前保底池没有启用的原句，需要人工确认', 'sources': []}
            if not invite and not continue_wx:
                # An unaccepted invitation or a refusal doesn't authorize a move to WeChat.
                pool = [r for r in pool if r.get('optimize', True) or not (
                    CONTACT_REQUEST.search(r['intent']) or WECHAT_INTENT_RE.search(r['intent']))]
            if not pool:
                return plain_verification(dialogue, question)
            rule = FALLBACK_SELECTOR(pool)
            if not rule.get('optimize', True):
                original = rule['intent']
                if (IDENTITY_DISCLOSURE.search(original) or
                        (invite and '微信' not in original) or
                        (not invite and re.search(r'加(?!班).{0,6}微|换.{0,4}微|加我|扫码|微信号|手机号', original))):
                    return plain_verification(dialogue, question)
                return dict(plain_verification(dialogue, question, original),
                            verbatim_fallback=True, suppress_contact_exchange=not invite,
                            semantic_receipt=dict(id=rule['id'], stage=stage, invited=invite))
            current, recent = fallback_context(request.get('snapshot') or {}, dialogue, question)
            avoid = [hashlib.sha256(re.sub(r'[\W_]', '', t).encode()).hexdigest() for t in texts[-8:]]
            try:
                result = self.platform_client.hosting_request(
                    'POST', '/knowledge/semantic-fallbacks/generate', candidate_owner=owner, timeout_seconds=15,
                    body=dict(id=rule['id'], stage=stage, question=current, job_id=job,
                              history=recent, continue_wechat=continue_wx, invite=invite, avoid=avoid,
                              sentence_digest=hashlib.sha256(rule['intent'].encode()).hexdigest()))
                if (isinstance(result, dict) and result.get('id') == rule['id']
                        and result.get('stage') == stage and result.get('invited') is invite):
                    candidate = result.get('text')
                    if (isinstance(candidate, str) and 8 <= len(candidate) <= 90
                            and not re.search(r'[\r\n0-9@]|知识库|机器人|系统提示|内部资料|自动回复', candidate)
                            and not IDENTITY_DISCLOSURE.search(candidate)
                            and _fallback_key(candidate) not in history
                            and (('微信' in candidate) if invite else (
                                not re.search(r'加(?!班).{0,6}微|换.{0,4}微|加我|扫.{0,3}码|微信号|手机号|电话', candidate)
                                if continue_wx else not (
                                    CONTACT_REQUEST.search(candidate) or WECHAT_INTENT_RE.search(candidate))))):
                        text = candidate
                        metadata = dict(id=rule['id'], stage=stage, invited=invite)
            except (RuntimeError, OSError, ValueError) as exc:
                if getattr(exc, 'code', '') == 'candidate_owner_changed':
                    raise
                if getattr(exc, 'status_code', 0) in (401, 403, 409, 422):
                    cache.due = 0
                    return {'action': 'manual', 'text': '保底语句池需要重新同步，请人工确认', 'sources': []}
        if not text:
            # No model or no valid wording: never send the instructions themselves.
            neutral = [start + ending for start in ('这个我先问问', '我再确认一下', '这点我得核实一下')
                       for ending in ('，问清楚了跟您说', '，有消息了回您', '，免得跟您说错了')]
            unused = [t for t in neutral if _fallback_key(t) not in history]
            if not unused:
                return {'action': 'manual', 'text': '待核实事项需要人工确认', 'sources': []}
            text = FALLBACK_SELECTOR(unused)
        return {'action': 'reply', 'text': text, 'segments': [text], 'sources': [],
                'suppress_contact_exchange': not metadata.get('invited'),
                'semantic_receipt': metadata or None,
                'handoff': {'question': question, 'source': 'knowledge_gap',
                            'message_id': next((m.get('id') for m in reversed(dialogue)
                                                if m['role'] == 'candidate'), None),
                            'reason': '知识库无法确认该问题，等待人工补充'}}

    def verification_reply(self, request, dialogue, question):
        if self.cfg.get('needs_verification_reply', True) is False:
            return {'action': 'manual', 'text': '知识库无法确认该问题，自动保底已关闭，需要人工确认',
                    'sources': []}
        cache = getattr(self.platform_client, 'fallback_cache', None)
        rows = cache.get(self._snapshot_owner(request.get('snapshot') or {})) if cache is not None else None
        if cache is not None:
            return self._semantic_reply(request, dialogue, question, cache, rows)
        # Compatibility for the standalone legacy client without the desktop platform.
        templates = configured_fallback_replies(self.cfg.get('fallback_replies'))
        pools = [{t: FALLBACK_WITHOUT_INVITE.get(t, t) for t in templates}, FALLBACK_WITHOUT_INVITE]
        history = '\n'.join(_fallback_key(m['text']) for m in dialogue if m['role'] == 'recruiter')
        suppress = (request.get('wechat_already_requested') or request.get('_contact_available')
                    or contact_already_available(dialogue) or declined_contact(dialogue))
        insurance = re.search(r'五险|公积金|社保|社会保险', question)

        def available_templates(pool):
            for template, plain in pool.items():
                text = plain if suppress else template
                if suppress and (CONTACT_REQUEST.search(text) or WECHAT_INTENT_RE.search(text)):
                    continue
                if IDENTITY_DISCLOSURE.search(text) or (insurance and re.search(r'五险|公积金|社保|社会保险', text)):
                    continue
                if any(_fallback_key(version) in history for version in (template, plain)):
                    continue
                yield text

        for pool in pools:
            eligible = list(available_templates(pool))
            if eligible:
                break
        if not eligible:
            note = {
                'question': question,
                'message_id': next((message.get('id') for message in reversed(dialogue)
                                    if message['role'] == 'candidate'
                                    and message['text'] == question), None),
                'reason': '可用保底话术已全部使用，本题已跳过',
                'source': 'knowledge_gap',
                'ignored': True,
            }
            return {'action': 'skip', 'reason': 'fallback_exhausted',
                    'handoff': note, 'handoffs': [note], 'sources': []}
        text = FALLBACK_SELECTOR(eligible)
        text = text.rstrip('。').strip()
        return {'action': 'reply', 'text': text, 'segments': [text], 'sources': [],
                'suppress_contact_exchange': bool(suppress),
                'handoff': {'question': question,
                            'message_id': next((m.get('id') for m in reversed(dialogue)
                                                if m['role'] == 'candidate' and m['text'] == question), None),
                            'reason': '知识库无法确认该问题，已安排保底话术，等待人工补充',
                            'source': 'knowledge_gap'}}


def _fallback_key(text):
    return re.sub(r'[\s，,。！!？?；;～~]+', '', str(text or ''))


def safe_reply_segments(replies):
    return list(dict.fromkeys(
        RECRUITING_ASSISTANT if IDENTITY_DISCLOSURE.search(text) else text
        for text in _reply_segments(replies)))


def plain_verification(dialogue, question, text=''):
    text = text or '这个我先帮您问一下，问清楚了就在这里回您。'
    return dict(action='reply', text=text, segments=[text], sources=[],
                suppress_contact_exchange=True, semantic_receipt=None,
                handoff=dict(question=question, source='knowledge_gap',
                             message_id=next((m.get('id') for m in reversed(dialogue)
                                              if m.get('role') == 'candidate'), None),
                             reason='知识库无法确认该问题，等待人工补充'))


def declined_contact(dialogue):
    return any(re.search(
        r'(?:不|别|拒绝|不用|不想|不愿意|不方便|不要|不需要)(?:再)?(?:交换|换|加|给|留)(?:个|您|你|我)?(?:联系方式|微信|电话|手机号|微|[vV])|'
        r'(?:不|别|不愿意|不想|不用|拒绝|不方便|不要)交换(?:了|吧|$|[，,。！!])|'
        r'(?:不想|不愿意|不用|拒绝|不要|不方便|不)加(?:了|吧|$|[，,。！!])|'
        r'(?:先不|暂不|别|不用|不方便)加(?!班)|(?:微信|联系方式).{0,4}不(?:加|留|方便)|'
        r'不(?:想|方便|愿意)?留(?:下|个)?(?:联系方式|电话|微信)|'
        r'(?:平台|这里|这边|这儿|在这|BOSS|boss)(?:上|里)?(?:聊|沟通|说|联系)',
        m.get('text', '')) for m in dialogue if m.get('role') == 'candidate')


def configured_fallback_replies(value):
    if not isinstance(value, (list, tuple)) or tuple(value) == LEGACY_FALLBACK_REPLIES:
        return list(DEFAULT_FALLBACK_REPLIES)
    lines = (line.strip() for line in value if isinstance(line, str))
    return list(dict.fromkeys(
        line for line in lines if 0 < len(line) <= FALLBACK_REPLY_LIMIT
        and not re.search(r'[\r\n\0]', line))) or list(DEFAULT_FALLBACK_REPLIES)


def active_questions(request):
    snapshot = request['snapshot']
    messages = snapshot.get('messages') or []
    completed = request.get('completed_questions') or []
    settled_by_message = {}
    settled_fallbacks = set()
    for note in completed:
        key = _question_key(note['question'])
        if note.get('message_id'):
            settled_by_message.setdefault(note['message_id'], set()).add(key)
        if note.get('fallback'):
            settled_fallbacks.add(key)
    active = []
    for index in _burst_indices(snapshot):
        message = messages[index]
        text = message['text']
        settled = settled_fallbacks | settled_by_message.get(message.get('id'), set())
        if _question_key(text) in settled:
            continue
        if settled:
            # Remove only whole questions or adjacent clauses with an exact
            # normalized match. A new question with a changed condition stays.
            fragments = [part.strip() for part in re.split(r'[\n，,。！？?；;]+', text) if part.strip()]
            leftover = []
            start = 0
            while start < len(fragments):
                end = next((end for end in range(min(start + 8, len(fragments)), start, -1)
                            if _question_key('，'.join(fragments[start:end])) in settled), start)
                if end > start:
                    start = end
                else:
                    leftover.append(fragments[start])
                    start += 1
            if not leftover:
                continue
            if len(leftover) != len(fragments):
                text = '；'.join(leftover)
        active.append(dict(message, text=text))
    return active


def _question_key(text):
    original = unicodedata.normalize('NFKC', text).lower().strip()
    text = original
    text = re.sub(r'^(?:(?:你好|您好|请问|想问一下|问一下|麻烦问下)[\s,。!！]*)+', '', text)
    text = re.sub(r'[\s,。!?、;]+', '', text).rstrip('.')
    text = re.sub(r'^(?:请问|想问一下|问一下)', '', text)
    text = re.sub(r'(?:(?:呢|呀|啊|哦|吗|嘛)|请问)+$', '', text)
    text = re.sub(r'薪资待遇|工资待遇|薪资|薪水|薪酬', '工资', text)
    text = re.sub(r'^(?:这个岗位|这个工作|这个职位)(?=的?工资)', '', text).removeprefix('的')
    if re.fullmatch(r'(?:月工资|工资)(?:每月|一个月)?(?:是)?多少(?:钱)?|(?:一个月|每月)工资(?:是)?多少(?:钱)?', text):
        return '月工资多少'
    text = re.sub(r'提供住宿|有宿舍|提供宿舍', '有住宿', text)
    return text.replace('包住宿', '包住') or original


def decompose_question(text):
    """Turn one candidate message into independent question units."""
    text = str(text or '').strip()
    if not text:
        return ['']
    clauses = [part.strip() for part in re.split(r'[？?\n]+', text) if part.strip()]
    if len(clauses) > 1:
        questions = []
        for clause in clauses:
            questions.extend(_facet_questions(clause) or [clause])
        return questions[:3]
    return _facet_questions(text) or [text]


def _facet_questions(text):
    matches = []
    for facet, pattern in FACET_RULES:
        matches.extend((match.start(), match.end(), facet)
                       for match in pattern.finditer(text))
    matches.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    selected = []
    seen = set()
    last_end = -1
    for start, end, facet in matches:
        if start < last_end or facet in seen:
            continue
        selected.append((start, end, facet))
        seen.add(facet)
        last_end = end
    if len(selected) < 2:
        return []
    tail = text[selected[-1][1]:].strip('，,。！!？?；; ')
    questions = [_facet_question(facet, _facet_suffix(facet, tail, text))
                 for _, _, facet in selected[:2]]
    if len(selected) > 2:
        rest = '、'.join(facet for _, _, facet in selected[2:])
        questions.append(_facet_question(rest, _facet_suffix('', tail, text)))
    return questions


def _facet_suffix(facet, tail, text):
    if tail in ('是什么', '什么', '啥'):
        return '是什么'
    if tail in ('怎么样', '咋样', '如何'):
        return tail
    if '多少' in tail or (not tail and facet == '工资'):
        return '多少'
    if not tail and facet == '发薪':
        return '是什么时候'
    if not tail:
        return FACET_DEFAULT.get(facet, '怎么样')
    return tail


def _facet_question(facet, suffix):
    return facet + suffix


def _reply_segments(replies):
    parts = [part for reply in replies for part in split_reply_text(reply)]
    if not parts:
        raise ValueError('cloud_reply_text_invalid')
    return parts


def _burst_indices(snapshot):
    messages = snapshot.get('messages') or []
    indices = []
    for index in range(len(messages) - 1, -1, -1):
        role = messages[index].get('role')
        if role == 'system':
            continue
        if role != 'candidate':
            break
        indices.insert(0, index)
    return indices


def _smalltalk(text):
    if _platform_intro(text) or is_contact_card(text):
        return True
    if _courtesy_only(text) or _greeting_only(text) or _defer_only(text):
        return True
    return bool(re.fullmatch(
        r'(在吗|在不在|你好|您好|嗨|hello|hi|好的|好|嗯|哦|谢谢|行|'
        r'可以|收到|在的|稍等|等会|好久不见|好久不聊了|好久没聊了|'
        r'最近怎么样|最近好吗|最近咋样|忙不忙|忙吗|谢谢(?:你|您)?|'
        r'感谢(?:你|您)?|辛苦了|辛苦啦|再见|拜拜|回头聊|先这样|'
        r'明白|明白了|知道|知道了|了解|了解了)[呀啊嘛呢啦哈嘞。！!？?\s]*',
        (text or '').strip(), re.I))


def _courtesy_only(text):
    compact = re.sub(r'[\s，,。！!？?~～]+', '', str(text or ''))
    return bool(re.fullmatch(
        r'(?:好的|好嘞|好|嗯|哦|收到|明白|明白了|知道|知道了|了解|了解了|'
        r'谢谢(?:你|您)?啦?|谢啦|感谢(?:你|您)?啦?|辛苦(?:你|您)?(?:了|啦)|行)+', compact))


def _greeting_only(text):
    compact = re.sub(r'[\s，,。！!？?~～]+', '', str(text or '')).lower()
    return compact in ('在吗', '在不在', '你好', '您好', '嗨', 'hello', 'hi')


def _defer_only(text):
    compact = re.sub(r'[\s，,。！!？?~～]+', '', str(text or ''))
    return compact in ('不用了', '暂不考虑', '不考虑了', '再考虑下', '我考虑一下')


def _platform_intro(text):
    compact = re.sub(r'[\s，,。！!？?；;～~]+', '', str(text or ''))
    if not compact:
        return False
    greeting = r'(?:你|您)好'
    interest = (r'我(?:对)?(?:这个|这份|该|贵)(?:职位|岗位|工作)'
                r'(?:很|非常|挺|比较)?(?:有|感)?兴趣')
    chat = (r'(?:(?:如|如果)?方便(?:的话)?)?(?:能否|能|可以|想)?(?:和您|跟您)?'
            r'(?:聊聊|聊一聊|聊一下|聊下|沟通一下|沟通下|沟通|交流一下|交流)'
            r'(?:吗|呢|呀)?')
    return bool(re.fullmatch(
        r'(?:' + greeting + interest + chat + '|'
        + greeting + chat + interest + r')', compact))


def is_contact_card(text):
    raw = str(text or '')
    return bool(
        re.search(r'复制(?:微信号|手机号|电话号码)|\[交换(?:微信|电话|手机号|简历)\]|(?:的微信号|的手机号|的手机号码)\s*[:：]?', raw)
        or re.search(
            r'我想要和您交换(?:微信|电话|手机号|简历|联系方式).*?(?:您是否同意|是否同意)|'
            r'(?:对方|候选人|我)?(?:想要|想|希望)?(?:和您|与您|跟您)?(?:请求|申请)?交换(?:微信|电话|手机号|简历|联系方式).*?(?:您是否同意|是否同意)',
            raw,
            re.S | re.I,
        )
        or re.fullmatch(
            r'\s*(?:我的?)?(?:微信号?|wx|vx|手机号|手机|电话)\s*(?:是|为)?'
            r'[:：\s]*[A-Za-z0-9_-]{6,20}\s*', raw, re.I)
    )


def is_contact_receipt(message):
    if not isinstance(message, dict):
        return False
    if message.get('contact_kind'):
        return True
    text = message.get('text') or ''
    role = message.get('role')
    if role == 'candidate' and is_contact_card(text):
        return True
    if role == 'recruiter' and re.search(
            r'复制手机号|的手机号|复制微信号|的微信号|的简历', text):
        return True
    return bool(re.search(r'这是我的简历|简历如下|简历在这里|简历发您|发给您简历',
                          text))


def similar_reply(left, right):
    left_times = re.findall(r'\d{1,2}[:：]\d{2}', str(left))
    right_times = re.findall(r'\d{1,2}[:：]\d{2}', str(right))
    def normalize(text):
        return re.sub(r'[^\w\u4e00-\u9fff]', '', str(text).lower())
    left, right = normalize(left), normalize(right)
    if not left or not right:
        return False
    if left == right:
        return True
    if re.findall(r'\d+', left) != re.findall(r'\d+', right):
        return False
    if bool(re.search(r'不|无|没有|自费', left)) != bool(re.search(r'不|无|没有|自费', right)):
        return False
    if (('白班' in left and '夜班' in right)
            or ('夜班' in left and '白班' in right)
            or ('长白班' in left and '两班倒' in right)
            or ('两班倒' in left and '长白班' in right)):
        return False
    threshold = .72 if len(left_times) >= 2 and left_times == right_times else .78
    return SequenceMatcher(None, left, right).ratio() >= threshold


def contact_already_available(dialogue):
    from reply_records import extract_contacts

    if any(
        CONTACT_REQUEST.search(message.get('text') or '')
        or WECHAT_INTENT_RE.search(message.get('text') or '')
        for message in dialogue if message.get('role') == 'recruiter'
    ):
        return True
    contacts = extract_contacts([
        message for message in dialogue if message.get('role') == 'candidate'])
    return any((contacts.get(kind) or {}).get('value') for kind in ('wechat', 'phone'))


def fallback_context(snapshot, dialogue, question):
    from llm_client import redact_pii

    def clean(text, limit):
        text = str(text or '')
        for key in ('candidate_name', 'recruiter_name', 'candidate_alias'):
            name = str(snapshot.get(key) or '').strip()
            if len(name) > 1:
                text = text.replace(name, '对方')
        text = re.sub(r'https?://\S+|[\w.+-]+@[\w.-]+', ' ', text)
        text = re.sub(r'(?:我叫|姓名[：:]?)\s*[\u4e00-\u9fff]{2,4}', ' ', text)
        text = re.sub(r'[a-zA-Z0-9_-]{5,}', ' ', redact_pii(text))
        return re.sub(r'\s+', ' ', text).strip()[-limit:]

    prior = list(dialogue)
    # Do not duplicate the current turn when it consists of several consecutive questions.
    tail = question.strip()
    while prior and prior[-1].get('role') == 'candidate':
        last = str(prior[-1].get('text') or '').strip()
        if not last or not tail.endswith(last):
            break
        prior.pop()
        tail = tail[:-len(last)].strip()
    history = []
    for m in prior[-6:]:
        if m.get('kind') not in (None, '', 'text') or m.get('role') not in ('candidate', 'recruiter'):
            continue
        text = clean(m.get('text'), 120)
        if text:
            history.append(dict(role=m['role'], text=text))
    return clean(question, 500) or '刚才的问题', history


def fallback_contact_available(dialogue, wechat_only=False):
    from reply_records import extract_contacts

    contacts = extract_contacts([m for m in dialogue if m.get('role') == 'candidate'])
    return any((contacts.get(kind) or {}).get('value')
               and (contacts.get(kind) or {}).get('role') == 'candidate'
               for kind in (('wechat',) if wechat_only else ('wechat', 'phone')))


def first_greeting(snapshot):
    if any(message.get('role') == 'recruiter'
           for message in snapshot.get('messages') or []):
        return ''
    name = str(snapshot.get('candidate_name') or '').strip()
    if (snapshot.get('candidate_name_reliable') is False
            or name in ('候选人', '未命名', '未知', '牛人', '用户')):
        return '你好'
    gender = snapshot.get('candidate_gender')
    suffix = {'male': '先生', 'female': '女生', '男': '先生', '女': '女生'}.get(gender, '')
    explicit = next((title for title in ('先生', '女士', '女生') if name.endswith(title)), '')
    if explicit:
        name = name.removesuffix(explicit)
        suffix = '先生' if explicit == '先生' else '女生'
    if not suffix or not re.fullmatch(r'[\u4e00-\u9fff]{1,4}', name):
        return '你好'
    surname = next((prefix for prefix in COMPOUND_SURNAMES if name.startswith(prefix)), name[0])
    return '你好，' + surname + suffix


def candidate_declined(snapshot, burst):
    """Use only an explicit decline or a contextual answer, never infer from a numeric age."""
    text = re.sub(r'[。！!~～，,、\s]+', '', ''.join(burst))
    text = re.sub(r'^(?:好的?|嗯嗯?|那|算了|不好意思|谢谢你?)', '', text)
    text = re.sub(r'(?:谢谢(?:您|你)?了?|感谢|不好意思|再见)$', '', text)
    if re.fullmatch(r'(?:我|我就|那我)?(?:不[去做用]了|不了|不考虑了?|暂时不考虑|不感兴趣|不想做了|不太?合适|不符合要求|不合适了)', text):
        return True
    if re.fullmatch(r'(?:我(?:的)?)?(?:年龄|年纪|岁数)(?:已[经]?|有点)?(?:超(?:过)?了|大了|不符(?:合)?|不够|超标了?)|我?超龄了?', text):
        return True
    if not re.fullmatch(r'(?:我|那我)?(?:已经|已)?超(?:过)?了(?:啊|哦|呀|吧)?', text):
        return False
    # Ignore exchange cards. A terse "我超了" needs the immediately preceding recruiter turn.
    indices = _burst_indices(snapshot)
    if not indices:
        return False
    for msg in reversed(snapshot['messages'][:indices[0]]):
        if msg.get('role') == 'candidate':
            break
        if msg.get('role') != 'recruiter' or msg.get('kind', 'text') != 'text':
            continue
        previous = str(msg.get('text') or '')
        if re.search(r'年龄|岁数|年纪|\d+\s*岁|多大了', previous):
            return True
        if not re.search(r'微信|联系方式|电话|岗位详情', previous):
            break
    return False


def candidate_closing_reply(snapshot, burst):
    if not burst:
        return ''
    if candidate_declined(snapshot, burst):
        return '好的，感谢您的回复，祝您一切顺利！'
    short = re.sub(r'[。！!~～，,\\s]+', '', burst[-1])
    if not all(_courtesy_only(text) or _greeting_only(text) or _defer_only(text)
               for text in burst):
        return ''
    recruiter_texts = [m.get('text', '') for m in snapshot.get('messages', [])
                       if m.get('role') == 'recruiter']
    if recruiter_texts and recruiter_texts[-1].startswith(
            ('不客气', '好的，有问题随时问我', '好的，祝您', '不辛苦')):
        if (re.search(r'谢谢|谢啦|感谢|辛苦', short)
                or short in ('好', '好的', '嗯', '哦', '行', '收到', '明白',
                             '明白了', '知道', '知道了', '了解', '了解了')):
            return ''
    if re.search(r'谢谢|谢啦|感谢', short):
        return '不客气，这是应该的'
    if '辛苦' in short:
        return '不辛苦，有问题随时问我'
    if short in ('再见', '拜拜', '回头聊', '先这样'):
        return '好的，祝您顺利，有需要再联系'
    if short in ('在吗', '在不在', '你好', '您好', '嗨', 'hello', 'hi'):
        return '你好，您想了解这个岗位的哪方面？'
    if short in ('不用了', '暂不考虑', '不考虑了', '再考虑下', '我考虑一下'):
        return '好的，您先考虑，有需要再联系'
    if recruiter_texts:
        return '好的，有问题随时问我'
    return ''


def can_invite_contact(request, dialogue):
    if request.get('_contact_available') or request.get('_contact_declined'):
        return False
    rounds = request.get('recent_reply_rounds') or []
    if request.get('wechat_already_requested') is not False:
        return False
    if contact_already_available(dialogue):
        return False
    if declined_contact(dialogue):
        return False
    if rounds:
        return not rounds[0].get('wechat_guided')
    if request.get('allow_opportunistic_wechat_guidance'):
        # Look for a natural opening during normal conversation (e.g., substantive inquiry
        # after initial exchange or multi-turn engagement) without forcing on bare smalltalk.
        cand_turns = [m.get('text', '') for m in dialogue if m.get('role') == 'candidate' and not _smalltalk(m.get('text', ''))]
        rec_turns = [m.get('text', '') for m in dialogue if m.get('role') == 'recruiter']
        if len(cand_turns) >= 2 or (cand_turns and rec_turns):
            return True
    return False


def add_reply_guidance(request, result):
    if result.get('semantic_receipt'):
        return result
    result = lead_reply_with_direct_answer(result)
    result = guide_after_fallback(request, result)
    if result.get('action') == 'reply' and result.get('segments'):
        max_wx = 0 if request.get('wechat_already_requested') is True else 1
        deduped_segs = deduplicate_reply_segments(result['segments'], max_wechat=max_wx)
        if deduped_segs and deduped_segs != list(result['segments']):
            result = dict(result, segments=deduped_segs, text=' '.join(deduped_segs))
    if result.get('action') != 'reply' or request.get('wechat_already_requested') is not False:
        return result
    groups = result.get('items') or []
    if groups and all(group.get('status') == 'conversation' for group in groups):
        return result
    snapshot = request['snapshot']
    messages = snapshot.get('messages') or []
    dialogue = [m for m in messages if m.get('role') in ('candidate', 'recruiter')]
    tail = [messages[i]['text'] for i in _burst_indices(snapshot)]
    if not tail or not any(not _smalltalk(text) for text in tail):
        return result
    if CONTACT_REQUEST.search(result['text']) or WECHAT_INTENT_RE.search(result['text']):
        return dict(result, wechat_guided=True)
    if (not can_invite_contact(request, dialogue)
            or result.get('handoff')
            or re.search(r'不用|不考虑|不加|不想|就在平台|平台聊|先不|先别', ' '.join(tail))):
        return result
    phrase = contact_guidance(snapshot)
    guided = append_guidance(result, phrase)
    balanced_segs = balance_reply_segments(guided.get('segments') or [], max_segments=3, max_wechat=1)
    if balanced_segs:
        guided = dict(guided, segments=balanced_segs, text=' '.join(balanced_segs))
    return dict(guided, wechat_guided=True)


def contact_guidance(snapshot):
    job_text = ' '.join(str(snapshot.get(key) or '') for key in
                        ('job_title', 'knowledge_position', 'job_id'))
    family = next((name for name, pattern in JOB_FAMILY_RULES
                   if pattern.search(job_text)), '')
    if family in ('factory', 'warehouse'):
        return '方便加个微信？发您车间实拍看看'
    return '方便加个微信？发您岗位详情看看'


def lead_reply_with_direct_answer(result):
    if result.get('action') != 'reply' or not result.get('items'):
        return result
    changed = False
    groups = []
    segments = []
    for group in result['items']:
        texts = list(group.get('segments') or [group.get('text') or ''])
        questions = group.get('answered_questions') or []
        if questions and texts and not group.get('handoff') and group.get('status') != 'conversation':
            lead = direct_answer_lead(questions[0].get('question') or '')
            if lead:
                index = next((position for position, text in enumerate(texts)
                              if not re.fullmatch(r'(?:你好|您好)(?:，[^，]{1,12})?', text)), 0)
                updated = apply_direct_answer(texts[index], lead)
                if updated != texts[index]:
                    texts[index] = updated
                    changed = True
        groups.append(dict(group, segments=texts, text=' '.join(texts)))
        segments.extend(texts)
    if not changed:
        return result
    return dict(result, items=groups, segments=segments, text=' '.join(segments))


def direct_answer_lead(question):
    first = next((part.strip() for part in re.split(r'[。？！?!]+', question) if part.strip()), '')
    if not first:
        return ''
    if re.search(r'(?:可以|能不能|能否|可不可以|行不行).*(?:吗|嘛|么)$', first):
        return '可以的'
    if re.search(r'(?:有没有|有).*(?:吗|嘛|么)$', first):
        return '有的'
    if re.search(r'(?:是不是|是否|吗|嘛|么)$', first):
        return '是的'
    return ''


def apply_direct_answer(text, lead):
    text = str(text or '').strip()
    if not text or text.startswith(lead):
        return text
    if lead == '可以的' and text.startswith('可以'):
        rest = text[len('可以'):].lstrip('，, ')
        return '可以的，' + rest if rest else '可以的'
    if lead == '是的' and text.startswith('是') and not text.startswith('是不是'):
        rest = text[len('是'):].lstrip('，, ')
        return '是的，' + rest if rest else '是的'
    if text.startswith(('不是', '不可以', '不能', '没有', '没', '不', '无需', '不用',
                        '可以', '有的', '能', '会', '需要', '包', '管')):
        return text
    return lead + '，' + text


def append_guidance(result, phrase):
    phrase = phrase.strip().rstrip('。！？!?；;，, ')
    segments = [*result['segments'], phrase]
    output = dict(result, segments=segments, text=' '.join(segments))
    if result.get('items'):
        groups = list(result['items'])
        texts = [*groups[-1]['segments'], phrase]
        groups[-1] = dict(groups[-1], segments=texts, text=' '.join(texts))
        output['items'] = groups
    return output


JOB_FAMILY_RULES = (
    ('factory', re.compile(r'普工|操作工|装配|生产|车间|工厂|一线|包装|打磨|铆工|挂件|计件')),
    ('sales', re.compile(r'销售|业务|客户经理|招商|渠道|门店')),
    ('service', re.compile(r'客服|文员|助理|行政|前台|接待')),
    ('warehouse', re.compile(r'仓管|仓库|质检|检验|巡检|品检')),
)
EXPERIENCE_QUESTIONS = {
    'factory': '您有工厂经验吗？',
    'sales': '您有销售经验吗？',
    'service': '您有客服经验吗？',
    'warehouse': '您有仓库或质检经验吗？',
}


def screening_guidance(snapshot, messages, sources=()):
    """Ask job-specific screening questions instead of generic small talk."""
    recent = ' '.join(str(message.get('text') or '') for message in messages[-12:])
    job_text = ' '.join(str(snapshot.get(key) or '') for key in
                        ('job_title', 'knowledge_position', 'job_id'))
    family = next((name for name, pattern in JOB_FAMILY_RULES if pattern.search(job_text)), '')
    questions = []
    locations = [str(snapshot.get(key) or '') for key in ('work_district', 'work_location')]
    for source in sources:
        if source.get('library') != 'jobs' or source.get('company') != snapshot.get('job_id'):
            continue
        locations.extend(re.findall(
            r'(?:工作地点|工作地址|上班地点|厂址)\s*[:：是为在]?\s*([\u4e00-\u9fff]{2,30})',
            source.get('text') or ''))
    districts = set()
    for location in locations:
        location = re.sub(r'^.*?省', '', location)
        if location.count('市') > 1 or ('市' in location and not location.endswith('市')):
            location = location.split('市', 1)[1]
        match = re.match(r'^([\u4e00-\u9fff]{1,6}?(?:区|县|市))', location)
        if match and not match[1].endswith(('园区', '厂区', '小区')):
            districts.add(match[1])
    if len(districts) == 1 and not re.search(r'工作地点|上班地点|地址|在哪|哪儿|通勤|远不远', recent):
        questions.append(f'您能接受在{next(iter(districts))}上班吗？')
    if not re.search(r'离职|在职|待业|目前没上班|刚辞职|已经辞职', recent):
        questions.append('您目前是离职状态吗？')
    if not re.search(r'经验|做过|干过|没做过|没干过', recent):
        questions.append(EXPERIENCE_QUESTIONS.get(family, '您之前做过相关岗位吗？'))
    if (len(questions) < 3 and family in ('factory', 'warehouse')
            and not re.search(r'倒班|夜班|白班|班次|排班', recent)):
        questions.append('您能接受倒班吗？')
    return questions[0] if questions else ''


def guide_after_fallback(request, result):
    if result.get('action') != 'reply':
        return result
    prior = request.get('recent_reply_rounds', [])[:2]
    groups = result.get('items') or [result]
    if (sum(round_.get('includes_fallback', False) for round_ in prior) != 1
            or any(round_.get('topic_guided') for round_ in prior)
            or not any((group.get('handoff') or {}).get('source') == 'knowledge_gap'
                       for group in groups)):
        return result
    dialogue = request['snapshot'].get('messages') or []
    recent = ' '.join(message.get('text', '') for message in dialogue[-12:]
                      if message.get('role') == 'candidate')
    if re.search(r'只想知道|就想知道|别问|不用问|不用介绍|不用了|不考虑|不用说别的|先回答', recent):
        return result
    if any(re.search(r'[？?]', segment) for segment in result['segments']):
        return result
    guidance = screening_guidance(request['snapshot'], dialogue, result.get('sources') or ())
    if not guidance:
        return result
    return dict(append_guidance(result, guidance), topic_guided=True)


def finalize_reply(snapshot, result):
    if result.get('verbatim_fallback'):
        return result
    groups = result.get('items') or [result]
    dialogue = [message for message in snapshot.get('messages') or []
                if message.get('role') in ('candidate', 'recruiter')]
    seen = ([message['text'] for message in dialogue[-8:]
             if message.get('role') == 'recruiter']
            if dialogue and dialogue[-1].get('role') == 'recruiter' else [])
    kept = []
    for group in groups:
        segments = []
        for text in group.get('segments') or [group.get('text') or '']:
            if text and not any(similar_reply(text, previous) for previous in seen):
                segments.append(text)
                seen.append(text)
        if segments:
            kept.append(dict(group, segments=segments, text=' '.join(segments)))
    if not kept:
        notes = result.get('handoffs') or []
        if notes:
            notes = [dict(note, reason='重复话术已省略，本题已跳过', ignored=True) for note in notes]
            return {'action': 'skip', 'reason': 'duplicate_reply',
                    'handoff': notes[0], 'handoffs': notes}
        return {'action': 'skip', 'reason': 'duplicate_reply'}
    greeting = '' if any(g.get('semantic_receipt') for g in kept) else first_greeting(snapshot)
    if greeting:
        body = list(kept[0]['segments'])
        if re.match(r'^(?:你好|您好)', body[0]):
            body[0] = re.sub(r'^(?:你好|您好)[，,！!\s]*', '', body[0])
            full_name = str(snapshot.get('candidate_name') or '').strip()
            if full_name:
                body[0] = re.sub(r'^' + re.escape(full_name) + r'(?:[，,！!\s]+|$)', '', body[0])
            name = greeting.split('，', 1)[1] if '，' in greeting else ''
            if name and body[0].startswith(name):
                body[0] = body[0][len(name):].lstrip('，,！! ')
            else:
                body[0] = re.sub(
                    r'^[\u4e00-\u9fffA-Za-z·]{1,12}(?:先生|女士|女生|师傅)[，,！!\s]*',
                    '', body[0])
            body = [text for text in body if text]
        first = [greeting] + body
        kept[0].update(segments=first, text=' '.join(first))
    segments = [text for group in kept for text in group['segments']]
    if any(len(text) > 300 for text in segments):
        note = {'question': '', 'source': 'agent_handoff',
                'reason': '单条回复超过发送长度'}
        notes = [*(result.get('handoffs') or []), note]
        return {'action': 'manual', 'text': note['reason'], 'handoff': note, 'handoffs': notes}
    if not snapshot.get('candidate_gender'):
        def strip_salutation(text):
            return re.sub(
                r'^[\u4e00-\u9fffA-Za-z·]{1,4}(?:先生|女士|女生)[，,！!\s]*', '',
                text or '').strip()
        for group in kept:
            if group.get('verbatim_fallback'):
                continue
            group['segments'] = [part for part in
                                 (strip_salutation(text) for text in group['segments'])
                                 if part]
            group['text'] = ' '.join(group['segments'])
        segments = [part for group in kept for part in group['segments']]
    segments = deduplicate_reply_segments(segments, max_wechat=1)
    output = dict(result, segments=segments, text=' '.join(segments))
    if result.get('items'):
        output['items'] = kept
        if any(g.get('verbatim_fallback') for g in kept):
            output['verbatim_fallback'] = True
        for group in kept:
            receipt = group.get('semantic_receipt')
            if receipt and any(part in segments and (not receipt['invited'] or '微信' in part)
                               for part in group['segments']):
                output['semantic_receipt'] = receipt
                break
        if any(group.get('suppress_contact_exchange') for group in kept):
            output['suppress_contact_exchange'] = True
    return output
