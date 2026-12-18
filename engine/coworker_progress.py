"""Any coworker contact <=7 days old skips; complete older history may continue.

Input is a small, directed UIA observation, never the full resume or page tree.
This module performs no browser operations and sends no messages.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

CN_TZ = timezone(timedelta(hours=8))
LOCAL_EXCEL_DEDUP_ENABLED = False

COWORKER_TAB_TITLES: frozenset[str] = frozenset({
    "同事沟通进度",
    "同事沟通记录",
    "同事沟通",
    "同事联系记录",
})

COWORKER_EMPTY_PHRASES: tuple[str, ...] = (
    "暂无同事沟通记录",
    "暂无同事沟通进度",
    "暂无沟通记录",
    "暂无沟通进度",
    "暂无记录",
    "暂无数据",
    "还没有同事",
    "暂无与ta沟通",
    "暂无与Ta沟通",
    "没有同事沟通",
    "无同事沟通",
    "未找到同事",
    "暂未有同事",
)

_NON_RECORD_HINTS: tuple[str, ...] = (
    "牛人分析器",
    "我的沟通进度",
    "沟通boss",
    "求职意愿",
    "偏好地点",
    "偏好工作地点",
    "查看你和同事",
    "查看全部",
    "暂未沟通",
    "未沟通过",
    "活跃",
    "在线",
    "回复率",
    "平均回复",
)

_RECORD_ACTION_RE = re.compile(
    r"(?:向\s*(?:Ta|ta|TA|他|她)\s*发起沟通|发起了?沟通|已向\s*(?:Ta|ta|TA|他|她)\s*打招呼|联系了\s*(?:Ta|ta|TA|他|她)|与\s*(?:Ta|ta|TA|他|她)\s*沟通|(?<!未)沟通过)",
    re.I,
)

_UNICODE_SPACE_RE = re.compile(r"[\u00a0\u1680\u2000-\u200b\u202f\u205f\u3000]+")
_FULLWIDTH_TRANS = str.maketrans(
    {
        "０": "0",
        "１": "1",
        "２": "2",
        "３": "3",
        "４": "4",
        "５": "5",
        "６": "6",
        "７": "7",
        "８": "8",
        "９": "9",
        "：": ":",
        "／": "/",
        "．": ".",
        "－": "-",
        "—": "-",
        "–": "-",
        "−": "-",
    }
)
_OCR_CJK_GAP_RE = re.compile(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[\u4e00-\u9fff])")
# Merge digit -> CJK time/date unit gaps (e.g. "2026 年" -> "2026年", "15 日" -> "15日", "3 天前" -> "3天前")
# and "年 08" / "月 15" -> "年08" / "月15", while NEVER deleting spaces after 日/号/天 before HH:MM!
_OCR_DIGIT_UNIT_GAP_RE = re.compile(r"(?<=\d)[ \t]+(?=[年月日号天周分钟小时秒个前])")
_OCR_YM_DIGIT_GAP_RE = re.compile(r"(?<=[年月])[ \t]+(?=\d)")
_OCR_SPACED_YEAR_RE = re.compile(r"(?<!\d)(\d)[ \t]+(\d)[ \t]+(\d)[ \t]+(\d)(?=[ \t]*[-/.年])")
_OCR_SPACED_TIME_RE = re.compile(
    r"(?<!\d)(\d)[ \t]*(\d)?[ \t]*:[ \t]*(\d)[ \t]*(\d)(?:[ \t]*:[ \t]*(\d)[ \t]*(\d))?(?!\d)"
)
_OCR_SPACED_2DIG_RE = re.compile(r"(?<=[-/.年月])[ \t]*(\d)[ \t]+(\d)(?!\d|:)")
_OCR_PUNCT_GAP_RE = re.compile(r"(?<=\d)[ \t]+([-/.])|([-/.])[ \t]+(?=\d)")
_OCR_REL_2DIG_RE = re.compile(r"(?<!\d)(\d)[ \t]+(\d)(?=(?:分钟|小时|天|周|个月|月)前)")

# Strict priority order:
# 1. Full YYYY-MM-DD HH:MM(:SS) (including '.', '/', '年/月/日', both "日 05:20" and tight "日05:20")
# 2. Full YYYY-MM-DD (date-only with 4-digit year)
# 3. MM月DD日 [HH:MM] / MM-DD [HH:MM]
# 4. 今天/昨天/前天 [HH:MM] and 刚刚 / N分钟|小时|天|周|个月前 (excluding 活跃/在线 activity tags)
# 5. Standalone pure HH:MM(:SS) ONLY when no date prefix exists
_FLEX_EXACT_DT_RE = re.compile(
    r"(?<!\d)(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})(?:[日号][T\s]*|[T\s]+)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)"
)
_FLEX_DATE_ONLY_RE = re.compile(
    r"(?<!\d)(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})[日号]?(?!\d)"
)
_FLEX_CN_MD_RE = re.compile(
    r"(?<!\d)(?<!年)(\d{1,2})月(\d{1,2})[日号]?(?:\s*(\d{1,2}):(\d{2})(?::(\d{2}))?)?(?!\d)"
)
_FLEX_NUM_MD_RE = re.compile(
    r"(?<!\d)(?<!\d[-/.])(\d{1,2})[-/.](\d{1,2})(?![-/.]\d)(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?(?![\dkKwW万千百十岁年%％元薪天人])"
)
_FLEX_DAY_WORD_RE = re.compile(
    r"(今天|昨天|前天)(?:\s*(\d{1,2}):(\d{2})(?::(\d{2}))?)?(?!\s*(?:活跃|在线))"
)
_FLEX_RELATIVE_RE = re.compile(
    r"(?:刚刚|(?<!\d)(\d{1,4})\s*(分钟|小时|天|周|个月|月)前)(?!\s*(?:活跃|在线|内活跃))"
)
_FLEX_TIME_ONLY_RE = re.compile(
    r"(?<!\d)(?<![-/.年月日号\d:])([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?(?!\d|:)"
)
_DANGLING_DATE_PREFIX_RE = re.compile(
    r"(?:\d{1,4}\s*[-/.年]\s*\d{0,2}(?:\s*[-/.月]\s*[^\s|]{0,8})?|\d{1,2}\s*月\s*[^\s|]{0,8}|\[INVALID_DT\])\s*$"
)
_CORRUPT_DATE_FRAGMENT_RE = re.compile(
    r"(?:\d{4}\s*[-/.年]\s*\d{0,2}(?:\s*[-/.月]\s*[^\s|]{0,8})?|\d{1,2}\s*月\s*[^\s|\u4e00-\u9fff]{0,6}[日号]?)"
)


def normalize_time_text(raw: str) -> str:
    """Collapse spurious WinRT OCR spacing and fullwidth punctuation without merging '日' + 'HH:MM'."""
    s = _UNICODE_SPACE_RE.sub(" ", str(raw or "")).translate(_FULLWIDTH_TRANS).strip()
    if not s:
        return ""
    s = _OCR_CJK_GAP_RE.sub("", s)
    s = _OCR_DIGIT_UNIT_GAP_RE.sub("", s)
    s = _OCR_YM_DIGIT_GAP_RE.sub("", s)
    s = _OCR_SPACED_YEAR_RE.sub(r"\1\2\3\4", s)

    def _join_time(m: re.Match[str]) -> str:
        hh = m.group(1) + (m.group(2) or "")
        mm = m.group(3) + m.group(4)
        if m.group(5) and m.group(6):
            return f"{hh}:{mm}:{m.group(5)}{m.group(6)}"
        return f"{hh}:{mm}"

    s = _OCR_SPACED_TIME_RE.sub(_join_time, s)
    s = _OCR_PUNCT_GAP_RE.sub(lambda m: m.group(1) or m.group(2) or "", s)
    s = _OCR_SPACED_2DIG_RE.sub(r"\1\2", s)
    s = re.sub(r"(?<!\d)(\d)[ \t]+(\d)(?=[月日号])", r"\1\2", s)
    s = _OCR_REL_2DIG_RE.sub(r"\1\2", s)
    s = _OCR_DIGIT_UNIT_GAP_RE.sub("", s)
    s = _OCR_YM_DIGIT_GAP_RE.sub("", s)
    return s


def format_cn_timestamp(dt_val: datetime) -> str:
    """Format a timezone-aware datetime as ISO-8601 +08:00 accepted by ``parse_greeting_time``."""
    cn_dt = dt_val.astimezone(CN_TZ)
    s = cn_dt.strftime("%Y-%m-%d %H:%M:%S%z")
    return s[:-2] + ":" + s[-2:] if len(s) >= 5 else s


def is_coworker_empty_text(raw: str) -> bool:
    """Return True when text explicitly states there are no coworker contact records."""
    norm = normalize_time_text(raw).lower()
    if not norm:
        return False
    return any(phrase.lower() in norm for phrase in COWORKER_EMPTY_PHRASES)


def is_coworker_chrome_or_non_record(raw: str) -> bool:
    """Return True for tab labels, intro headers, or non-coworker sidebar widgets."""
    norm = normalize_time_text(raw).strip()
    if not norm:
        return True
    if norm in COWORKER_TAB_TITLES:
        return True
    low = norm.lower()
    if any(hint in low for hint in _NON_RECORD_HINTS):
        return True
    if ("同事" in norm or "我的" in norm or "协作" in norm) and (
        "沟通进度" in norm or "沟通记录" in norm or norm in ("协作", "沟通进度", "沟通记录")
    ) and not _RECORD_ACTION_RE.search(norm):
        return True
    if norm in ("我的沟通进度", "沟通进度", "沟通记录", "协作", "协作进度"):
        return True
    return False


def is_coworker_record_marker(raw: str) -> bool:
    """Return True only when text represents an actual coworker contact event (not tab title/tips/analyzer)."""
    norm = normalize_time_text(raw).strip()
    if not norm or is_coworker_empty_text(norm) or is_coworker_chrome_or_non_record(norm):
        return False
    return bool(_RECORD_ACTION_RE.search(norm))


def has_coworker_timestamp_candidate(raw: str) -> bool:
    """Quick predicate used by UIA sidebar extractor so standalone timestamp nodes are never dropped."""
    norm = normalize_time_text(raw)
    if not norm or is_coworker_chrome_or_non_record(norm):
        return False
    return bool(
        _FLEX_EXACT_DT_RE.search(norm)
        or _FLEX_DATE_ONLY_RE.search(norm)
        or _FLEX_CN_MD_RE.search(norm)
        or _FLEX_NUM_MD_RE.search(norm)
        or _FLEX_DAY_WORD_RE.search(norm)
        or _FLEX_RELATIVE_RE.search(norm)
        or _FLEX_TIME_ONLY_RE.search(norm)
    )


def extract_greeting_timestamps_with_status(
    raw: str,
    *,
    reference_time: datetime,
) -> tuple[list[datetime], bool]:
    """Extract valid coworker timestamps and report whether any date-prefixed fragment failed to parse.

    Returns ``(timestamps, has_unparseable_date)``. When a syntactic date/datetime span fails calendar
    validation (e.g. ``2026-02-29 05:20``, ``2026年13月40日 05:20``, ``2026-08-?? 05:20``), the entire
    span is scrubbed so trailing ``HH:MM`` can NEVER degrade into today's timestamp, and
    ``has_unparseable_date=True`` signals callers to route conservatively to manual review.
    """
    if reference_time.tzinfo is None:
        raise ValueError("reference_time must include timezone")
    norm = normalize_time_text(raw)
    if not norm or is_coworker_chrome_or_non_record(norm):
        return [], False

    now_cn = reference_time.astimezone(CN_TZ)
    results: list[datetime] = []
    has_invalid_date = False
    remaining = norm

    def _consume(pattern: re.Pattern[str], handler, *, scrub_on_invalid: bool = False) -> None:
        nonlocal remaining, has_invalid_date

        def _repl(match: re.Match[str]) -> str:
            nonlocal has_invalid_date
            parsed = handler(match)
            if parsed is not None:
                results.append(parsed)
                return " | "
            if scrub_on_invalid:
                has_invalid_date = True
                return " [INVALID_DT] "
            return match.group(0)

        remaining = pattern.sub(_repl, remaining)

    def _handle_exact_dt(m: re.Match[str]) -> datetime | None:
        try:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if not (2000 <= y <= 2100):
                return None
            hh, mm, ss = int(m.group(4)), int(m.group(5)), int(m.group(6) or 0)
            return datetime(y, mo, d, hh, mm, ss, tzinfo=CN_TZ)
        except ValueError:
            return None

    def _handle_day_word(m: re.Match[str]) -> datetime | None:
        offset = {"今天": 0, "昨天": 1, "前天": 2}[m.group(1)]
        base_day = (now_cn - timedelta(days=offset)).replace(hour=0, minute=0, second=0, microsecond=0)
        if m.group(2) and m.group(3):
            try:
                return base_day.replace(
                    hour=int(m.group(2)),
                    minute=int(m.group(3)),
                    second=int(m.group(4) or 0),
                )
            except ValueError:
                return None
        return min(now_cn, base_day.replace(hour=23, minute=59, second=59))

    def _handle_relative(m: re.Match[str]) -> datetime | None:
        if m.group(0).startswith("刚刚"):
            return now_cn
        qty = int(m.group(1))
        unit = m.group(2)
        if unit == "分钟":
            delta = timedelta(minutes=qty)
        elif unit == "小时":
            delta = timedelta(hours=qty)
        elif unit == "天":
            delta = timedelta(days=qty)
        elif unit == "周":
            delta = timedelta(days=qty * 7)
        else:
            # 个月 / 月: conservatively use 30 days per month (1个月前 > 7天)
            delta = timedelta(days=qty * 30)
        return (reference_time - delta).astimezone(CN_TZ)

    def _handle_date_only(m: re.Match[str]) -> datetime | None:
        try:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if not (2000 <= y <= 2100):
                return None
            return min(now_cn, datetime(y, mo, d, 23, 59, 59, tzinfo=CN_TZ))
        except ValueError:
            return None

    def _handle_month_day(m: re.Match[str]) -> datetime | None:
        try:
            mo, d = int(m.group(1)), int(m.group(2))
            if not (1 <= mo <= 12 and 1 <= d <= 31):
                return None
            hh = int(m.group(3)) if m.group(3) else 23
            mm = int(m.group(4)) if m.group(4) else 59
            ss = int(m.group(5)) if m.group(5) else (0 if m.group(3) else 59)
            if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
                return None
            # Support yearless 02-29 / 2月29日 in non-leap years by resolving to most recent valid past year
            cand: datetime | None = None
            for back_years in range(0, 9):
                cand_year = now_cn.year - back_years
                try:
                    dt_try = datetime(cand_year, mo, d, hh, mm, ss, tzinfo=CN_TZ)
                except ValueError:
                    continue
                if dt_try <= now_cn + timedelta(days=1):
                    cand = dt_try
                    break
            if cand is None:
                return None
            return min(now_cn, cand)
        except ValueError:
            return None

    def _handle_time_only(m: re.Match[str]) -> datetime | None:
        nonlocal has_invalid_date
        # Never extract standalone HH:MM when immediately preceded by an unconsumed/corrupted date prefix
        prefix = remaining[: m.start()]
        if _DANGLING_DATE_PREFIX_RE.search(prefix):
            has_invalid_date = True
            return None
        try:
            hh = int(m.group(1))
            mm = int(m.group(2))
            ss = int(m.group(3) or 0)
            base_day = now_cn.replace(hour=0, minute=0, second=0, microsecond=0)
            cand = base_day.replace(hour=hh, minute=mm, second=ss)
            if cand > now_cn + timedelta(minutes=5):
                cand -= timedelta(days=1)
            return min(now_cn, cand)
        except ValueError:
            return None

    # Strict descending specificity: YYYY-MM-DD HH:MM -> YYYY-MM-DD -> MM-DD -> relative/day-word -> pure HH:MM
    _consume(_FLEX_EXACT_DT_RE, _handle_exact_dt, scrub_on_invalid=True)
    _consume(_FLEX_DATE_ONLY_RE, _handle_date_only, scrub_on_invalid=True)
    _consume(_FLEX_CN_MD_RE, _handle_month_day, scrub_on_invalid=True)
    _consume(_FLEX_NUM_MD_RE, _handle_month_day, scrub_on_invalid=True)
    _consume(_FLEX_DAY_WORD_RE, _handle_day_word, scrub_on_invalid=True)
    _consume(_FLEX_RELATIVE_RE, _handle_relative, scrub_on_invalid=False)
    _consume(_FLEX_TIME_ONLY_RE, _handle_time_only, scrub_on_invalid=False)

    if not has_invalid_date and _CORRUPT_DATE_FRAGMENT_RE.search(remaining):
        # Ignore benign job/salary ranges like "2020-2024" or "3-5年"; flag leftover broken date prefixes
        for m_rem in _CORRUPT_DATE_FRAGMENT_RE.finditer(remaining):
            frag = m_rem.group(0).strip()
            if any(ch in frag for ch in ("年", "月", "日", "?", "？")) or re.match(r"^\d{4}[-/.]\d{1,2}[-/.]", frag):
                has_invalid_date = True
                break

    return results, has_invalid_date


def extract_greeting_timestamps(raw: str, *, reference_time: datetime) -> list[datetime]:
    """Extract all valid BOSS coworker timestamps from normalized/mixed/OCR text."""
    stamps, _ = extract_greeting_timestamps_with_status(raw, reference_time=reference_time)
    return stamps


def parse_greeting_time(value: str) -> datetime:
    value = value.strip()
    # Do not guess the year/time from relative or date-only labels.
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?", value):
        raise ValueError("first_coworker_time_unreadable")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return stamp.replace(tzinfo=CN_TZ) if stamp.tzinfo is None else stamp


def date_interval(value, observed):
    """Only unambiguous dates; relative labels are anchored to observation time."""
    try:
        exact=parse_greeting_time(value)
        return exact,exact
    except (ValueError,TypeError):pass
    match=re.fullmatch(r'(今天|昨天)(?:\s*(\d{1,2}):(\d{2}))?',value.strip())
    if match:
        day=observed.astimezone(CN_TZ).replace(hour=0,minute=0,second=0,microsecond=0)
        if match[1]=='昨天':day-=timedelta(days=1)
        if match[2]:
            try:exact=day.replace(hour=int(match[2]),minute=int(match[3]))
            except ValueError:return None
            return exact,exact
        return day,day+timedelta(days=1)-timedelta(microseconds=1)
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}',value.strip()):
        try:day=datetime.fromisoformat(value.strip()).replace(tzinfo=CN_TZ)
        except ValueError:return None
        return day,day+timedelta(days=1)-timedelta(microseconds=1)
    return None


def format_coworker_contact_summary(
    stamp: datetime,
    *,
    at: datetime,
    threshold_days: float = 7,
    skipped: bool,
) -> dict[str, Any]:
    """Build human-readable Chinese date/days-ago explanation aligned with the 24h*N (168h) threshold."""
    now_cn = at.astimezone(CN_TZ)
    stamp_cn = stamp.astimezone(CN_TZ)
    is_date_only = stamp_cn.hour == 23 and stamp_cn.minute == 59 and stamp_cn.second == 59
    if is_date_only:
        display_time = stamp_cn.strftime("%Y-%m-%d")
    else:
        display_time = stamp_cn.strftime("%Y-%m-%d %H:%M")

    elapsed_seconds = max(0.0, (now_cn - stamp_cn).total_seconds())
    elapsed_hours = round(elapsed_seconds / 3600.0, 1)
    threshold_hours = round(float(threshold_days) * 24.0, 1)
    cal_days = max(0, (now_cn.date() - stamp_cn.date()).days)
    full_24h_days = max(0, int(elapsed_seconds // 86400))
    thresh_label = f"{threshold_days:g}"
    thresh_hours_label = f"{threshold_hours:g}"

    if skipped:
        # Within <= threshold_hours (e.g. <= 168h). Avoid saying "7 天前" when < 168h on the 7th calendar day.
        if not is_date_only and float(cal_days) >= float(threshold_days) and full_24h_days < float(threshold_days):
            days_ago = full_24h_days
            summary_zh = (
                f"同事 {display_time}（{int(elapsed_hours)} 小时前，未满 {thresh_label} 天/{thresh_hours_label} 小时）"
                f"已沟通，{thresh_label} 天内自动跳过"
            )
        else:
            days_ago = cal_days
            summary_zh = f"同事 {display_time}（{days_ago} 天前）已沟通，{thresh_label} 天内自动跳过"
    else:
        # Strictly > threshold_hours (e.g. > 168h). Avoid contradictory "7 天前，超过 7 天放行" on same calendar day 7!
        if float(cal_days) <= float(threshold_days):
            days_ago = max(cal_days, full_24h_days)
            summary_zh = (
                f"同事上次沟通于 {display_time}（已满 {int(elapsed_hours)} 小时，"
                f"超过 {thresh_label} 天/{thresh_hours_label} 小时放行）"
            )
        else:
            days_ago = cal_days
            summary_zh = f"同事上次沟通于 {display_time}（{days_ago} 天前，超过 {thresh_label} 天放行）"

    return {
        "display_time": display_time,
        "days_ago": days_ago,
        "elapsed_hours": elapsed_hours,
        "threshold_hours": threshold_hours,
        "threshold_label": thresh_label,
        "summary_zh": summary_zh,
    }


def evaluate(observation: dict | None, at: datetime | None = None, threshold_days=7) -> dict:
    at = at or datetime.now(timezone.utc)
    if at.tzinfo is None:
        raise ValueError("checked_at must include timezone")
    observation = observation if isinstance(observation, dict) else {}
    state = observation.get("state", "unavailable")
    evidence = str(observation.get("evidence", "")).strip()
    result = {"action": "review", "reason": "coworker_check_required",
              "state": state, "first_greeting_at": observation.get("first_greeting_at"),
              "evidence": evidence, "checked_at": at.isoformat(), "skip": False,
              "may_continue": False, "threshold_days": threshold_days,
              "lookup_completed": observation.get("lookup_completed") is True}
    records=observation.get('records')
    result.update(records=records,records_complete=observation.get('records_complete') is True)
    if not evidence:
        return result
    if state == "empty" and not observation.get("first_greeting_at") and not records:
        return dict(result, action="continue", reason="no_coworker_greetings", may_continue=True)
    if (state == "not_found" and observation.get("lookup_completed") is True
            and not observation.get("first_greeting_at") and not records):
        return dict(result, action="continue", reason="coworker_not_found_user_policy", may_continue=True)
    if state not in ("first_record","records"):
        return dict(result, reason="coworker_progress_unavailable")
    if records is None:records=[observation.get('first_greeting_at')]
    if not isinstance(records,list) or not records:return dict(result,reason='coworker_times_unreadable')

    error=None
    valid_stamps: list[datetime] = []
    for record in records:
        value=record.get('greeting_at') if isinstance(record,dict) else record
        try:stamp=parse_greeting_time(str(value or ''))
        except (TypeError,ValueError):
            error='coworker_time_unreadable';continue
        if stamp > at + timedelta(minutes=5):
            error='coworker_time_in_future';continue
        if stamp > at:
            stamp = at
        valid_stamps.append(stamp)

    # Always sort and select the LATEST timestamp across all valid coworker records before threshold comparison
    valid_stamps.sort()
    cutoff = at - timedelta(hours=float(threshold_days) * 24.0)
    if valid_stamps:
        latest_stamp = valid_stamps[-1]
        if latest_stamp >= cutoff:
            summary_info = format_coworker_contact_summary(
                latest_stamp, at=at, threshold_days=threshold_days, skipped=True
            )
            return dict(
                result,
                action='skip',
                skip=True,
                may_continue=False,
                matched_greeting_at=latest_stamp.isoformat(),
                matched_display=summary_info["display_time"],
                matched_days_ago=summary_info["days_ago"],
                matched_elapsed_hours=summary_info["elapsed_hours"],
                reason_zh=summary_info["summary_zh"],
                reason=f'coworker_within_or_exactly_{threshold_days:g}_days',
            )

    if error and not valid_stamps:
        return dict(result, reason=error)
    if not result['records_complete'] and not observation.get('first_record_only') and not valid_stamps:
        return dict(result, reason='coworker_history_incomplete_requires_fresh_lookup')
    extra_old: dict[str, Any] = {}
    if valid_stamps:
        latest_stamp = valid_stamps[-1]
        summary_info = format_coworker_contact_summary(
            latest_stamp, at=at, threshold_days=threshold_days, skipped=False
        )
        extra_old = {
            "latest_greeting_at": latest_stamp.isoformat(),
            "latest_display": summary_info["display_time"],
            "latest_days_ago": summary_info["days_ago"],
            "latest_elapsed_hours": summary_info["elapsed_hours"],
            "reason_zh": summary_info["summary_zh"],
        }
    return dict(
        result,
        action='continue',
        may_continue=True,
        reason=f'all_coworker_contacts_older_than_{threshold_days:g}_days',
        **extra_old,
    )


def disabled(rules):
    config = rules.get('hr_job_config', {})
    return config.get('coworker_zero_disables') is True and config.get('coworker_days') == 0


def evaluate_for_rules(observation, rules, at=None):
    """Worker v2 permits attempted but unreadable checks, never a known recent contact."""
    import recruiting_rules
    if disabled(rules):
        return dict(state='disabled', action='not_applicable', may_continue=True, skip=False,
                    reason='coworker_check_disabled_by_config', evidence='同事配置为0天，未判断同事沟通',
                    lookup_completed=False, notice_required=False)
    result = evaluate(observation, at, rules.get('hr_job_config', {}).get('coworker_days', 7))
    if rules.get('coworker_notice_policy') == 1:
        if not isinstance(observation, dict) or observation.get('state') in (None, 'not_checked'):
            return result
        records=list(observation.get('records') or [])
        if observation.get('first_greeting_at'):records.append(observation['first_greeting_at'])
        checked=at or datetime.now(timezone.utc)
        threshold=rules.get('hr_job_config',{}).get('coworker_days',7)
        try:observed=datetime.fromisoformat(observation.get('observed_at',''))
        except (ValueError,TypeError):observed=checked
        if observed.tzinfo is None:observed=checked
        all_old=bool(records)
        for record in records:
            value=record.get('greeting_at') if isinstance(record,dict) else record
            interval=date_interval(str(value or ''),observed)
            if not interval:
                all_old=False;continue
            start,end=interval;cutoff=checked-timedelta(days=threshold)
            if cutoff <= start <= checked:
                return dict(result,skip=True,may_continue=False,action='skip',reason=f'coworker_within_or_exactly_{threshold:g}_days')
            if end>=cutoff:all_old=False
        if result.get('skip'):
            return result
        if all_old and observation.get('records_complete') and observation.get('evidence'):
            return dict(result,action='continue',may_continue=True,reason='all_confirmed_contacts_older_than_threshold')
        if result['may_continue'] and observation.get('state') != 'not_found':
            return result
        return dict(result, action='continue', may_continue=True, notice_required=True,
                    reason='coworker_unknown_requires_chat_notice', unreadable_reason=result['reason'])
    if not recruiting_rules.worker_v2(rules):
        return result
    if not isinstance(observation, dict) or not observation or observation.get('state') in (None, 'not_checked'):
        return result
    at = at or datetime.now(timezone.utc)
    records = observation.get('records')
    records = list(records) if isinstance(records, list) else []
    if observation.get('first_greeting_at'):
        records.append(observation['first_greeting_at'])
    recent_v2: list[datetime] = []
    for record in records:
        value = record.get('greeting_at') if isinstance(record, dict) else record
        try:
            stamp = parse_greeting_time(str(value or ''))
        except (ValueError, TypeError):
            continue
        if at - timedelta(days=7) <= stamp <= at + timedelta(minutes=5):
            recent_v2.append(min(stamp, at))
    if recent_v2:
        latest_v2 = max(recent_v2)
        return dict(result, action='skip', skip=True, may_continue=False,
                    matched_greeting_at=latest_v2.isoformat(), reason='coworker_within_or_exactly_7_days')
    if result['may_continue']:
        return result
    return dict(result, action='continue', skip=False, may_continue=True,
                unreadable_reason=result['reason'], reason='worker_unreadable_coworker_allowed_by_user')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Small directed UIA observation JSON")
    parser.add_argument("--checked-at", help="Explicit timezone-aware time for replay/testing")
    args = parser.parse_args()
    observation = json.loads(args.input.read_text(encoding="utf-8-sig"))
    at = datetime.fromisoformat(args.checked_at) if args.checked_at else None
    print(json.dumps(evaluate(observation, at), ensure_ascii=False))


if __name__ == "__main__":
    main()
