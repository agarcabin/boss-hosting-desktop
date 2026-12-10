"""Compact summaries with bounded, non-executing legacy JSON parsing."""
import json
import re
def words(hits):
    result=[]
    def visit(value,depth=0):
        if depth>8:return
        if isinstance(value,dict):
            word=value.get('word') or value.get('company')
            if isinstance(word,str) and word and word not in result:result.append(word)
            for key in ('hits','evidence','direct_evidence','matches'):
                if key in value:visit(value[key],depth+1)
        elif isinstance(value,list):
            for item in value[:1000]:visit(item,depth+1)
    visit(hits)
    return result


def summary(hits):
    values=words(hits)
    return '命中词：'+'、'.join(values) if values else '未命中关键词'


def legacy(value):
    text=str(value or '').strip()
    if not (re.match(r'^直接规则命中\s*[:：]',text) or text.startswith(('[{','{"'))):return None
    raw=re.sub(r'^直接规则命中\s*[:：]\s*','',text)
    if len(raw)>200000:return []
    try:return words(json.loads(raw))
    except (ValueError,TypeError,RecursionError):return []

def display(value,hits=None):
    values=words(hits);old=legacy(value)
    if old is not None:
        values=values or old
        return '命中词：'+'、'.join(values) if values else '规则命中，历史证据待解析'
    text=str(value or '')
    if values and text.strip().startswith('命中词：'):return '命中词：'+'、'.join(values)
    return text

def visible(hits,*fallback):
    if words(hits):return summary(hits)
    for value in fallback:
        if value:return display(value)
    return ''


def grouped(hits):
    groups={key:[] for key in ('A','B')}
    for hit in hits if isinstance(hits,list) else []:
        if not isinstance(hit,dict):continue
        group=str(hit.get('group','')).upper()
        word=hit.get('word') or hit.get('company')
        if group in groups and isinstance(word,str) and word and word not in groups[group]:groups[group].append(word)
    populated=[key for key,values in groups.items() if values]
    if len(populated)==1:
        return '词库：'+'、'.join(groups[populated[0]])
    if len(populated)>1:
        return '；'.join(key+'组：'+('、'.join(values) if values else '未命中') for key,values in groups.items())
    return '、'.join(words(hits)) or '未命中'


def reason(decision, eligibility=None, sent=False, coworker=None):
    eligibility = eligibility if isinstance(eligibility, dict) else {}
    hits = eligibility.get('hits', [])
    if not isinstance(hits, list):
        hits = []

    if sent and words(hits):
        return summary(hits)

    coworker = coworker if isinstance(coworker, dict) else {}
    if coworker.get('action') == 'skip':
        greeting_at = str(coworker.get('first_greeting_at') or '').strip()
        suffix = f'（{greeting_at}）' if greeting_at else ''
        return f'沟通率：7 天内同事已沟通{suffix}'

    location = eligibility.get('location_decision')
    if isinstance(location, dict) and location.get('state') == 'mismatch':
        observed = str(location.get('observed') or '').strip()
        return f'地点不符：现居{observed}，未命中岗位地点清单' if observed else '地点不符：未命中岗位地点清单'

    intent = eligibility.get('intent_decision')
    if isinstance(intent, dict) and intent.get('state') == 'below_threshold':
        detail = str(intent.get('reason') or '求职意愿未达岗位门槛').strip()
        return f'求职意愿：{detail}'

    communication = eligibility.get('communication_boss_decision')
    if isinstance(communication, dict) and communication.get('state') == 'below_threshold':
        detail = str(communication.get('reason') or '沟通率未达岗位门槛').strip()
        return f'沟通率：{detail}'

    negative_hits = eligibility.get('negative_hits')
    if isinstance(negative_hits, list) and negative_hits:
        values = '、'.join(words(negative_hits))
        penalty = int(eligibility.get('negative_penalty') or 0)
        return f'减分：{values}（-{penalty}）' if penalty else f'减分：{values}'

    trigger = str(eligibility.get('trigger') or '').strip()
    if trigger == 'ai_overall_review':
        detail = str(eligibility.get('ai_review_reason') or 'AI 综合判断不适合').strip()
        return f'AI 综合判断：{detail}'
    if trigger == 'list_prefilter':
        return '列表预筛：未命中岗位关键词'
    if trigger == 'coworker_unknown':
        return '同事沟通记录：无法判断'
    if trigger == 'score_incomplete':
        return '评分：材料未完整读取'

    detail = (
        eligibility.get('reason')
        or eligibility.get('ai_review_reason')
        or eligibility.get('read_warning')
        or eligibility.get('resume_save_error')
    )
    if detail:
        return str(detail).strip()
    if words(hits):
        return summary(hits)
    return '无可列示原因'
