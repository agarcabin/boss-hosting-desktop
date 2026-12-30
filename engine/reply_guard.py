"""Checks shared by the desktop reply loop and its read-only conversation view."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re


_CN = timezone(timedelta(hours=8))
# Notices can leak into the last text bubble through accessibility providers.
_NOTICE = re.compile(
    r"(?:对方|候选人|TA)(?:(?:刚刚?|已)?收藏了?(?:您|你)的(?:职位|岗位)|"
    r"(?:刚刚?|已)?(?:向您)?(?:申请|请求|希望|想要?)(?:和您|与您|跟您)?交换(?:微信|电话|手机号码?|联系方式|简历))"
    r"[。！! ]*$", re.I
)


def notice_tail(text: str) -> bool:
    return bool(_NOTICE.search(str(text or "").strip()))


def _instant(value):
    if isinstance(value, datetime):
        dt = value
    else:
        raw = str(value or "").strip()
        if not re.search(r"[ T]\d{2}:\d{2}", raw):
            return None
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=_CN)


def recent_exchange(item: dict, now: datetime) -> bool:
    """Only the card's own source time qualifies. Observation times are never evidence."""
    if item.get("sent_time_state") not in (None, "", "source_message", "source_separator"):
        return False
    if item.get("sent_at_precision") not in (None, "", "minute", "second", "millisecond"):
        return False
    stamp = _instant(item.get("sent_at"))
    return stamp is not None and 0 <= (_instant(now) - stamp).total_seconds() < 3600


def safe_wechat(value):
    if isinstance(value, str):
        value = value.strip()
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{4,31}", value) and value.lower() not in (
            "false", "unknown", "hidden", "masked", "redacted", "wechat", "exchanged"
        ):
            return value
    return None


def merge_chat(messages: list[dict]) -> list[dict]:
    """Merge synchronized copies one-for-one without dropping real repeated turns."""
    result = []
    # Keep source membership per occurrence. Two equal local bubbles can each
    # absorb one archive/cloud mirror. A minute bucket alone proves nothing.
    mirrors = {}
    for message in messages:
        body = message["content"].strip()
        direction = message["direction"]
        stamp = _instant(message.get("sent_at"))
        source = message.get("source_kind")
        norm = re.sub(r"\s+", "", body)
        notice = _NOTICE.search(body)
        if notice and notice.start() == 0:
            direction = "system"
            message = dict(message, direction="system", reply_source="system", reply_source_label="系统消息")
        key = (direction, norm)
        matches = mirrors.setdefault(key, [])
        if stamp:
            copy = next((sources for ts, sources in reversed(matches)
                         if source not in sources and abs((stamp - ts).total_seconds()) < 60), None)
            if copy is not None:
                copy.add(source)
                continue
            matches.append((stamp, {source}))
        result.append(message)

    # UIA reports fragments among unrelated system cards. Check adjacent
    # messages in the relevant stream and retain the original display order.
    hidden = set()
    inbound = []
    previous_reply = skipped_suffix = None
    norms = [re.sub(r"\s+", "", m["content"]) for m in result]
    stamps = [_instant(m.get("sent_at")) for m in result]

    for i, message in enumerate(result):
        def near(j):
            return bool(stamps[i] and stamps[j] and abs((stamps[i] - stamps[j]).total_seconds()) <= 10)

        if message["direction"] != "recruiter":
            is_notice = notice_tail(message["content"])
            if message["direction"] == "system" and not is_notice:
                continue
            if len(inbound) == 2 and is_notice and all(near(j) for j in inbound):
                a, b = inbound
                if (result[a]["direction"] == "candidate" and result[b]["direction"] == "system"
                        and norms[i] == norms[a] + norms[b]):
                    hidden.add(i)
                    continue
                if (message["direction"] == "system" and result[b]["direction"] == "candidate"
                        and result[a]["direction"] == "candidate" and norms[a] == norms[b] + norms[i]):
                    hidden.add(a)
            inbound = inbound[-1:] + [i]
            continue

        prev = previous_reply
        suffix, skipped_suffix = skipped_suffix, None
        if message.get("reply_source") != "hosting":
            previous_reply = None
            continue
        if prev is not None and near(prev):
            if suffix is not None and near(suffix) and norms[i] == norms[prev]:
                hidden.add(i)
                continue
            if 6 <= len(norms[i]) < len(norms[prev]) and norms[prev].endswith(norms[i]):
                hidden.add(i)
                skipped_suffix = i
                continue
            if 6 <= len(norms[prev]) < len(norms[i]) and norms[i].endswith(norms[prev]):
                hidden.add(prev)
        previous_reply = i
    return [m for i, m in enumerate(result) if i not in hidden]
