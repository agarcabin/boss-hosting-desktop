"""Safe bidirectional linking between greeted candidates and replied conversations,
plus contact-exchange badge aggregation (WeChat / Phone / Resume).

Strictly scoped to a single owner/account_key:
1. Primary match: exact non-empty, non-placeholder candidate/conversation identifier
   (``candidate_uid``, ``native_candidate_id``, ``native_geek_id``, ``geek_id``,
   ``conversation_key``).
2. Fallback match: ONLY when both sides carry an exact, unmasked, non-placeholder
   BOSS name (no ``*`` / ``＊``, not ``候选人``/``未知候选人``/``牛人`` etc.) AND
   either:
   - both sides have the same non-empty normalized ``job_title`` without duplicate
     candidate-ID ambiguity under ``(name, job_title)``, OR
   - the name is globally unambiguous across both sets (at most 1 distinct candidate
     per side) and the two sides do not hold conflicting non-empty candidate UIDs.
"""
from __future__ import annotations

import re
from typing import Any

_PLACEHOLDER_NAMES: frozenset[str] = frozenset({
    "候选人",
    "当前候选人",
    "未知候选人",
    "牛人",
    "未命名",
    "未知",
    "姓名未获取",
    "求职者",
    "用户",
})
_PLACEHOLDER_NAME_PREFIXES: tuple[str, ...] = (
    "候选人#",
    "历史记录#",
    "姓名未",
    "未知",
    "未命名",
)
_PLACEHOLDER_JOBS: frozenset[str] = frozenset({
    "岗位",
    "职位",
    "未标注岗位",
    "待确认岗位",
    "当前对话岗位",
    "未知岗位",
})
_PLACEHOLDER_UID_PREFIXES: tuple[str, ...] = (
    "unknown",
    "row-",
    "synthetic-",
    "conv-unknown",
)


def clean_boss_name(raw: Any) -> str:
    return " ".join(str(raw or "").split()).strip()


def is_exact_unmasked_boss_name(raw: Any) -> bool:
    name = clean_boss_name(raw)
    if len(name) < 2:
        return False
    if "*" in name or "＊" in name:
        return False
    if name in _PLACEHOLDER_NAMES:
        return False
    if any(name.startswith(prefix) for prefix in _PLACEHOLDER_NAME_PREFIXES):
        return False
    return True


def normalize_job_title(raw: Any) -> str:
    title = " ".join(str(raw or "").split()).strip()
    if not title or title in _PLACEHOLDER_JOBS:
        return ""
    return re.sub(r"\s+", " ", title).lower()


def _valid_uid(raw: Any) -> str:
    val = str(raw or "").strip()
    if not val or len(val) < 3:
        return ""
    low = val.lower()
    if any(low.startswith(p) for p in _PLACEHOLDER_UID_PREFIXES):
        return ""
    if val in _PLACEHOLDER_NAMES:
        return ""
    return val


def extract_candidate_ids(row: dict[str, Any]) -> set[str]:
    """Return all reliable candidate/conversation identifiers on a greeting or reply record."""
    ids: set[str] = set()
    for field in (
        "candidate_uid",
        "native_candidate_id",
        "native_geek_id",
        "geek_id",
        "candidate_id",
        "conversation_key",
    ):
        val = _valid_uid(row.get(field))
        if val:
            ids.add(val)
    return ids


def extract_primary_candidate_uids(row: dict[str, Any]) -> set[str]:
    """Return candidate-level UIDs (excluding conversation_key) for conflict detection."""
    ids: set[str] = set()
    for field in (
        "candidate_uid",
        "native_candidate_id",
        "native_geek_id",
        "geek_id",
        "candidate_id",
    ):
        val = _valid_uid(row.get(field))
        if val:
            ids.add(val)
    return ids


_EXCHANGE_VALUE_PLACEHOLDERS: frozenset[str] = frozenset({
    "",
    "否",
    "无",
    "未交换",
    "none",
    "null",
})


