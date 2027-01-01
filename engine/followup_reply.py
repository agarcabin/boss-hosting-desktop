"""Follow-up reply engine and daily/post-greeting scheduler for Boss Hosting Desktop.

Implements:
- Three-state BOSS chat sidebar parsing (``[已读]`` -> ``peer_read_unreplied``,
  ``[送达]`` -> ``sent_unread`` direct zero-click skip, no prefix -> ``we_unreplied``).
- Automatic left-chat-list pagination (scroll back to top, multi-page downward scroll
  with cross-page dedup, pinned-row exclusion, date-boundary stop, and bottom detection).
- Unconditional full chat history scraping & cloud sync on every opened dialog.
- Gentle re-engagement / WeChat-nudge follow-up generation for ``peer_read_unreplied``
  with anti-repeat guardrails (same-day dedup, consecutive follow-up guard, decline guard,
  polite farewell closing guard, and in-dialog delivered secondary guard).
- Standard RAG reply for ``we_unreplied``.
- Automatic Task 1 WeChat -> Phone -> Resume exchange trigger + post-reply chat re-sync.
- Safe daily scheduled trigger (``HH:MM`` with ``YYYY-MM-DD`` dedup and busy queuing)
  and graceful cancellation via ``followup.stop``, sharing ``_boss_ui_lock`` and strict
  CAPTCHA / anomaly freeze redlines.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any, Callable
import uuid

from adapters import boss_electron as be
import anomaly_monitor as anomaly_mod
import config_provider as cfg_mod
import electron_auto_reply as ear
import llm_client
import state_paths

CN_TZ = timezone(timedelta(hours=8))

DEFAULT_FOLLOWUP_CONFIG: dict[str, Any] = {
    "date_range": "today",
    "reply_peer_read_unreplied": True,
    "reply_we_unreplied": True,
    "followup_before_greeting": False,
    "followup_after_greeting": True,
    "followup_at_time_enabled": False,
    "followup_at_time": "18:00",
    "followup_interval_enabled": False,
    "followup_interval_hours": 2,
}

_CONTEXT_REASONS = {
    "shift_mismatch": "班次不匹配，岗位无法满足候选人的上班时间要求",
    "work_type_mismatch": "用工形式不匹配，岗位不提供候选人要求的工作形式",
    "requirements_mismatch": "对话中已明确岗位条件不合适",
    "candidate_declined": "候选人已明确表示不考虑该岗位",
    "candidate_hired": "候选人已说明找到工作",
    "contact_refused": "候选人明确要求不再联系",
    "closing_farewell_dialogue": "已礼貌结束沟通",
}
_DECLINE = re.compile(
    r"(?:^|[，,。！!、])(?:好的?|嗯|哦|那|我|这份工作|这个岗位|这边|暂时?|就|还是|谢谢|不好意思)*"
    r"(?:不考虑|不用了|不感兴趣|不需要了|不[去做]了?|不想做了?|算了|不太?合适|不接受|没兴趣)"
    r"(?:了|啦|啊|哈|吧|哦|谢谢[你您]?|不好意思)*(?:$|[，,。！!、])"
    r"|太远了?不想[去做]|不考虑(?:这个|这份)(?:岗位|工作)"
)
_QUESTION = re.compile(r"[?？]|(?:吗|么|呢)[啊呀哦。！!~～]*$|是不是|能不能|可不可以|行不行|有没有|哪里不|是否")
_REOPEN = re.compile(
    r"还招|还要人|还有(?:别的|其他|其它)|怎么|如何|多少|几点|在哪|哪里|什么时候|能否|想(?:再)?(?:了解|问|咨询|报名|应聘|面试|试试)"
    r"|(?:可以|能|愿意|接受|考虑)(?:上班|轮班|倒班|上?[夜晚白]班|面试|入职|去试试)|(?:班|时间|岗位)(?:我)?也?(?:可以|能)接受"
    r"|(?:我|现在|也)(?:可以|能)接受|(?:发|给)我.{0,6}(?:地址|位置|详情)|^(?:地址|位置|工资|待遇|薪资|工作时间|联系方式)[。！!]*$"
    r"|(?:倒班|轮班|夜班|白班)(?:我)?(?:也|现在)?(?:可以了|没问题|能上|可以上)|(?:安排|预约|参加)面试"
)
_ACK = re.compile(r"(?:好的?|好吧|嗯|哦|噢|行|了解了?|知道了?|明白了?|收到|谢谢[您你]?|感谢|[。！!？?，,~～])+")
_SHIFT_REQUEST = re.compile(
    r"(?:只|固定|纯|不想|不能|不接受|上不了|不方便|没法上|想上|想做).{0,8}(?:班|白天|晚上|点)"
    r"|选(?:择)?(?:班|时间)|长白班|常白班|(?:晚上|白天|下午).{0,8}兼职|[一二三四五六七八九十\d]点(?:后|到|以后|之后|才)|\d{1,2}[:：]\d\d"
)
_SHIFT_LIMIT = re.compile(
    r"(?:不能|不可以|不让|没法|无法)(?:自己|只)?选(?:择)?(?:一个|某个)?(?:班|时间)"
    r"|(?:白班.{0,5}夜班|早晚班|白夜班).{0,5}都(?:得|要|需要)上"
    r"|(?:必须|一定要|只能|需要|要)(?:上)?(?:两班倒|倒班|轮班|白夜班)|(?:我们|这个岗位|岗位|这边)(?:是|实行)?两班倒"
)
_INCOMPATIBLE = re.compile(
    r"(?:时间|班次|条件|要求|薪资|工资|距离|年龄|岗位|专业|经验)(?:上|这块|确实|也|就)?(?:不太?合适|不太?匹配|不符(?:合)?|对不上|不允许|达不到|没法满足)"
    r"|不符合(?:我们|这个岗位|岗位|招聘)?(?:的)?(?:要求|条件)|(?:这个岗位|我们这边|您这边|那就|那确实)不太?合适"
    r"|^(?:那|确实|实在|我们|这边|您|你|就)*不太?(?:合适|匹配|符合)(?:了|啊|哈|哦|呀|。|！)*$"
)
# Require both a question about applying and an explicit negative answer.
# Never infer a decision from a number or from a profile.
_APPLICATION_QUESTION = re.compile(
    r"(?:虚(?:岁|[0-9])|周岁|年龄|未满|没满|未成年|才满|刚满|月满|岁|学历|毕业证|没有经验|没经验|无经验|应届生|在校生)"
    r"|^(?:我|这样|这种情况)*(?:能|可以|能不能|可不可以)(?:应聘|报名|入职|面试|来做|进厂)|(?:还|能)招吗"
)
_TIME_CONFLICT = re.compile(r"(?:班次|上班时间|工作时间)(?:不太?合适|不太?匹配|对不上)")
_CONDITIONAL = re.compile(r"如果|假如|要是|不是不|并非|的话")
_DENIED = re.compile(r"(?:^|[，,。])(?:那|这个|这样|这边|就|确实)*(?:不太行|不行|不可以|安排不了|没办法安排|满足不了|没有)(?:的|啊|呀|哦|哈|了|吧|呢|。|！|!)*$")


def _shift_conflict(request: str, answer: str) -> bool:
    if not _SHIFT_REQUEST.search(request) or re.search(r"不(?:需要|用|要求)(?:轮班|倒班)|可以安排|可以固定", answer):
        return False
    if _DENIED.search(answer) or _SHIFT_LIMIT.search(answer):
        return True
    for shift in ("白班", "夜班", "晚班", "早班"):
        if re.search(r"(?:不能上?|上不了|不想上|没法上|不接受)" + shift, request):
            return bool(re.search(r"(?:必须|一定要|需要|只能|都要)上?" + shift, answer))
        if shift in request and re.search(r"(?:没有|不招|不提供)(?:固定|纯|长|常)?" + shift, answer):
            return not re.search(r"不能|不想|上不了|不接受", request)
    if "白班" in request and re.search(r"(?:只有|只能上|只招)(?:晚班|夜班)", answer):
        return True
    if ("晚班" in request or "夜班" in request) and re.search(r"(?:只有|只能上|只招)白班", answer):
        return True
    return False


def followup_context_reason(messages: list[dict[str, Any]]) -> str:
    """Replay the actual dialogue. Only a new candidate inquiry can reopen a closed turn."""
    reason = ""
    request = ""
    recruiter_turn = ""
    prior_denial = False
    for msg in messages:
        role = msg.get("role")
        if role not in ("candidate", "recruiter") or (msg.get("kind") or "text") != "text":
            continue
        text = re.sub(r"\s+", "", str(msg.get("text") or ""))
        if not text or _ACK.fullmatch(text):
            continue
        question = bool(_QUESTION.search(text))
        if role == "candidate":
            if re.search(r"别再?联系|不要再?联系|不用再?联系|请勿(?:联系|打扰)|别再?打扰", text):
                reason = "contact_refused"
            elif prior_denial and ear.is_denial_reminder(
                    text if recruiter_turn or not request else request + "\n" + text):
                reason = "requirements_mismatch"
            elif question or (_REOPEN.search(text) and not re.search(
                    r"不想|不愿|不接受|不考虑|不能|不可以|没法|无法|不方便|接受不了|不去|不了解|不需要|不感兴趣|算了", text)):
                reason = ""
            elif re.search(r"^(?:我|已经?|现在|刚)*(?:找到新?工作[了啦]?|入职了|有工作了|找到[了啦]$)", text):
                reason = "candidate_hired"
            elif _DECLINE.search(text) and not (
                re.search(r"微信|电话|简历|换微|加微", recruiter_turn + text)
                and re.search(r"不用了|不需要了|算了|不接受", text)
                and not re.search(r"不考虑|没兴趣|不感兴趣|不想做", text)
            ):
                reason = "candidate_declined"
            elif re.search(r"(?:不接受|不能上?|上不了|没法上|不想上)(?:倒班|轮班|夜班|白班)", text) and _shift_conflict(text, recruiter_turn):
                reason = "shift_mismatch"
            elif _INCOMPATIBLE.search(text) and not _CONDITIONAL.search(text):
                reason = "shift_mismatch" if _TIME_CONFLICT.search(text) else "requirements_mismatch"
            request = text if recruiter_turn or not request else (request + "，" + text)[-300:]
            recruiter_turn = ""
            continue

        # Acknowledgements, recruiter prompts and system cards never reset a decision.
        recruiter_turn = (recruiter_turn + "，" + text)[-300:]
        if reason and reason != "closing_farewell_dialogue":
            continue
        if question or _CONDITIONAL.search(text) or "也可以选" in text:
            continue
        negative_answer = ear.is_negative_answer(text)
        prior_denial = prior_denial or negative_answer
        if _shift_conflict(request, text):
            reason = "shift_mismatch"
        elif (("兼职" in request and re.search(r"不招兼职|没有兼职|不接受兼职|只招全职|只要全职", text))
              or ("短期" in request and re.search(r"不招短期|只招长期|只要长期", text))) and not re.search(
                  r"不(?:要|做|找|考虑)(?:兼职|短期)|全职也可以|长期也可以", request):
            reason = "work_type_mismatch"
        elif _TIME_CONFLICT.search(text):
            reason = "shift_mismatch"
        elif _INCOMPATIBLE.search(text) or (
            _APPLICATION_QUESTION.search(request) and negative_answer
        ):
            reason = "requirements_mismatch"
        elif is_recruiter_closing_message(text):
            reason = "closing_farewell_dialogue"
    return reason


_RECRUITER_FOLLOWUP_NUDGE_RE = re.compile(
    r"刚才(?:给您)?发|看到吗|有看到|已读(?:消息|没回)|还没回|还考虑|方便看|加(?:一下|个|下)?微(?![博软信度波笑妙粒])|加(?:一下|个|下)?微信|换(?:一下|个|下)?微|发您参考|发您.{0,6}实拍|随时联系|方便的话|有(?:什么|啥)顾虑|担心哪方面|哪里不放心"
)

# Explicit polite closing / farewell / soft-rejection endings sent by our recruiter.
_RECRUITER_CLOSING_FAREWELL_RE = re.compile(
    r"打扰您了|打扰到您了?|打扰了|打扰啦|就不打扰了|先不打扰|不打扰您?了"
    r"|(?:非常)?(?:抱歉|不好意思)打扰(?!一?下)"
    r"|祝您?工作顺利|祝您找到满意|祝您?生活愉快|祝您?一切顺利|祝您?前程似锦|祝好|再见|拜拜"
    r"|暂时不太合适|暂不合适|不太合适|不太符合|暂不符合|暂不匹配|目前不太匹配|不太匹配"
    r"|年龄超出|超出年龄范围"
    r"|有合适的再联系您?|后续有合适岗位再联系|以后有机会再合作"
    r"|感谢您的回复[，,、\s]*先不打扰"
)

# Guard against false positives on polite openers, apologies before continuing, or questions/invitations.
_RECRUITER_OPENING_OR_CONTINUATION_RE = re.compile(
    r"[?？]"
    r"|打扰一?下"
    r"|方便(?:加|发|看|留|聊|问|沟通|把)"
    r"|可以(?:加|发|看|留|聊|问)"
    r"|加(?:一下|个|下)?微(?:信)?"
    r"|发(?:份|个|下)?简历"
    r"|考虑(?:一下|下|吗)"
    r"|哪里(?:不太合适|不合适|不符合|不匹配)"
    r"|请问"
    r"|(?:吗|呢)[！!。.~～]*$"
)


def is_recruiter_closing_message(text: str) -> bool:
    """Return True when a recruiter message is an explicit polite farewell or rejection closing."""
    clean = " ".join(str(text or "").split()).strip()
    if not clean:
        return False
    if _RECRUITER_OPENING_OR_CONTINUATION_RE.search(clean):
        return False
    return bool(_RECRUITER_CLOSING_FAREWELL_RE.search(clean))


def is_closing_farewell_dialogue(messages: list[dict[str, Any]]) -> bool:
    """Return True only when the last valid message is from our recruiter and the trailing 1-2
    consecutive recruiter messages clearly end the conversation politely.

    If the candidate sent any new message after our closing remark (so the last message is from
    ``candidate``), this returns False so normal follow-up/reply still runs.
    """
    dialogue = [
        m
        for m in (messages or [])
        if m.get("role") in ("candidate", "recruiter") and str(m.get("text") or "").strip()
    ]
    if not dialogue or dialogue[-1].get("role") != "recruiter":
        return False

    trailing_recruiter: list[str] = []
    for msg in reversed(dialogue):
        if msg.get("role") != "recruiter":
            break
        trailing_recruiter.append(" ".join(str(msg.get("text") or "").split()).strip())
        if len(trailing_recruiter) >= 2:
            break
    trailing_recruiter.reverse()

    latest_text = trailing_recruiter[-1]
    if _RECRUITER_OPENING_OR_CONTINUATION_RE.search(latest_text):
        return False
    if is_recruiter_closing_message(latest_text):
        return True
    if len(trailing_recruiter) == 2:
        combined = "，".join(trailing_recruiter)
        if is_recruiter_closing_message(combined):
            return True
    return False

_CONCERN_INQUIRY_RE = re.compile(
    r"顾虑|担心|犹豫|不放心|拿不准|不清楚|疑问|想了解|想确认|考虑哪|哪方面|卡在|介意|不合适|纠结|还有哪"
)

_PEER_READ_CONCERN_WECHAT_TEMPLATES: tuple[str, ...] = (
    "看您已读没回，是有啥顾虑吗？{supplement}方便加个微信？发您车间实拍看看",
    "看您还没回，主要担心哪方面？{supplement}方便加微信发您岗位详情看看吗？",
    "对岗位有啥顾虑都可以先问我。{supplement}加个微信发您现场实拍参考下？",
)
_PEER_READ_CONCERN_GENTLE_TEMPLATES: tuple[str, ...] = (
    "看您已读没回，是有啥顾虑吗？{supplement}有担心的地方随时问我",
    "看您还没回，主要担心哪方面？{supplement}细节都可以跟您对一下",
    "对岗位还有啥顾虑尽管说。{supplement}我帮您核实清楚",
)

_CONTEXT_TOPIC_SUPPLEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"工资|薪资|底薪|发薪|多少钱|综合|绩效|计件"), "薪资和发薪日都能给您列清楚。"),
    (re.compile(r"住|宿舍|吃|餐|食堂|食宿"), "吃住和宿舍环境都有实拍。"),
    (re.compile(r"白班|夜班|倒班|班次|工时|几点|加班|休息|月休"), "班次和工时都能提前对清楚。"),
    (re.compile(r"地址|在哪|位置|远|通勤|交通|厂址|地点"), "上班定位和通勤都能发您看。"),
    (re.compile(r"经验|年龄|学历|体检|面试|入职|要求"), "没经验也能带，入职很简单。"),
)


def _extract_peer_read_context_supplement(
    dialogue: list[dict[str, Any]],
    *,
    job_title: str = "",
) -> str:
    """Derive a brief, spoken-HR job/context supplement (10-18 chars) from recent chat and job title."""
    recent_cand = " ".join(str(m.get("text") or "") for m in dialogue[-8:] if m.get("role") == "candidate")
    recent_all = " ".join(str(m.get("text") or "") for m in dialogue[-8:])
    for text_scope in (recent_cand, recent_all):
        if not text_scope.strip():
            continue
        for pat, supplement in _CONTEXT_TOPIC_SUPPLEMENTS:
            if pat.search(text_scope):
                return supplement
    clean_job = " ".join(str(job_title or "").split()).strip()
    if clean_job and clean_job not in ("岗位", "职位", "当前对话岗位"):
        short_job = clean_job.split("+")[-1].strip() if "+" in clean_job else clean_job
        if len(short_job) > 10:
            short_job = short_job[:10]
        return f"{short_job}班次吃住都能细对。"
    return "薪资班次和吃住都能跟您细对。"


_DELIVERED_STATUS_VALUES: frozenset[str] = frozenset({
    "delivered",
    "sent_unread",
    "送达",
    "已送达",
    "[送达]",
    "【送达】",
    "［送达］",
    "[已送达]",
    "【已送达】",
    "［已送达］",
})
_READ_STATUS_VALUES: frozenset[str] = frozenset({"read", "已读", "[已读]", "【已读】", "［已读］"})


def is_dialog_last_recruiter_message_delivered(dialog: dict[str, Any] | None) -> bool:
    """Secondary in-dialog guard: return True when our latest bubble is still marked as delivered (送达)."""
    if not isinstance(dialog, dict):
        return False
    source_msgs = list(dialog.get("messages") or [])
    if not source_msgs:
        source_msgs = list(dialog.get("all_messages") or [])
    dialogue = [
        m
        for m in source_msgs
        if isinstance(m, dict)
        and m.get("role") in ("candidate", "recruiter")
        and (str(m.get("text") or "").strip() or str(m.get("card_text") or "").strip())
    ]
    if not dialogue or dialogue[-1].get("role") != "recruiter":
        return False
    last_status = str(dialogue[-1].get("delivery_status") or "").strip().lower()
    if last_status in _DELIVERED_STATUS_VALUES:
        return True
    if last_status in _READ_STATUS_VALUES:
        return False
    dlg_status = str(dialog.get("last_recruiter_delivery_status") or "").strip().lower()
    if dlg_status in _DELIVERED_STATUS_VALUES:
        return True
    if dlg_status in _READ_STATUS_VALUES:
        return False
    if str(dialog.get("selected_row_followup_state") or "").strip() == "sent_unread":
        return True
    return False


def _date_range_label_zh(date_range: str) -> str:
    norm = str(date_range or "today").strip().lower()
    labels = {
        "today": "今日",
        "yesterday": "昨日",
        "recent_3d": "近三日",
        "recent_7d": "近七日",
        "all": "全部",
    }
    if norm in labels:
        return labels[norm]
    if ".." in norm:
        parts = [p.strip() for p in norm.split("..", 1)]
        if len(parts) == 2 and parts[0] and parts[1]:
            return f"{parts[0]} 至 {parts[1]}"
    return norm or "今日"


def _stable_conversation_key(row: dict[str, Any]) -> str:
    native_cid = str(row.get("native_conversation_id") or "").strip()
    if native_cid:
        return native_cid
    cid = str(row.get("conversation_id") or "").strip()
    if cid:
        return cid
    name = " ".join(str(row.get("candidate_name") or "").split()).strip()
    job = " ".join(str(row.get("job_title") or "").split()).strip()
    date_s = " ".join(str(row.get("date") or "").split()).strip()
    preview = " ".join(str(row.get("preview") or "").split()).strip()
    return f"row-{name}|{job}|{date_s}|{preview}"


def _page_signature(rows: list[dict[str, Any]]) -> tuple[str, ...]:
    return tuple(_stable_conversation_key(r) for r in (rows or []) if isinstance(r, dict))


def _invoke_scroll_down(
    scroll_fn: Callable[..., Any],
    *,
    boost: bool = False,
    rows: list[dict[str, Any]] | None = None,
    known_titles: tuple[str, ...] = (),
) -> Any:
    try:
        return scroll_fn(
            direction="down",
            step_ratio=0.72,
            boost=boost,
            rows=rows,
            known_job_titles=known_titles,
        )
    except TypeError:
        return scroll_fn(direction="down")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".followup-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def read_followup_config(provider: cfg_mod.ConfigProvider) -> dict[str, Any]:
    """Read follow-up + scheduling settings from ConfigProvider with safe defaults."""
    raw_settings: dict[str, Any] = {}
    try:
        raw_settings = dict((provider.get_settings() or {}).get("settings") or {})
    except Exception:
        raw_settings = {}

    date_range_raw = str(raw_settings.get("followup_date_range") or DEFAULT_FOLLOWUP_CONFIG["date_range"]).strip().lower()
    try:
        date_range = cfg_mod.validate_followup_date_range(date_range_raw)
    except ValueError:
        date_range = DEFAULT_FOLLOWUP_CONFIG["date_range"]

    at_time = str(raw_settings.get("followup_at_time") or DEFAULT_FOLLOWUP_CONFIG["followup_at_time"]).strip()
    try:
        at_time = cfg_mod.validate_followup_at_time(at_time)
    except ValueError:
        at_time = DEFAULT_FOLLOWUP_CONFIG["followup_at_time"]

    interval_enabled = raw_settings.get("followup_interval_enabled") is True
    try:
        hours = cfg_mod.validate_followup_interval_hours(raw_settings.get("followup_interval_hours", 2))
    except ValueError:
        interval_enabled, hours = False, 2

    return {
        "followup_interval_enabled": interval_enabled,
        "followup_interval_hours": hours,
        "date_range": date_range,
        "reply_peer_read_unreplied": bool(
            raw_settings.get("followup_reply_peer_read_unreplied", DEFAULT_FOLLOWUP_CONFIG["reply_peer_read_unreplied"])
        ),
        "reply_we_unreplied": bool(
            raw_settings.get("followup_reply_we_unreplied", DEFAULT_FOLLOWUP_CONFIG["reply_we_unreplied"])
        ),
        "followup_before_greeting": bool(raw_settings.get("followup_before_greeting", False)),
        "followup_after_greeting": bool(
            raw_settings.get("followup_after_greeting", DEFAULT_FOLLOWUP_CONFIG["followup_after_greeting"])
        ),
        "followup_at_time_enabled": bool(
            raw_settings.get("followup_at_time_enabled", DEFAULT_FOLLOWUP_CONFIG["followup_at_time_enabled"])
        ),
        "followup_at_time": at_time,
    }


def save_followup_config(provider: cfg_mod.ConfigProvider, patch: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and persist follow-up & scheduling settings via ConfigProvider."""
    src: dict[str, Any] = {}
    if isinstance(patch, dict):
        if isinstance(patch.get("config"), dict):
            src.update(patch["config"])
        if isinstance(patch.get("followup_config"), dict):
            src.update(patch["followup_config"])
        for k, v in patch.items():
            if k not in ("config", "followup_config"):
                src[k] = v

    settings_patch: dict[str, Any] = {}
    key_map = {
        "date_range": "followup_date_range",
        "followup_date_range": "followup_date_range",
        "reply_peer_read_unreplied": "followup_reply_peer_read_unreplied",
        "followup_reply_peer_read_unreplied": "followup_reply_peer_read_unreplied",
        "reply_we_unreplied": "followup_reply_we_unreplied",
        "followup_reply_we_unreplied": "followup_reply_we_unreplied",
        "followup_before_greeting": "followup_before_greeting",
        "followup_after_greeting": "followup_after_greeting",
        "followup_at_time_enabled": "followup_at_time_enabled",
        "followup_at_time": "followup_at_time",
        "followup_interval_enabled": "followup_interval_enabled",
        "followup_interval_hours": "followup_interval_hours",
    }
    for in_key, out_key in key_map.items():
        if in_key not in src or src[in_key] is None:
            continue
        val = src[in_key]
        if out_key == "followup_date_range":
            settings_patch[out_key] = cfg_mod.validate_followup_date_range(val)
        elif out_key == "followup_interval_hours":
            settings_patch[out_key] = cfg_mod.validate_followup_interval_hours(val)
        elif out_key == "followup_interval_enabled" and type(val) is not bool:
            raise ValueError("invalid_followup_interval_enabled")
        elif out_key == "followup_at_time":
            settings_patch[out_key] = cfg_mod.validate_followup_at_time(val)
        else:
            settings_patch[out_key] = bool(val)

    if settings_patch:
        provider.save_settings(settings_patch=settings_patch)
    return read_followup_config(provider)


