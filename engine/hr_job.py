"""Compile HR Markdown into detached run JSON; never execute document text."""
import hashlib
import json
from pathlib import Path
import re
import workspace_paths


class ConfigError(ValueError):
    pass


HEADINGS = ('一、列表卡片', '二、电子简历', '三、其他配置')
SETTINGS = ('单简历查看时间（为期望平均值）', '查看十人后休息', '同事几天以上可打招呼', '三句招呼（关闭为单句）', 'AI优缺点判断')
SETTING_ALIASES = {
    'AI总评': SETTINGS[4],
    '单简历查看时间（不足时补足）': SETTINGS[0],
    '单简历查看时间不低于': SETTINGS[0],
    '连续招呼五次后额外休息': SETTINGS[1],
    '同事几天以上可打招呼（填 0 为不判断同事）': SETTINGS[2],
    '同事几天以上可打招呼（填0为不判断同事）': SETTINGS[2],
    '沟通率筛选': '沟通Boss门槛',
    '沟通率未知处理': '沟通Boss未知处理',
}
OVERALL_REVIEW = '减分至合格线后AI整体复盘'
PASS_REVIEW = '过及格线就进行AI整体复盘'
LOCATION_FILTER = '偏好地点筛选'
INTENT_FILTER = '求职意愿筛选'
ANALYZER_ABSENT_POLICY = '无牛人分析器处理'
COMMUNICATION_BOSS_FILTER = '沟通Boss门槛'
COMMUNICATION_BOSS_UNKNOWN = '沟通Boss未知处理'
TEXT_SECTIONS = ('AI整体复盘规则', '偏好地点筛选')


def is_hr(text):
    return not text.lstrip('\ufeff').startswith('---') and bool(re.search(r'^# +\S', text, re.M))


def clean(text):
    text = re.sub(r'<!--.*?-->', '', text, flags=re.S)
    lines = []
    for line in text.splitlines():
        line = re.sub(r'^\s*(?:>\s*)?(?:[-*]\s+)?', '', line).strip()
        if line and not line.startswith(('注释：', '注释:', '说明：', '说明:', '备注：', '备注:')):
            lines.append(line)
    return '\n'.join(lines)


def words(text):
    from misjudgment_review import unmark
    text = unmark(text)
    result = [w.strip() for w in re.split(r'[、，,；;\n]+', text) if w.strip()]
    if any(w in ('xx', 'XX', '…', '...', '{{关键词}}') for w in result):
        raise ConfigError('请把示例词替换为实际词语，或直接留空')
    return list(dict.fromkeys(result))


def positive(text, grouped):
    groups, plain, formula = {}, [], None
    for line in clean(text).splitlines():
        rule = re.fullmatch(r'(?:匹配方式|组合)\s*[：:]\s*(.*)', line)
        label = re.fullmatch(r'([A-Za-z][0-9]*)(?:组|词库)?\s*[：:]\s*(.*)', line)
        if rule:
            if formula is not None:
                raise ConfigError('匹配方式不能重复')
            formula = rule[1]
        elif label:
            key = label[1].upper()
            if key in groups or not words(label[2]):
                raise ConfigError('分组词库不能重名或留空')
            groups[key] = words(label[2])
        else:
            plain.append(line)
    if groups:
        if plain or not grouped:
            raise ConfigError('列表初筛只填词语；简历分组词库请每组单独一行')
    else:
        values = words('\n'.join(plain))
        groups = {'A': values} if values else {}
    if formula is None:
        terms = [[key] for key in groups]
    else:
        formula = re.sub(r'\s+', '', formula).upper().replace('＋', '+').replace('／', '/')
        terms = [part.split('/') for part in formula.split('+')]
        if any(not re.fullmatch(r'[A-Z][0-9]*', key) or key not in groups for term in terms for key in term):
            raise ConfigError('匹配方式请使用已填写的词库名称以及 +、/，例如 A1+B1/B2')
        if set(key for term in terms for key in term) != set(groups):
            raise ConfigError('匹配方式须包含所有已填写词库')
    return dict(groups=groups, terms=terms)


def duration(value, label, days=False):
    match = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(秒|分钟|分|天)', value)
    if not match or (days != (match[2] == '天')):
        raise ConfigError(f'{label}请填写非负数字和正确单位')
    number = float(match[1]) * (60 if match[2] in ('分钟', '分') else 1)
    if number > (3650 if days else 86400):
        raise ConfigError(f'{label}数值过大，请检查单位')
    return number