def normalize_reply_source(raw: Any, *, question_summary: str = "", needs_verification: bool = False) -> str:
    """Normalize reply source code to ``auto_rag`` / ``auto_followup`` / ``fallback`` / ``manual``."""
    s = str(raw or "").strip().lower()
    if s in ("auto_followup", "followup", "peer_read_unreplied") or "自动跟进" in str(question_summary or ""):
        return "auto_followup"
    if s in ("fallback",) or (not s and needs_verification):
        return "fallback"
    if s in ("manual", "manual_takeover", "human", "人工", "人工接管", "人工回复"):
        return "manual"
    return "auto_rag"


def format_reply_source_label(raw: Any, *, question_summary: str = "", needs_verification: bool = False) -> str:
    """Return user-facing Chinese reply source label: ``托管回复`` or ``人工回复``."""
    norm = normalize_reply_source(raw, question_summary=question_summary, needs_verification=needs_verification)
    if norm == "manual":
        return "人工回复"
    return "托管回复"


def _pick_real_exchange_value(
    sources: list[dict[str, Any]],
    primary_keys: tuple[str, ...],
    contact_channel: str,
    *,
    allow_status_label: bool = False,
    status_placeholders: frozenset[str] = frozenset(),
) -> str | None:
    best_status: str | None = None
    for src in sources:
        if not isinstance(src, dict):
            continue
        candidates: list[Any] = [src.get(k) for k in primary_keys]
        contacts = src.get("contacts")
        if isinstance(contacts, dict):
            ch = contacts.get(contact_channel)
            if isinstance(ch, dict):
                candidates.append(ch.get("value"))
            elif isinstance(ch, str):
                candidates.append(ch)
        for val in candidates:
            text = " ".join(str(val or "").split()).strip()
            if not text or text.lower() in _EXCHANGE_VALUE_PLACEHOLDERS:
                continue
            if text in status_placeholders:
                if allow_status_label and best_status is None:
                    best_status = text
                continue
            return text
    return best_status


def resolve_reply_exchange_flags(
    row: dict[str, Any],
    *,
    exchange_status_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, bool]:
    """Resolve ``wechat_exchanged`` / ``phone_exchanged`` / ``resume_exchanged`` for one reply row."""
    details = resolve_reply_exchange_details(row, exchange_status_map=exchange_status_map)
    return {
        "wechat_exchanged": bool(details["wechat_exchanged"]),
        "phone_exchanged": bool(details["phone_exchanged"]),
        "resume_exchanged": bool(details["resume_exchanged"]),
    }