def _allows_followup(mapping: dict[str, Any]) -> bool:
    # Legacy rows followed the auto-reply switch. Explicit opt-outs always win.
    return bool(mapping.get("mapped")) and mapping.get("auto_followup", mapping.get("reply_enabled")) is True


def compute_backfill_digest(conv_id: str, date_text: str, preview: str) -> str:
    """Compute a stable digest from conversation id + sidebar date + preview summary."""
    seed = f"{str(conv_id or '').strip()}|{str(date_text or '').strip()}|{' '.join(str(preview or '').split())}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]


_STOP_PROACTIVE = frozenset({
    "requirements_mismatch", "work_type_mismatch", "shift_mismatch",
    "candidate_declined", "candidate_hired", "contact_refused",
})


def _pause_key(owner: str, item: dict[str, Any]) -> str:
    # Only cache an actual conversation. A title or a display name alone can collide.
    native = str(item.get("native_conversation_id") or "").strip()
    job = " ".join(str(item.get("job_title") or "").split())
    if not owner or not native or not job or job in be._PLACEHOLDER_CHAT_JOB_TITLES:
        return ""
    return hashlib.sha256("\x1f".join((owner, native, job)).encode()).hexdigest()


class FollowUpStateStore:
    """Persistent state for read-only backfill dedup, same-day follow-up guard, and daily scheduler dedup."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else state_paths.followup_state_path()
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {
            "proactive_pauses": {},
            "backfill_digests": {},
            "followup_sent": {},
            "scheduler": {
                "last_scheduled_date": "",
                "last_scheduled_time": "",
                "last_scheduled_triggered_at": "",
            },
        }
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self.path.is_file():
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict):
                    if isinstance(raw.get("backfill_digests"), dict):
                        self._data["backfill_digests"] = dict(raw["backfill_digests"])
                    if isinstance(raw.get("followup_sent"), dict):
                        self._data["followup_sent"] = dict(raw["followup_sent"])
                    if isinstance(raw.get("proactive_pauses"), dict):
                        self._data["proactive_pauses"] = {
                            k: v for k, v in raw["proactive_pauses"].items()
                            if isinstance(v, str) and v in _STOP_PROACTIVE
                        }
                    if isinstance(raw.get("scheduler"), dict):
                        self._data["scheduler"].update(raw["scheduler"])
            except Exception:
                pass

    def _save(self) -> None:
        with self._lock:
            for bucket in ("backfill_digests", "followup_sent", "proactive_pauses"):
                d = self._data.get(bucket)
                if isinstance(d, dict) and len(d) > 2000:
                    keys = list(d.keys())[:-1500]
                    for k in keys:
                        d.pop(k, None)
            with contextlib.suppress(Exception):
                _atomic_write_json(self.path, self._data)

    def paused_reason(self, owner: str, row: dict[str, Any]) -> str:
        with self._lock:
            return self._data["proactive_pauses"].get(_pause_key(owner, row), "")

    def observe_dialog(self, owner: str, dialog: dict[str, Any]) -> None:
        key = _pause_key(owner, dialog)
        if not key or dialog.get("identity_ambiguous") or dialog.get("native_identity_conflict"):
            return
        messages = dialog.get("messages") or []
        reason = followup_context_reason(messages)
        with self._lock:
            paused = self._data["proactive_pauses"]
            if reason in _STOP_PROACTIVE:
                if paused.get(key) == reason:
                    return
                paused[key] = reason
            elif not reason and key in paused:
                # A partial viewport, read receipt or acknowledgement cannot lift the pause.
                inquiry = ear.extract_latest_candidate_question(messages)
                if not inquiry or ear.is_denial_reminder(inquiry) or _ACK.fullmatch(inquiry):
                    return
                if not (_QUESTION.search(inquiry) or _REOPEN.search(inquiry)):
                    return
                del paused[key]
            else:
                return
            self._save()

    def is_backfilled(self, conv_key: str, digest: str) -> bool:
        with self._lock:
            entry = (self._data.get("backfill_digests") or {}).get(conv_key)
            return isinstance(entry, dict) and entry.get("digest") == digest

    def mark_backfilled(self, conv_key: str, digest: str, *, now_iso: str) -> None:
        with self._lock:
            self._data.setdefault("backfill_digests", {})[conv_key] = {
                "digest": digest,
                "updated_at": now_iso,
            }
            self._save()

    def get_followup_sent(self, conv_key: str) -> dict[str, Any] | None:
        with self._lock:
            entry = (self._data.get("followup_sent") or {}).get(conv_key)
            return dict(entry) if isinstance(entry, dict) else None

    def mark_followup_sent(self, conv_key: str, *, local_date: str, now_iso: str, turn_fp: str) -> None:
        with self._lock:
            bucket = self._data.setdefault("followup_sent", {})
            prev = bucket.get(conv_key) if isinstance(bucket.get(conv_key), dict) else {}
            bucket[conv_key] = {
                "last_date": local_date,
                "last_at": now_iso,
                "last_turn_fp": turn_fp,
                "count": int(prev.get("count") or 0) + 1,
            }
            self._save()

    def scheduler_info(self) -> dict[str, str]:
        with self._lock:
            sched = self._data.get("scheduler") or {}
            return {
                "last_scheduled_date": str(sched.get("last_scheduled_date") or ""),
                "last_scheduled_time": str(sched.get("last_scheduled_time") or ""),
                "last_scheduled_triggered_at": str(sched.get("last_scheduled_triggered_at") or ""),
            }

    def mark_scheduled_triggered(self, *, local_date: str, scheduled_time: str, now_iso: str) -> None:
        with self._lock:
            self._data["scheduler"] = {
                "last_scheduled_date": local_date,
                "last_scheduled_time": scheduled_time,
                "last_scheduled_triggered_at": now_iso,
            }
            self._save()


def check_peer_read_followup_guard(
    *,
    messages: list[dict[str, Any]],
    sent_record: dict[str, Any] | None,
    today_date: str,
    turn_fp: str,
) -> tuple[bool, str]:
    """Return ``(allowed, skip_reason)`` for a ``peer_read_unreplied`` conversation."""
    if isinstance(sent_record, dict):
        if str(sent_record.get("last_date") or "") == today_date:
            return False, "already_followed_up_today"
        if turn_fp and str(sent_record.get("last_turn_fp") or "") == turn_fp:
            return False, "no_new_candidate_reply_since_followup"

    dialogue = [m for m in (messages or []) if m.get("role") in ("candidate", "recruiter") and str(m.get("text") or "").strip()]
    if not dialogue:
        return False, "no_messages_extracted"

    reason = followup_context_reason(dialogue)
    if reason:
        return False, reason

    # Guard against sending back-to-back follow-up nudges when our last 2 messages are already recruiter messages
    # and the latest one is already a follow-up/contact nudge.
    if len(dialogue) >= 2 and dialogue[-1]["role"] == "recruiter" and dialogue[-2]["role"] == "recruiter":
        if _RECRUITER_FOLLOWUP_NUDGE_RE.search(str(dialogue[-1].get("text") or "")):
            return False, "consecutive_followup_guard"

    return True, "ok"


def select_peer_read_followup_template(
    dialogue: list[dict[str, Any]],
    *,
    has_candidate_contact: bool,
    job_title: str = "",
) -> str:
    """Pick a contextual, non-repetitive peer-read follow-up: ask concerns + light job supplement + WeChat nudge."""
    recruiter_texts = [str(m.get("text") or "") for m in dialogue if m.get("role") == "recruiter"]
    raw_pool = _PEER_READ_CONCERN_GENTLE_TEMPLATES if has_candidate_contact else _PEER_READ_CONCERN_WECHAT_TEMPLATES
    supplement = _extract_peer_read_context_supplement(dialogue, job_title=job_title)
    pool = tuple(tpl.format(supplement=supplement) for tpl in raw_pool)
    try:
        import cloud as cloud_mod

        sim_fn = cloud_mod.similar_reply
    except Exception:
        sim_fn = lambda a, b: a.strip() == b.strip()

    for phrase in pool:
        if not any(sim_fn(phrase, prev) for prev in recruiter_texts[-8:]):
            return phrase
    return pool[0]


class FollowUpController:
    """Backend follow-up reply controller + daily/post-greeting scheduler."""

    def __init__(
        self,
        *,
        boss_adapter: be.BossElectronAdapter,
        anomaly_monitor: anomaly_mod.AnomalyMonitor,
        platform_client: Any,
        config_provider: cfg_mod.ConfigProvider,
        auto_reply_controller: ear.ElectronAutoReplyController,
        ui_lock: threading.RLock | None = None,
        state_path: Path | None = None,
        on_log: Callable[[str, str], None] | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        on_health_alert: Callable[[dict[str, Any]], None] | None = None,
        is_busy_fn: Callable[[], bool] | None = None,
        clock_fn: Callable[[], datetime] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        max_scroll_pages: int = 30,
        max_conversations: int = 120,
    ) -> None:
        self.boss = boss_adapter
        self.anomaly_monitor = anomaly_monitor
        self.platform_client = platform_client
        self.provider = config_provider
        self.auto_reply = auto_reply_controller
        self.ui_lock = ui_lock or auto_reply_controller.ui_lock
        self.state_store = FollowUpStateStore(path=state_path)
        self.auto_reply.on_followup_dialog = self.state_store.observe_dialog
        self._on_log = on_log
        self._on_event = on_event
        self._on_health_alert = on_health_alert
        self._is_busy_fn = is_busy_fn
        self._clock = clock_fn or (lambda: datetime.now(CN_TZ))
        self._sleep = sleep_fn
        self.max_scroll_pages = max(1, int(max_scroll_pages))
        self.max_conversations = max(1, int(max_conversations))

        self._state_lock = threading.RLock()
        self._state: str = "idle"  # idle | running | stopping | completed | stopped | frozen | error
        self._run_id: str = ""
        self._trigger: str = ""
        self._started_at: str = ""
        self._active_since: float | None = None
        self._finished_at: str = ""
        self._current_candidate: str = ""
        self._current_job_title: str = ""
        self._current_stage: str = "idle"
        self._message: str = "跟进回复待机中"
        self._stop_reason: str = ""
        self._active_alert: dict[str, Any] | None = None
        self._stats: dict[str, int] = self._empty_stats()
        self._context_skips: dict[str, int] = {}
        self._cancel_event: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._schedule_lock = threading.Lock()
        self.interval_session_fn: Callable[[], str] = lambda: ""
        self._interval_key = ("", 0)
        self._interval_due_at = 0.0
        self.interval_pending = False
        self._pending_scheduled: bool = False
        self._pending_scheduled_date: str = ""
        self._pending_scheduled_time: str = ""

    @staticmethod
    def _empty_stats() -> dict[str, int]:
        return {
            "pages_scanned": 0,
            "scanned": 0,
            "in_range": 0,
            "opened": 0,
            "history_synced": 0,
            "replied_we_unreplied": 0,
            "replied_peer_read": 0,
            "skipped_sent_unread": 0,
            "backfilled_sent_unread": 0,
            "backfill_skipped_dedup": 0,
            "exchange_triggered": 0,
            "exchange_succeeded": 0,
            "skipped": 0,
            "handoffs": 0,
            "errors": 0,
        }

    def _now_local(self) -> datetime:
        dt = self._clock()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=CN_TZ)
        return dt.astimezone(CN_TZ)

    def _log(self, level: str, message: str) -> None:
        clean = llm_client.redact_pii(str(message or ""))
        if self._on_log is not None:
            with contextlib.suppress(Exception):
                self._on_log(level, clean)

    def get_config(self) -> dict[str, Any]:
        return read_followup_config(self.provider)

    def save_config(self, patch: dict[str, Any] | None) -> dict[str, Any]:
        updated = save_followup_config(self.provider, patch)
        self._log(
            "info",
            (
                f"跟进配置已保存：date_range={updated['date_range']} "
                f"peer_read={updated['reply_peer_read_unreplied']} we_unreplied={updated['reply_we_unreplied']} "
                f"after_greeting={updated['followup_after_greeting']} "
                f"at_time={updated['followup_at_time'] if updated['followup_at_time_enabled'] else 'off'}"
            ),
        )
        return updated

    def active_seconds(self) -> int:
        with self._state_lock:
            return max(0, int(time.monotonic() - self._active_since)) if self._active_since is not None else 0

    def is_running(self) -> bool:
        with self._state_lock:
            return bool(
                self._state in ("running", "stopping")
                # The final progress callback must publish the terminal status.
                # Other callers still need to wait for that callback to drain.
                or (self._thread is not None and self._thread is not threading.current_thread()
                    and self._thread.is_alive())
            )

    def status(self) -> dict[str, Any]:
        cfg = self.get_config()
        sched = self.state_store.scheduler_info()
        with self._state_lock:
            payload: dict[str, Any] = {
                "ok": True,
                "state": self._state,
                "run_id": self._run_id,
                "trigger": self._trigger,
                "started_at": self._started_at,
                "finished_at": self._finished_at,
                "current_candidate": self._current_candidate,
                "current_job_title": self._current_job_title,
                "current_stage": self._current_stage,
                "message": self._message,
                "stop_reason": self._stop_reason,
                "config": cfg,
                "stats": dict(self._stats),
                "context_skips": dict(self._context_skips),
                "scheduler": {
                    "followup_before_greeting": cfg["followup_before_greeting"],
                    "followup_after_greeting": cfg["followup_after_greeting"],
                    "followup_at_time_enabled": cfg["followup_at_time_enabled"],
                    "followup_at_time": cfg["followup_at_time"],
                    "followup_interval_enabled": cfg["followup_interval_enabled"],
                    "followup_interval_hours": cfg["followup_interval_hours"],
                    "pending_interval": self.interval_pending,
                    "last_scheduled_date": sched["last_scheduled_date"],
                    "last_scheduled_triggered_at": sched["last_scheduled_triggered_at"],
                    "pending_scheduled": self._pending_scheduled,
                },
            }
            if self._active_alert is not None:
                payload["active_alert"] = dict(self._active_alert)
            return payload

    def _emit_progress(
        self,
        *,
        stage: str | None = None,
        candidate: str | None = None,
        job_title: str | None = None,
        message: str | None = None,
        state: str | None = None,
        stop_reason: str | None = None,
        active_alert: dict[str, Any] | None = None,
    ) -> None:
        with self._state_lock:
            if stage is not None:
                self._current_stage = stage
            if candidate is not None:
                self._current_candidate = candidate
            if job_title is not None:
                self._current_job_title = job_title
            if message is not None:
                self._message = message
            if state is not None:
                self._state = state
            if stop_reason is not None:
                self._stop_reason = stop_reason
            if active_alert is not None:
                self._active_alert = active_alert
        snap = self.status()
        if self._on_event is not None:
            with contextlib.suppress(Exception):
                self._on_event("event.followup_progress", snap)

    # ------------------------------------------------------------------ Scheduling (Task 4)

    def check_scheduled_trigger(self, *, now_dt: datetime | None = None,
                                greeting_boundary: bool = False) -> dict[str, Any]:
        """The timer and a greeting boundary may race. Claim at most one round."""
        with self._schedule_lock:
            return self._check_schedule(now_dt, greeting_boundary)

    def _check_schedule(self, now_dt, greeting_boundary):
        cfg = self.get_config()
        local_now = now_dt.astimezone(CN_TZ) if (now_dt is not None and now_dt.tzinfo is not None) else (
            now_dt.replace(tzinfo=CN_TZ) if now_dt is not None else self._now_local()
        )
        session = self.interval_session_fn() if cfg.get("followup_interval_enabled") else ""
        hours = cfg.get("followup_interval_hours", 2)
        now = local_now.timestamp()
        if self._interval_key != (session, hours):
            self._interval_key = (session, hours)
            self._interval_due_at = now + hours * 3600
        self.interval_pending = bool(session and now >= self._interval_due_at)
        daily_enabled = bool(cfg.get("followup_at_time_enabled"))
        if not daily_enabled:
            with self._state_lock:
                self._pending_scheduled = False
        if not self.interval_pending and (greeting_boundary or not daily_enabled):
            return {"triggered": False, "queued": False, "reason": "interval_wait" if session else "disabled"}

        if (
            self.platform_client is not None
            and bool(getattr(self.platform_client, "is_authenticated", False))
            and not bool(getattr(self.platform_client, "offline_mode", False))
            and bool(getattr(self.platform_client, "is_guest", False))
        ):
            return {"triggered": False, "queued": False, "reason": "guest_blocked"}

        active_al = self.anomaly_monitor.active_alert_dict()
        wl_check_fn = getattr(self.anomaly_monitor, "window_lost_check_enabled", None)
        wl_enabled = bool(wl_check_fn()) if callable(wl_check_fn) else True
        if active_al is not None and not (str(active_al.get("code") or "") == "window_lost" and not wl_enabled):
            return {"triggered": False, "queued": False, "reason": "anomaly_active"}

        today_str = local_now.strftime("%Y-%m-%d")
        target = str(cfg.get("followup_at_time") or "18:00")
        done = self.state_store.scheduler_info()["last_scheduled_date"] == today_str
        daily_due = daily_enabled and not done and local_now.strftime("%H:%M") >= target
        if not daily_due:
            with self._state_lock:
                self._pending_scheduled = False
            if not self.interval_pending:
                return {"triggered": False, "queued": False,
                        "reason": "already_triggered_today" if done else "before_scheduled_time"}

        busy = self.is_running() or (not greeting_boundary and self._is_busy_fn and self._is_busy_fn())
        if busy or not self.ui_lock.acquire(blocking=False):
            if daily_due:
                with self._state_lock:
                    self._pending_scheduled = True
                    self._pending_scheduled_date = today_str
                    self._pending_scheduled_time = target
            return {"triggered": False, "queued": True,
                    "reason": "queued_waiting_idle" if busy else "queued_ui_lock_busy"}

        self.ui_lock.release()
        # A daily and interval deadline reached together share a traversal. A
        # failed/already-running start must not consume either deadline.
        result = self.start(trigger="scheduled" if daily_due else "interval")
        started = bool(result.get("ok") and not result.get("already_running"))
        if started:
            if daily_due:
                self.state_store.mark_scheduled_triggered(
                    local_date=today_str, scheduled_time=target,
                    now_iso=local_now.replace(microsecond=0).isoformat(),
                )
            if session:
                self._interval_due_at = now + hours * 3600
            self.interval_pending = False
            with self._state_lock:
                self._pending_scheduled = False
                self._pending_scheduled_date = self._pending_scheduled_time = ""
            self._log("info", "开始每日定时跟进" if daily_due else f"开始循环跟进（每 {hours} 小时）")
        return {"triggered": started, "queued": not started,
                "reason": "started" if started else str(result.get("reason") or "start_failed"),
                "status": result}

    def on_hosting_idle_boundary(self, *, now_dt: datetime | None = None) -> bool:
        """If a scheduled follow-up was queued while hosting/self-check was busy, run it now."""
        with self._state_lock:
            has_pending = self._pending_scheduled
        if not has_pending:
            return False
        res = self.check_scheduled_trigger(now_dt=now_dt)
        return bool(res.get("triggered"))

    # ------------------------------------------------------------------ Start / Stop Lifecycle

    def start(
        self,
        *,
        overrides: dict[str, Any] | None = None,
        trigger: str = "manual",
        on_finished: Callable[[dict[str, Any]], None] | None = None,
        elapsed_before: int = 0,
    ) -> dict[str, Any]:
        """Start a background follow-up reply round."""
        # Resolve before launching the worker, so it cannot borrow a later selection.
        scope_fn = getattr(self, "scope_fn", None)
        scope = scope_fn() if scope_fn is not None else None
        base_cfg = self.get_config()
        effective_cfg = dict(base_cfg)
        if trigger == "interval":
            # Bind before the worker waits on the UI lock. A stop/new session
            # must invalidate this round even if its first operation is delayed.
            effective_cfg["_interval_session"] = self._interval_key[0]
        if isinstance(overrides, dict):
            if overrides.get("date_range") is not None:
                effective_cfg["date_range"] = cfg_mod.validate_followup_date_range(overrides["date_range"])
            if overrides.get("reply_peer_read_unreplied") is not None:
                effective_cfg["reply_peer_read_unreplied"] = bool(overrides["reply_peer_read_unreplied"])
            if overrides.get("reply_we_unreplied") is not None:
                effective_cfg["reply_we_unreplied"] = bool(overrides["reply_we_unreplied"])

        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                st = self.status()
                st["already_running"] = True
                return st

            cancel_ev = threading.Event()
            run_id = f"followup-{uuid.uuid4().hex[:12]}"
            self._cancel_event = cancel_ev
            if self.hosting_stop_event is not None and self.hosting_stop_event.is_set():
                cancel_ev.set()
            self._run_id = run_id
            self._trigger = str(trigger or "manual")
            self._active_since = time.monotonic() - elapsed_before
            self._started_at = self._now_local().replace(microsecond=0).isoformat()
            self._finished_at = ""
            self._current_candidate = ""
            self._current_job_title = ""
            self._current_stage = "scanning"
            self._message = f"正在启动跟进回复（范围：{_date_range_label_zh(effective_cfg['date_range'])}）"
            self._stop_reason = ""
            self._active_alert = None
            self._stats = self._empty_stats()
            self._context_skips = {}
            self._state = "running"

            def _worker() -> None:
                # During an interval round the standalone reply poll must not
                # change chat selection or scroll position between candidates.
                guard = self.auto_reply._using_reply_scope(scope) if scope is not None else contextlib.nullcontext()
                with guard, self.ui_lock if trigger == "interval" else contextlib.nullcontext():
                    result = self.run_once(
                        config_override=effective_cfg,
                        trigger=self._trigger,
                        cancel_event=cancel_ev,
                        run_id=run_id,
                    )
                if on_finished is not None:
                    with contextlib.suppress(Exception):
                        on_finished(result)

            t = threading.Thread(target=_worker, name=f"followup-reply-{run_id[-6:]}", daemon=True)
            self._thread = t
            t.start()
        return self.status()

    hosting_stop_event: threading.Event | None = None

    def signal_stop(self) -> None:
        cancel = self._cancel_event
        if cancel is not None:
            cancel.set()

    def stop(self, *, join_timeout: float = 2.0) -> dict[str, Any]:
        """Gracefully cancel the active follow-up round and wait briefly for thread exit."""
        t: threading.Thread | None = None
        with self._state_lock:
            if self._cancel_event is not None:
                self._cancel_event.set()
            if self._state == "running":
                self._state = "stopping"
                self._message = "正在停止跟进回复..."
            t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=max(0.05, float(join_timeout)))
        with self._state_lock:
            if self._thread is t and (t is None or not t.is_alive()):
                self._thread = None
                if self._state == "stopping":
                    self._state = "stopped"
                    self._stop_reason = self._stop_reason or "manual_stop"
                    self._finished_at = self._finished_at or self._now_local().replace(microsecond=0).isoformat()
                    self._message = "跟进回复已手动停止"
        return self.status()

    # ------------------------------------------------------------------ Peer-Read Follow-Up Execution

    def _generate_peer_read_followup_reply(
        self,
        *,
        dialog: dict[str, Any],
        mapping_info: dict[str, Any],
        conv_id: str,
        name_owner: str,
    ) -> tuple[list[str], dict[str, Any]]:
        """Generate a peer-read follow-up: ask concerns + contextual job supplement + WeChat nudge."""
        messages = list(dialog.get("messages") or [])
        dialogue = [m for m in messages if m.get("role") in ("candidate", "recruiter") and str(m.get("text") or "").strip()]
        provided = self.auto_reply._candidate_already_provided_kinds(dialog)
        has_wechat = "wechat" in provided
        has_contact = bool(provided & {"wechat", "phone"})
        job_title = " ".join(str(dialog.get("job_title") or "").split()).strip()

        # Try cloud/RAG contextual generation first when available (uses standard /api/v1/knowledge/query fields only).
        cloud_segments: list[str] = []
        gen_result: dict[str, Any] = {}
        try:
            cloud_cli, cleanup = self.auto_reply._build_cloud_engine()
            try:
                cand_name = " ".join(str(dialog.get("candidate_name") or "").split()).strip()
                conv_key = str(dialog.get("native_conversation_id") or conv_id or "").strip()
                ex_counts = self.auto_reply._get_exchange_counts(conv_key) if conv_key else {}
                guidance_prompt = (
                    "对方已读未回。请用真人HR微信口语短句（1-2条、至多3条短气泡，单条10-24字，总字数不超过46字，禁客套套话、禁连续两句问顾虑）："
                    "简短问一句有什么顾虑，点出1个岗位亮点（薪资/班次/吃住/经验门槛）"
                    + (
                        "，不重复索要已有联系方式。"
                        if has_wechat
                        else "，顺带一句简短加微信发实拍或岗位详情（整轮只允许提1次加微）。"
                    )
                )
                snapshot = {
                    "_candidate_owner": name_owner,
                    "conversation_id": conv_id,
                    "candidate_name": cand_name,
                    "candidate_uid": str(
                        dialog.get("native_candidate_id")
                        or dialog.get("native_geek_id")
                        or conv_id
                    ),
                    "candidate_gender": str(dialog.get("candidate_gender") or ""),
                    "job_id": str(mapping_info.get("job_id") or "global"),
                    "job_title": job_title,
                    "platform_job_id": mapping_info.get("job_id"),
                    "platform_company_id": mapping_info.get("company_id"),
                    "messages": dialogue[-18:],
                    "draft": "",
                }
                req = {
                    "conversation_id": conv_id,
                    "snapshot": snapshot,
                    "force_reply": True,
                    "preview_only": False,
                    "defer_side_effects": True,
                    "allow_active_mapping_fallback": False,
                    "platform_job_id": mapping_info.get("job_id"),
                    "platform_company_id": mapping_info.get("company_id"),
                    "wechat_already_requested": bool(ex_counts.get("wechat") or has_wechat),
                    "followup_mode": "peer_read_unreplied",
                    "_focus_text": guidance_prompt,
                }
                if hasattr(cloud_cli, "use_platform_knowledge") and cloud_cli.use_platform_knowledge():
                    gen_result = dict(cloud_cli._generate_via_platform_knowledge(req) or {})
                else:
                    gen_result = dict(cloud_cli.generate(req) or {})
                if gen_result.get("action") and gen_result.get("action") != "reply":
                    # Respect policy decisions even when no reply text was generated.
                    return [], gen_result
                if gen_result.get("action") == "reply":
                    raw_segs = gen_result.get("segments")
                    if isinstance(raw_segs, list) and raw_segs:
                        cloud_segments = [str(s).strip() for s in raw_segs if str(s).strip()][:3]
                    elif str(gen_result.get("text") or "").strip():
                        cloud_segments = [str(gen_result["text"]).strip()]
            finally:
                cleanup()
        except Exception:
            cloud_segments = []
            gen_result = {}

        # Verify cloud suggestion isn't duplicate and covers concern-inquiry (+ WeChat nudge when needed).
        recruiter_recent = [str(m.get("text") or "") for m in dialogue[-6:] if m.get("role") == "recruiter"]
        if cloud_segments:
            try:
                import cloud as cloud_mod

                sim_fn = cloud_mod.similar_reply
            except Exception:
                sim_fn = lambda a, b: a.strip() == b.strip()
            if not any(sim_fn(seg, prev) for seg in cloud_segments for prev in recruiter_recent):
                try:
                    from segmentation import (
                        WECHAT_INTENT_RE,
                        balance_reply_segments,
                        deduplicate_reply_segments,
                    )
                except Exception:
                    WECHAT_INTENT_RE = ear.WECHAT_GUIDANCE_RE  # type: ignore[assignment]
                    balance_reply_segments = None  # type: ignore[assignment]
                    deduplicate_reply_segments = None  # type: ignore[assignment]

                max_wx = 0 if has_wechat else 1
                enriched = list(cloud_segments)
                if deduplicate_reply_segments is not None:
                    enriched = deduplicate_reply_segments(
                        enriched,
                        max_wechat=max_wx,
                        dedup_concern=True,
                    )
                joined = " ".join(enriched)
                if not _CONCERN_INQUIRY_RE.search(joined):
                    enriched.insert(0, "看您已读没回，是有啥顾虑吗？")
                joined_after_concern = " ".join(enriched)
                has_wx_intent = bool(
                    ear.WECHAT_GUIDANCE_RE.search(joined_after_concern)
                    or WECHAT_INTENT_RE.search(joined_after_concern)
                )
                if not has_wechat and not has_wx_intent:
                    enriched.append("方便加个微信？发您车间实拍看看")
                if balance_reply_segments is not None:
                    enriched = balance_reply_segments(
                        enriched,
                        max_segments=3,
                        max_wechat=max_wx,
                        dedup_concern=True,
                    )
                else:
                    enriched = enriched[:3]
                gen_result = {
                    **gen_result,
                    "segments": enriched,
                    "text": " ".join(enriched),
                    "wechat_guided": not has_wechat,
                    "followup_mode": "peer_read_unreplied",
                }
                return enriched, gen_result

        fallback_phrase = select_peer_read_followup_template(
            dialogue,
            has_candidate_contact=has_wechat or has_contact,
            job_title=job_title,
        )
        try:
            from segmentation import balance_reply_segments, split_reply_text

            fallback_segs = balance_reply_segments(split_reply_text(fallback_phrase), max_segments=3) or [fallback_phrase]
        except Exception:
            fallback_segs = [fallback_phrase]
        return fallback_segs, {
            "action": "reply",
            "text": " ".join(fallback_segs),
            "segments": fallback_segs,
            "wechat_guided": not has_wechat,
            "followup_mode": "peer_read_unreplied",
            "followup_template": True,
            "needs_verification": False,
        }

    def _followup_send_guard(self, dialog, mapping_info, platform_session, cancel):
        expected = (mapping_info.get("job_id"), mapping_info.get("company_id"))
        title = str(dialog.get("job_title") or "").strip()

        def check():
            if reason := cancel():
                return reason
            if platform_session != self.auto_reply._platform_reply_session():
                return "platform_session_changed"
            if self.auto_reply.manual_cooling(dialog):
                return "manual_cooldown"
            live = self.auto_reply._resolve_job_mapping(title, allow_active_fallback=False)
            if (not _allows_followup(live) or not expected[0]
                    or (live.get("job_id"), live.get("company_id")) != expected):
                return "followup_disabled"
            return None

        return check

    def _execute_peer_read_followup(
        self,
        *,
        dialog: dict[str, Any],
        mapping_info: dict[str, Any],
        target_row: dict[str, Any],
        today_date: str,
        now_iso: str,
        archive_scope: str,
        name_owner: str,
        run_id: str,
        cancel_check_fn: Callable[[], str | None],
        operation_session: Any,
        platform_session: tuple[str, int] | None = None,
    ) -> dict[str, Any]:
        valid_id, id_reason = be._has_valid_chat_identity(dialog)
        if not valid_id:
            return {"ok": False, "action": "skipped", "reason": id_reason}
        if dialog.get("closed"):
            return {"ok": False, "action": "skipped", "reason": "conversation_closed"}
        if ear._notice_at_end(dialog):
            return {"ok": True, "action": "skipped", "reason": "system_notice"}
        if str(dialog.get("draft") or "").strip():
            return {"ok": False, "action": "skipped", "reason": "human_draft_present"}
        if is_dialog_last_recruiter_message_delivered(dialog):
            cand_alias = ear.mask_candidate_alias(
                " ".join(str(dialog.get("candidate_name") or "").split()).strip()
            )
            dlg_job_title = " ".join(str(dialog.get("job_title") or "").split()).strip()
            self._log(
                "info",
                f"跳过跟进：对方尚未查看（对话内最新消息仍为送达）（{cand_alias} · {dlg_job_title or '未知岗位'}）",
            )
            return {"ok": True, "action": "skipped", "reason": "dialog_last_message_delivered"}

        conv_id = (
            str(dialog.get("selected_row_id") or "").strip()
            or str(dialog.get("conversation_id") or "").strip()
        )
        conv_key = str(dialog.get("native_conversation_id") or conv_id or "").strip()
        messages = list(dialog.get("messages") or [])
        turn_fp = ear.compute_turn_fingerprint(conv_id, messages)
        if self.auto_reply._receipt_locked(dialog, turn_fp):
            return {"ok": False, "action": "skipped", "reason": "pending_receipt_verification"}
        sent_rec = self.state_store.get_followup_sent(conv_key) if conv_key else None
        allowed, guard_reason = check_peer_read_followup_guard(
            messages=messages,
            sent_record=sent_rec,
            today_date=today_date,
            turn_fp=turn_fp,
        )
        if not allowed:
            return {"ok": True, "action": "skipped", "reason": guard_reason}

        candidate_name = " ".join(str(dialog.get("candidate_name") or "").split()).strip()
        alias = ear.mask_candidate_alias(candidate_name)
        job_title = " ".join(str(dialog.get("job_title") or "").split()).strip()
        cancel_check_fn = self._followup_send_guard(
            dialog, mapping_info, platform_session or self.auto_reply._platform_reply_session(), cancel_check_fn)
        if creason := cancel_check_fn():
            return {"ok": False, "action": "cancelled", "reason": f"cancelled:{creason}"}
        segments, gen_result = self._generate_peer_read_followup_reply(
            dialog=dialog,
            mapping_info=mapping_info,
            conv_id=conv_id,
            name_owner=name_owner,
        )
        if gen_result.get("action") and gen_result.get("action") != "reply":
            return {"ok": True, "action": "skipped", "reason": "followup_policy_blocked"}
        if not segments:
            return {"ok": False, "action": "skipped", "reason": "empty_followup_segments"}

        if creason := cancel_check_fn():
            return {"ok": False, "action": "cancelled", "reason": f"cancelled:{creason}"}
        alert = self.auto_reply._safety_check(allow_recent_scan=False)
        if alert is not None:
            return {"ok": False, "action": "frozen", "reason": f"anomaly:{alert.get('code')}", "active_alert": alert}

        native_identity = be._chat_native_expectations(dialog)
        row_identity = be._chat_native_expectations(target_row or {})
        if row_identity["expected_native_account_id"]:
            native_identity["expected_native_account_id"] = row_identity["expected_native_account_id"]
        row_only_ids = {k: v for k, v in row_identity.items() if v and not native_identity[k]}
        send_options: dict[str, Any] = {}
        if row_only_ids:
            send_options["expected_row_identity"] = row_only_ids

        safety_check = lambda: self.auto_reply._safety_check(allow_recent_scan=True)
        operation_id = uuid.uuid4().hex
        send_res = ear.reply_receipts.submit(
            self.auto_reply, self.boss, dialog, segments, token=operation_id, fp=turn_fp, run_id=run_id,
            source="auto_followup", row=target_row, question="[对方已读未回 · 自动跟进]",
            turn_check_fn=ear.reply_turn_guard(dialog),
            expected_candidate_name=candidate_name,
            expected_job_title=job_title,
            expected_conversation_id=str(dialog.get("conversation_id") or "").strip(),
            expected_selected_row_id=str(dialog.get("selected_row_id") or "").strip(),
            expected_messages=be._chat_message_identity(dialog),
            **native_identity,
            safety_check_fn=safety_check,
            cancel_check_fn=cancel_check_fn,
            **send_options,
        )
        if not send_res.get("ok"):
            err_reason = str(send_res.get("reason") or "send_failed")
            if send_res.get("confirmed_only"):
                return {"ok": False, "action": "frozen" if send_res.get("frozen") else "skipped",
                        "reason": err_reason, "active_alert": send_res.get("active_alert")}
            uncertain = bool(send_res.get("pending_verification") or send_res.get("submit_unconfirmed")
                             or send_res.get("sent_texts") or err_reason == "send_receipt_unconfirmed")
            if uncertain:
                self.auto_reply._uncertain_inbound.add(self.auto_reply._inbound_key(dialog))
                self.auto_reply._unconfirmed_turns[turn_fp] = {"reason": err_reason, "conversation_id": conv_id}
                self.auto_reply._skip_technical("reply_receipt_unconfirmed", conv_id,
                                                receipt_detail=ear._receipt_detail(send_res))
                self.auto_reply._queue_skipped_handoff(
                    dict(target_row or dialog, _receipt_token=send_res.get("receipt_token")),
                    self.auto_reply._platform_reply_session(), "reply_receipt_unconfirmed")
            if send_res.get("frozen") or err_reason.startswith("anomaly:"):
                return {
                    "ok": False,
                    "action": "frozen",
                    "reason": err_reason,
                    "active_alert": send_res.get("active_alert") or self.anomaly_monitor.active_alert_dict(),
                }
            if send_res.get("cancelled") or err_reason.startswith("cancelled:"):
                return {"ok": False, "action": "cancelled", "reason": err_reason}
            return {"ok": False, "action": "unconfirmed" if uncertain else "error", "reason": err_reason,
                    "receipt_token": send_res.get("receipt_token")}

        full_text = " ".join(segments)
        self.auto_reply.record_auto_sent_ledger(
            dialog=dialog,
            conv_id=conv_id,
            segments=list(send_res.get("sent_texts") or segments),
            full_text=full_text,
            reply_source="auto_followup",
            name_owner=name_owner,
            candidate_name=candidate_name,
            job_title=job_title,
            native_msg_ids=tuple(send_res.get("automatic_ids") or ()),
        )
        if conv_key:
            self.state_store.mark_followup_sent(
                conv_key,
                local_date=today_date,
                now_iso=now_iso,
                turn_fp=turn_fp,
            )
        if self.auto_reply.operation_counts and operation_session is not None:
            with contextlib.suppress(Exception):
                self.auto_reply.operation_counts.confirm(operation_session, "replied", operation_id)

        # After peer-read follow-up message, proactively request WeChat exchange unless WeChat is already exchanged.
        provided_kinds = self.auto_reply._candidate_already_provided_kinds(dialog)
        if creason := cancel_check_fn():
            exchange_result = {"triggered": False, "ok": False, "state": "cancelled", "reason": creason}
        elif "wechat" in provided_kinds:
            exchange_result = {
                "triggered": False,
                "ok": False,
                "state": "already_exchanged",
                "kind": "wechat",
                "reason": "wechat_already_exchanged",
            }
        else:
            exchange_result = self.auto_reply.maybe_request_contact_exchange(
                dialog=dialog,
                conv_id=conv_id,
                reply_text=full_text,
                gen_result=gen_result,
                candidate_name=candidate_name,
                job_title=job_title,
                native_identity=native_identity,
                safety_check_fn=safety_check,
                cancel_check_fn=cancel_check_fn,
                force_trigger_reason="peer_read_followup_wechat",
            )

        # Re-sync updated dialog history (including follow-up reply & exchange card)
        post_dialog_for_flags: dict[str, Any] = dialog
        with contextlib.suppress(Exception):
            post_dialog = self.boss.read_current_chat_dialog(known_job_titles=self.auto_reply._known_boss_job_titles())
            if post_dialog.get("ok") and not post_dialog.get("native_identity_conflict"):
                post_dialog_for_flags = post_dialog
                self.auto_reply.sync_opened_dialog_history(
                    ear.followup_snapshot(dialog, post_dialog),
                    mapping_info=mapping_info,
                    archive_scope=archive_scope,
                    name_owner=name_owner,
                    cancel_check_fn=cancel_check_fn,
                    sent_reply_texts=tuple(segments),
                    trigger="followup_post_reply",
                )

        linkage = ear.sent_reply_chat_linkage(dialog, name_owner or archive_scope)
        merged_ex_details = ear.extract_dialog_exchange_details(
            post_dialog_for_flags,
            exchange_result=exchange_result,
            existing=ear.extract_dialog_exchange_details(dialog),
        )
        self.auto_reply._persist_sent_reply(
            candidate_alias=alias,
            candidate_name=linkage["candidate_name"],
            source_name_masked=linkage["source_name_masked"],
            account_key=linkage["account_key"],
            conversation_key=linkage["conversation_key"],
            conversation_id=conv_id,
            candidate_uid=linkage["candidate_uid"],
            job_title=job_title,
            question_summary="[对方已读未回 · 自动跟进]",
            reply_text=full_text,
            needs_verification=False,
            turn_fingerprint=turn_fp,
            run_id=run_id,
            name_source=dialog,
            name_owner=name_owner,
            exchange_result=exchange_result,
            exchange_flags=merged_ex_details,
            reply_source="auto_followup",
        )
        self._log("info", f"已发送已读未回跟进回复：{alias}（{job_title}）")
        return {
            "ok": True,
            "action": "replied_peer_read",
            "candidate_alias": alias,
            "job_title": job_title,
            "reply_text": llm_client.redact_pii(full_text),
            "exchange": exchange_result,
        }

    # ------------------------------------------------------------------ Main Follow-Up Traversal

    def run_once(
        self,
        *,
        config_override: dict[str, Any] | None = None,
        trigger: str = "manual",
        cancel_event: threading.Event | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute one complete follow-up traversal round within ``date_range``."""
        cfg = dict(self.get_config())
        if isinstance(config_override, dict):
            cfg.update(config_override)
        date_range = cfg_mod.validate_followup_date_range(cfg.get("date_range") or "today")
        reply_peer_read = bool(cfg.get("reply_peer_read_unreplied", True))
        reply_we_unreplied = bool(cfg.get("reply_we_unreplied", True))

        eff_cancel = cancel_event or threading.Event()
        eff_run_id = run_id or f"followup-{uuid.uuid4().hex[:12]}"
        local_now = self._now_local()
        today_date = local_now.strftime("%Y-%m-%d")
        now_iso = local_now.replace(microsecond=0).isoformat()

        interval_session = cfg.get("_interval_session", "")
        def check_cancel() -> str | None:
            if trigger == "interval" and (not interval_session or self.interval_session_fn() != interval_session):
                return "hosting_stopped"
            if eff_cancel.is_set():
                return "followup_stopped"
            return None

        range_label_zh = _date_range_label_zh(date_range)
        with self._state_lock:
            self._run_id = eff_run_id
            self._trigger = str(trigger or "manual")
            if run_id is None or self._active_since is None:
                self._active_since = time.monotonic()
            self._started_at = self._started_at or now_iso
            self._finished_at = ""
            self._state = "running"
            self._stop_reason = ""
            self._active_alert = None
            self._stats = self._empty_stats()
            self._context_skips = {}
        self._emit_progress(
            stage="scanning",
            candidate="",
            job_title="",
            message=(
                f"正在回到会话列表顶部，准备扫描{range_label_zh}对话"
                f"（已读未回{'开启' if reply_peer_read else '关闭'}，待回复{'开启' if reply_we_unreplied else '关闭'}）"
            ),
        )
        self._log("info", f"跟进回复已启动：范围={range_label_zh}，触发方式={trigger}")

        outcomes: list[dict[str, Any]] = []
        final_state = "completed"
        stop_reason = "completed"
        boundary_note = ""
        active_alert_out: dict[str, Any] | None = None

        try:
            # Step 1: Safety & navigate to BOSS chat page under _boss_ui_lock, then reset list to top
            with self.ui_lock:
                if check_cancel():
                    final_state, stop_reason = "stopped", "manual_stop"
                else:
                    alert = self.auto_reply._safety_check()
                    if alert is not None:
                        final_state = "frozen"
                        stop_reason = f"anomaly:{alert.get('code') or 'anomaly_active'}"
                        active_alert_out = alert
                    else:
                        nav_res = self.boss.ensure_chat_page()
                        if not nav_res.get("ok"):
                            final_state = "error"
                            stop_reason = str(nav_res.get("reason") or "chat_page_unavailable")
                        else:
                            reset_top = getattr(self.boss, "reset_chat_conversation_list_top", None)
                            if callable(reset_top):
                                with contextlib.suppress(Exception):
                                    reset_top()

            if final_state != "completed":
                return self._finalize_run(
                    final_state=final_state,
                    stop_reason=stop_reason,
                    active_alert=active_alert_out,
                    outcomes=outcomes,
                    boundary_note=boundary_note,
                )

            seen_conv_ids: set[str] = set()
            saw_in_range = False
            out_of_range_streak = 0
            empty_scroll_pages = 0
            prev_page_sig: tuple[str, ...] | None = None
            reached_date_boundary = False

            for page_idx in range(self.max_scroll_pages):
                page_no = page_idx + 1
                if check_cancel():
                    final_state, stop_reason = "stopped", "manual_stop"
                    break

                with self.ui_lock:
                    alert = self.auto_reply._safety_check()
                    if alert is not None:
                        final_state = "frozen"
                        stop_reason = f"anomaly:{alert.get('code') or 'anomaly_active'}"
                        active_alert_out = alert
                        break
                    platform_session = self.auto_reply._platform_reply_session()
                    archive_scope = self.auto_reply._chat_archive_scope()
                    name_owner = platform_session[0]
                    known_titles = self.auto_reply._known_boss_job_titles()
                    operation_session = (
                        self.auto_reply.operation_counts.observe() if self.auto_reply.operation_counts else None
                    )
                    name_account = self.auto_reply._read_name_account()
                    rows = self.boss.scan_chat_conversations(
                        recover_unread_tab=False,
                        known_job_titles=known_titles,
                    )
                    if name_account:
                        for r in rows:
                            r.setdefault("native_account_id", name_account)

                with self._state_lock:
                    if rows or page_no == 1:
                        self._stats["pages_scanned"] = page_no
                    skipped_delivered_now = self._stats["skipped_sent_unread"]
                self._emit_progress(
                    stage="scanning",
                    candidate="",
                    job_title="",
                    message=(
                        f"正在扫描第 {page_no} 页会话"
                        + (f"（已跳过送达未读 {skipped_delivered_now} 条）" if skipped_delivered_now else "")
                    ),
                )

                page_sig = _page_signature(rows)
                unseen_in_page = 0
                for row in rows:
                    if check_cancel():
                        final_state, stop_reason = "stopped", "manual_stop"
                        break

                    dedup_key = _stable_conversation_key(row)
                    if dedup_key in seen_conv_ids:
                        continue
                    seen_conv_ids.add(dedup_key)
                    cid = str(row.get("conversation_id") or dedup_key).strip()
                    unseen_in_page += 1
                    with self._state_lock:
                        self._stats["scanned"] += 1

                    date_str = str(row.get("date") or "").strip()
                    in_range, parsed_date = be.is_chat_list_date_in_range(
                        date_str,
                        date_range,
                        observed_at=local_now,
                    )
                    if not in_range:
                        if row.get("is_pinned"):
                            continue
                        # Only trigger date-boundary early stop when row date is strictly older than range start
                        if parsed_date.get("before_range_start"):
                            out_of_range_streak += 1
                            if (saw_in_range and out_of_range_streak >= 2) or out_of_range_streak >= 3:
                                reached_date_boundary = True
                                boundary_note = "已到达设定日期范围之前"
                                self._log(
                                    "info",
                                    f"已到达设定日期范围之前（范围={range_label_zh}，当前行日期={date_str or '未知'}），停止继续向下翻页",
                                )
                                break
                        continue

                    saw_in_range = True
                    out_of_range_streak = 0
                    with self._state_lock:
                        self._stats["in_range"] += 1
                        in_range_total = self._stats["in_range"]
                    if in_range_total > self.max_conversations:
                        reached_date_boundary = True
                        boundary_note = f"已达到单轮最多处理会话上限（{self.max_conversations} 条）"
                        self._log("info", f"{boundary_note}，结束本轮扫描")
                        break

                    cand_name = " ".join(str(row.get("candidate_name") or "").split()).strip()
                    alias = ear.mask_candidate_alias(cand_name)
                    row_job = " ".join(str(row.get("job_title") or "").split()).strip()
                    preview = str(row.get("preview") or "").strip()
                    followup_state = str(row.get("followup_state") or "").strip()
                    if followup_state not in ("peer_read_unreplied", "sent_unread", "we_unreplied"):
                        followup_state, _ = be.classify_chat_row_followup_state(
                            preview,
                            unread_count=int(row.get("unread_count") or 0),
                            is_unread=bool(row.get("is_unread")),
                            delivery_tag=str(row.get("delivery_prefix") or ""),
                        )

                    # Branch A: [送达] -> ZERO-CLICK direct skip (never open, never backfill, never reply, never exchange)
                    if followup_state == "sent_unread":
                        with self._state_lock:
                            self._stats["skipped"] += 1
                            self._stats["skipped_sent_unread"] += 1
                            skipped_delivered_total = self._stats["skipped_sent_unread"]
                        self._log(
                            "info",
                            f"跳过跟进：对方尚未查看（送达）（{alias} · {row_job or '未知岗位'}）",
                        )
                        self._emit_progress(
                            stage="scanning",
                            candidate=cand_name,
                            job_title=row_job,
                            message=f"第 {page_no} 页：跳过送达未读对话（累计已跳过 {skipped_delivered_total} 条）",
                        )
                        outcomes.append({
                            "ok": True,
                            "action": "skipped",
                            "reason": "sent_unread_delivered",
                            "followup_state": "sent_unread",
                            "candidate_name": cand_name,
                            "date": date_str,
                        })
                        continue

                    should_reply = (
                        (followup_state == "we_unreplied" and reply_we_unreplied)
                        or (followup_state == "peer_read_unreplied" and reply_peer_read)
                    )
                    if not should_reply:
                        with self._state_lock:
                            self._stats["skipped"] += 1
                        outcomes.append({
                            "ok": True,
                            "action": "skipped",
                            "reason": "category_disabled",
                            "followup_state": followup_state,
                            "candidate_name": cand_name,
                            "date": date_str,
                        })
                        continue

                    state_zh = "对方已读未回" if followup_state == "peer_read_unreplied" else "待回复"
                    self._emit_progress(
                        stage="opening",
                        candidate=cand_name,
                        job_title=row_job,
                        message=f"第 {page_no} 页：正在查看 {cand_name}（{row_job or '待识别岗位'} · {state_zh}）",
                    )

                    # Branch B/C: we_unreplied or peer_read_unreplied enabled for reply
                    with self.ui_lock:
                        alert = self.auto_reply._safety_check()
                        if alert is not None:
                            final_state = "frozen"
                            stop_reason = f"anomaly:{alert.get('code') or 'anomaly_active'}"
                            active_alert_out = alert
                            break

                        # Opening alone clears BOSS's unread badge, even if no message is sent.
                        before_open = (self.auto_reply._resolve_job_mapping(row_job, allow_active_fallback=False)
                                       if row_job and row_job not in be._PLACEHOLDER_CHAT_JOB_TITLES else {})
                        if not _allows_followup(before_open):
                            with self._state_lock:
                                self._stats["skipped"] += 1
                            outcomes.append({"ok": True, "action": "skipped",
                                             "reason": before_open.get("unmapped_reason") or
                                             ("followup_disabled" if before_open else "missing_job_title"),
                                             "candidate_name": cand_name, "date": date_str})
                            continue
                        if (followup_state == "peer_read_unreplied" and not row.get("is_unread")
                                and not int(row.get("unread_count") or 0)):
                            paused = self.state_store.paused_reason(name_owner, row)
                            if paused:
                                label = _CONTEXT_REASONS[paused]
                                with self._state_lock:
                                    self._stats["skipped"] += 1
                                    self._context_skips[label] = self._context_skips.get(label, 0) + 1
                                self._log("info", f"跳过跟进：已暂停主动跟进，{label}（{alias} · {row_job}）")
                                outcomes.append({"ok": True, "action": "skipped", "reason": paused,
                                                 "reason_text": label, "candidate_name": cand_name,
                                                 "date": date_str, "followup_state": followup_state})
                                continue
                        dialog = self._open_and_read_full_dialog(
                            row=row,
                            known_titles=known_titles,
                            cancel_check_fn=check_cancel,
                        )
                        if not dialog.get("ok"):
                            open_reason = str(dialog.get("reason") or "open_failed")
                            if open_reason.startswith("cancelled:"):
                                final_state, stop_reason = "stopped", "manual_stop"
                                break
                            if open_reason == "boss_app_error" or open_reason.startswith("anomaly:"):
                                final_state, stop_reason, active_alert_out = self._handle_open_anomaly(dialog, open_reason)
                                break
                            with self._state_lock:
                                self._stats["errors"] += 1
                            outcomes.append({
                                "ok": False,
                                "action": "error",
                                "followup_state": followup_state,
                                "candidate_name": cand_name,
                                "reason": open_reason,
                            })
                            continue

                        with self._state_lock:
                            self._stats["opened"] += 1

                        dlg_job = " ".join(str(dialog.get("job_title") or row_job).split()).strip()

                        # Secondary in-dialog guard: if the opened dialog reveals our latest bubble is still "送达"
                        # (e.g., list preview was truncated), immediately skip with zero send & zero exchange!
                        if is_dialog_last_recruiter_message_delivered(dialog):
                            with self._state_lock:
                                self._stats["skipped"] += 1
                                self._stats["skipped_sent_unread"] += 1
                            self._log(
                                "info",
                                f"跳过跟进：对方尚未查看（对话内最新消息仍为送达）（{alias} · {dlg_job or '未知岗位'}）",
                            )
                            outcomes.append({
                                "ok": True,
                                "action": "skipped",
                                "reason": "dialog_last_message_delivered",
                                "followup_state": followup_state,
                                "candidate_name": cand_name,
                                "date": date_str,
                            })
                            continue

                        mapping_info = self.auto_reply._resolve_job_mapping(
                            dlg_job,
                            allow_active_fallback=False,
                        )

                        if (not _allows_followup(mapping_info) or dlg_job != row_job
                                or mapping_info.get("job_id") != before_open.get("job_id")):
                            outcomes.append(self.auto_reply._skip_technical("conversation_mismatch", row.get("conversation_id")))
                            continue

                        # Only archive the conversation after rechecking the same mapping.
                        self._emit_progress(
                            stage="syncing_history",
                            candidate=cand_name,
                            job_title=dlg_job,
                            message=f"正在同步聊天记录：{cand_name}（{dlg_job or '待识别岗位'}）",
                        )
                        sync_res = self.auto_reply.sync_opened_dialog_history(
                            dialog,
                            mapping_info=mapping_info,
                            archive_scope=archive_scope,
                            name_owner=name_owner,
                            cancel_check_fn=check_cancel,
                            trigger=f"followup_{followup_state}",
                        )
                        self.auto_reply._observe_chat_name(name_owner, dialog)
                        if sync_res.get("uploaded"):
                            with self._state_lock:
                                self._stats["history_synced"] += 1

                        matched_open, mismatch_reason = be._chat_dialog_matches_expected(
                            dialog,
                            expected_name=cand_name,
                            expected_job=row_job,
                            expected_conv_id=cid,
                            **be._chat_native_expectations(row),
                        )
                        if not matched_open:
                            with self._state_lock:
                                self._stats["skipped"] += 1
                            self.auto_reply._skip_technical("conversation_mismatch", str(row.get("conversation_id") or ""))
                            outcomes.append({
                                "ok": False,
                                "action": "skipped",
                                "followup_state": followup_state,
                                "candidate_name": cand_name,
                                "reason": f"conversation_mismatch:{mismatch_reason}",
                            })
                            continue

                        if self.auto_reply.manual_cooling(dialog):
                            with self._state_lock:
                                self._stats["skipped"] += 1
                            outcomes.append({"ok": True, "action": "skipped", "reason": "manual_cooldown",
                                             "followup_state": followup_state, "candidate_name": cand_name})
                            continue

                        # Decide exact reply mode based on real live transcript + row state
                        msgs = list(dialog.get("messages") or [])
                        last_role = msgs[-1].get("role") if msgs else None
                        effective_mode = followup_state
                        if ear._notice_at_end(dialog):
                            effective_mode = "skip"
                        elif followup_state == "peer_read_unreplied" and last_role == "candidate":
                            effective_mode = "we_unreplied" if reply_we_unreplied else "skip"
                        elif followup_state == "we_unreplied" and last_role == "recruiter":
                            effective_mode = "skip"

                        if effective_mode == "skip":
                            with self._state_lock:
                                self._stats["skipped"] += 1
                            outcomes.append({
                                "ok": True,
                                "action": "skipped",
                                "followup_state": followup_state,
                                "candidate_name": cand_name,
                                "reason": "latest_message_state_changed",
                                "history_uploaded": bool(sync_res.get("uploaded")),
                            })
                            continue

                        # Check both routes after archiving, before any generation or exchange.
                        # A stale read marker may have switched to a pending acknowledgement.
                        context_reason = followup_context_reason(msgs)
                        if not context_reason and effective_mode == "peer_read_unreplied":
                            context_reason = self.state_store.paused_reason(name_owner, dialog)
                        if context_reason:
                            label = _CONTEXT_REASONS[context_reason]
                            with self._state_lock:
                                self._stats["skipped"] += 1
                                self._context_skips[label] = self._context_skips.get(label, 0) + 1
                            self._log("info", f"跳过跟进：{label}（{alias} · {dlg_job or '未知岗位'}）")
                            outcomes.append({
                                "ok": True, "action": "skipped", "reason": context_reason,
                                "reason_text": label, "candidate_name": cand_name, "date": date_str,
                                "followup_state": followup_state, "history_uploaded": bool(sync_res.get("uploaded")),
                            })
                            continue

                        self._emit_progress(
                            stage="replying",
                            candidate=cand_name,
                            job_title=dlg_job,
                            message=f"正在跟进回复 {cand_name}（{dlg_job} · {'待回复' if effective_mode == 'we_unreplied' else '对方已读未回'}）",
                        )
                        if effective_mode == "we_unreplied":
                            res = self.auto_reply._execute_dialog_reply(
                                dialog,
                                mapping_info,
                                followup=True,
                                force=False,
                                preview_only=False,
                                allow_active_mapping_fallback=False,
                                cancel_check_fn=self._followup_send_guard(
                                    dialog, mapping_info, platform_session, check_cancel),
                                archive_scope=archive_scope,
                                name_owner=name_owner,
                                run_id=eff_run_id,
                                target_row=row,
                                platform_session=platform_session,
                                operation_session=operation_session,
                            )
                        else:
                            res = self._execute_peer_read_followup(
                                dialog=dialog,
                                platform_session=platform_session,
                                mapping_info=mapping_info,
                                target_row=row,
                                today_date=today_date,
                                now_iso=now_iso,
                                archive_scope=archive_scope,
                                name_owner=name_owner,
                                run_id=eff_run_id,
                                cancel_check_fn=check_cancel,
                                operation_session=operation_session,
                            )

                        res_out = {**res, "followup_state": followup_state, "candidate_name": cand_name, "date": date_str}
                        outcomes.append(res_out)
                        action = str(res.get("action") or "")
                        ex = res.get("exchange") if isinstance(res.get("exchange"), dict) else {}
                        with self._state_lock:
                            if action == "replied":
                                self._stats["replied_we_unreplied"] += 1
                            elif action == "replied_peer_read":
                                self._stats["replied_peer_read"] += 1
                            elif action == "skipped":
                                self._stats["skipped"] += 1
                            elif action == "unconfirmed":
                                self._stats["skipped"] += 1
                            elif action == "manual":
                                self._stats["handoffs"] += 1
                            elif action == "error":
                                self._stats["errors"] += 1
                            if ex.get("triggered"):
                                self._stats["exchange_triggered"] += 1
                                if ex.get("ok"):
                                    self._stats["exchange_succeeded"] += 1

                        if action == "frozen" or str(res.get("reason") or "").startswith("anomaly:"):
                            final_state = "frozen"
                            stop_reason = str(res.get("reason") or "anomaly:active")
                            active_alert_out = res.get("active_alert") or self.anomaly_monitor.active_alert_dict()
                            break
                        if action == "cancelled" or str(res.get("reason") or "").startswith("cancelled:"):
                            final_state, stop_reason = "stopped", "manual_stop"
                            break

                if final_state != "completed" or reached_date_boundary:
                    break

                if page_no >= self.max_scroll_pages:
                    boundary_note = f"已达到最大翻页上限（{self.max_scroll_pages} 页）"
                    self._log("info", f"{boundary_note}，结束本轮扫描")
                    break

                same_as_prev = bool(prev_page_sig is not None and page_sig == prev_page_sig)
                if unseen_in_page == 0 or same_as_prev:
                    empty_scroll_pages += 1
                    if empty_scroll_pages >= 2:
                        boundary_note = "已翻页至列表底部"
                        self._log("info", "已翻页至列表底部，结束本轮扫描")
                        break
                else:
                    empty_scroll_pages = 0
                prev_page_sig = page_sig

                if check_cancel():
                    final_state, stop_reason = "stopped", "manual_stop"
                    break

                scroll_fn = getattr(self.boss, "scroll_chat_conversation_list", None)
                if not callable(scroll_fn):
                    break

                with self._state_lock:
                    skipped_delivered_now = self._stats["skipped_sent_unread"]
                self._emit_progress(
                    stage="scrolling",
                    candidate="",
                    job_title="",
                    message=(
                        f"正在向下翻页扫描第 {page_no + 1} 页会话"
                        + (f"（已跳过送达未读 {skipped_delivered_now} 条）" if skipped_delivered_now else "")
                    ),
                )

                with self.ui_lock:
                    alert = self.auto_reply._safety_check()
                    if alert is not None:
                        final_state = "frozen"
                        stop_reason = f"anomaly:{alert.get('code') or 'anomaly_active'}"
                        active_alert_out = alert
                        break
                    scroll_res = _invoke_scroll_down(
                        scroll_fn,
                        boost=(empty_scroll_pages >= 1),
                        rows=rows,
                        known_titles=known_titles,
                    )
                    if isinstance(scroll_res, dict) and not scroll_res.get("moved") and not scroll_res.get("at_end"):
                        # One boosted retry before concluding list cannot scroll further
                        scroll_res = _invoke_scroll_down(
                            scroll_fn,
                            boost=True,
                            rows=rows,
                            known_titles=known_titles,
                        )

                if not isinstance(scroll_res, dict) or not scroll_res.get("moved"):
                    boundary_note = "已翻页至列表底部"
                    self._log("info", "已翻页至列表底部，结束本轮扫描")
                    break
                # Wait briefly for virtualized list DOM to stabilize before scanning the newly revealed rows
                self._sleep(0.26)

        except Exception as exc:
            final_state = "error"
            stop_reason = f"followup_exception:{type(exc).__name__}"
            self._log("error", f"跟进回复运行异常：{type(exc).__name__}: {exc}")

        return self._finalize_run(
            final_state=final_state,
            stop_reason=stop_reason,
            active_alert=active_alert_out,
            outcomes=outcomes,
            boundary_note=boundary_note,
        )

    def _open_and_read_full_dialog(
        self,
        *,
        row: dict[str, Any],
        known_titles: tuple[str, ...],
        cancel_check_fn: Callable[[], str | None],
    ) -> dict[str, Any]:
        if row.get("is_selected"):
            dialog = self.auto_reply._read_dialog_full_history(
                known_job_titles=known_titles,
                cancel_check_fn=cancel_check_fn,
                safety_check_fn=self.auto_reply._safety_check,
            )
            if dialog.get("ok"):
                return dialog
        opened = self.boss.open_chat_conversation(
            {**row, "require_unread": False},
            known_job_titles=known_titles,
            cancel_check_fn=cancel_check_fn,
        )
        if not opened.get("ok"):
            return opened
        if callable(getattr(self.boss, "read_full_chat_dialog", None)):
            full = self.auto_reply._read_dialog_full_history(
                known_job_titles=known_titles,
                cancel_check_fn=cancel_check_fn,
                safety_check_fn=self.auto_reply._safety_check,
            )
            if full.get("ok") and not be._chat_native_conflict(opened, full):
                return full
        return opened

    def _handle_open_anomaly(
        self,
        dialog: dict[str, Any],
        open_reason: str,
    ) -> tuple[str, str, dict[str, Any] | None]:
        code = open_reason.removeprefix("anomaly:")
        if open_reason == "boss_app_error":
            inspection = self.anomaly_monitor.report_boss_app_error(dialog.get("boss_error") or {})
            alert = inspection.alert.to_dict()
        else:
            alert = self.auto_reply._safety_check() or self.anomaly_monitor.active_alert_dict()
        return "frozen", f"anomaly:{code}", alert

    def _finalize_run(
        self,
        *,
        final_state: str,
        stop_reason: str,
        active_alert: dict[str, Any] | None,
        outcomes: list[dict[str, Any]],
        boundary_note: str = "",
    ) -> dict[str, Any]:
        finished_iso = self._now_local().replace(microsecond=0).isoformat()
        with self._state_lock:
            elapsed = self.active_seconds()
            self._active_since = None
            self._finished_at = finished_iso
            self._state = final_state
            self._stop_reason = stop_reason
            self._active_alert = active_alert
            st_copy = dict(self._stats)
        note_suffix = f"（{boundary_note}）" if boundary_note else ""
        summary_msg = {
            "completed": (
                f"跟进回复已完成{note_suffix}：扫描 {st_copy.get('pages_scanned', 0)} 页，"
                f"范围内 {st_copy['in_range']} 条，待回复已回 {st_copy['replied_we_unreplied']} 条，"
                f"已读未回跟进 {st_copy['replied_peer_read']} 条，跳过送达未读 {st_copy.get('skipped_sent_unread', 0)} 条，"
                f"同步聊天 {st_copy['history_synced']} 条"
            ),
            "stopped": "跟进回复已手动停止",
            "frozen": "检测到异常或安全验证，跟进回复已立即冻结",
            "error": "跟进回复执行中断，请稍后重试",
        }.get(final_state, "跟进回复已结束")
        stage_map = {
            "completed": "finished",
            "stopped": "stopped",
            "frozen": "frozen",
            "error": "error",
        }
        self._emit_progress(
            stage=stage_map.get(final_state, "finished"),
            candidate="",
            job_title="",
            message=summary_msg,
            state=final_state,
            stop_reason=stop_reason,
            active_alert=active_alert,
        )
        self._log("warning" if final_state in ("frozen", "error") else "info", summary_msg)
        result = self.status()
        result["active_seconds"] = elapsed
        result["ok"] = final_state == "completed"
        result["outcomes"] = outcomes
        # Keep stop() able to join while the last event reads the ledger.
        # Release before on_finished, which can start the next hosting phase.
        with self._state_lock:
            if self._thread is threading.current_thread():
                self._thread = None
        return result