def parse(text):
    if len(text.encode('utf-8')) > 1024*1024:
        raise ConfigError('岗位文件超过1MiB')
    titles = re.findall(r'^# +(.+?)\s*$', text, re.M)
    if len(titles) != 1 or '{{' in titles[0]:
        raise ConfigError('请在第一行填写实际岗位名称')
    sections, current, sub = {}, None, None
    for line in text.splitlines():
        location_switch = re.fullmatch(r'##\s*偏好地点筛选\s*[：:]\s*(开|关)\s*', line)
        if location_switch:
            if current != HEADINGS[2]:raise ConfigError('偏好地点筛选开关请放在其他配置中')
            sections[current].setdefault(None, []).append(LOCATION_FILTER+'：'+location_switch[1])
            continue
        heading = re.fullmatch(r'##\s*([^#].+?)\s*[：:]?\s*', line)
        item = re.fullmatch(r'### +([123])\.\s*(初筛词库|减分词库|否决词库|误判复诊)\s*', line)
        if heading:
            current, sub = heading[1].rstrip('：:').strip(), None
            if current not in (*HEADINGS, *TEXT_SECTIONS) or current in sections:
                raise ConfigError('请保留模板的三个板块，且不要重复')
            sections[current] = {}
        elif item:
            if current not in HEADINGS[:2] or not ((item[1], item[2]) in (('1', '初筛词库'), ('2', '减分词库')) or (current == HEADINGS[0] and (item[1], item[2]) == ('2', '否决词库')) or (current == HEADINGS[1] and (item[1], item[2]) == ('3', '误判复诊'))):
                raise ConfigError('词库小标题与模板不一致')
            sub = '减分词库' if item[2] == '否决词库' else item[2]
            if sub in sections[current]:
                raise ConfigError('词库小标题不能重复')
            sections[current][sub] = []
        elif line.startswith('###'):
            raise ConfigError('请保留模板中的词库小标题')
        elif current:
            sections[current].setdefault(sub, []).append(line)
    if not set(HEADINGS) <= set(sections):
        raise ConfigError('请保留列表卡片、电子简历、其他配置三个板块')
    config = dict(format='hr-job/v1', position=titles[0])
    for title, stage in zip(HEADINGS[:2], ('list', 'resume')):
        part = sections[title]
        if not {'初筛词库', '减分词库'} <= set(part) or clean('\n'.join(part.get(None, []))):
            raise ConfigError('请在对应初筛词库和减分词库小标题下填写词语')
        config[stage] = positive('\n'.join(part['初筛词库']), stage == 'resume')
        config[stage]['negative'] = words(clean('\n'.join(part['减分词库'])))
        if stage == 'resume':
            review = clean('\n'.join(part.get('误判复诊', []))) or '开'
            if review not in ('开', '关'):
                raise ConfigError('误判复诊请填写“开”或“关”')
            config[stage]['misjudgment_review'] = review == '开'
    settings = {}
    for line in clean('\n'.join(sections[HEADINGS[2]].get(None, []))).splitlines():
        match = re.fullmatch(r'(.+?)\s*[：:]\s*(.*)', line)
        label = SETTING_ALIASES.get(match[1], match[1]) if match else None
        if not match or label not in (*SETTINGS, OVERALL_REVIEW, PASS_REVIEW, LOCATION_FILTER,
                                      INTENT_FILTER, ANALYZER_ABSENT_POLICY,
                                      COMMUNICATION_BOSS_FILTER, COMMUNICATION_BOSS_UNKNOWN) or label in settings:
            raise ConfigError('其他配置名称与模板不一致，或重复填写')
        settings[label] = match[2]
    settings.setdefault(SETTINGS[0], '30 秒')
    settings.setdefault(OVERALL_REVIEW, '开')
    settings.setdefault(SETTINGS[4], '关')
    settings.setdefault(PASS_REVIEW, '关')
    # Missing in old documents/snapshots means the pre-switch behavior remains.
    settings.setdefault(LOCATION_FILTER, '开')
    settings.setdefault(INTENT_FILTER, '关')
    settings.setdefault(ANALYZER_ABSENT_POLICY, '符合')
    settings.setdefault(COMMUNICATION_BOSS_FILTER, '0%')
    settings.setdefault(COMMUNICATION_BOSS_UNKNOWN, '符合')
    if set(settings) != set(SETTINGS) | {
        OVERALL_REVIEW, PASS_REVIEW, LOCATION_FILTER,
        INTENT_FILTER, ANALYZER_ABSENT_POLICY,
        COMMUNICATION_BOSS_FILTER, COMMUNICATION_BOSS_UNKNOWN,
    }:
        raise ConfigError('请填写其他配置中的设置项')
    if settings[SETTINGS[3]] not in ('开', '关'):
        raise ConfigError('三句招呼请填写“开”或“关”')
    if settings[OVERALL_REVIEW] not in ('开', '关'):
        raise ConfigError(OVERALL_REVIEW+'请填写“开”或“关”')
    if settings[SETTINGS[4]] not in ('开', '关') or settings[PASS_REVIEW] not in ('开', '关'):
        raise ConfigError('AI优缺点判断及达标复盘请填写“开”或“关”')
    if settings[LOCATION_FILTER] not in ('开', '关'):raise ConfigError('偏好地点筛选开关请填写“开”或“关”')
    config.update(average_seconds=duration(settings[SETTINGS[0]], SETTINGS[0]),
                  rest_seconds=duration(settings[SETTINGS[1]], SETTINGS[1]),
                  coworker_days=duration(settings[SETTINGS[2]], SETTINGS[2], True),
                  greeting_mode='triple' if settings[SETTINGS[3]] == '开' else 'single')
    config['minimum_seconds'] = config['average_seconds']
    config['coworker_zero_disables'] = True
    config['rest_after_greetings'] = 5
    config['overall_review'] = settings[OVERALL_REVIEW] == '开'
    config['ai_total_review'] = settings[SETTINGS[4]] == '开'
    config['overall_review_on_pass'] = settings[PASS_REVIEW] == '开'
    config['preferred_location_filter_enabled'] = settings[LOCATION_FILTER] == '开'
    config['intent_filter_enabled'] = settings[INTENT_FILTER] != '关'
    config['intent_preferences'] = words(settings[INTENT_FILTER]) if config['intent_filter_enabled'] else []
    if config['intent_filter_enabled'] and any(
            value not in ('一般', '较强', '强', '很强')
            for value in config['intent_preferences']):
        raise ConfigError('求职意愿筛选只支持“一般”“较强”“强”和“很强”')
    if settings[ANALYZER_ABSENT_POLICY] not in ('符合', '放弃'):
        raise ConfigError('无牛人分析器处理请填写“符合”或“放弃”')
    config['analyzer_absent_policy'] = 'pass' if settings[ANALYZER_ABSENT_POLICY] == '符合' else 'skip'
    rate_value = re.sub(r'\s+', '', settings[COMMUNICATION_BOSS_FILTER].strip())
    config['communication_boss_filter_enabled'] = rate_value not in ('关', '0', '0%', '0％', '')
    if config['communication_boss_filter_enabled']:
        rate_match = re.fullmatch(r'(\d{1,3}(?:\.\d+)?)\s*(?:%|％)?', rate_value)
        if not rate_match or not 0 <= float(rate_match[1]) <= 100:
            raise ConfigError('沟通Boss门槛请填写“关”或 0–100 的百分位，例如 90')
        config['communication_boss_minimum'] = float(rate_match[1])
    else:
        config['communication_boss_minimum'] = 0.0
    if settings[COMMUNICATION_BOSS_UNKNOWN] not in ('符合', '放弃'):
        raise ConfigError('沟通Boss未知处理请填写“符合”或“放弃”')
    config['communication_boss_unknown_policy'] = 'pass' if settings[COMMUNICATION_BOSS_UNKNOWN] == '符合' else 'skip'
    config['overall_review_rules'] = clean('\n'.join(sections.get(TEXT_SECTIONS[0], {}).get(None, [])))
    import preferred_locations
    config['preferred_locations'] = preferred_locations.parse_config(clean('\n'.join(sections.get(TEXT_SECTIONS[1], {}).get(None, []))))
    return config