def resolve_reply_exchange_details(
    row: dict[str, Any],
    *,
    exchange_status_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve boolean exchange flags + real extracted ``exchanged_wechat`` / ``exchanged_phone`` / ``exchanged_resume``."""
    wechat = bool(row.get("wechat_exchanged"))
    phone = bool(row.get("phone_exchanged"))
    resume = bool(row.get("resume_exchanged"))

    # Legacy backfill from `exchange_action` stored on sent_replies
    ex_act = row.get("exchange_action")
    if isinstance(ex_act, dict) and ex_act.get("ok"):
        kind = str(ex_act.get("kind") or "").strip().lower()
        state = str(ex_act.get("state") or "").strip().lower()
        if state in ("exchange_sent", "exchange_clicked", "exchange_accepted", "exchanged", ""):
            if kind == "wechat":
                wechat = True
            elif kind == "phone":
                phone = True
            elif kind == "resume":
                resume = True

    map_entries: list[dict[str, Any]] = []
    if isinstance(exchange_status_map, dict):
        lookup_keys = [
            str(row.get("conversation_key") or "").strip(),
            str(row.get("candidate_uid") or "").strip(),
            str(row.get("native_conversation_id") or "").strip(),
            str(row.get("conversation_id") or "").strip(),
        ]
        for key in lookup_keys:
            if not key:
                continue
            entry = exchange_status_map.get(key)
            if isinstance(entry, dict):
                map_entries.append(entry)
                wechat = wechat or bool(entry.get("wechat_exchanged"))
                phone = phone or bool(entry.get("phone_exchanged"))
                resume = resume or bool(entry.get("resume_exchanged"))

    sources = [row, *map_entries]
    exchanged_wechat = _pick_real_exchange_value(
        sources,
        ("exchanged_wechat", "wechat_id", "wechat"),
        "wechat",
        allow_status_label=False,
        status_placeholders=frozenset({"已交换微信"}),
    )
    exchanged_phone = _pick_real_exchange_value(
        sources,
        ("exchanged_phone", "phone", "phone_number"),
        "phone",
        allow_status_label=False,
        status_placeholders=frozenset({"已交换电话"}),
    )
    exchanged_resume = _pick_real_exchange_value(
        sources,
        ("exchanged_resume", "resume_name", "resume_file"),
        "resume",
        allow_status_label=True,
        status_placeholders=frozenset({"已交换简历"}),
    )

    if exchanged_wechat:
        wechat = True
    if exchanged_phone:
        phone = True
    if exchanged_resume:
        resume = True

    return {
        "wechat_exchanged": wechat,
        "phone_exchanged": phone,
        "resume_exchanged": resume,
        "exchanged_wechat": exchanged_wechat,
        "exchanged_phone": exchanged_phone,
        "exchanged_resume": exchanged_resume,
    }


def _row_exact_name(row: dict[str, Any]) -> str:
    if row.get("source_name_masked") is True:
        return ""
    for field in ("candidate_display_name", "candidate_name", "candidate_alias"):
        val = clean_boss_name(row.get(field))
        if is_exact_unmasked_boss_name(val):
            return val
    return ""


def _distinct_entity_tokens(rows: list[dict[str, Any]]) -> set[str]:
    """Count distinct candidate identities among rows sharing the same exact name."""
    tokens: set[str] = set()
    for row in rows:
        uids = extract_primary_candidate_uids(row)
        if uids:
            tokens.add(sorted(uids)[0])
        else:
            conv = _valid_uid(row.get("conversation_key"))
            if conv:
                tokens.add(f"conv:{conv}")
    return tokens


def _build_greet_summary_snapshot(greet: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(greet.get("id") or ""),
        "run_id": str(greet.get("run_id") or ""),
        "timestamp": str(greet.get("timestamp") or ""),
        "candidate_display_name": str(greet.get("candidate_display_name") or greet.get("candidate_name") or ""),
        "candidate_name": str(greet.get("candidate_name") or ""),
        "candidate_name_state": str(greet.get("candidate_name_state") or "source_full"),
        "candidate_alias": str(greet.get("candidate_alias") or greet.get("candidate_name") or "候选人"),
        "job_title": str(greet.get("job_title") or ""),
        "decision": str(greet.get("decision") or "sent"),
        "score": greet.get("score"),
        "hits": list(greet.get("hits") or []),
        "negative_hits": list(greet.get("negative_hits") or []),
        "reason_code": str(greet.get("reason_code") or ""),
        "reason_zh": str(greet.get("reason_zh") or ""),
        "duration_seconds": greet.get("duration_seconds"),
        "ai_decision": str(greet.get("ai_decision") or ""),
        "resume_image_path": greet.get("resume_image_path"),
        "resume_image_url": greet.get("resume_image_url"),
        "resume_summary": greet.get("resume_summary"),
        "resume_highlights": greet.get("resume_highlights"),
    }


def dashboard_resume(row: dict[str, Any], greetings: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Match only within an owner-scoped page. Never use a display name as a resume key."""
    uids = extract_primary_candidate_uids(row)
    chat = _valid_uid(str(row.get("conversation_key") or row.get("conversation_id") or "").removeprefix("chat:"))
    if not uids and not chat:
        return None
    matches = []
    identities = set()
    for item in greetings:
        other = extract_primary_candidate_uids(item)
        same_uid = bool(uids & other)
        same_chat = chat and chat == str(item.get("conversation_key") or "").removeprefix("chat:")
        if not same_uid and (not same_chat or (uids and other)):
            continue
        if not uids and other:
            identities.add(frozenset(other))
        if item.get("resume_image_path") or item.get("resume_image_url") or item.get("resume_summary"):
            matches.append(item)
    if len(identities) > 1:
        return None
    # Input is newest first. Prefer this job, then a saved screenshot over a summary.
    job = normalize_job_title(row.get("job_title"))
    return max(matches, key=lambda item: (
        bool(job and job == normalize_job_title(item.get("job_title"))),
        bool(item.get("resume_image_path") or item.get("resume_image_url")),
    ), default=None)


def link_greetings_and_replies(
    greetings: list[dict[str, Any]],
    replies: list[dict[str, Any]],
    *,
    exchange_status_map: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Safely cross-link greeting records and reply records within a single account.

    Returns ``(reply_link_by_id, greeting_link_by_id)``.
    """
    if not greetings or not replies:
        return {}, {}

    # Pre-resolve exchange flags & extracted values per reply row
    reply_flags: dict[str, dict[str, Any]] = {}
    for idx, rep in enumerate(replies):
        rid = str(rep.get("id") or f"rep-{idx}")
        reply_flags[rid] = resolve_reply_exchange_details(rep, exchange_status_map=exchange_status_map)

    # Index greetings by exact ID and by exact unmasked name
    greets_by_uid: dict[str, list[dict[str, Any]]] = {}
    greets_by_name: dict[str, list[dict[str, Any]]] = {}
    greets_by_name_job: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for g in greetings:
        for cid in extract_candidate_ids(g):
            greets_by_uid.setdefault(cid, []).append(g)
        exact = _row_exact_name(g)
        if exact:
            greets_by_name.setdefault(exact, []).append(g)
            nj = normalize_job_title(g.get("job_title"))
            if nj:
                greets_by_name_job.setdefault((exact, nj), []).append(g)

    # Index replies by exact unmasked name for ambiguity detection
    replies_by_name: dict[str, list[dict[str, Any]]] = {}
    replies_by_name_job: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for rep in replies:
        exact = _row_exact_name(rep)
        if exact:
            replies_by_name.setdefault(exact, []).append(rep)
            nj = normalize_job_title(rep.get("job_title"))
            if nj:
                replies_by_name_job.setdefault((exact, nj), []).append(rep)

    def _pick_best_greeting(candidates: list[dict[str, Any]]) -> dict[str, Any]:
        def _rank(g: dict[str, Any]) -> tuple[int, int, str]:
            is_sent = 1 if str(g.get("decision") or "") == "sent" else 0
            has_resume = 1 if (g.get("resume_image_path") or g.get("resume_image_url") or g.get("resume_summary")) else 0
            return (is_sent, has_resume, str(g.get("timestamp") or ""))

        return max(candidates, key=_rank)

    reply_link_by_id: dict[str, dict[str, Any]] = {}
    matched_replies_by_greet_id: dict[str, list[dict[str, Any]]] = {}

    for idx, rep in enumerate(replies):
        rid = str(rep.get("id") or f"rep-{idx}")
        rep_all_ids = extract_candidate_ids(rep)
        rep_primary_uids = extract_primary_candidate_uids(rep)

        matched_greets: list[dict[str, Any]] = []
        # 1) Primary match: exact non-placeholder ID
        if rep_all_ids:
            seen_gids: set[str] = set()
            for cid in rep_all_ids:
                for g in greets_by_uid.get(cid, ()):
                    gid = str(g.get("id") or id(g))
                    if gid not in seen_gids:
                        seen_gids.add(gid)
                        matched_greets.append(g)

        # 2) Safe fallback: exact unmasked BOSS name within same account
        if not matched_greets:
            exact = _row_exact_name(rep)
            if exact:
                nj = normalize_job_title(rep.get("job_title"))
                candidate_pool: list[dict[str, Any]] = []
                if nj and (exact, nj) in greets_by_name_job:
                    g_group = greets_by_name_job[(exact, nj)]
                    r_group = replies_by_name_job.get((exact, nj), [rep])
                    if len(_distinct_entity_tokens(g_group)) <= 1 and len(_distinct_entity_tokens(r_group)) <= 1:
                        candidate_pool = g_group
                elif exact in greets_by_name:
                    g_all = greets_by_name[exact]
                    r_all = replies_by_name.get(exact, [rep])
                    g_jobs = {normalize_job_title(x.get("job_title")) for x in g_all if normalize_job_title(x.get("job_title"))}
                    if (
                        len(_distinct_entity_tokens(g_all)) <= 1
                        and len(_distinct_entity_tokens(r_all)) <= 1
                        and (not nj or not g_jobs or nj in g_jobs or len(g_jobs) <= 1)
                    ):
                        candidate_pool = g_all

                for g in candidate_pool:
                    g_primary_uids = extract_primary_candidate_uids(g)
                    if rep_primary_uids and g_primary_uids and not (rep_primary_uids & g_primary_uids):
                        continue
                    matched_greets.append(g)

        if not matched_greets:
            continue

        best_greet = _pick_best_greeting(matched_greets)
        reply_link_by_id[rid] = {
            "greeted": True,
            "greeted_at": str(best_greet.get("timestamp") or "") or None,
            "greet_job_title": str(best_greet.get("job_title") or "") or None,
            "greet_score": best_greet.get("score"),
            "greet_record": _build_greet_summary_snapshot(best_greet),
        }
        for g in matched_greets:
            gid = str(g.get("id") or "")
            if gid:
                matched_replies_by_greet_id.setdefault(gid, []).append(rep)

    greeting_link_by_id: dict[str, dict[str, Any]] = {}
    for gid, reps in matched_replies_by_greet_id.items():
        seen_rids: set[str] = set()
        unique_reps: list[dict[str, Any]] = []
        for idx, rep in enumerate(reps):
            rid = str(rep.get("id") or f"rep-{idx}")
            if rid not in seen_rids:
                seen_rids.add(rid)
                unique_reps.append(rep)
        wechat = any(reply_flags.get(str(r.get("id") or ""), {}).get("wechat_exchanged") for r in unique_reps)
        phone = any(reply_flags.get(str(r.get("id") or ""), {}).get("phone_exchanged") for r in unique_reps)
        resume = any(reply_flags.get(str(r.get("id") or ""), {}).get("resume_exchanged") for r in unique_reps)
        ex_wx = next(
            (reply_flags.get(str(r.get("id") or ""), {}).get("exchanged_wechat") for r in unique_reps if reply_flags.get(str(r.get("id") or ""), {}).get("exchanged_wechat")),
            None,
        )
        ex_ph = next(
            (reply_flags.get(str(r.get("id") or ""), {}).get("exchanged_phone") for r in unique_reps if reply_flags.get(str(r.get("id") or ""), {}).get("exchanged_phone")),
            None,
        )
        ex_rs = next(
            (reply_flags.get(str(r.get("id") or ""), {}).get("exchanged_resume") for r in unique_reps if reply_flags.get(str(r.get("id") or ""), {}).get("exchanged_resume")),
            None,
        )
        conv_key = next((str(r.get("conversation_key") or "").strip() for r in unique_reps if str(r.get("conversation_key") or "").strip()), "")
        greeting_link_by_id[gid] = {
            "replied": True,
            "reply_count": len(unique_reps),
            "wechat_exchanged": wechat,
            "phone_exchanged": phone,
            "resume_exchanged": resume,
            "exchanged_wechat": ex_wx,
            "exchanged_phone": ex_ph,
            "exchanged_resume": ex_rs,
            "conversation_key": conv_key or None,
        }

    return reply_link_by_id, greeting_link_by_id