def metadata(profile):
    profile = Path(profile)
    path = workspace_paths.migrate_metadata(profile)
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.is_file() else {}


def fields(profile, text=None):
    profile = Path(profile)
    config = parse(text if text is not None else profile.read_text(encoding='utf-8-sig'))
    meta = metadata(profile)
    company = meta.get('company') or re.sub(r'^\d+\s+', '', profile.parent.name)
    identity = 'project-'+hashlib.sha256(f"{company}\0{config['position']}".encode()).hexdigest()[:16]
    return dict(schema='boss-greeting-profile/v1', company=company, position=config['position'],
                candidate_namespace=meta.get('candidate_namespace') or meta.get('project_id') or identity,
                evaluation_mode='resume', trigger_policy='hr_job', greeting_mode=config['greeting_mode'], approval='approved')


def snapshot(profile):
    text = Path(profile).read_text(encoding='utf-8-sig')
    config = parse(text)
    return dict(hr_job_config=config,
                hr_config_sha256=hashlib.sha256(json.dumps(config, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
                namespace=fields(profile, text)['candidate_namespace'], policy='hr_job', mode='resume',
                greeting_mode=config['greeting_mode'], browser_target='boss_electron', pdf_required=False,
                list_prefilter=True, ai_pros_cons=config['ai_total_review'], short_view_wait=True, coworker_skip_wait_exempt=True,
                release_policy=1410, current_rules=20261115, view_wait_policy=3, coworker_notice_policy=1,
                csv_reports=False, ocr_highlights=True, page_layout_policy=1, review_policy_version=151)


def match(config, text, grouped):
    from recruiting_rules import positive_hits
    hits = [dict(h, group=key) for key, values in config['groups'].items() for h in positive_hits(text, values)]
    negative = positive_hits(text, config['negative'])
    found = {h['group'] for h in hits}
    qualified = all(any(key in found for key in term) for term in config['terms']) if grouped else bool(found)
    if not config['groups']:
        qualified = True
    return dict(eligible=qualified and not negative, positive_eligible=qualified, hits=hits, negative_hits=negative)


def keyword_score(config, result):
    count = len({h['word'].casefold() for h in result['hits']})
    grouped = len(config['groups']) >= 2
    multi = len({h['group'] for h in result['hits']}) >= 2
    threshold = 70 if len(config['terms']) >= 2 else 60
    before = min(100, 70+max(0, count-2)*2 if multi else 60 if grouped else 60+max(0, count-1)*2) if count else (60 if not config['groups'] else 0)
    negatives = {h['word'].casefold() for h in result['negative_hits']}
    return dict(score=max(0, before-10*len(negatives)), score_before_experience=before,
                negative_penalty=10*len(negatives), qualifying_score=threshold)


def list_assessment(rules, payload):
    config = rules['hr_job_config']['list']
    text = payload.get('raw_text') or (payload.get('card') or {}).get('readable_text') or ''
    result = match(config, text, False)
    readable = bool(text.strip()) or not (config['groups'] or config['negative'])
    if rules.get('current_rules'):
        new_veto = rules.get('review_policy_version', 0) >= 151
        if new_veto:
            # A list veto is literal occurrence, independent of positive-word
            # negation heuristics, and never subtracts from the list score.
            result['negative_hits'] = [dict(word=word, quote=text) for word in config['negative']
                                       if result['positive_eligible'] and word.casefold() in text.casefold()]
        scores = keyword_score(config, dict(result, negative_hits=[]) if new_veto else result)
        veto = new_veto and bool(result['negative_hits'])
        return dict(result, **scores, configured=True, readable=readable,
                    vetoed=veto, eligible=readable and result['positive_eligible'] and not veto and scores['score'] >= scores['qualifying_score'])
    return dict(result, configured=True, readable=readable, eligible=readable and result['eligible'])


def assessment(rules, payload):
    if payload.get('evaluation_stage') == 'list':
        result = list_assessment(rules, payload)
        return dict(result, eligible=False, score=0, requirements={}, trigger='list_prefilter')
    text = payload.get('keyword_text') or ''
    source = (payload.get('resume_evidence') or {}).get('ocr_text')
    if source:
        try:
            text = Path(source).read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError):
            text = ''
    config = rules['hr_job_config']['resume']
    result = match(config, text, True)
    complete = payload.get('read_complete') is True and bool(text.strip())
    count = len({h['word'].casefold() for h in result['hits']})
    multi = len({h['group'] for h in result['hits']}) >= 2
    grouped = len(config['groups']) >= 2
    score = min(100, 70+max(0, count-2)*2 if multi else 60 if grouped else 60+max(0, count-1)*2) if count else 0
    summary = ('命中跳过词：'+'、'.join(h['word'] for h in result['negative_hits']) if result['negative_hits'] else
               '命中词：'+'、'.join(h['word'] for h in result['hits']) if count else
               '未设置简历初筛词库' if not config['groups'] else '未满足简历词库条件')
    calculated = dict(result, eligible=complete and result['eligible'], score=score, scoring_complete=complete,
                requirements={}, trigger=('hr_job' if result['eligible'] else ('hr_job_positive_miss' if not count else 'hr_job_ineligible')) if complete else 'score_incomplete',
                score_before_experience=score, experience_penalty=0, preference_penalty=0,
                direct_channels=['hr_job'] if complete and result['eligible'] else [], method='direct_rule', summary=summary)
    if rules.get('current_rules'):
        scores = keyword_score(config, result)
        eligible = complete and result['positive_eligible'] and scores['score'] >= scores['qualifying_score']
        calculated.update(scores, eligible=eligible, direct_channels=['hr_job'] if eligible else [])
        if complete and eligible:
            calculated['trigger'] = 'hr_job'
        elif complete and not result['positive_eligible']:
            if not count:
                calculated.update(trigger='hr_job_positive_miss', summary='电子简历未命中正向词库关键词（0分）')
            else:
                calculated.update(trigger='hr_job_group_incomplete', summary='电子简历未满足正向词库全部必选分组；'+summary)
        elif complete and result['positive_eligible'] and not eligible:
            if result['negative_hits']:
                calculated.update(trigger='negative_below_threshold', summary='命中减分词后低于合格线：'+str(scores['score'])+'分；'+summary)
            else:
                calculated.update(trigger='hr_job_below_threshold', summary='规则分值低于合格线：'+str(scores['score'])+'分；'+summary)
        if rules.get('review_policy_version', 0) >= 151:
            import candidate_preferences
            intent = candidate_preferences.evaluate_intent(
                rules['hr_job_config'].get('intent_filter_enabled', False),
                rules['hr_job_config'].get('intent_preferences', []), text)
            calculated['intent_decision'] = intent
            rate = candidate_preferences.evaluate_communication_boss(
                rules['hr_job_config'].get('communication_boss_filter_enabled', False),
                rules['hr_job_config'].get('communication_boss_minimum', 0),
                rules['hr_job_config'].get('communication_boss_unknown_policy', 'pass'), text)
            calculated['communication_boss_decision'] = rate
            analyzer_absent = not candidate_preferences.analyzer_present(text)
            analyzer_policy = rules['hr_job_config'].get('analyzer_absent_policy', 'pass')
            calculated['analyzer_decision'] = dict(
                state='absent' if analyzer_absent else 'present',
                policy='pass' if analyzer_absent and analyzer_policy == 'pass' else 'skip' if analyzer_absent else 'normal',
                reason=('无牛人分析器，按符合处理' if analyzer_absent and analyzer_policy == 'pass'
                        else '无牛人分析器，按规则放弃' if analyzer_absent else '牛人分析器存在'),
            )
            rejected = False
            if analyzer_absent and analyzer_policy == 'skip':
                calculated.update(eligible=False, direct_channels=[], trigger='analyzer_absent',
                                  summary='无牛人分析器，按岗位配置放弃')
                rejected = True
            elif intent['state'] in ('mismatch', 'unknown'):
                calculated.update(eligible=False, direct_channels=[], trigger='intent_'+intent['state'],
                                  summary=intent['reason'])
                rejected = True
            elif rate['state'] in ('mismatch', 'unknown'):
                calculated.update(eligible=False, direct_channels=[], trigger='communication_boss_'+rate['state'],
                                  summary=rate['reason'])
                rejected = True
            if not rejected:
                import preferred_locations
                place = preferred_locations.evaluate(rules['hr_job_config'], payload)
                calculated['location_decision'] = place
                if place['state'] in ('mismatch', 'unknown'):
                    calculated.update(eligible=False, direct_channels=[], trigger='location_'+place['state'],
                                      summary=place['reason'])
            if analyzer_absent and analyzer_policy == 'pass' and (
                    rules['hr_job_config'].get('intent_filter_enabled')
                    or rules['hr_job_config'].get('communication_boss_filter_enabled')):
                calculated['summary'] = '无牛人分析器（按符合处理）；' + str(calculated.get('summary', ''))
        import overall_review
        if calculated.get('trigger') not in (
                'intent_mismatch', 'intent_unknown',
                'communication_boss_mismatch', 'communication_boss_unknown',
                'location_mismatch', 'location_unknown', 'analyzer_absent'):
            calculated = overall_review.apply(rules, payload, calculated)
    return calculated
