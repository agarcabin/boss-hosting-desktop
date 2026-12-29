"""Native BOSS Electron auto-reply controller (standalone hosting + greeting-interleaved + force-current dialog).

Deeply aligns Boss Hosting Desktop with the proven closed-loop logic of ``boss-auto-reply`` and ``boss-recruiting``:
1. Standalone Reply Hosting Mode (``ReplyTab``): high-frequency polling of BOSS「消息」unread badges &
   unread conversation rows -> enter conversation -> extract dialogue context -> anti-duplicate turn
   fingerprint -> query Unified Platform public-track knowledge base (``POST /api/v1/knowledge/query``,
   ``channel="external"``, ``include_internal=False``) -> send verified reply segments (or send safe
   verification fallback phrase + report ``/api/v1/unanswered-questions`` + archive ``/api/v1/chats/ingest``).
2. Combined Greeting + Auto-Reply Mode (``ElectronGreetingLoop``): interleaved at safe candidate boundaries
   whenever unread badge > 0, every N candidates, or during rest intervals, automatically returning to
   the「推荐」page afterward.
3. Force Current Dialog Reply (``reply.force_current_dialog``): clears stale non-CAPTCHA anomalies,
   does NOT switch conversations and does NOT require an unread red badge, reads the currently open
   BOSS chat dialog directly, queries cloud knowledge base, and sends (or previews) the reply while
   preserving the ironclad CAPTCHA freeze redline.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
from typing import Any, Callable
import uuid

_ENGINE_ROOT = Path(__file__).resolve().parent
_REPLY_SCRIPTS = _ENGINE_ROOT / "combined_reply" / "backend" / "scripts"
for _p in (str(_ENGINE_ROOT), str(_REPLY_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters import boss_electron as be  # noqa: E402
import anomaly_monitor as anomaly_mod  # noqa: E402
from chat_archive import can_archive_chat_dialog, chat_archive_keys, chat_candidate_uid  # noqa: E402
from candidate_names import full_name
from operation_counts import OperationCounts, OperationSession
import config_provider as cfg_mod  # noqa: E402
import focus_guard  # noqa: E402
import llm_client  # noqa: E402
import platform_client as platform_mod  # noqa: E402
import record_linking  # noqa: E402
import state_paths  # noqa: E402
import updater  # noqa: E402

CN_TZ = timezone(timedelta(hours=8))

WECHAT_GUIDANCE_RE = re.compile(
    r"加微|加微信|加(?:一下|个|下|我|我的|咱|咱们)?微信|加(?:一下|个|下|我|我的|咱|咱们)?微(?![博软信度波笑妙粒])|加上微信|"
    r"换微信|换(?:一下|个|下)?微信|换(?:一下|个|下)?微(?![博软信度波笑妙粒])|交换微信|互换微信|"
    r"微信号|企微|企业微信|[vV]信|威信|薇信|发微信|发个?微信|微信发|微信聊|微信联系|微信沟通|微信上|在微信|"
    r"绿泡泡|加(?:一下|个|下)?[vV][xX]?|换(?:一下|个|下)?[vV][xX]?|留(?:一下|个|下)?[vV][xX]?|留(?:一下|个|下)?微(?![博软信度波笑妙粒])|留微信|"
    r"[vV]上(?:聊|联系|沟通|发)|(?<![A-Za-z0-9])[vVwW][xX](?![A-Za-z0-9])|"
    r"车间(?:现场)?(?:图|照片|视频|实拍)|岗位详情单|现场实拍|"
    r"方便发定位|发定位和资料|发定位给您|发您定位|发资料给您|把资料发|发地址和资料|发工厂环境|照片或视频发给您|工作详细内容.*发给您|"
    r"留个?联系方式|留个?号|留个?电话|方便留.{0,4}联系|方便加一下"
)
_CONTACT_RECEIVED_ACK_RE = re.compile(
    r"^(?:收到|好的|明白|了解)[，,！!\s]*(?:那我们在[vV]上继续联系|我(?:现在|这边|马上)?加您(?:微信)?|已收到(?:您的)?(?:微信|手机号|联系方式|简历)).*$"
)
UNKNOWN_OR_FALLBACK_REPLY_RE = re.compile(
    r"向经理确认|跟经理核实|跟经理确认|问一下负责同事|跟现场对一下|"
    r"让业务员|转业务员|负责老师|专员联系|核实好.{0,6}(?:回您|回复|答复|告诉您)|"
    r"确认好.{0,4}(?:回您|回复|答复|告诉您)|确认清楚后再|不太清楚.{0,6}确认|暂时没查到|先(?:核实|确认)一下"
)
EXCHANGE_STEP_ORDER: tuple[str, ...] = ("wechat", "phone", "resume")
_EXCHANGE_KIND_ZH: dict[str, str] = {
    "wechat": "交换微信",
    "phone": "交换手机号",
    "resume": "索要简历",
}

WECHAT_EXCHANGED_ACK_POOL: tuple[str, ...] = (
    "收到您的微信号啦，因为公司工作号每天主动加好友有次数限制，麻烦您主动加一下我这边微信哦，通过后我马上把岗位明细和现场实拍发您",
    "微信号收到啦！近期加人比较频繁，我这边主动搜索添加好友受限了，麻烦您那边主动加一下我微信哈，加好立刻给您发详细岗位介绍",
    "好的，微信号已经收到啦～公司号最近风控限制主动加人，方便您主动点一下加我微信吗？加上后我把车间环境和薪资明细直接发您看",
    "收到您的微信啦！我这边工作号今天主动添加额度用完了，麻烦您顺手加一下我微信哦，通过后随时细聊确认细节",
    "微信号已收到～为了更快把岗位详情单和上班定位发给您，加上公司号主动加好友有限制，麻烦您主动加一下我微信哈",
    "收到啦，因为我这边工作微信近期主动加人受限，麻烦您那边主动加一下我哦，加上后我第一时间把岗位资料发给您参考",
)
_WECHAT_EXCHANGED_ACK_SENT_RE = re.compile(
    r"(?:收到(?:您的)?微信号?|微信号(?:已)?收到).*?(?:主动加|加一下我|顺手加)|"
    r"(?:主动加好友|主动搜索|主动添加|主动加人).{0,10}(?:限制|受限|额度用完).*?(?:加一下我|主动加|顺手加)",
    re.S,
)


def is_exchange_card_or_request_text(text: str) -> bool:
    """Return True if text is a BOSS contact-exchange request card or exchanged result card."""
    is_ex, _, _ = be.classify_exchange_card_text(str(text or ""))
    return is_ex


def select_wechat_exchanged_ack_reply(
    *,
    conv_key: str = "",
    recent_recruiter_texts: list[str] | tuple[str, ...] = (),
    rotation_index: int = 0,
) -> str:
    """Pick a varied, colloquial post-WeChat-exchange reply asking the candidate to add us."""
    pool = WECHAT_EXCHANGED_ACK_POOL
    seed = abs(rotation_index)
    if conv_key:
        seed += int(hashlib.sha256(conv_key.encode("utf-8")).hexdigest()[:8], 16)
    start = seed % len(pool)
    recent_norm = {" ".join(str(t or "").split()) for t in recent_recruiter_texts[-8:]}
    for offset in range(len(pool)):
        cand = pool[(start + offset) % len(pool)]
        if cand not in recent_norm:
            return cand
    return pool[start]


def normalize_ledger_exact(text: Any) -> str:
    """Whitespace-collapsed normalization for sent reply matching."""
    return be._normalize_chat_editor_text(str(text or ""))


def normalize_ledger_loose(text: Any) -> str:
    """Whitespace- and punctuation-stripped normalization for resilient DOM bubble matching."""
    raw = str(text or "").strip().lower()
    if not raw:
        return ""
    return re.sub(r"[^\w\u4e00-\u9fff]", "", raw).replace("_", "")


def followup_snapshot(before, after):
    """Attach a date only to a confirmed follow-up in the same unconverted chat."""
    try:
        if not before.get("ok") or not after.get("ok") or any(
            d.get("native_identity_conflict") for d in (before, after)
        ):
            return after
        shared = False
        for key in ("native_account_id", "native_candidate_id", "native_conversation_id", "conversation_id"):
            a, b = (str(d.get(key) or "").strip() for d in (before, after))
            if a and b and a != b:
                return after
            if key != "native_account_id" and a and a == b:
                shared = True
        if not shared or any(extract_dialog_exchange_details(before).values()):
            return after
        return {**after, "_followup_day": datetime.now(CN_TZ).date().isoformat()}
    except Exception:
        return after


def extract_dialog_exchange_details(
    dialog: dict[str, Any] | None,
    *,
    exchange_result: dict[str, Any] | None = None,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract boolean ``*_exchanged`` flags AND real ``exchanged_wechat`` / ``exchanged_phone`` / ``exchanged_resume``."""
    flags = detect_dialog_exchange_flags(
        dialog,
        exchange_result=exchange_result,
        existing=existing,
    )
    existing_dict = existing if isinstance(existing, dict) else {}
    dialog_dict = dialog if isinstance(dialog, dict) else {}
    prior_resolved = record_linking.resolve_reply_exchange_details(
        {**existing_dict, **{k: dialog_dict.get(k) for k in (
            "exchanged_wechat", "exchanged_phone", "exchanged_resume",
            "wechat_id", "phone", "resume_name",
        ) if dialog_dict.get(k)}}
    )
    exchanged_wechat: str | None = prior_resolved.get("exchanged_wechat")
    exchanged_phone: str | None = prior_resolved.get("exchanged_phone")
    exchanged_resume: str | None = prior_resolved.get("exchanged_resume")

    if isinstance(dialog, dict):
        seen_obj_ids: set[int] = set()
        all_items: list[dict[str, Any]] = []
        for bucket in ("all_messages", "archive_messages", "messages"):
            vals = dialog.get(bucket)
            if isinstance(vals, list):
                for m in vals:
                    if isinstance(m, dict) and id(m) not in seen_obj_ids:
                        seen_obj_ids.add(id(m))
                        all_items.append(m)
        try:
            from reply_records import extract_contacts, extract_resume_name_or_status

            for item in all_items:
                role = str(item.get("role") or "").strip().lower()
                kind = str(item.get("kind") or "text").strip().lower()
                card_type = str(item.get("card_type") or "").strip().lower()
                ex_state = str(item.get("exchange_state") or "").strip().lower()
                raw_text = str(item.get("card_text") or item.get("text") or "").strip()
                if not raw_text:
                    continue
                is_ex, inferred_type, inferred_state = be.classify_exchange_card_text(raw_text)
                eff_type = card_type or inferred_type
                eff_state = ex_state or inferred_state
                if kind == "attachment" or (is_ex and eff_state == "exchanged" and eff_type == "resume_exchange"):
                    r_val = extract_resume_name_or_status(
                        raw_text,
                        role,
                        kind="attachment" if kind == "attachment" else "contact_exchange",
                        card_type=eff_type or card_type,
                        exchange_state=eff_state,
                    )
                    if r_val and (not exchanged_resume or exchanged_resume == "已交换简历"):
                        exchanged_resume = r_val

            contacts = extract_contacts(all_items)
            wx_info = contacts.get("wechat") if isinstance(contacts.get("wechat"), dict) else {}
            wx_val = str(wx_info.get("value") or "").strip()
            wx_ev = str(wx_info.get("evidence") or "")
            wx_role = str(wx_info.get("role") or "").strip().lower()
            if wx_val and wx_val != "已交换微信":
                if wx_role in ("candidate", "system", "") or any(
                    tok in wx_ev for tok in ("复制微信号", "[交换微信]", "的微信号")
                ):
                    exchanged_wechat = wx_val

            ph_info = contacts.get("phone") if isinstance(contacts.get("phone"), dict) else {}
            ph_val = str(ph_info.get("value") or "").strip()
            ph_ev = str(ph_info.get("evidence") or "")
            ph_role = str(ph_info.get("role") or "").strip().lower()
            if ph_val and ph_val != "已交换电话":
                if ph_role in ("candidate", "system", "") or any(
                    tok in ph_ev for tok in ("复制手机号", "复制电话号码", "[交换电话]", "的手机号", "的手机号码")
                ):
                    exchanged_phone = ph_val

            rs_info = contacts.get("resume") if isinstance(contacts.get("resume"), dict) else {}
            rs_val = str(rs_info.get("value") or "").strip()
            if rs_val and (not exchanged_resume or (exchanged_resume == "已交换简历" and rs_val != "已交换简历")):
                exchanged_resume = rs_val
        except Exception:
            pass

    wechat_flag = bool(flags.get("wechat_exchanged") or exchanged_wechat)
    phone_flag = bool(flags.get("phone_exchanged") or exchanged_phone)
    resume_flag = bool(flags.get("resume_exchanged") or exchanged_resume)

    return {
        "wechat_exchanged": wechat_flag,
        "phone_exchanged": phone_flag,
        "resume_exchanged": resume_flag,
        "exchanged_wechat": exchanged_wechat or None,
        "exchanged_phone": exchanged_phone or None,
        "exchanged_resume": exchanged_resume or None,
    }


def detect_dialog_exchange_flags(
    dialog: dict[str, Any] | None,
    *,
    exchange_result: dict[str, Any] | None = None,
    existing: dict[str, Any] | None = None,
    candidate_contacts_only: bool = False,
) -> dict[str, bool]:
    """Detect ``wechat_exchanged`` / ``phone_exchanged`` / ``resume_exchanged`` from all signals."""
    wechat = bool((existing or {}).get("wechat_exchanged"))
    phone = bool((existing or {}).get("phone_exchanged"))
    resume = bool((existing or {}).get("resume_exchanged"))

    if isinstance(exchange_result, dict) and exchange_result.get("ok"):
        kind = str(exchange_result.get("kind") or "").strip().lower()
        state = str(exchange_result.get("state") or "").strip().lower()
        if state in ("exchange_sent", "exchange_clicked", "exchange_accepted", "exchanged", ""):
            if kind == "wechat":
                wechat = True
            elif kind == "phone":
                phone = True
            elif kind == "resume":
                resume = True

    if isinstance(dialog, dict):
        if dialog.get("just_accepted_wechat_exchange") or dialog.get("wechat_exchanged"):
            wechat = True
        if dialog.get("just_accepted_phone_exchange") or dialog.get("phone_exchanged"):
            phone = True
        if dialog.get("just_accepted_resume_exchange") or dialog.get("resume_exchanged"):
            resume = True
        accepted = str(dialog.get("accepted_exchange_kind") or "").strip().lower()
        if accepted == "wechat":
            wechat = True
        elif accepted == "phone":
            phone = True
        elif accepted == "resume":
            resume = True

        all_items: list[dict[str, Any]] = []
        for bucket in ("all_messages", "archive_messages", "messages"):
            vals = dialog.get(bucket)
            if isinstance(vals, list):
                all_items.extend(m for m in vals if isinstance(m, dict))
        for item in all_items:
            kind = str(item.get("kind") or "text").strip().lower()
            card_type = str(item.get("card_type") or "").strip().lower()
            ex_state = str(item.get("exchange_state") or "").strip().lower()
            raw_text = str(item.get("card_text") or item.get("text") or "").strip()
            is_ex, inferred_type, inferred_state = be.classify_exchange_card_text(raw_text)
            eff_type = card_type or inferred_type
            eff_state = ex_state or inferred_state
            if kind == "attachment" and (eff_type == "resume" or "简历" in raw_text):
                resume = True
            if (kind == "contact_exchange" or is_ex) and eff_state == "exchanged":
                if eff_type == "wechat_exchange" or "微信" in raw_text:
                    wechat = True
                elif eff_type == "phone_exchange" or "手机" in raw_text or "电话" in raw_text:
                    phone = True
                elif eff_type == "resume_exchange" or "简历" in raw_text:
                    resume = True
        try:
            from reply_records import extract_contacts

            contacts = extract_contacts([m for m in all_items if m.get("role") == "candidate"]
                                        if candidate_contacts_only else all_items)
            if (contacts.get("wechat") or {}).get("value"):
                wechat = True
            if (contacts.get("phone") or {}).get("value"):
                phone = True
            if (contacts.get("resume") or {}).get("value"):
                resume = True
        except Exception:
            pass

    return {
        "wechat_exchanged": wechat,
        "phone_exchanged": phone,
        "resume_exchanged": resume,
    }


def has_unacknowledged_wechat_exchange(
    dialog: dict[str, Any] | None,
    *,
    ack_already_sent: bool = False,
) -> bool:
    """Return True when the dialog shows a newly exchanged WeChat card/agreement awaiting our ask-to-add reply."""
    if ack_already_sent or not isinstance(dialog, dict):
        return False
    if dialog.get("just_accepted_wechat_exchange") or str(dialog.get("accepted_exchange_kind") or "").lower() == "wechat":
        return True
    ordered = list(dialog.get("all_messages") or dialog.get("archive_messages") or dialog.get("messages") or [])
    last_wx_idx = -1
    for idx, item in enumerate(ordered):
        if not isinstance(item, dict):
            continue
        raw_text = str(item.get("card_text") or item.get("text") or "").strip()
        kind = str(item.get("kind") or "text").strip().lower()
        card_type = str(item.get("card_type") or "").strip().lower()
        ex_state = str(item.get("exchange_state") or "").strip().lower()
        is_ex, inferred_type, inferred_state = be.classify_exchange_card_text(raw_text)
        eff_type = card_type or inferred_type
        eff_state = ex_state or inferred_state
        if (kind == "contact_exchange" or is_ex) and eff_state == "exchanged" and (
            eff_type == "wechat_exchange" or "微信" in raw_text
        ):
            last_wx_idx = idx
    if last_wx_idx < 0:
        return False
    for item in ordered:
        if not isinstance(item, dict) or item.get("role") != "recruiter":
            continue
        txt = str(item.get("text") or "").strip()
        if txt and (_WECHAT_EXCHANGED_ACK_SENT_RE.search(txt) or _CONTACT_RECEIVED_ACK_RE.fullmatch(txt)):
            return False
    for item in ordered[last_wx_idx + 1 :]:
        if not isinstance(item, dict):
            continue
        if item.get("role") == "candidate" and str(item.get("kind") or "text").lower() == "text":
            txt = str(item.get("text") or "").strip()
            if txt and not is_exchange_card_or_request_text(txt):
                return False
    return True


def is_wechat_guidance_reply(reply_text: str, gen_result: dict[str, Any] | None = None) -> bool:
    """Return True if the actual sent reply or structured generation metadata guides the candidate to WeChat/contact."""
    text = " ".join(str(reply_text or "").split()).strip()
    if text and _CONTACT_RECEIVED_ACK_RE.fullmatch(text):
        return False
    gen = gen_result if isinstance(gen_result, dict) else {}
    if (
        gen.get("wechat_guided")
        or gen.get("request_wechat")
        or gen.get("guide_wechat")
        or str(gen.get("exchange_action") or "").strip().lower() in EXCHANGE_STEP_ORDER
    ):
        return True
    return bool(text and WECHAT_GUIDANCE_RE.search(text))


def is_fallback_or_unknown_reply(reply_text: str, gen_result: dict[str, Any] | None = None) -> bool:
    """Return True if the reply is a fallback reply or handles an unknown/RAG-miss/handoff-to-salesperson question."""
    gen = gen_result if isinstance(gen_result, dict) else {}
    if gen.get("needs_verification") or gen.get("includes_fallback"):
        return True
    if gen.get("unknown_question") or gen.get("rag_miss") or gen.get("route_to_sales"):
        return True
    route_type = str(gen.get("route_type") or "").strip().lower()
    if route_type in ("fallback", "unknown", "sales_handoff", "human_handoff"):
        return True
    handoff = gen.get("handoff")
    if isinstance(handoff, dict) and str(handoff.get("source") or "").strip() in ("knowledge_gap", "unknown_question", "sales_handoff"):
        return True
    eff = gen.get("deferred_platform_effects")
    if isinstance(eff, dict) and (eff.get("reply_source") == "fallback" or eff.get("report_unanswered")):
        return True
    text = " ".join(str(reply_text or "").split()).strip()
    return bool(text and UNKNOWN_OR_FALLBACK_REPLY_RE.search(text))


def evaluate_exchange_trigger(
    reply_text: str,
    gen_result: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Determine whether sending this reply MUST trigger the automatic contact exchange ladder."""
    gen = gen_result if isinstance(gen_result, dict) else {}
    if gen.get("suppress_contact_exchange"):
        return False, ""
    if gen.get("needs_verification") or gen.get("includes_fallback") or (
        isinstance(gen.get("deferred_platform_effects"), dict)
        and (
            gen["deferred_platform_effects"].get("reply_source") == "fallback"
            or gen["deferred_platform_effects"].get("report_unanswered")
        )
    ):
        return True, "fallback_reply"
    if is_fallback_or_unknown_reply(reply_text, gen):
        return True, "unknown_question"
    if is_wechat_guidance_reply(reply_text, gen):
        return True, "wechat_guidance"
    return False, ""


def sent_reply_chat_linkage(dialog: dict[str, Any], archive_scope: str) -> dict[str, Any]:
    """Derive stable chat linkage fields for a locally persisted sent reply."""
    source_candidate_name = dialog.get("source_candidate_name")
    if not isinstance(source_candidate_name, str) or not source_candidate_name.strip():
        source_candidate_name = dialog.get("candidate_name")
    source_name_masked = dialog.get("source_name_masked")
    if not isinstance(source_name_masked, bool):
        source_name_masked = None
    account_key = ""
    conversation_key = ""
    candidate_uid = ""
    native_account_id = str(dialog.get("native_account_id") or "").strip()
    native_conversation_id = str(dialog.get("native_conversation_id") or "").strip()
    if archive_scope and native_account_id and native_conversation_id:
        account_key, conversation_key = chat_archive_keys(
            archive_scope, native_account_id, native_conversation_id,
        )
        native_candidate_id = str(dialog.get("native_candidate_id") or "").strip()
        if native_candidate_id:
            candidate_uid = chat_candidate_uid(account_key, native_candidate_id)
    return {
        "candidate_name": str(source_candidate_name or "").strip()[:128] or None,
        "source_name_masked": source_name_masked,
        "account_key": account_key or None,
        "conversation_key": conversation_key or None,
        "candidate_uid": candidate_uid or None,
    }


_CHAT_DIAGNOSTIC_REASONS = frozenset({
    "ok", "chat_document_missing", "chat_page_not_open", "no_open_chat_dialog", "dialog_unavailable",
    "conversation_identity_ambiguous", "conversation_identity_incomplete", "conversation_selection_mismatch",
    "conversation_row_not_clickable", "conversation_not_opened", "conversation_switch_timeout",
    "chat_editor_missing", "chat_editor_ambiguous",
    "foreground_input_deferred",
    "conversation_mismatch", "conversation_candidate_mismatch", "conversation_job_mismatch",
    "conversation_account_mismatch",
    "conversation_id_mismatch", "missing_candidate_identity", "missing_job_identity",
    "missing_conversation_id", "anomaly:human_verification_required", "anomaly:login_expired",
    "boss_app_error", "anomaly:boss_app_error", "boss_error_dialog_blocks_chat_pane",
    "message_recalled", "send_receipt_unconfirmed", "conversation_changed_during_send",
    "conversation_changed_before_send", "conversation_changed_before_submit",
    "chat_editor_write_failed", "chat_submit_unavailable",
    "chat_editor_not_found", "chat_send_button_not_found",
    "conversation_closed", "human_draft_present", "reply_segments_invalid", "job_closed",
})


def _chat_diagnostic_reason(reason: Any) -> str:
    return reason if isinstance(reason, str) and reason in _CHAT_DIAGNOSTIC_REASONS else "other"


def _chat_title_state(title: str) -> str:
    if not title:
        return "missing"
    if title in be._PLACEHOLDER_CHAT_JOB_TITLES:
        return "placeholder"
    return "truncated" if title.endswith(("...", "…")) else "present"


# Stale non-CAPTCHA anomaly codes safe to auto-clear on explicit operator force-start
STALE_CLEARABLE_ANOMALY_CODES: frozenset[str] = frozenset(
    {
        anomaly_mod.AnomalyCode.WINDOW_LOST.value,
        anomaly_mod.AnomalyCode.CAPTURE_BLACK_FRAME.value,
        anomaly_mod.AnomalyCode.SELECTOR_MISMATCH.value,
    }
)


def mask_candidate_alias(raw_name: str) -> str:
    """Return the exact BOSS candidate display name verbatim (no asterisk masking; scrubs only phone/ID/email PII)."""
    s = " ".join(llm_client.redact_pii(str(raw_name or "")).split()).strip()
    return s or "候选人"


def extract_latest_candidate_question(messages: list[dict[str, Any]], *, allow_fallback: bool = False) -> str:
    """Extract the trailing candidate burst question text from ordered dialog messages.

    Never treats BOSS contact-exchange request/result cards as candidate questions.
    """
    dialogue = [
        m for m in (messages or [])
        if m.get("role") in ("candidate", "recruiter")
        and str(m.get("kind") or "text").strip().lower() == "text"
        and str(m.get("text") or "").strip()
        and not is_exchange_card_or_request_text(str(m.get("text") or ""))
    ]
    if not dialogue:
        return "请结合岗位信息礼貌跟进候选人" if allow_fallback else ""
    if dialogue[-1]["role"] == "candidate":
        idx = len(dialogue) - 1
        while idx > 0 and dialogue[idx - 1]["role"] == "candidate":
            idx -= 1
        return "\n".join(str(m["text"]).strip() for m in dialogue[idx:] if str(m.get("text") or "").strip())[:1500]
    if not allow_fallback:
        return ""
    for idx in range(len(dialogue) - 1, -1, -1):
        if dialogue[idx]["role"] == "candidate":
            start = idx
            while start > 0 and dialogue[start - 1]["role"] == "candidate":
                start -= 1
            return "\n".join(
                str(m["text"]).strip() for m in dialogue[start : idx + 1] if str(m.get("text") or "").strip()
            )[:1500]
    return "请结合岗位信息礼貌跟进这位候选人"


def compute_turn_fingerprint(conversation_id: str, messages: list[dict[str, Any]]) -> str:
    """Deterministic fingerprint for a candidate's latest message turn to prevent duplicate replies."""
    dialogue = [m for m in (messages or []) if m.get("role") in ("candidate", "recruiter")]
    tail = [{"role": m.get("role", ""), "text": " ".join(str(m.get("text") or "").split())} for m in dialogue[-4:]]
    raw = f"{conversation_id}\x1f{len(dialogue)}\x1f" + "\x1e".join(f"{t['role']}:{t['text']}" for t in tail)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def clear_stale_anomalies_safely(
    anomaly_monitor: anomaly_mod.AnomalyMonitor,
    *,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Read-only precheck live BOSS state first, then clear stale non-CAPTCHA latches if safe."""
    latched_before = anomaly_monitor.active_alert_dict()
    prev_code = str(latched_before.get("code") or "").strip() if isinstance(latched_before, dict) else ""

    # Step 1: Read-only live inspection FIRST so live CAPTCHA / login-expiry / missing window
    # blocks immediately without prematurely emitting any cleared events or killing paused runs.
    insp = anomaly_monitor.inspect_once(
        check_screenshot=False,
        check_selectors=False,
        run_id=run_id,
        preflight=True,
    )
    if insp.anomaly_detected and insp.alert is not None:
        live_alert = insp.alert.to_dict()
        live_code = str(live_alert.get("code") or "")
        if (
            live_code not in STALE_CLEARABLE_ANOMALY_CODES
            or live_code == anomaly_mod.AnomalyCode.WINDOW_LOST.value
        ):
            return {
                "ok": False,
                "cleared_codes": [],
                "cleared_code": None,
                "active_alert": live_alert,
            }

    # Step 2: Live state is clear of critical anomalies; record any auto-cleared code or clear stale latches
    cleared_codes: list[str] = []
    latched = anomaly_monitor.active_alert_dict()
    if prev_code and latched is None:
        cleared_codes.append(prev_code)
    if latched is not None:
        code = str(latched.get("code") or "").strip()
        if code in STALE_CLEARABLE_ANOMALY_CODES:
            anomaly_monitor.acknowledge(code=code)
            if code not in cleared_codes:
                cleared_codes.append(code)
        else:
            res = anomaly_monitor.clear_if_resolved(
                run_id=run_id,
                check_screenshot=False,
                check_selectors=False,
            )
            c_code = str(res.get("cleared_code") or "").strip()
            if res.get("cleared") and c_code and c_code not in cleared_codes:
                cleared_codes.append(c_code)

    active_after = anomaly_monitor.active_alert_dict()
    blocked = active_after is not None
    return {
        "ok": not blocked,
        "cleared_codes": cleared_codes if not blocked else [],
        "cleared_code": (cleared_codes[0] if (cleared_codes and not blocked) else None),
        "active_alert": active_after,
    }


MANUAL_COOLDOWN_SECONDS = 30


class ElectronAutoReplyController:
    """Unified auto-reply runtime for standalone ReplyTab hosting, combined greeting loop, and force-current dialog."""

    def __init__(
        self,
        *,
        boss_adapter: be.BossElectronAdapter,
        anomaly_monitor: anomaly_mod.AnomalyMonitor,
        platform_client: Any,
        config_provider: cfg_mod.ConfigProvider,
        reply_db_path: Path | None = None,
        reply_prefs_root: Path | None = None,
        ui_lock: threading.RLock | None = None,
        on_log: Callable[[str, str], None] | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        on_health_alert: Callable[[dict[str, Any]], None] | None = None,
        poll_interval_s: float = 4.0,
        cloud_factory: Callable[[dict[str, Any], Any], Any] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
        clock_fn: Callable[[], datetime] | None = None,
        operation_counts: OperationCounts | None = None,
    ) -> None:
        self.app_version = updater.load_installed_version_info()["version"]
        self.boss = boss_adapter
        self.anomaly_monitor = anomaly_monitor
        self.boss_job_title_is_ambiguous: Callable[[str], bool] = lambda _title: False
        self.mapping_owner_matches: Callable[[str], bool] = lambda _label: True
        self.boss_job_recruiting_status: Callable[[str], bool | None] = lambda _title: None
        self.platform_client = platform_client
        self.operation_counts = operation_counts
        self._latest_run_id: str | None = None
        self.provider = config_provider
        self.reply_db_path = Path(reply_db_path) if reply_db_path is not None else state_paths.reply_db_path()
        self.reply_prefs_root = Path(reply_prefs_root) if reply_prefs_root is not None else None
        self.ui_lock = ui_lock or threading.RLock()
        self._on_log = on_log
        self._on_event = on_event
        self._on_health_alert = on_health_alert
        self.poll_interval_s = max(0.2, float(poll_interval_s))
        self._cloud_factory = cloud_factory
        self._sleep = sleep_fn
        self._monotonic = monotonic_fn
        self._clock = clock_fn or (lambda: datetime.now(timezone.utc))

        self._state_lock = threading.RLock()
        self._reply_elapsed = 0.0
        self._reply_running_since: float | None = None
        self._standalone_state: str = "idle"  # "idle" | "running" | "paused"
        self._run_cancel_event: threading.Event | None = None
        self._pause_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._replied_fingerprints: set[str] = set()
        self._unconfirmed_turns: dict[str, dict[str, Any]] = {}
        self._pending_retry_conversations: dict[str, dict[str, Any]] = {}
        self._pending_retry_ttl_s: float = 600.0
        # Session-local fast path for persistent unread dots. Never cache message bodies.
        self._skip_handoff_turns: dict[str, str] = {}
        self._recovery_reviews: dict[str, dict[str, Any]] = {}
        self._next_recovery_scan = 0.0
        # UI operations are serialized by ui_lock. Keep only hashes, no chat bodies.
        self._manual_turns: dict[tuple[str, str, str], tuple[list[bytes], float]] = {}
        self._manual_until: dict[tuple[str, str, str], float] = {}
        self._manual_pending: set[tuple[str, str, str]] = set()
        self._input_failures = set()
        self._uncertain_acks = set()
        self._exhausted_turns = set()
        self._uncertain_inbound = set()
        self._health_attempts = self._health_success = self._health_pending = 0
        self._health_stage = ("", 0.)
        self._pending_retry_max_attempts: int = 3
        self._failed_conversation_cooldowns: dict[str, dict[str, Any]] = {}
        self._failed_conversation_cooldown_s: float = 75.0
        self._unmapped_rows = {}
        self.last_empty_poll = None
        self._exchange_counts_cache: dict[str, dict[str, int]] = {}
        self._stats: dict[str, int] = {
            "scanned_rounds": 0,
            "unread_detected": 0,
            "replied": 0,
            "fallback_replied": 0,
            "handoffs": 0,
            "skipped": 0,
            "exchange_triggered": 0,
            "exchange_succeeded": 0,
            "exchange_failed": 0,
            "history_synced": 0,
        }
        self._last_scan_at: str = ""
        self._last_activity: str = "自动回复待机中"
        self._active_candidate_label: str | None = None
        self._wechat_ack_sent_convs: set[str] = set()
        self._wechat_ack_rotation_counter: int = 0
        self._resume_backfill_fail_cooldowns: dict[str, float] = {}
        self._resume_backfill_fail_cooldown_s: float = 300.0
        self._ocr_fn: Callable[[bytes, int, int], Any] | None = None
        self._load_persisted_fingerprints()

    # ------------------------------------------------------------------ Persistence & Logging

    def _open_preferences(self):
        import preferences

        return preferences.Preferences(root=self.reply_prefs_root)

    def _open_store(self):
        import engine as reply_engine

        return reply_engine.Store(self.reply_db_path)

    def _open_reply_ledger_db(self) -> sqlite3.Connection:
        self.reply_db_path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.reply_db_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS auto_sent_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                record_owner TEXT NOT NULL DEFAULT '',
                conv_id TEXT NOT NULL DEFAULT '',
                native_conv_id TEXT NOT NULL DEFAULT '',
                conversation_key TEXT NOT NULL DEFAULT '',
                candidate_uid TEXT NOT NULL DEFAULT '',
                candidate_name TEXT NOT NULL DEFAULT '',
                job_title TEXT NOT NULL DEFAULT '',
                reply_source TEXT NOT NULL DEFAULT 'auto_rag',
                entry_kind TEXT NOT NULL DEFAULT 'segment',
                raw_text TEXT NOT NULL,
                norm_exact TEXT NOT NULL,
                norm_loose TEXT NOT NULL,
                native_msg_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_auto_sent_ledger_conv
                ON auto_sent_ledger(record_owner, native_conv_id, conv_id, conversation_key);
            CREATE INDEX IF NOT EXISTS idx_auto_sent_ledger_loose
                ON auto_sent_ledger(norm_loose);

            -- Keep observed completion times separate from the ladder's attempt flags.
            CREATE TABLE IF NOT EXISTS dashboard_exchanges (
                record_owner TEXT NOT NULL, conv_key TEXT NOT NULL, chat_key TEXT NOT NULL,
                wechat_at TEXT, phone_at TEXT, resume_at TEXT,
                PRIMARY KEY(record_owner, conv_key)
            );

            CREATE TABLE IF NOT EXISTS conversation_exchanges (
                record_owner TEXT NOT NULL DEFAULT '',
                conv_key TEXT NOT NULL,
                candidate_uid TEXT NOT NULL DEFAULT '',
                candidate_name TEXT NOT NULL DEFAULT '',
                job_title TEXT NOT NULL DEFAULT '',
                wechat_exchanged INTEGER NOT NULL DEFAULT 0,
                phone_exchanged INTEGER NOT NULL DEFAULT 0,
                resume_exchanged INTEGER NOT NULL DEFAULT 0,
                exchanged_wechat TEXT,
                exchanged_phone TEXT,
                exchanged_resume TEXT,
                wechat_ack_sent INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (record_owner, conv_key)
            );

            CREATE TABLE IF NOT EXISTS resume_backfill_cache (
                record_owner TEXT NOT NULL DEFAULT '',
                dedup_key TEXT NOT NULL,
                candidate_uid TEXT NOT NULL DEFAULT '',
                candidate_name TEXT NOT NULL DEFAULT '',
                job_id INTEGER,
                job_title TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'completed',
                resume_image_url TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (record_owner, dedup_key)
            );

            CREATE TABLE IF NOT EXISTS conversation_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                record_owner TEXT NOT NULL DEFAULT '',
                conv_id TEXT NOT NULL DEFAULT '',
                conversation_key TEXT NOT NULL DEFAULT '',
                candidate_uid TEXT NOT NULL DEFAULT '',
                candidate_name TEXT NOT NULL DEFAULT '',
                job_title TEXT NOT NULL DEFAULT '',
                client_message_id TEXT NOT NULL,
                direction TEXT NOT NULL DEFAULT 'candidate',
                kind TEXT NOT NULL DEFAULT 'text',
                reply_source TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                sent_at_text TEXT NOT NULL DEFAULT '',
                sent_at TEXT NOT NULL DEFAULT '',
                observed_at TEXT NOT NULL DEFAULT '',
                sequence_no INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(record_owner, client_message_id)
            );
            CREATE INDEX IF NOT EXISTS idx_conv_messages_lookup
                ON conversation_messages(record_owner, conv_id, conversation_key, candidate_name);
            """
        )
        return db

    def record_conversation_messages(
        self,
        *,
        messages: list[dict[str, Any]],
        conv_id: str = "",
        conversation_key: str = "",
        candidate_uid: str = "",
        candidate_name: str = "",
        job_title: str = "",
        record_owner: str = "",
    ) -> int:
        """Persist observed & sent chat messages locally in ``reply.sqlite3::conversation_messages``.

        Works for both native-ID and composite-ID BOSS Electron conversations so HR can always
        inspect a candidate's complete multi-turn chat history offline or online.
        """
        if not messages:
            return 0
        eff_owner = str(record_owner or "").strip()
        eff_conv_id = str(conv_id or "").strip()
        eff_conv_key = str(conversation_key or "").strip()
        eff_uid = str(candidate_uid or "").strip()
        eff_name = " ".join(str(candidate_name or "").split()).strip()[:128]
        if eff_name in ("候选人", "当前候选人", "未知候选人"):
            eff_name = ""
        eff_job = " ".join(str(job_title or "").split()).strip()[:160]
        now_iso = self._clock().astimezone().replace(microsecond=0).isoformat()
        rows_to_upsert: list[tuple[Any, ...]] = []
        for idx, msg in enumerate(messages):
            if not isinstance(msg, dict):
                continue
            content = str(msg.get("content") or msg.get("text") or "").strip()
            if not content:
                continue
            direction = str(msg.get("direction") or msg.get("role") or "candidate").strip().lower()
            if direction not in ("candidate", "recruiter", "system"):
                direction = "candidate"
            kind = str(msg.get("kind") or "text").strip().lower() or "text"
            raw_src = str(msg.get("reply_source") or msg.get("source") or "").strip().lower()
            if direction == "candidate":
                reply_source = "candidate"
            elif raw_src in ("auto_rag", "auto_followup", "auto", "fallback", "greeting", "hosting"):
                reply_source = raw_src
            else:
                reply_source = "manual"
            sent_at = str(msg.get("sent_at") or msg.get("message_time") or "").strip()
            sent_at_text = str(msg.get("sent_at_text") or "").strip()
            observed_at = str(msg.get("observed_at") or sent_at or now_iso).strip()
            cmid = str(msg.get("client_message_id") or "").strip()
            if not cmid:
                seed = f"{eff_conv_id or eff_conv_key or eff_name}|{idx}|{direction}|{kind}|{content}|{sent_at or sent_at_text}"
                cmid = "local-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
            rows_to_upsert.append(
                (
                    eff_owner,
                    eff_conv_id,
                    eff_conv_key,
                    eff_uid,
                    eff_name,
                    eff_job,
                    cmid,
                    direction,
                    kind,
                    reply_source,
                    content[:2000],
                    sent_at_text[:64],
                    sent_at[:64],
                    observed_at[:64],
                    int(msg.get("source_sequence") if msg.get("source_sequence") is not None else idx),
                    now_iso,
                )
            )
        if not rows_to_upsert:
            return 0
        try:
            with contextlib.closing(self._open_reply_ledger_db()) as db, db:
                db.executemany(
                    """
                    INSERT INTO conversation_messages (
                        record_owner, conv_id, conversation_key, candidate_uid,
                        candidate_name, job_title, client_message_id,
                        direction, kind, reply_source, content,
                        sent_at_text, sent_at, observed_at, sequence_no, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(record_owner, client_message_id) DO UPDATE SET
                        conv_id = CASE WHEN excluded.conv_id <> '' THEN excluded.conv_id ELSE conversation_messages.conv_id END,
                        conversation_key = CASE WHEN excluded.conversation_key <> '' THEN excluded.conversation_key ELSE conversation_messages.conversation_key END,
                        candidate_uid = CASE WHEN excluded.candidate_uid <> '' THEN excluded.candidate_uid ELSE conversation_messages.candidate_uid END,
                        candidate_name = CASE WHEN excluded.candidate_name <> '' THEN excluded.candidate_name ELSE conversation_messages.candidate_name END,
                        job_title = CASE WHEN excluded.job_title <> '' THEN excluded.job_title ELSE conversation_messages.job_title END,
                        reply_source = CASE
                            WHEN conversation_messages.direction = 'recruiter' AND excluded.reply_source IN ('auto_rag', 'auto_followup', 'fallback', 'greeting')
                            THEN excluded.reply_source
                            ELSE conversation_messages.reply_source
                        END,
                        sent_at_text = CASE WHEN excluded.sent_at_text <> '' THEN excluded.sent_at_text ELSE conversation_messages.sent_at_text END,
                        sent_at = CASE WHEN excluded.sent_at <> '' THEN excluded.sent_at ELSE conversation_messages.sent_at END
                    """,
                    rows_to_upsert,
                )
            return len(rows_to_upsert)
        except Exception:
            return 0

    def lookup_conversation_id_map(self, record_owner: str = "") -> dict[tuple[str, str], str]:
        """Build a read-only ``(candidate_name, job_title) -> conv_id`` index from ``reply.sqlite3``."""
        mapping: dict[tuple[str, str], str] = {}
        if not self.reply_db_path.exists():
            return mapping
        try:
            with contextlib.closing(
                sqlite3.connect(f"file:{self.reply_db_path}?mode=ro", uri=True, timeout=2.0)
            ) as db:
                db.row_factory = sqlite3.Row
                tables = {
                    r[0]
                    for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "auto_sent_ledger" in tables:
                    rows = db.execute(
                        """
                        SELECT candidate_name, job_title, conv_id, conversation_key
                        FROM auto_sent_ledger
                        WHERE (? = '' OR record_owner = '' OR record_owner = ?)
                          AND candidate_name <> ''
                          AND (conv_id <> '' OR conversation_key <> '')
                        ORDER BY id DESC
                        """,
                        (record_owner, record_owner),
                    ).fetchall()
                    for r in rows:
                        cname = str(r["candidate_name"] or "").strip()
                        jtitle = str(r["job_title"] or "").strip()
                        cid = str(r["conv_id"] or r["conversation_key"] or "").strip()
                        if cname and cid:
                            mapping.setdefault((cname, jtitle), cid)
                            mapping.setdefault((cname, ""), cid)
                if "conversation_messages" in tables:
                    rows = db.execute(
                        """
                        SELECT candidate_name, job_title, conv_id, conversation_key
                        FROM conversation_messages
                        WHERE (? = '' OR record_owner = '' OR record_owner = ?)
                          AND candidate_name <> ''
                          AND (conv_id <> '' OR conversation_key <> '')
                        ORDER BY id DESC
                        """,
                        (record_owner, record_owner),
                    ).fetchall()
                    for r in rows:
                        cname = str(r["candidate_name"] or "").strip()
                        jtitle = str(r["job_title"] or "").strip()
                        cid = str(r["conv_id"] or r["conversation_key"] or "").strip()
                        if cname and cid:
                            mapping.setdefault((cname, jtitle), cid)
                            mapping.setdefault((cname, ""), cid)
        except Exception:
            pass
        return mapping

    def record_auto_sent_ledger(
        self,
        *,
        dialog: dict[str, Any] | None = None,
        conv_id: str = "",
        segments: list[str] | tuple[str, ...] = (),
        full_text: str = "",
        reply_source: str = "auto_rag",
        record_owner: str = "",
        name_owner: str = "",
        candidate_uid: str = "",
        candidate_name: str = "",
        job_title: str = "",
        native_msg_ids: list[str] | tuple[str, ...] = (),
    ) -> int:
        """Persist auto-sent full text, segments, and sub-clauses into SQLite ``auto_sent_ledger``."""
        dlg = dialog if isinstance(dialog, dict) else {}
        eff_owner = str(record_owner or self._business_record_owner(name_owner or self._candidate_name_scope(), dlg) or "")
        linkage = sent_reply_chat_linkage(dlg, name_owner or self._candidate_name_scope()) if dlg else {}
        eff_conv_id = str(conv_id or dlg.get("conversation_id") or dlg.get("selected_row_id") or "").strip()
        eff_native_conv = str(dlg.get("native_conversation_id") or "").strip()
        eff_conv_key = str(linkage.get("conversation_key") or "").strip()
        eff_uid = str(
            candidate_uid
            or linkage.get("candidate_uid")
            or dlg.get("native_candidate_id")
            or dlg.get("native_geek_id")
            or ""
        ).strip()
        eff_name = " ".join(
            str(candidate_name or linkage.get("candidate_name") or dlg.get("source_candidate_name") or dlg.get("candidate_name") or "").split()
        ).strip()
        eff_job = " ".join(str(job_title or dlg.get("source_job_title") or dlg.get("job_title") or "").split()).strip()
        norm_source = record_linking.normalize_reply_source(reply_source)
        created_at = self._clock().astimezone(CN_TZ).replace(microsecond=0).isoformat()

        entries: list[tuple[str, str, str]] = []
        clean_segs = [str(s or "").strip() for s in (segments or ()) if str(s or "").strip()]
        eff_full = str(full_text or " ".join(clean_segs)).strip()
        if eff_full:
            entries.append(("full", eff_full, ""))
        msg_ids = [str(m or "").strip() for m in (native_msg_ids or ())]
        for idx, seg in enumerate(clean_segs):
            mid = msg_ids[idx] if idx < len(msg_ids) else ""
            entries.append(("segment", seg, mid))
            with contextlib.suppress(Exception):
                from segmentation import split_reply_text

                for sub in split_reply_text(seg):
                    if sub and sub != seg:
                        entries.append(("clause", sub, ""))
            for comma_part in re.split(r"[，,。？！?!；;\r\n]+", seg):
                cp = comma_part.strip()
                if len(normalize_ledger_loose(cp)) >= 4 and cp != seg:
                    entries.append(("clause", cp, ""))

        rows_to_insert: list[tuple[Any, ...]] = []
        seen_pairs: set[tuple[str, str, str]] = set()
        for kind_tag, txt, mid in entries:
            n_exact = normalize_ledger_exact(txt)
            n_loose = normalize_ledger_loose(txt)
            if not n_exact and not n_loose:
                continue
            dedup_k = (kind_tag, n_exact, mid)
            if dedup_k in seen_pairs:
                continue
            seen_pairs.add(dedup_k)
            rows_to_insert.append(
                (
                    eff_owner,
                    eff_conv_id,
                    eff_native_conv,
                    eff_conv_key,
                    eff_uid,
                    eff_name,
                    eff_job,
                    norm_source,
                    kind_tag,
                    txt[:500],
                    n_exact[:500],
                    n_loose[:500],
                    mid[:128],
                    created_at,
                )
            )
        if not rows_to_insert:
            return 0
        try:
            with contextlib.closing(self._open_reply_ledger_db()) as db, db:
                db.executemany(
                    """
                    INSERT INTO auto_sent_ledger (
                        record_owner, conv_id, native_conv_id, conversation_key,
                        candidate_uid, candidate_name, job_title, reply_source,
                        entry_kind, raw_text, norm_exact, norm_loose, native_msg_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows_to_insert,
                )
            return len(rows_to_insert)
        except Exception:
            return 0

    def lookup_auto_sent_matcher(
        self,
        *,
        dialog: dict[str, Any] | None = None,
        conv_id: str = "",
        record_owner: str = "",
        name_owner: str = "",
        extra_texts: list[str] | tuple[str, ...] = (),
        automatic_ids: list[str] | tuple[str, ...] = (),
    ) -> Callable[[str, str], str | None]:
        """Build a fast matcher returning ``reply_source`` (``auto_rag``/``auto_followup``/``fallback``) for auto-sent bubbles."""
        dlg = dialog if isinstance(dialog, dict) else {}
        eff_owner = str(record_owner or self._business_record_owner(name_owner or self._candidate_name_scope(), dlg) or "")
        linkage = sent_reply_chat_linkage(dlg, name_owner or self._candidate_name_scope()) if dlg else {}
        cand_tokens = {
            t
            for t in (
                str(conv_id or "").strip(),
                str(dlg.get("conversation_id") or "").strip(),
                str(dlg.get("selected_row_id") or "").strip(),
                str(dlg.get("native_conversation_id") or "").strip(),
                str(linkage.get("conversation_key") or "").strip(),
                str(linkage.get("candidate_uid") or "").strip(),
                str(dlg.get("native_candidate_id") or "").strip(),
                str(dlg.get("native_geek_id") or "").strip(),
            )
            if t and t != "conv-unknown"
        }
        cand_name = " ".join(
            str(linkage.get("candidate_name") or dlg.get("source_candidate_name") or dlg.get("candidate_name") or "").split()
        ).strip()
        if cand_name in ("候选人", "当前候选人", "未知候选人") or "*" in cand_name or "＊" in cand_name:
            cand_name = ""
        cand_job = " ".join(str(dlg.get("source_job_title") or dlg.get("job_title") or "").split()).strip()

        native_id_to_src: dict[str, str] = {
            str(aid).strip(): "auto_rag" for aid in (automatic_ids or ()) if str(aid or "").strip()
        }
        exact_to_src: dict[str, str] = {}
        loose_to_src: dict[str, str] = {}
        raw_segments: list[tuple[str, str]] = []

        def _register_text(txt: str, src: str) -> None:
            clean_t = str(txt or "").strip()
            if not clean_t:
                return
            norm_src = record_linking.normalize_reply_source(src)
            ne = normalize_ledger_exact(clean_t)
            nl = normalize_ledger_loose(clean_t)
            if ne:
                exact_to_src.setdefault(ne, norm_src)
            if nl:
                loose_to_src.setdefault(nl, norm_src)
            raw_segments.append((clean_t, norm_src))

        for extra in extra_texts or ():
            _register_text(str(extra or ""), "auto_rag")
            with contextlib.suppress(Exception):
                from segmentation import split_reply_text

                for sub in split_reply_text(str(extra or "")):
                    _register_text(sub, "auto_rag")

        # 1) Query SQLite auto_sent_ledger
        try:
            if self.reply_db_path.exists():
                with contextlib.closing(self._open_reply_ledger_db()) as db:
                    rows = db.execute(
                        """
                        SELECT conv_id, native_conv_id, conversation_key, candidate_uid,
                               candidate_name, job_title, reply_source, raw_text,
                               norm_exact, norm_loose, native_msg_id, record_owner
                        FROM auto_sent_ledger
                        WHERE (? = '' OR record_owner = '' OR record_owner = ?)
                        ORDER BY id DESC LIMIT 2500
                        """,
                        (eff_owner, eff_owner),
                    ).fetchall()
                for row in rows:
                    row_tokens = {
                        str(row["conv_id"] or "").strip(),
                        str(row["native_conv_id"] or "").strip(),
                        str(row["conversation_key"] or "").strip(),
                        str(row["candidate_uid"] or "").strip(),
                    } - {"", "conv-unknown"}
                    token_hit = bool(cand_tokens and row_tokens and (cand_tokens & row_tokens))
                    name_hit = bool(
                        not token_hit
                        and cand_name
                        and str(row["candidate_name"] or "").strip() == cand_name
                        and (not cand_job or not str(row["job_title"] or "").strip() or str(row["job_title"] or "").strip() == cand_job)
                    )
                    if not (token_hit or name_hit):
                        continue
                    src = record_linking.normalize_reply_source(row["reply_source"])
                    mid = str(row["native_msg_id"] or "").strip()
                    if mid:
                        native_id_to_src.setdefault(mid, src)
                    ne = str(row["norm_exact"] or "").strip()
                    nl = str(row["norm_loose"] or "").strip()
                    if ne:
                        exact_to_src.setdefault(ne, src)
                    if nl:
                        loose_to_src.setdefault(nl, src)
                    raw_t = str(row["raw_text"] or "").strip()
                    if raw_t:
                        raw_segments.append((raw_t, src))
        except Exception:
            pass

        # 2) Legacy backfill from Preferences sent_replies
        try:
            prefs = self._open_preferences()
            sent_rows = prefs.data.get("sent_replies")
            if isinstance(sent_rows, list):
                for row in reversed(sent_rows[-400:]):
                    if not isinstance(row, dict):
                        continue
                    r_owner = str(row.get("record_owner") or "")
                    if eff_owner and r_owner and r_owner != eff_owner:
                        continue
                    row_tokens = {
                        str(row.get("conversation_key") or "").strip(),
                        str(row.get("candidate_uid") or "").strip(),
                    } - {""}
                    token_hit = bool(cand_tokens and row_tokens and (cand_tokens & row_tokens))
                    name_hit = bool(
                        not token_hit
                        and cand_name
                        and str(row.get("candidate_name") or "").strip() == cand_name
                        and (not cand_job or not str(row.get("job_title") or "").strip() or str(row.get("job_title") or "").strip() == cand_job)
                    )
                    if not (token_hit or name_hit):
                        continue
                    src = record_linking.normalize_reply_source(
                        row.get("reply_source"),
                        question_summary=str(row.get("question_summary") or ""),
                        needs_verification=bool(row.get("needs_verification")),
                    )
                    r_txt = str(row.get("reply_text") or "").strip()
                    if r_txt:
                        _register_text(r_txt, src)
                        with contextlib.suppress(Exception):
                            from segmentation import split_reply_text

                            for sub in split_reply_text(r_txt):
                                _register_text(sub, src)
        except Exception:
            pass

        def _match(text: str, native_id: str = "") -> str | None:
            mid = str(native_id or "").strip()
            if mid and mid in native_id_to_src:
                return native_id_to_src[mid]
            body = str(text or "").strip()
            if not body:
                return None
            ne = normalize_ledger_exact(body)
            if ne and ne in exact_to_src:
                return exact_to_src[ne]
            nl = normalize_ledger_loose(body)
            if nl and nl in loose_to_src:
                return loose_to_src[nl]

            # Handle BOSS quote-prefixed reply bubbles ("候选人：xxx\n我们的回复")
            with contextlib.suppress(Exception):
                from reply_records import reply_text_matches

                for seg_txt, seg_src in raw_segments:
                    if reply_text_matches(body, seg_txt):
                        return seg_src
            lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
            if len(lines) >= 2 and re.match(r"^.{1,40}[:：]", lines[0]):
                tail_nl = normalize_ledger_loose(lines[-1])
                if tail_nl and tail_nl in loose_to_src:
                    return loose_to_src[tail_nl]

            # Handle multi-clause bubble composed entirely of auto-sent clauses
            parts = [normalize_ledger_loose(p) for p in re.split(r"[，,。？！?!；;\r\n]+", body)]
            parts = [p for p in parts if p]
            if len(parts) >= 2 and all(len(p) >= 4 and p in loose_to_src for p in parts):
                return loose_to_src[parts[0]]
            return None

        return _match

    def load_conversation_exchange_map(self, record_owner: str = "") -> dict[str, dict[str, Any]]:
        """Load merged conversation exchange status + real values from SQLite ``conversation_exchanges`` and Preferences."""
        merged: dict[str, dict[str, Any]] = {}
        try:
            prefs = self._open_preferences()
            ex_map = prefs.data.get("conversation_exchange_status")
            if isinstance(ex_map, dict):
                for k, v in ex_map.items():
                    if not isinstance(v, dict):
                        continue
                    v_owner = str(v.get("record_owner") or "")
                    if record_owner and v_owner and v_owner != record_owner:
                        continue
                    merged[str(k)] = dict(v)
        except Exception:
            pass
        try:
            if self.reply_db_path.exists():
                with contextlib.closing(self._open_reply_ledger_db()) as db:
                    rows = db.execute(
                        """
                        SELECT record_owner, conv_key, candidate_uid, candidate_name, job_title,
                               wechat_exchanged, phone_exchanged, resume_exchanged,
                               exchanged_wechat, exchanged_phone, exchanged_resume, wechat_ack_sent
                        FROM conversation_exchanges
                        WHERE (? = '' OR record_owner = '' OR record_owner = ?)
                        """,
                        (record_owner, record_owner),
                    ).fetchall()
                for r in rows:
                    entry = {
                        "record_owner": str(r["record_owner"] or ""),
                        "wechat_exchanged": bool(r["wechat_exchanged"]),
                        "phone_exchanged": bool(r["phone_exchanged"]),
                        "resume_exchanged": bool(r["resume_exchanged"]),
                        "exchanged_wechat": r["exchanged_wechat"] or None,
                        "exchanged_phone": r["exchanged_phone"] or None,
                        "exchanged_resume": r["exchanged_resume"] or None,
                        "wechat_ack_sent": bool(r["wechat_ack_sent"]),
                    }
                    for key in (str(r["conv_key"] or "").strip(), str(r["candidate_uid"] or "").strip()):
                        if not key:
                            continue
                        prev = merged.get(key) or {}
                        merged[key] = {
                            "record_owner": entry["record_owner"] or str(prev.get("record_owner") or ""),
                            "wechat_exchanged": bool(prev.get("wechat_exchanged")) or entry["wechat_exchanged"],
                            "phone_exchanged": bool(prev.get("phone_exchanged")) or entry["phone_exchanged"],
                            "resume_exchanged": bool(prev.get("resume_exchanged")) or entry["resume_exchanged"],
                            "exchanged_wechat": entry["exchanged_wechat"] or prev.get("exchanged_wechat") or None,
                            "exchanged_phone": entry["exchanged_phone"] or prev.get("exchanged_phone") or None,
                            "exchanged_resume": entry["exchanged_resume"] or prev.get("exchanged_resume") or None,
                            "wechat_ack_sent": bool(prev.get("wechat_ack_sent")) or entry["wechat_ack_sent"],
                        }
        except Exception:
            pass
        return merged

    def _load_persisted_fingerprints(self) -> None:
        try:
            prefs = self._open_preferences()
            rows = prefs.data.get("sent_replies") or []
            if isinstance(rows, list):
                for r in rows[-300:]:
                    if isinstance(r, dict) and r.get("turn_fingerprint"):
                        self._replied_fingerprints.add(str(r["turn_fingerprint"]))
            ex_map = prefs.data.get("conversation_exchange_status") or {}
            if isinstance(ex_map, dict):
                for k, v in ex_map.items():
                    if isinstance(v, dict) and v.get("wechat_ack_sent"):
                        self._wechat_ack_sent_convs.add(str(k))
        except Exception:
            pass

    def _has_sent_wechat_ack(self, *keys: str) -> bool:
        clean_keys = [str(k or "").strip() for k in keys if str(k or "").strip()]
        if not clean_keys:
            return False
        with self._state_lock:
            if any(k in self._wechat_ack_sent_convs for k in clean_keys):
                return True
        try:
            prefs = self._open_preferences()
            ex_map = prefs.data.get("conversation_exchange_status")
            if isinstance(ex_map, dict):
                for k in clean_keys:
                    entry = ex_map.get(k)
                    if isinstance(entry, dict) and entry.get("wechat_ack_sent"):
                        with self._state_lock:
                            self._wechat_ack_sent_convs.add(k)
                        return True
        except Exception:
            pass
        return False

    def _update_conversation_exchange_flags(
        self,
        *,
        keys: list[str] | tuple[str, ...],
        flags: dict[str, Any],
        record_owner: str = "",
        wechat_ack_sent: bool = False,
        exchange_result: dict[str, Any] | None = None,
        candidate_uid: str = "",
        candidate_name: str = "",
        job_title: str = "",
    ) -> None:
        clean_keys = [str(k or "").strip() for k in keys if str(k or "").strip()]
        if not clean_keys:
            return
        has_any_flag = any(
            bool(flags.get(k))
            for k in (
                "wechat_exchanged",
                "phone_exchanged",
                "resume_exchanged",
                "exchanged_wechat",
                "exchanged_phone",
                "exchanged_resume",
            )
        )
        if not has_any_flag and not wechat_ack_sent:
            return
        if wechat_ack_sent:
            with self._state_lock:
                for k in clean_keys:
                    self._wechat_ack_sent_convs.add(k)
        ex_wx = str(flags.get("exchanged_wechat") or "").strip() or None
        ex_ph = str(flags.get("exchanged_phone") or "").strip() or None
        ex_rs = str(flags.get("exchanged_resume") or "").strip() or None
        if ex_wx == "已交换微信":
            ex_wx = None
        if ex_ph == "已交换电话":
            ex_ph = None
        now_iso = self._clock().astimezone(CN_TZ).replace(microsecond=0).isoformat()

        # The first key is the archive conversation key, then the native/local chat IDs.
        # A successful click only sends an invitation. A later dialog scan can confirm it.
        action = exchange_result if isinstance(exchange_result, dict) else {}

        def observed_at(kind):
            value = flags.get("exchanged_" + kind)
            if action.get("kind") == kind and action.get("state") not in ("exchange_accepted", "exchanged") and not value:
                return None
            return now_iso if flags.get(kind + "_exchanged") or value else None

        # Persist to SQLite conversation_exchanges
        try:
            with contextlib.closing(self._open_reply_ledger_db()) as db, db:
                for k in clean_keys:
                    prev_row = db.execute(
                        "SELECT * FROM conversation_exchanges WHERE record_owner = ? AND conv_key = ?",
                        (str(record_owner or ""), k),
                    ).fetchone()
                    p_wx = prev_row["exchanged_wechat"] if prev_row else None
                    p_ph = prev_row["exchanged_phone"] if prev_row else None
                    p_rs = prev_row["exchanged_resume"] if prev_row else None
                    m_wx = ex_wx or p_wx
                    m_ph = ex_ph or p_ph
                    m_rs = (
                        ex_rs
                        if (ex_rs and (not p_rs or p_rs == "已交换简历"))
                        else (p_rs or ex_rs)
                    )
                    db.execute(
                        """
                        INSERT INTO conversation_exchanges (
                            record_owner, conv_key, candidate_uid, candidate_name, job_title,
                            wechat_exchanged, phone_exchanged, resume_exchanged,
                            exchanged_wechat, exchanged_phone, exchanged_resume,
                            wechat_ack_sent, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(record_owner, conv_key) DO UPDATE SET
                            candidate_uid = CASE WHEN excluded.candidate_uid <> '' THEN excluded.candidate_uid ELSE conversation_exchanges.candidate_uid END,
                            candidate_name = CASE WHEN excluded.candidate_name <> '' THEN excluded.candidate_name ELSE conversation_exchanges.candidate_name END,
                            job_title = CASE WHEN excluded.job_title <> '' THEN excluded.job_title ELSE conversation_exchanges.job_title END,
                            wechat_exchanged = MAX(conversation_exchanges.wechat_exchanged, excluded.wechat_exchanged),
                            phone_exchanged = MAX(conversation_exchanges.phone_exchanged, excluded.phone_exchanged),
                            resume_exchanged = MAX(conversation_exchanges.resume_exchanged, excluded.resume_exchanged),
                            exchanged_wechat = COALESCE(?, conversation_exchanges.exchanged_wechat),
                            exchanged_phone = COALESCE(?, conversation_exchanges.exchanged_phone),
                            exchanged_resume = COALESCE(?, conversation_exchanges.exchanged_resume),
                            wechat_ack_sent = MAX(conversation_exchanges.wechat_ack_sent, excluded.wechat_ack_sent),
                            updated_at = excluded.updated_at
                        """,
                        (
                            str(record_owner or ""),
                            k,
                            str(candidate_uid or ""),
                            str(candidate_name or ""),
                            str(job_title or ""),
                            1 if (bool(flags.get("wechat_exchanged")) or bool(m_wx)) else 0,
                            1 if (bool(flags.get("phone_exchanged")) or bool(m_ph)) else 0,
                            1 if (bool(flags.get("resume_exchanged")) or bool(m_rs)) else 0,
                            m_wx,
                            m_ph,
                            m_rs,
                            1 if wechat_ack_sent else 0,
                            now_iso,
                            m_wx,
                            m_ph,
                            m_rs,
                        ),
                    )
                if record_owner:
                    with contextlib.suppress(sqlite3.Error):
                        db.executemany(
                            """INSERT INTO dashboard_exchanges
                               (record_owner, conv_key, chat_key, wechat_at, phone_at, resume_at)
                               VALUES (?, ?, ?, ?, ?, ?)
                               ON CONFLICT(record_owner, conv_key) DO UPDATE SET
                                 chat_key=excluded.chat_key,
                                 wechat_at=COALESCE(wechat_at, excluded.wechat_at),
                                 phone_at=COALESCE(phone_at, excluded.phone_at),
                                 resume_at=COALESCE(resume_at, excluded.resume_at)""",
                            [(record_owner, key, clean_keys[0], observed_at("wechat"),
                              observed_at("phone"), observed_at("resume")) for key in dict.fromkeys(clean_keys)
                             if key != candidate_uid or key == clean_keys[0]],
                        )
        except Exception:
            pass

        try:
            prefs = self._open_preferences()
            ex_map = prefs.data.setdefault("conversation_exchange_status", {})
            if not isinstance(ex_map, dict):
                ex_map = {}
                prefs.data["conversation_exchange_status"] = ex_map
            changed = False
            for k in clean_keys:
                prev = ex_map.get(k) if isinstance(ex_map.get(k), dict) else {}
                prev_rs = prev.get("exchanged_resume")
                merged_rs = ex_rs if (ex_rs and (not prev_rs or prev_rs == "已交换简历")) else (prev_rs or ex_rs)
                updated = {
                    "wechat_exchanged": bool(prev.get("wechat_exchanged")) or bool(flags.get("wechat_exchanged")) or bool(ex_wx),
                    "phone_exchanged": bool(prev.get("phone_exchanged")) or bool(flags.get("phone_exchanged")) or bool(ex_ph),
                    "resume_exchanged": bool(prev.get("resume_exchanged")) or bool(flags.get("resume_exchanged")) or bool(merged_rs),
                    "exchanged_wechat": ex_wx or prev.get("exchanged_wechat") or None,
                    "exchanged_phone": ex_ph or prev.get("exchanged_phone") or None,
                    "exchanged_resume": merged_rs or None,
                    "wechat_ack_sent": bool(prev.get("wechat_ack_sent")) or bool(wechat_ack_sent),
                    "record_owner": str(record_owner or prev.get("record_owner") or ""),
                }
                if updated != prev:
                    ex_map[k] = updated
                    changed = True
            if len(ex_map) > 1200:
                for old_k in list(ex_map.keys())[:-900]:
                    ex_map.pop(old_k, None)
                    changed = True
            sent_list = prefs.data.get("sent_replies")
            if isinstance(sent_list, list) and has_any_flag:
                key_set = set(clean_keys)
                for row in sent_list:
                    if not isinstance(row, dict):
                        continue
                    if record_owner and row.get("record_owner") and row.get("record_owner") != record_owner:
                        continue
                    if (
                        str(row.get("conversation_key") or "").strip() in key_set
                        or str(row.get("candidate_uid") or "").strip() in key_set
                    ):
                        for f_key in ("wechat_exchanged", "phone_exchanged", "resume_exchanged"):
                            if flags.get(f_key) and not row.get(f_key):
                                row[f_key] = True
                                changed = True
                        if ex_wx and row.get("exchanged_wechat") != ex_wx:
                            row["exchanged_wechat"] = ex_wx
                            row["wechat_exchanged"] = True
                            changed = True
                        if ex_ph and row.get("exchanged_phone") != ex_ph:
                            row["exchanged_phone"] = ex_ph
                            row["phone_exchanged"] = True
                            changed = True
                        if ex_rs and (not row.get("exchanged_resume") or (row.get("exchanged_resume") == "已交换简历" and ex_rs != "已交换简历")):
                            row["exchanged_resume"] = ex_rs
                            row["resume_exchanged"] = True
                            changed = True
            if changed:
                prefs.flush()
        except Exception:
            pass

    def _log(self, level: str, message: str, *, update_activity: bool = True) -> None:
        clean = llm_client.redact_pii(str(message or ""))
        if update_activity:
            with self._state_lock:
                self._last_activity = clean[:180]
        if self._on_log is not None:
            try:
                self._on_log(level, clean)
            except Exception:
                pass

    def _log_job_diagnostic(self, trace_id: str, stage: str, *, ok: bool, **fields: Any) -> None:
        if trace_id:
            # Callers pass only fixed labels, counts and flags. Never serialize UI text or IDs.
            record = {"app_version": self.app_version, "trace_id": trace_id, "stage": stage, "ok": ok, **fields}
            self._log("info", "reply_job_diagnostic " + json.dumps(record, separators=(",", ":")),
                      update_activity=False)

    prepare_chat_layout: Callable[[], bool] | None = None

    def _ensure_chat_space(self) -> None:
        if self.prepare_chat_layout and self.prepare_chat_layout():
            # Chromium rebuilds its accessibility tree after the dock changes.
            self._sleep(.25)
            self.boss.detect_state(ax_timeout_s=.4)

    def _emit_queue_event(self, *, pending_count: int = 0, candidate_label: str | None = None) -> None:
        with self._state_lock:
            self._active_candidate_label = candidate_label
            self._health_pending = max(0, int(pending_count))
            self._health_stage = ("打开会话" if candidate_label else "", self._monotonic())
            st = self._standalone_state
            stats_copy = dict(self._stats)
            last_act = self._last_activity
        if self._on_event is not None:
            try:
                self._on_event(
                    "event.reply_queue",
                    {
                        "pending_count": max(0, int(pending_count)),
                        "silence_remaining_sec": 0,
                        "silence_total_sec": 4,
                        "active_candidate_label": candidate_label,
                        "state": st,
                        "stats": stats_copy,
                        "last_activity": last_act,
                    },
                )
            except Exception:
                pass

    # ------------------------------------------------------------------ Safety Gate

    def _safety_check(self, *, preflight: bool = False, allow_recent_scan: bool = False) -> dict[str, Any] | None:
        """Return blocking alert dict if an anomaly (e.g. CAPTCHA) is active; None when safe to proceed.

        Auto-reply never defers or sleeps on foreground window focus, IME composition, or human mouse/key
        quiet periods; only genuine BOSS anomalies (CAPTCHA/login/rate-limit/app error) block execution.
        """
        latched = self.anomaly_monitor.active_alert_dict()
        wl_check_fn = getattr(self.anomaly_monitor, "window_lost_check_enabled", None)
        wl_enabled = bool(wl_check_fn()) if callable(wl_check_fn) else True
        if (
            latched is not None
            and latched.get("requires_manual_resume")
            and not (str(latched.get("code") or "") == "window_lost" and not wl_enabled)
        ):
            return latched
        now = self._monotonic()
        last_clean = float(getattr(self, "_last_clean_safety_scan_at", -999.0))
        if allow_recent_scan and (now - last_clean) < 1.5:
            return None
        with be.uia_observation(self.boss):
            insp = self.anomaly_monitor.inspect_once(check_screenshot=False, check_selectors=False, preflight=preflight)
        if insp.anomaly_detected and insp.alert is not None:
            alert_dict = insp.alert.to_dict()
            if self._on_health_alert is not None and not (preflight or insp.emitted or insp.deduplicated):
                with contextlib.suppress(Exception):
                    self._on_health_alert(alert_dict)
            return alert_dict
        latched = self.anomaly_monitor.active_alert_dict()
        wl_check_fn = getattr(self.anomaly_monitor, "window_lost_check_enabled", None)
        wl_enabled = bool(wl_check_fn()) if callable(wl_check_fn) else True
        if (
            latched is not None
            and latched.get("requires_manual_resume")
            and not (str(latched.get("code") or "") == "window_lost" and not wl_enabled)
        ):
            return latched
        self._last_clean_safety_scan_at = self._monotonic()
        return None

    # ------------------------------------------------------------------ Mapping & Cloud RAG

    @staticmethod
    def _mapping_reply_enabled(mapping: dict[str, Any]) -> bool:
        if "auto_reply" in mapping and mapping.get("auto_reply") is not None:
            return bool(mapping.get("auto_reply"))
        return bool(mapping.get("reply_enabled", True))

    def _known_boss_job_titles(self) -> tuple[str, ...]:
        """Collect currently open/mapped BOSS published titles for row title/preview disambiguation."""
        titles: set[str] = set()
        if self.platform_client is not None:
            with contextlib.suppress(Exception):
                for mapping in self.platform_client.daily_mappings_list() or []:
                    if isinstance(mapping, dict):
                        title = str(mapping.get("boss_published_title") or mapping.get("job_title") or "").strip()
                        if title and self.boss_job_recruiting_status(title) is not False:
                            titles.add(title)
            with contextlib.suppress(Exception):
                active = dict(self.platform_client.active_mapping or {})
                title = str(active.get("boss_published_title") or active.get("job_title") or "").strip()
                if title and self.boss_job_recruiting_status(title) is not False:
                    titles.add(title)
        return tuple(sorted(titles, key=len, reverse=True))

    def _resolve_job_mapping(
        self,
        dialog_job_title: str,
        *,
        allow_active_fallback: bool = False,
        trace_id: str = "",
        stage: str = "job_mapping",
    ) -> dict[str, Any]:
        """Map BOSS conversation job title -> Unified Platform ``(company_id, job_id, reply_enabled)``.

        Matches ONLY against currently open/published BOSS jobs bound in active/daily mappings.
        Closed/unlisted jobs and the deprecated legacy local ``Preferences`` mapping table are never used.
        """
        clean_title = " ".join(str(dialog_job_title or "").split()).strip()
        daily_list: list[dict[str, Any]] = []
        active_map: dict[str, Any] = {}
        daily_read = active_read = "no_client"
        if self.platform_client is not None:
            daily_read = active_read = "read_failed"
            try:
                daily_list = list(self.platform_client.daily_mappings_list() or [])
                daily_read = "ok"
            except Exception:
                pass
            try:
                active_map = dict(self.platform_client.active_mapping or {})
                active_read = "ok"
            except Exception:
                pass

        raw_candidates = list(daily_list)
        active_included = bool(active_map) and all(
            m.get("job_id") != active_map.get("job_id")
            and str(m.get("boss_published_title") or "").strip() != str(active_map.get("boss_published_title") or "").strip()
            for m in raw_candidates if isinstance(m, dict)
        )
        if active_included:
            raw_candidates.insert(0, active_map)

        candidates = [
            m for m in raw_candidates
            if isinstance(m, dict)
            and self.mapping_owner_matches(str(m.get("boss_account_label") or "").strip())
            and self.boss_job_recruiting_status(
                str(m.get("boss_published_title") or m.get("job_title") or "").strip()
            ) is not False
        ]

        compatible_count = exact_count = match_count = None

        def finish(result: dict[str, Any], *, source: str = "none", reason: str = "matched") -> dict[str, Any]:
            if trace_id:
                matching_without_job_id = sum(
                    1 for m in candidates if isinstance(m, dict) and m.get("job_id") is None
                    and be._chat_job_titles_compatible(
                        str(m.get("boss_published_title") or m.get("job_title") or ""), clean_title
                    )
                )
                self._log_job_diagnostic(
                    trace_id, stage, ok=bool(result.get("mapped")),
                    reason=reason, title_state=_chat_title_state(clean_title), source=source,
                    has_job_id=result.get("job_id") is not None, has_company_id=result.get("company_id") is not None,
                    reply_enabled=bool(result.get("reply_enabled")), allow_active_fallback=allow_active_fallback,
                    compatible_count=compatible_count, exact_count=exact_count, match_count=match_count,
                    candidates={
                        "daily": {"read": daily_read, "count": len(daily_list)},
                        "active": {"read": active_read, "present": bool(active_map), "included": active_included,
                                   "has_job_id": active_map.get("job_id") is not None,
                                   "has_title": bool(active_map.get("boss_published_title") or active_map.get("job_title"))},
                        "local": {"read": "disabled", "count": 0, "examined_exact_count": 0},
                        "matching_without_job_id": matching_without_job_id,
                    },
                )
            return result

        if clean_title and self.boss_job_title_is_ambiguous(clean_title):
            return finish({"mapped": False, "reply_enabled": False, "unmapped_reason": "ambiguous_job_title"},
                          reason="ambiguous_published_title")
        if clean_title and self.boss_job_recruiting_status(clean_title) is False:
            return finish({
                "mapped": False,
                "reply_enabled": False,
                "unmapped_reason": "job_closed",
                "company_id": None,
                "job_id": None,
                "job_title": clean_title,
                "mapped_boss_title": "",
            }, reason="job_closed")

        best_map: dict[str, Any] | None = None
        source = "none"
        compatible_count = exact_count = match_count = 0
        if clean_title:
            matches = [
                m for m in candidates if isinstance(m, dict) and m.get("job_id") is not None
                and str(m.get("boss_published_title") or "").strip()
                and be._chat_job_titles_compatible(
                    str(m.get("boss_published_title") or m.get("job_title") or ""), clean_title
                )
            ]
            exact = [m for m in matches if str(m.get("boss_published_title") or m.get("job_title") or "").strip() == clean_title]
            compatible_count, exact_count = len(matches), len(exact)
            matches = exact
            match_count = len(matches)
            if len(matches) > 1:
                return finish({"mapped": False, "reply_enabled": False, "unmapped_reason": "ambiguous_job_title"},
                              reason="ambiguous_mapping")
            if matches:
                best_map = matches[0]
                source = "active_title_match" if best_map is active_map else "daily"

        if best_map is None and allow_active_fallback:
            active_title = str((active_map or {}).get("boss_published_title") or (active_map or {}).get("job_title") or "").strip()
            if (
                active_map
                and active_map.get("job_id") is not None
                and self.boss_job_recruiting_status(active_title) is not False
            ):
                best_map = active_map
            elif candidates:
                best_map = next((m for m in candidates if isinstance(m, dict) and m.get("job_id") is not None), None)
            source = "active_fallback" if best_map is active_map else "daily_fallback"

        if best_map is not None:
            m_title = str(best_map.get("boss_published_title") or best_map.get("job_title") or clean_title or "当前绑定岗位")
            reply_enabled = self._mapping_reply_enabled(best_map)
            return finish({
                "mapped": True,
                "reply_enabled": True if allow_active_fallback else reply_enabled,
                "company_id": best_map.get("company_id"),
                "job_id": best_map.get("job_id"),
                "job_title": clean_title or m_title,
                "mapped_boss_title": m_title,
            }, source=source, reason="matched" if reply_enabled or allow_active_fallback else "reply_disabled")

        if allow_active_fallback:
            return finish({
                "mapped": bool(self.platform_client and self.platform_client.can_use_cloud_rag()),
                "reply_enabled": True,
                "company_id": active_map.get("company_id") if active_map else None,
                "job_id": active_map.get("job_id") if active_map else None,
                "job_title": clean_title or "当前对话岗位",
                "mapped_boss_title": clean_title or "当前对话岗位",
            }, source="cloud_context_fallback", reason="no_scoped_match")

        reason = "missing_job_title" if not clean_title else "job_not_mapped"
        return finish({
            "mapped": False,
            "reply_enabled": False,
            "unmapped_reason": reason,
            "company_id": None,
            "job_id": None,
            "job_title": clean_title,
            "mapped_boss_title": "",
        }, reason=reason)

    def _observe_semantic_exchange(self, owner, linkage, dialog, *, with_wechat=False):
        empty = (False, False, False) if with_wechat else (False, False)
        cache = getattr(self.platform_client, "fallback_cache", None)
        if cache is None or not linkage.get("conversation_key"):
            return empty
        # Do not use the exchange ladder's click result or its historical attempt flags.
        with contextlib.suppress(Exception):
            flags = detect_dialog_exchange_flags(dialog, candidate_contacts_only=True)
            return cache.remember(owner, linkage["conversation_key"],
                                  exchanged=bool(flags["wechat_exchanged"] or dialog.get("exchanged_wechat")),
                                  phone=bool(flags["phone_exchanged"] or dialog.get("exchanged_phone")),
                                  with_wechat=with_wechat)
        return empty

    def _build_cloud_engine(self) -> tuple[Any, Callable[[], None]]:
        """Instantiate ``combined_reply`` ``Cloud`` wired to ``PlatformClient`` (or local DPAPI RAG fallback)."""
        import cloud as cloud_mod

        raw_cfg = self.provider.get_settings()
        if hasattr(self.provider, "get_runtime_secrets"):
            sec_plain = self.provider.get_runtime_secrets()
        elif hasattr(self.provider, "get_decrypted_secrets"):
            sec_plain = self.provider.get_decrypted_secrets()
        else:
            sec_plain = {}
        rag_url = str((sec_plain or {}).get("rag_base_url") or "").strip()
        rag_user = str((sec_plain or {}).get("rag_username") or "").strip()
        rag_key = str((sec_plain or {}).get("rag_api_key") or "").strip()

        old_env_key = os.environ.get("BOSS_KB_API_KEY")
        if rag_key:
            os.environ["BOSS_KB_API_KEY"] = rag_key

        def _cleanup() -> None:
            if rag_key:
                if old_env_key is None:
                    os.environ.pop("BOSS_KB_API_KEY", None)
                else:
                    os.environ["BOSS_KB_API_KEY"] = old_env_key

        cfg = {
            "cloud_url": rag_url,
            "cloud_username": rag_user,
            "reply_identity": str(((raw_cfg.get("settings") or {}).get("reply_identity")) or "hr-sim"),
        }
        if self._cloud_factory is not None:
            return self._cloud_factory(cfg, self.platform_client), _cleanup
        return cloud_mod.Cloud(cfg, platform_client=self.platform_client), _cleanup

    def _persist_sent_reply(
        self,
        *,
        candidate_alias: str,
        job_title: str,
        question_summary: str,
        reply_text: str,
        needs_verification: bool,
        turn_fingerprint: str,
        candidate_name: str | None = None,
        source_name_masked: bool | None = None,
        account_key: str | None = None,
        conversation_key: str | None = None,
        conversation_id: str | None = None,
        candidate_uid: str | None = None,
        run_id: str | None = None,
        name_source: dict[str, Any] | None = None,
        name_owner: str = "",
        exchange_result: dict[str, Any] | None = None,
        exchange_flags: dict[str, Any] | None = None,
        reply_source: str = "",
    ) -> None:
        now_dt = self._clock().astimezone()
        now_cn = now_dt.astimezone(CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        sent_at_iso = now_dt.replace(microsecond=0).isoformat()
        record_id = f"reply-{uuid.uuid4().hex[:12]}"
        if name_source is not None:
            self._observe_chat_name(name_owner, name_source, record=record_id)
        record_owner = self._business_record_owner(name_owner, name_source)
        resolved_details = extract_dialog_exchange_details(
            name_source,
            exchange_result=exchange_result,
            existing=exchange_flags,
        )
        # A successful exchange can become visible only after the reply.
        # Re-extract from the live receipt without reusing cached flags.
        if name_owner and name_source and name_source.get("ok") and not name_source.get("native_identity_conflict"):
            with contextlib.suppress(Exception):
                live = extract_dialog_exchange_details(name_source, exchange_result=exchange_result)
                if live.get("exchanged_phone") or live.get("exchanged_wechat"):
                    self.platform_client.notify_xiaoba(name_source, live, candidate_owner=name_owner)
        norm_reply_source = record_linking.normalize_reply_source(
            reply_source,
            question_summary=question_summary,
            needs_verification=needs_verification,
        )
        reply_source_label = record_linking.format_reply_source_label(norm_reply_source)
        # Preserve unmasked BOSS candidate name in local business storage
        raw_exact_name = " ".join(
            llm_client.redact_pii(
                str(
                    candidate_name
                    or (name_source or {}).get("source_candidate_name")
                    or (name_source or {}).get("candidate_name")
                    or candidate_alias
                    or ""
                )
            ).split()
        ).strip()
        if raw_exact_name in ("候选人", "当前候选人", "未知候选人"):
            raw_exact_name = ""
        display_name = raw_exact_name or None
        track_label = "公开轨 · 保底待核实" if needs_verification else "公开轨 (external)"
        eff_conv_id = str(
            conversation_id
            or (name_source or {}).get("native_conversation_id")
            or (name_source or {}).get("selected_row_id")
            or (name_source or {}).get("conversation_id")
            or conversation_key
            or ""
        ).strip()
        try:
            prefs = self._open_preferences()
            sent_list = prefs.data.setdefault("sent_replies", [])
            if not isinstance(sent_list, list):
                sent_list = []
                prefs.data["sent_replies"] = sent_list
            sent_list.append(
                {
                    "id": record_id,
                    "record_owner": record_owner,
                    "run_id": run_id,
                    "timestamp": now_cn,
                    "sent_at": sent_at_iso,
                    "candidate_alias": raw_exact_name or llm_client.redact_pii(candidate_alias) or "候选人",
                    "candidate_name": display_name,
                    "candidate_name_local": name_source is not None,
                    "source_name_masked": False if display_name else None,
                    "account_key": account_key or None,
                    "conversation_key": conversation_key or None,
                    "conversation_id": eff_conv_id or None,
                    "candidate_uid": candidate_uid or None,
                    "job_title": str(job_title or ""),
                    "question_summary": llm_client.redact_pii(question_summary)[:160],
                    "reply_text": llm_client.redact_pii(reply_text)[:260],
                    "reply_source": norm_reply_source,
                    "reply_source_label": reply_source_label,
                    "knowledge_track": track_label,
                    "needs_verification": bool(needs_verification),
                    "turn_fingerprint": turn_fingerprint,
                    "wechat_exchanged": bool(resolved_details.get("wechat_exchanged")),
                    "phone_exchanged": bool(resolved_details.get("phone_exchanged")),
                    "resume_exchanged": bool(resolved_details.get("resume_exchanged")),
                    "exchanged_wechat": resolved_details.get("exchanged_wechat"),
                    "exchanged_phone": resolved_details.get("exchanged_phone"),
                    "exchanged_resume": resolved_details.get("exchanged_resume"),
                    "exchange_action": (
                        {
                            "triggered": bool(exchange_result.get("triggered")),
                            "ok": bool(exchange_result.get("ok")),
                            "kind": str(exchange_result.get("kind") or ""),
                            "state": str(exchange_result.get("state") or ""),
                            "reason": str(exchange_result.get("reason") or ""),
                            "trigger_reason": str(exchange_result.get("trigger_reason") or ""),
                        }
                        if isinstance(exchange_result, dict) and exchange_result.get("triggered")
                        else None
                    ),
                }
            )
            if len(sent_list) > 500:
                del sent_list[:-500]
            prefs.flush()
        except Exception:
            pass
        self._update_conversation_exchange_flags(
            keys=[conversation_key or "", eff_conv_id, candidate_uid or ""],
            flags=resolved_details,
            exchange_result=exchange_result,
            record_owner=record_owner,
            candidate_uid=str(candidate_uid or ""),
            candidate_name=raw_exact_name,
            job_title=str(job_title or ""),
        )
        # Ensure this turn is also indexed in local conversation_messages for instant modal lookup.
        fallback_turn_msgs: list[dict[str, Any]] = []
        clean_q = llm_client.redact_pii(str(question_summary or "")).strip()
        clean_r = llm_client.redact_pii(str(reply_text or "")).strip()
        if clean_q and not clean_q.startswith("["):
            fallback_turn_msgs.append(
                {
                    "client_message_id": f"sent-q-{record_id}",
                    "direction": "candidate",
                    "kind": "text",
                    "reply_source": "candidate",
                    "content": clean_q,
                    "sent_at": sent_at_iso,
                    "observed_at": sent_at_iso,
                    "source_sequence": 0,
                }
            )
        if clean_r:
            fallback_turn_msgs.append(
                {
                    "client_message_id": f"sent-r-{record_id}",
                    "direction": "recruiter",
                    "kind": "text",
                    "reply_source": norm_reply_source,
                    "content": clean_r,
                    "sent_at": sent_at_iso,
                    "observed_at": sent_at_iso,
                    "source_sequence": 1,
                }
            )
        if fallback_turn_msgs:
            self.record_conversation_messages(
                messages=fallback_turn_msgs,
                conv_id=eff_conv_id,
                conversation_key=str(conversation_key or ""),
                candidate_uid=str(candidate_uid or ""),
                candidate_name=raw_exact_name,
                job_title=str(job_title or ""),
                record_owner=record_owner,
            )

    def _persist_handoff(
        self,
        *,
        conversation_id: str,
        candidate_alias: str,
        job_title: str,
        question_summary: str,
        reason: str,
        name_source: dict[str, Any] | None = None,
        name_owner: str = "",
    ) -> None:
        now_ts = time.time()
        exact_handoff_name = " ".join(
            llm_client.redact_pii(
                str(
                    (name_source or {}).get("source_candidate_name")
                    or (name_source or {}).get("candidate_name")
                    or candidate_alias
                    or ""
                )
            ).split()
        ).strip()
        if exact_handoff_name in ("候选人", "当前候选人", "未知候选人"):
            exact_handoff_name = ""
        key = llm_client.redact_pii(exact_handoff_name or candidate_alias or conversation_id)
        if name_source is not None:
            chat_key = self._observe_chat_name(name_owner, name_source)
            key = f"chat:{chat_key}" if chat_key else f"handoff-{uuid.uuid4().hex}"
            if not chat_key:
                self._observe_chat_name(name_owner, name_source, record=key)
        record_owner = self._business_record_owner(name_owner, name_source)
        try:
            store = self._open_store()
            with store.db() as db:
                handoff_cols = {row[1] for row in db.execute("PRAGMA table_info(handoffs)").fetchall()}
                if "candidate_name" not in handoff_cols:
                    with contextlib.suppress(Exception):
                        db.execute("ALTER TABLE handoffs ADD COLUMN candidate_name TEXT")
                        handoff_cols.add("candidate_name")
                if "cleared_at" not in handoff_cols:
                    with contextlib.suppress(Exception):
                        db.execute("ALTER TABLE handoffs ADD COLUMN cleared_at REAL")
                        handoff_cols.add("cleared_at")
                if "candidate_name" in handoff_cols and "cleared_at" in handoff_cols:
                    db.execute(
                        """INSERT INTO handoffs(conversation, question, reason, source, request, created, updated, candidate_name, cleared_at)
                           VALUES (?, ?, ?, ?, '', ?, ?, ?, NULL)
                           ON CONFLICT(conversation) DO UPDATE SET
                               question = excluded.question,
                               reason = excluded.reason,
                               source = excluded.source,
                               updated = excluded.updated,
                               candidate_name = COALESCE(NULLIF(excluded.candidate_name, ''), handoffs.candidate_name),
                               cleared_at = NULL""",
                        (
                            key,
                            llm_client.redact_pii(question_summary)[:240],
                            llm_client.redact_pii(reason)[:240],
                            str(job_title or "待确认岗位"),
                            now_ts,
                            now_ts,
                            exact_handoff_name,
                        ),
                    )
                elif "candidate_name" in handoff_cols:
                    db.execute(
                        """INSERT INTO handoffs(conversation, question, reason, source, request, created, updated, candidate_name)
                           VALUES (?, ?, ?, ?, '', ?, ?, ?)
                           ON CONFLICT(conversation) DO UPDATE SET
                               question = excluded.question,
                               reason = excluded.reason,
                               source = excluded.source,
                               updated = excluded.updated,
                               candidate_name = COALESCE(NULLIF(excluded.candidate_name, ''), handoffs.candidate_name)""",
                        (
                            key,
                            llm_client.redact_pii(question_summary)[:240],
                            llm_client.redact_pii(reason)[:240],
                            str(job_title or "待确认岗位"),
                            now_ts,
                            now_ts,
                            exact_handoff_name,
                        ),
                    )
                else:
                    db.execute(
                        """INSERT INTO handoffs(conversation, question, reason, source, request, created, updated)
                           VALUES (?, ?, ?, ?, '', ?, ?)
                           ON CONFLICT(conversation) DO UPDATE SET
                               question = excluded.question,
                               reason = excluded.reason,
                               source = excluded.source,
                               updated = excluded.updated""",
                        (
                            key,
                            llm_client.redact_pii(question_summary)[:240],
                            llm_client.redact_pii(reason)[:240],
                            str(job_title or "待确认岗位"),
                            now_ts,
                            now_ts,
                        ),
                    )
                db.execute("INSERT OR REPLACE INTO handoff_owners VALUES (?, ?)", (key, record_owner))
        except Exception:
            pass

    # ------------------------------------------------------------------ Core Dialog Execution

    def _chat_archive_scope(self) -> str:
        get_scope = getattr(self.platform_client, "chat_archive_scope", None)
        return get_scope() if get_scope else ""

    def _candidate_name_scope(self) -> str:
        get_scope = getattr(self.platform_client, "candidate_name_scope", None)
        return get_scope() if get_scope else ""

    def _platform_reply_session(self) -> tuple[str, int]:
        get_stamp = getattr(self.platform_client, "reply_session_stamp", None)
        return get_stamp() if get_stamp else (self._candidate_name_scope(), 0)

    def _read_name_account(self) -> str:
        with contextlib.suppress(Exception):
            return str(self.boss.read_bound_native_account_id() or "")
        return ""

    def _business_record_owner(self, owner, dialog) -> str:
        if not (owner and owner == self._candidate_name_scope()):
            return ""
        if dialog is not None and (
            not dialog.get("ok", True)
            or dialog.get("identity_ambiguous")
            or dialog.get("native_identity_conflict")
        ):
            return ""
        return chat_archive_keys(owner, "", "")[0]

    def _dialog_display_name(self, owner, dialog):
        account_key = self._business_record_owner(owner, dialog)
        if not account_key:
            return ""
        linkage = sent_reply_chat_linkage(dialog, owner)
        raw = " ".join(llm_client.redact_pii(str(linkage["candidate_name"] or "")).split()).strip()
        if raw and raw not in ("候选人", "当前候选人", "未知候选人"):
            return raw
        store = getattr(self.platform_client, "candidate_names", None)
        if store and linkage["conversation_key"]:
            name = store.lookup(owner, f"chat:{linkage['conversation_key']}", account_key=account_key,
                                source_name=linkage["candidate_name"] or "",
                                account=str((dialog or {}).get("native_account_id") or ""),
                                geek_id=str((dialog or {}).get("native_geek_id") or ""))
            return name if name and self._business_record_owner(owner, dialog) == account_key else ""
        return ""

    def _observe_chat_name(self, owner, dialog, *, record=""):
        store = getattr(self.platform_client, "candidate_names", None)
        account_key = self._business_record_owner(owner, dialog)
        if not store or not account_key:
            return ""
        account = str(dialog.get("native_account_id") or "")
        geek_id = str(dialog.get("native_geek_id") or "")
        linkage = sent_reply_chat_linkage(dialog, owner)
        raw_name = " ".join(llm_client.redact_pii(str(linkage["candidate_name"] or "")).split()).strip()
        name = "" if raw_name in ("候选人", "当前候选人", "未知候选人") else raw_name
        conversation_key = linkage["conversation_key"]
        for key in (record, f"chat:{conversation_key}" if conversation_key else ""):
            if not key:
                continue
            store.observe(
                owner,
                key,
                name,
                account=account,
                geek_id=geek_id,
                account_key="" if account else account_key,
            )
        return conversation_key or ""

    def _capture_chat_archive(
        self,
        scope,
        dialog,
        *,
        cancel_check_fn=None,
        automatic_ids=(),
        auto_text_matcher=None,
    ) -> int:
        if not scope or not can_archive_chat_dialog(dialog):
            return 0
        try:
            if (cancel_check_fn is not None and cancel_check_fn()) or self._safety_check() is not None:
                return 0
            cap_fn = self.platform_client.capture_chat_archive
            try:
                return int(
                    cap_fn(
                        scope,
                        dialog,
                        automatic_ids=automatic_ids,
                        auto_text_matcher=auto_text_matcher,
                    )
                    or 0
                )
            except TypeError:
                return int(cap_fn(scope, dialog, automatic_ids=automatic_ids) or 0)
        except Exception:
            self._log("warning", "chat_archive_capture_failed")
            return 0

    def _read_dialog_full_history(
        self,
        *,
        known_job_titles: Any = (),
        cancel_check_fn: Callable[[], str | None] | None = None,
        safety_check_fn: Callable[[], dict[str, Any] | None] | None = None,
    ) -> dict[str, Any]:
        """Read full dialog history (scrolling upward when supported), falling back safely to current viewport."""
        read_full = getattr(self.boss, "read_full_chat_dialog", None)
        if callable(read_full):
            return read_full(
                known_job_titles=known_job_titles,
                cancel_check_fn=cancel_check_fn,
                safety_check_fn=safety_check_fn,
            )
        return self.boss.read_current_chat_dialog(known_job_titles=known_job_titles)

    @staticmethod
    def _build_full_ingest_messages(
        dialog: dict[str, Any],
        *,
        conv_id: str,
        automatic_ids: tuple[str, ...] = (),
        sent_reply_texts: tuple[str, ...] = (),
        auto_ledger_matcher: Callable[[str, str], str | None] | None = None,
    ) -> list[dict[str, Any]]:
        """Build complete, deterministic, multi-type message records for ``POST /api/v1/chats/ingest``."""
        raw_items = list(
            dialog.get("all_messages")
            or dialog.get("archive_messages")
            or dialog.get("messages")
            or []
        )
        observed_iso = str(dialog.get("observed_at") or "").strip() or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        auto_id_set = {str(x) for x in (automatic_ids or ()) if str(x or "").strip()}
        sent_norm_set = {be._normalize_chat_editor_text(t) for t in (sent_reply_texts or ()) if str(t or "").strip()}
        sent_loose_set = {normalize_ledger_loose(t) for t in (sent_reply_texts or ()) if normalize_ledger_loose(t)}
        occ_counts: dict[tuple[str, str, str, str], int] = {}
        payload: list[dict[str, Any]] = []

        for item in raw_items:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "candidate").strip().lower()
            if role not in ("candidate", "recruiter", "system"):
                role = "candidate"
            kind = str(item.get("kind") or "text").strip().lower()
            card_type = str(item.get("card_type") or "").strip().lower()
            raw_text = str(item.get("text") or "").strip()
            card_text = str(item.get("card_text") or "").strip()
            if kind == "text":
                content = raw_text
            elif kind == "attachment":
                label = "简历卡片" if card_type == "resume" else "附件卡片"
                content = f"[{label}] {card_text or raw_text}".strip()
            elif kind == "contact_exchange":
                label_map = {
                    "wechat_exchange": "交换微信",
                    "phone_exchange": "交换电话",
                    "resume_exchange": "交换简历",
                }
                label = label_map.get(card_type, "交换联系方式")
                content = f"[{label}] {card_text or raw_text}".strip()
            else:
                content = f"[系统消息] {card_text or raw_text}".strip() if (card_text or raw_text) else ""
            if not content:
                continue

            native_id = str(item.get("native_id") or "").strip()
            sent_at = str(item.get("sent_at") or "").strip() or None
            sent_at_text = str(item.get("sent_at_text") or "").strip() or None
            msg_observed = str(item.get("observed_at") or "").strip() or observed_iso
            norm_content = be._normalize_chat_editor_text(content)
            loose_content = normalize_ledger_loose(content)
            time_anchor = sent_at or sent_at_text or ""

            if native_id:
                seed = f"{conv_id}|native|{native_id}"
            else:
                occ_key = (role, kind, norm_content, time_anchor)
                occ_idx = occ_counts.get(occ_key, 0)
                occ_counts[occ_key] = occ_idx + 1
                seed = f"{conv_id}|seq:{occ_idx}|{role}|{kind}|{norm_content}|{time_anchor}"
            client_msg_id = "boss-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]

            matched_auto_source: str | None = None
            if role == "recruiter":
                if native_id and native_id in auto_id_set:
                    matched_auto_source = "auto_rag"
                elif kind == "text" and (norm_content in sent_norm_set or (loose_content and loose_content in sent_loose_set)):
                    matched_auto_source = "auto_rag"
                elif kind == "text" and callable(auto_ledger_matcher):
                    matched_auto_source = auto_ledger_matcher(content, native_id)
            elif native_id and native_id in auto_id_set:
                matched_auto_source = "auto_rag"

            if role == "candidate":
                sent_status = "received"
                # Strictly never tag candidate messages as manual_takeover
                source = "manual"
            elif matched_auto_source:
                sent_status = "sent"
                source = "fallback" if matched_auto_source == "fallback" else "auto_rag"
            else:
                sent_status = "sent"
                source = "manual"

            entry: dict[str, Any] = {
                "client_message_id": client_msg_id,
                "direction": role,
                "kind": kind,
                "message_type": card_type or kind,
                "source": source,
                "sent_status": sent_status,
                "content": content,
                "message_time": sent_at or msg_observed,
            }
            if sent_at_text:
                entry["sent_at_text"] = sent_at_text
            if native_id:
                entry["native_message_id"] = native_id
            payload.append(entry)
        return payload

    def _manual_key(self, dialog: dict[str, Any]) -> tuple[str, str, str] | None:
        cid = str(dialog.get("native_conversation_id") or dialog.get("conversation_id") or "").strip()
        if not cid or cid == "conv-unknown" or dialog.get("native_identity_conflict"):
            return None
        return (self._candidate_name_scope(), str(dialog.get("native_account_id") or ""), cid)

    def _observe_manual_turn(self, dialog: dict[str, Any], matcher: Callable[[str, str], str | None]) -> None:
        key = self._manual_key(dialog)
        if not key:
            return
        messages = dialog.get("all_messages") or dialog.get("archive_messages") or dialog.get("messages") or []
        texts = [m for m in messages if isinstance(m, dict) and m.get("role") in ("candidate", "recruiter")
                 and (m.get("kind") or "text") == "text" and str(m.get("text") or "").strip()
                 and not is_exchange_card_or_request_text(str(m["text"]))]
        if not texts:
            return
        now = self._monotonic()
        outgoing = [m for m in texts if m["role"] == "recruiter"]
        latest = outgoing[-1] if outgoing else {}
        native = str(latest.get("native_id") or "")
        body = str(latest.get("text") or "")
        # A partial UIA refresh may expose a previous bubble at the tail again.
        # Keep recent outbound identities, including those before the latest.
        previous = self._manual_turns.get(key)
        seen = previous[0] if previous else []
        occurrences = {}
        recent = []
        for msg in outgoing[-64:]:
            text = str(msg["text"])
            occurrences[text] = occurrences.get(text, 0) + 1
            marker = msg.get("native_id") or msg.get("id") or (text, occurrences[text])
            recent.append(hashlib.sha256(str(marker).encode()).digest()[:16])
        new_outgoing = bool(recent and recent[-1] not in seen)
        self._manual_turns[key] = (list(dict.fromkeys(seen + recent))[-128:], now)
        if new_outgoing and not matcher(body, native):
            # First observation needs a real BOSS time. Old history loaded for
            # the first time must not look like a newly typed message.
            age = None
            if latest.get("sent_at"):
                with contextlib.suppress(ValueError, TypeError, OverflowError):
                    sent = datetime.fromisoformat(str(latest["sent_at"]))
                    if sent.tzinfo is None:
                        sent = sent.replace(tzinfo=CN_TZ)
                    age = max(0., (self._clock() - sent).total_seconds())
            if previous and now - previous[1] <= MANUAL_COOLDOWN_SECONDS and (
                age is None or age < MANUAL_COOLDOWN_SECONDS or latest.get("sent_time_state") == "source_separator"
            ):
                # A newly observed bubble can share a much older time separator.
                age = 0.
            if age is not None and age < MANUAL_COOLDOWN_SECONDS:
                remaining = MANUAL_COOLDOWN_SECONDS - age
                self._manual_until[key] = max(self._manual_until.get(key, 0), now + remaining)
                self._log("info", f"检测到人工发送，当前会话暂停自动回复 {int(remaining)} 秒")
        if texts[-1]["role"] == "recruiter":
            self._manual_pending.discard(key)
        elif self.manual_cooling(dialog):
            self._manual_pending.add(key)

    def manual_cooling(self, dialog: dict[str, Any]) -> bool:
        key = self._manual_key(dialog)
        return bool(key and self._manual_until.get(key, 0) > self._monotonic())

    def sync_opened_dialog_history(
        self,
        dialog: dict[str, Any],
        *,
        mapping_info: dict[str, Any] | None = None,
        archive_scope: str = "",
        name_owner: str = "",
        cancel_check_fn: Callable[[], str | None] | None = None,
        automatic_ids: tuple[str, ...] = (),
        sent_reply_texts: tuple[str, ...] = (),
        trigger: str = "dialog_open",
        force_ingest: bool = False,
    ) -> dict[str, Any]:
        """Unconditionally sync the full scraped chat history to cloud whenever a valid dialog is opened.

        Preserves exact unmasked BOSS candidate names, handles D06 encrypted archive when enabled,
        and guarantees full-history upload via ``POST /api/v1/chats/ingest`` (with deterministic
        ``client_message_id`` for server idempotency + DPAPI local retry queue on failure).
        """
        if not isinstance(dialog, dict) or not dialog.get("ok") or dialog.get("native_identity_conflict"):
            return {"ok": False, "uploaded": False, "reason": "invalid_or_conflicting_dialog"}

        conv_id = (
            str(dialog.get("native_conversation_id") or "").strip()
            or str(dialog.get("selected_row_id") or "").strip()
            or str(dialog.get("conversation_id") or "").strip()
        )
        eff_name_owner = name_owner or self._candidate_name_scope()
        obs_owner = self._business_record_owner(eff_name_owner, dialog)
        obs_linkage = sent_reply_chat_linkage(dialog, eff_name_owner or archive_scope)
        obs_details: dict[str, Any] = {
            "wechat_exchanged": False,
            "phone_exchanged": False,
            "resume_exchanged": False,
            "exchanged_wechat": None,
            "exchanged_phone": None,
            "exchanged_resume": None,
        }
        with contextlib.suppress(Exception):
            obs_details = extract_dialog_exchange_details(dialog)
            self._observe_semantic_exchange(eff_name_owner, obs_linkage, dialog)
            # Use only evidence on the live conversation, never the historical contact cache.
            if eff_name_owner and (obs_details.get("exchanged_phone") or obs_details.get("exchanged_wechat")):
                with contextlib.suppress(Exception):
                    self.platform_client.notify_xiaoba(dialog, obs_details, candidate_owner=eff_name_owner)
            if any(
                bool(obs_details.get(k))
                for k in (
                    "wechat_exchanged",
                    "phone_exchanged",
                    "resume_exchanged",
                    "exchanged_wechat",
                    "exchanged_phone",
                    "exchanged_resume",
                )
            ):
                self._update_conversation_exchange_flags(
                    keys=[
                        str(obs_linkage.get("conversation_key") or ""),
                        str(obs_linkage.get("candidate_uid") or ""),
                        str(dialog.get("native_conversation_id") or ""),
                        str(dialog.get("conversation_id") or ""),
                    ],
                    flags=obs_details,
                    record_owner=obs_owner,
                    candidate_uid=str(obs_linkage.get("candidate_uid") or ""),
                    candidate_name=str(obs_linkage.get("candidate_name") or ""),
                    job_title=str(dialog.get("source_job_title") or dialog.get("job_title") or ""),
                )
            # Merge previously stored real values for this conversation so subsequent syncs retain them
            stored_map = self.load_conversation_exchange_map(record_owner=obs_owner)
            obs_details = record_linking.resolve_reply_exchange_details(
                {
                    **obs_details,
                    "conversation_key": obs_linkage.get("conversation_key"),
                    "candidate_uid": obs_linkage.get("candidate_uid"),
                    "native_conversation_id": dialog.get("native_conversation_id"),
                    "conversation_id": dialog.get("conversation_id"),
                },
                exchange_status_map=stored_map,
            )

        ledger_matcher = self.lookup_auto_sent_matcher(
            dialog=dialog,
            conv_id=conv_id,
            record_owner=obs_owner,
            name_owner=eff_name_owner,
            extra_texts=sent_reply_texts,
            automatic_ids=automatic_ids,
        )

        self._observe_manual_turn(dialog, ledger_matcher)
        d06_captured = 0
        d06_eligible = bool(archive_scope and can_archive_chat_dialog(dialog))
        if d06_eligible:
            d06_captured = self._capture_chat_archive(
                archive_scope,
                {**dialog, "_exchange_flags": obs_details},
                cancel_check_fn=cancel_check_fn,
                automatic_ids=automatic_ids,
                auto_text_matcher=lambda txt, mid="": bool(ledger_matcher(txt, mid)),
            )

        raw_all = list(dialog.get("all_messages") or dialog.get("archive_messages") or dialog.get("messages") or [])
        d06_covers_all = bool(
            d06_eligible
            and raw_all
            and all(bool(str(m.get("native_id") or "").strip()) for m in raw_all if isinstance(m, dict))
        )

        payload_msgs = self._build_full_ingest_messages(
            dialog,
            conv_id=conv_id or "conv-unknown",
            automatic_ids=automatic_ids,
            sent_reply_texts=sent_reply_texts,
            auto_ledger_matcher=ledger_matcher,
        )
        if payload_msgs:
            local_exact_name = " ".join(
                str(
                    dialog.get("source_candidate_name")
                    or dialog.get("candidate_name")
                    or ""
                ).split()
            ).strip()
            local_job_title = " ".join(
                str(dialog.get("source_job_title") or dialog.get("job_title") or "").split()
            ).strip()
            self.record_conversation_messages(
                messages=payload_msgs,
                conv_id=conv_id,
                conversation_key=str(obs_linkage.get("conversation_key") or ""),
                candidate_uid=str(obs_linkage.get("candidate_uid") or dialog.get("native_candidate_id") or ""),
                candidate_name=local_exact_name,
                job_title=local_job_title,
                record_owner=obs_owner,
            )

        ingest_called = False
        ingest_queued = False
        ingest_count = 0
        ingest_error = ""
        pc = self.platform_client
        can_call_ingest = (
            pc is not None
            and callable(getattr(pc, "ingest_chat", None))
            and not bool(getattr(pc, "offline_mode", False))
            and not bool(getattr(pc, "is_guest", False))
            and (not hasattr(pc, "is_authenticated") or bool(getattr(pc, "is_authenticated", False)))
        )

        if can_call_ingest and (force_ingest or not d06_covers_all):
            if payload_msgs:
                exact_name = " ".join(
                    str(
                        dialog.get("source_candidate_name")
                        or dialog.get("candidate_name")
                        or ""
                    ).split()
                ).strip() or "候选人"
                job_title = " ".join(
                    str(dialog.get("source_job_title") or dialog.get("job_title") or "").split()
                ).strip()
                m_info = mapping_info if isinstance(mapping_info, dict) else {}
                if not m_info and job_title:
                    with contextlib.suppress(Exception):
                        m_info = self._resolve_job_mapping(job_title, allow_active_fallback=False)
                company_id = m_info.get("company_id") if m_info.get("mapped") else None
                job_id = m_info.get("job_id") if m_info.get("mapped") else None
                candidate_uid = (
                    str(dialog.get("native_candidate_id") or "").strip()
                    or str(dialog.get("native_geek_id") or "").strip()
                    or conv_id
                    or None
                )
                ingest_exchange_kwargs: dict[str, Any] = {}
                if dialog.get("_followup_day"):
                    ingest_exchange_kwargs["followup_day"] = dialog["_followup_day"]
                if any(
                    bool(obs_details.get(k))
                    for k in ("wechat_exchanged", "phone_exchanged", "resume_exchanged")
                ):
                    ingest_exchange_kwargs["wechat_exchanged"] = bool(obs_details.get("wechat_exchanged"))
                    ingest_exchange_kwargs["phone_exchanged"] = bool(obs_details.get("phone_exchanged"))
                    ingest_exchange_kwargs["resume_exchanged"] = bool(obs_details.get("resume_exchanged"))
                for s_key in ("exchanged_wechat", "exchanged_phone", "exchanged_resume"):
                    if obs_details.get(s_key):
                        ingest_exchange_kwargs[s_key] = obs_details[s_key]
                try:
                    if trigger in ("unread_open", "recovery", "selected_poll", "selected_idle") and isinstance(pc, platform_mod.PlatformClient):
                        # The existing owner-scoped upload queue handles transient failures.
                        ingest_exchange_kwargs["timeout_seconds"] = 3.0
                    upload_start = self._monotonic()
                    resp = pc.ingest_chat(
                        exact_name,
                        payload_msgs,
                        candidate_uid=candidate_uid,
                        company_id=company_id,
                        job_id=job_id,
                        job_title=job_title,
                        enqueue_on_failure=True,
                        candidate_owner=eff_name_owner,
                        **ingest_exchange_kwargs,
                    )
                    ingest_called = True
                    ingest_count = len(payload_msgs)
                    ingest_queued = bool(isinstance(resp, dict) and resp.get("queued"))
                    elapsed = int((self._monotonic() - upload_start) * 1000)
                    if ingest_queued or elapsed >= 1500:
                        self._log("info", f"chat_history_upload elapsed_ms={elapsed} queued={ingest_queued}")
                except Exception as exc:
                    diag = platform_mod.format_platform_error_diag(exc)
                    ingest_error = diag
                    self._log("warning", f"全量聊天记录上传异常（trigger={trigger}）：{diag}")

        # Task 5: Whenever WeChat / Phone / Resume has been exchanged, check cloud & backfill electronic resume if missing.
        if any(
            bool(obs_details.get(k))
            for k in ("wechat_exchanged", "phone_exchanged", "resume_exchanged")
        ):
            with contextlib.suppress(Exception):
                self.maybe_backfill_electronic_resume_on_exchange(
                    dialog=dialog,
                    mapping_info=mapping_info,
                    name_owner=eff_name_owner,
                    exchange_details=obs_details,
                    cancel_check_fn=cancel_check_fn,
                    trigger=trigger,
                )

        if d06_captured > 0 or ingest_called:
            with self._state_lock:
                self._stats["history_synced"] = int(self._stats.get("history_synced", 0)) + 1

        return {
            "ok": not bool(ingest_error),
            "uploaded": bool(d06_captured > 0 or ingest_called),
            "d06_captured": d06_captured,
            "ingest_called": ingest_called,
            "ingest_count": ingest_count,
            "ingest_queued": ingest_queued,
            "trigger": trigger,
            "error": ingest_error,
        }

    @staticmethod
    def _stitch_vertical_bgra_frames(
        frames: list[tuple[bytes, int, int, list[dict[str, Any]], float]],
    ) -> tuple[tuple[bytes, int, int] | None, list[dict[str, Any]]]:
        """Vertically stitch multi-page scrolled BGRA resume frames and offset OCR bounding boxes."""
        if not frames:
            return None, []
        first_bgra, base_w, first_h, first_boxes, first_pct = frames[0]
        if len(frames) == 1 or base_w <= 0 or first_h <= 0:
            return (bytes(first_bgra), base_w, first_h), [dict(b) for b in first_boxes if isinstance(b, dict)]

        stride = base_w * 4
        stitched = bytearray(first_bgra[: first_h * stride])
        stitched_h = first_h
        stitched_boxes: list[dict[str, Any]] = [dict(b) for b in first_boxes if isinstance(b, dict)]
        prev_bgra = first_bgra
        prev_h = first_h
        prev_pct = first_pct

        for cur_bgra, cur_w, cur_h, cur_boxes, cur_pct in frames[1:]:
            if cur_w != base_w or cur_h <= 0 or len(cur_bgra) < cur_h * stride:
                continue
            # Estimate pixel overlap via horizontal middle row-strip matching, with scroll-% fallback
            overlap_rows = 0
            strip_rows = min(12, prev_h // 6, cur_h // 6)
            if strip_rows >= 4:
                x_off = (base_w // 6) * 4
                x_len = max(16, (base_w * 2 // 3) * 4)
                tail_y = prev_h - strip_rows - min(16, prev_h // 10)
                if tail_y >= 0:
                    ref_row = prev_bgra[tail_y * stride + x_off : tail_y * stride + x_off + x_len]
                    max_search_y = min(cur_h - strip_rows, int(cur_h * 0.88))
                    for cand_y in range(0, max(1, max_search_y), 2):
                        if cur_bgra[cand_y * stride + x_off : cand_y * stride + x_off + x_len] == ref_row:
                            mid_off = strip_rows // 2
                            if (
                                cur_bgra[(cand_y + mid_off) * stride + x_off : (cand_y + mid_off) * stride + x_off + x_len]
                                == prev_bgra[(tail_y + mid_off) * stride + x_off : (tail_y + mid_off) * stride + x_off + x_len]
                            ):
                                overlap_rows = cand_y + (prev_h - tail_y)
                                break
            if overlap_rows <= 0 or overlap_rows >= cur_h:
                delta_pct = max(5.0, min(100.0, float(cur_pct) - float(prev_pct)))
                est_new_rows = max(24, min(cur_h, int(round(cur_h * (delta_pct / 100.0) * 1.35))))
                overlap_rows = max(0, cur_h - est_new_rows)

            crop_y = max(0, min(cur_h - 1, overlap_rows))
            new_rows = cur_h - crop_y
            if new_rows <= 8 or stitched_h + new_rows > 12000:
                continue
            y_offset = stitched_h - crop_y
            stitched.extend(cur_bgra[crop_y * stride : cur_h * stride])
            stitched_h += new_rows
            for b in cur_boxes or ():
                if not isinstance(b, dict):
                    continue
                raw_box = b.get("box")
                if not isinstance(raw_box, (list, tuple)) or len(raw_box) < 4:
                    continue
                if all(isinstance(v, (int, float)) for v in raw_box[:4]):
                    l_x, t_y, r_x, b_y = float(raw_box[0]), float(raw_box[1]), float(raw_box[2]), float(raw_box[3])
                    if b_y <= crop_y:
                        continue
                    shifted_box: Any = [l_x, max(0.0, t_y + y_offset), r_x, max(0.0, b_y + y_offset)]
                else:
                    pts = []
                    max_py = 0.0
                    for pt in raw_box:
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                            px, py = float(pt[0]), float(pt[1])
                            max_py = max(max_py, py)
                            pts.append([px, max(0.0, py + y_offset)])
                    if not pts or max_py <= crop_y:
                        continue
                    shifted_box = pts
                stitched_boxes.append({**b, "box": shifted_box})
            prev_bgra = cur_bgra
            prev_h = cur_h
            prev_pct = cur_pct

        return (bytes(stitched), base_w, stitched_h), stitched_boxes

    def _load_wordbook_rules_for_job(self, job_id: int | None, job_title: str = "") -> dict[str, Any] | None:
        """Resolve compiled ``hr_job`` wordbook rules for keyword red/green highlighting when available."""
        import hr_job

        candidates: list[Path] = []
        wb_dir = state_paths.cloud_wordbooks_dir()
        if job_id is not None:
            candidates.append(wb_dir / f"job_{int(job_id)}.md")
        if not any(p.is_file() for p in candidates) and job_id is not None and self.platform_client is not None:
            fetch_wb = getattr(self.platform_client, "fetch_effective_wordbook_markdown", None)
            if callable(fetch_wb):
                with contextlib.suppress(Exception):
                    fetched = fetch_wb(job_id=int(job_id), cache_dir=wb_dir)
                    if isinstance(fetched, dict) and fetched.get("cache_path"):
                        candidates.insert(0, Path(str(fetched["cache_path"])))
        for p in candidates:
            if p.is_file():
                try:
                    return hr_job.snapshot(p)
                except Exception:
                    continue
        return None

    def maybe_backfill_electronic_resume_on_exchange(
        self,
        *,
        dialog: dict[str, Any],
        mapping_info: dict[str, Any] | None = None,
        name_owner: str = "",
        exchange_details: dict[str, Any] | None = None,
        cancel_check_fn: Callable[[], str | None] | None = None,
        trigger: str = "exchange",
    ) -> dict[str, Any]:
        """Task 5: Check cloud electronic resume existence upon contact/resume exchange and backfill if missing.

        Never raises and always closes any opened electronic resume overlay/drawer in ``finally``.
        """
        opened_overlay: Any = None
        open_attempted = False
        dedup_key = ""
        alias = "候选人"
        try:
            if not isinstance(dialog, dict) or not dialog.get("ok") or dialog.get("native_identity_conflict"):
                return {"ok": False, "skipped": True, "reason": "invalid_dialog"}
            if cancel_check_fn is not None and cancel_check_fn():
                return {"ok": False, "skipped": True, "reason": "cancelled"}

            details = (
                exchange_details
                if isinstance(exchange_details, dict)
                else extract_dialog_exchange_details(dialog)
            )
            if not any(
                bool(details.get(k))
                for k in ("wechat_exchanged", "phone_exchanged", "resume_exchanged")
            ):
                return {"ok": False, "skipped": True, "reason": "no_exchange_detected"}

            eff_name_owner = name_owner or self._candidate_name_scope()
            rec_owner = self._business_record_owner(eff_name_owner, dialog)
            linkage = sent_reply_chat_linkage(dialog, eff_name_owner)
            conv_id = (
                str(dialog.get("native_conversation_id") or "").strip()
                or str(dialog.get("selected_row_id") or "").strip()
                or str(dialog.get("conversation_id") or "").strip()
            )
            exact_name = " ".join(
                str(
                    linkage.get("candidate_name")
                    or dialog.get("source_candidate_name")
                    or dialog.get("candidate_name")
                    or ""
                ).split()
            ).strip()
            alias = mask_candidate_alias(exact_name or "候选人")
            job_title = " ".join(
                str(dialog.get("source_job_title") or dialog.get("job_title") or "").split()
            ).strip()
            m_info = mapping_info if isinstance(mapping_info, dict) else {}
            if not m_info and job_title:
                with contextlib.suppress(Exception):
                    m_info = self._resolve_job_mapping(job_title, allow_active_fallback=False)
            company_id = m_info.get("company_id") if m_info.get("mapped") else None
            job_id = m_info.get("job_id") if m_info.get("mapped") else None
            candidate_uid = (
                str(dialog.get("native_candidate_id") or "").strip()
                or str(dialog.get("native_geek_id") or "").strip()
                or str(linkage.get("candidate_uid") or "").strip()
                or conv_id
            )
            dedup_key = str(
                candidate_uid
                or linkage.get("conversation_key")
                or conv_id
                or f"{exact_name}|{job_id or job_title}"
            ).strip()
            if not dedup_key:
                return {"ok": False, "skipped": True, "reason": "missing_dedup_key"}

            # 1) Check local SQLite dedup cache first
            try:
                with contextlib.closing(self._open_reply_ledger_db()) as db:
                    cached = db.execute(
                        """
                        SELECT status, resume_image_url FROM resume_backfill_cache
                        WHERE record_owner = ? AND (dedup_key = ? OR (? <> '' AND candidate_uid = ?))
                        LIMIT 1
                        """,
                        (str(rec_owner or ""), dedup_key, str(candidate_uid or ""), str(candidate_uid or "")),
                    ).fetchone()
                if cached is not None and str(cached["status"] or "") in ("already_in_cloud", "backfilled"):
                    return {"ok": True, "skipped": True, "reason": "local_cache_hit", "cache_status": cached["status"]}
            except Exception:
                pass

            now_mono = self._monotonic()
            with self._state_lock:
                fail_until = float(self._resume_backfill_fail_cooldowns.get(dedup_key, 0.0))
            if now_mono < fail_until:
                return {"ok": False, "skipped": True, "reason": "failure_cooldown"}

            pc = self.platform_client
            can_use_platform = (
                pc is not None
                and not bool(getattr(pc, "offline_mode", False))
                and not bool(getattr(pc, "is_guest", False))
                and (not hasattr(pc, "is_authenticated") or bool(getattr(pc, "is_authenticated", False)))
            )
            if not can_use_platform:
                return {"ok": False, "skipped": True, "reason": "platform_unavailable"}

            # 2) Query cloud GET /api/v1/desktop/candidate-resume-status (with graceful 404 degradation)
            status_fn = getattr(pc, "get_candidate_resume_status", None)
            status_resp: dict[str, Any] = {
                "ok": False,
                "degraded": True,
                "has_electronic_resume": False,
                "reason": "method_missing",
            }
            if callable(status_fn):
                try:
                    status_resp = dict(
                        status_fn(
                            candidate_uid=candidate_uid,
                            candidate_name=exact_name,
                            job_id=job_id,
                            boss_job_title=job_title,
                            candidate_owner=eff_name_owner,
                        )
                        or {}
                    )
                except Exception as exc:
                    status_resp = {
                        "ok": False,
                        "degraded": True,
                        "has_electronic_resume": False,
                        "reason": f"degraded_exc:{type(exc).__name__}",
                    }

            now_iso = self._clock().astimezone(CN_TZ).replace(microsecond=0).isoformat()
            if bool(status_resp.get("has_electronic_resume")):
                with contextlib.suppress(Exception):
                    with contextlib.closing(self._open_reply_ledger_db()) as db, db:
                        db.execute(
                            """
                            INSERT OR REPLACE INTO resume_backfill_cache (
                                record_owner, dedup_key, candidate_uid, candidate_name,
                                job_id, job_title, status, resume_image_url, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 'already_in_cloud', NULL, ?)
                            """,
                            (
                                str(rec_owner or ""),
                                dedup_key,
                                str(status_resp.get("candidate_uid") or candidate_uid or ""),
                                exact_name,
                                int(job_id) if job_id is not None else None,
                                job_title,
                                now_iso,
                            ),
                        )
                self._log("info", f"候选人电子简历已存在云端库中，跳过重复补录：{alias}（{job_title}）")
                return {"ok": True, "skipped": True, "reason": "already_has_electronic_resume"}

            open_fn = getattr(self.boss, "open_chat_online_resume", None)
            capture_fn = getattr(self.boss, "capture_region_frame", None)
            if not callable(open_fn) or not callable(capture_fn):
                return {"ok": False, "skipped": True, "reason": "adapter_open_resume_unsupported"}

            if self._safety_check(allow_recent_scan=True) is not None:
                return {"ok": False, "skipped": True, "reason": "anomaly_active"}

            if status_resp.get("degraded"):
                self._log(
                    "info",
                    f"检测到已交换信息（{alias}），云端简历状态查询降级（{status_resp.get('reason')}），开始本机去重补录电子简历",
                )
            else:
                self._log("info", f"检测到已交换信息且云端尚无电子简历，开始自动打开并补录：{alias}（{job_title}）")

            # 3) Open online/electronic resume in current BOSS chat dialog -> scroll capture stitch + RapidOCR + highlights + upload
            open_attempted = True
            opened = dict(open_fn(expected_candidate_name=exact_name) or {})
            opened_overlay = opened.get("overlay")
            if not opened.get("ok") or opened_overlay is None:
                with self._state_lock:
                    self._resume_backfill_fail_cooldowns[dedup_key] = now_mono + self._resume_backfill_fail_cooldown_s
                fail_reason = str(opened.get("reason") or "online_resume_open_failed")
                self._log("warning", f"自动补录电子简历未能打开在线简历入口（{alias}）：{fail_reason}")
                return {"ok": False, "backfilled": False, "reason": fail_reason}

            import hr_job
            import resume_acquisition
            from resume_image import encode_review_image
            import resume_ocr
            import resume_parser

            ocr_runner = self._ocr_fn or resume_ocr.run_dual_ocr_on_bgra
            scroll_fn = getattr(self.boss, "resume_scroll_pattern", None)
            scroll = scroll_fn(opened_overlay) if callable(scroll_fn) else None
            scroll_pos: float | None = None
            if scroll is not None:
                with contextlib.suppress(Exception):
                    scroll.SetScrollPercent(-1, 0)
                    self._sleep(0.15)
                    scroll_pos = float(scroll.CurrentVerticalScrollPercent)

            raw_frames: list[tuple[bytes, int, int, list[dict[str, Any]], float]] = []
            merged_lines: list[str] = []
            for page_idx in range(6):
                if cancel_check_fn is not None and cancel_check_fn():
                    break
                if self._safety_check(allow_recent_scan=True) is not None:
                    break
                refresh_fn = getattr(self.boss, "extract_chat_resume_overlay", None)
                cur_ov = refresh_fn() if callable(refresh_fn) else opened_overlay
                if cur_ov is not None:
                    opened_overlay = cur_ov
                bounds = opened_overlay.capture_bounds() or getattr(opened_overlay, "dialog_bounds", {})
                if not bounds or int(bounds.get("width", 0)) <= 0 or int(bounds.get("height", 0)) <= 0:
                    break
                cap = dict(capture_fn(bounds, flags=be.PW_RENDERFULLCONTENT) or {})
                if not cap.get("ok"):
                    break
                bgra = cap.get("bgra")
                cap_w = int(cap.get("width") or 0)
                cap_h = int(cap.get("height") or 0)
                if not isinstance(bgra, (bytes, bytearray)) or cap_w <= 0 or cap_h <= 0 or len(bgra) < cap_w * cap_h * 4:
                    break
                ocr_res = ocr_runner(bytes(bgra), cap_w, cap_h)
                page_text = (
                    ocr_res
                    if isinstance(ocr_res, str)
                    else (str(ocr_res.get("text") or "") if isinstance(ocr_res, dict) else "")
                )
                page_boxes = (
                    [dict(b) for b in ocr_res.get("boxes", []) if isinstance(b, dict)]
                    if isinstance(ocr_res, dict) and isinstance(ocr_res.get("boxes"), list)
                    else []
                )
                raw_frames.append((bytes(bgra), cap_w, cap_h, page_boxes, float(scroll_pos or 0.0)))
                lines, footer = resume_acquisition.body_lines(page_text)
                if lines:
                    merged_lines = (resume_acquisition.merge_pages(merged_lines, lines) or [*merged_lines, *lines]) if merged_lines else lines
                if footer or scroll is None or (scroll_pos is not None and scroll_pos >= 99.5):
                    break
                try:
                    view_sz = float(getattr(scroll, "CurrentVerticalViewSize", 55.0) or 55.0)
                    step = max(25.0, min(65.0, view_sz * 0.65))
                    cur_pct = float(scroll.CurrentVerticalScrollPercent)
                    target_pct = min(100.0, cur_pct + step)
                    if target_pct <= cur_pct + 0.5:
                        break
                    scroll.SetScrollPercent(-1, target_pct)
                    self._sleep(0.18)
                    next_pct = float(scroll.CurrentVerticalScrollPercent)
                    if next_pct <= cur_pct + 0.5:
                        break
                    scroll_pos = next_pct
                except Exception:
                    break

            stitched_frame, stitched_boxes = self._stitch_vertical_bgra_frames(raw_frames)
            full_ocr_text = "\n".join(merged_lines).strip()
            if not full_ocr_text:
                read_ax = getattr(self.boss, "read_resume_accessibility", None)
                if callable(read_ax):
                    with contextlib.suppress(Exception):
                        samples = read_ax(opened_overlay) or []
                        if samples:
                            full_ocr_text = str(samples[0][1] or "").strip()

            if stitched_frame is None and not full_ocr_text:
                with self._state_lock:
                    self._resume_backfill_fail_cooldowns[dedup_key] = now_mono + self._resume_backfill_fail_cooldown_s
                self._log("warning", f"自动补录电子简历截图与OCR结果为空（{alias}），已跳过本次补录")
                return {"ok": False, "backfilled": False, "reason": "resume_capture_and_ocr_empty"}

            # Compute wordbook keyword red/green highlights if corresponding job wordbook exists; else empty highlights
            score_detail: dict[str, Any] | None = None
            rules = self._load_wordbook_rules_for_job(job_id, job_title)
            header_texts = list(getattr(opened_overlay, "header_texts", None) or [])
            if rules is not None and full_ocr_text:
                with contextlib.suppress(Exception):
                    score_detail = hr_job.assessment(
                        rules,
                        {
                            "keyword_text": full_ocr_text,
                            "read_complete": True,
                            "card": {"readable_text": " ".join(header_texts)},
                        },
                    )
            resume_highlights: dict[str, Any] | None = None
            if stitched_frame is not None:
                _, st_w, st_h = stitched_frame
                if stitched_boxes:
                    resume_highlights = resume_ocr.build_resume_highlights(
                        ocr_boxes=stitched_boxes,
                        image_width=st_w,
                        image_height=st_h,
                        score_detail=score_detail,
                    )
                if resume_highlights is None:
                    resume_highlights = {
                        "version": 1,
                        "image_width": int(st_w),
                        "image_height": int(st_h),
                        "items": [],
                    }

            hit_keywords = [
                str(h.get("word") or "").strip()
                for h in ((score_detail or {}).get("hits") or [])
                if isinstance(h, dict) and str(h.get("word") or "").strip()
            ]
            deduct_keywords = [
                str(h.get("word") or "").strip()
                for h in ((score_detail or {}).get("negative_hits") or [])
                if isinstance(h, dict) and str(h.get("word") or "").strip()
            ]
            rule_score = float((score_detail or {}).get("score") or 0.0)
            captured_dt = self._clock().astimezone(CN_TZ)
            profile = resume_parser.parse_resume_profile(
                candidate_name=exact_name or getattr(opened_overlay, "candidate_name", ""),
                header_texts=header_texts,
                card_texts=(),
                ocr_text=full_ocr_text,
                coworker_result=None,
                hit_keywords=hit_keywords,
                deduct_keywords=deduct_keywords,
                rule_score=rule_score,
                decision="sent",
                decision_reason="聊天交换联系方式自动补录电子简历",
                captured_at=captured_dt,
            )

            # Save local WebP cache
            cached_webp_path = ""
            if stitched_frame is not None:
                with contextlib.suppress(Exception):
                    raw_img, _mime, ext = encode_review_image(*stitched_frame)
                    if raw_img:
                        cache_dir = state_paths.resume_capture_cache_dir()
                        cache_dir.mkdir(parents=True, exist_ok=True)
                        digest = hashlib.sha256(f"backfill\x00{dedup_key}".encode("utf-8")).hexdigest()[:16]
                        out_p = cache_dir / f"resume_backfill_{digest}.{ext}"
                        tmp_p = out_p.with_suffix(f".{ext}.tmp")
                        tmp_p.write_bytes(raw_img)
                        os.replace(tmp_p, out_p)
                        cached_webp_path = str(out_p)

            eff_uid = str(status_resp.get("candidate_uid") or candidate_uid or dedup_key).strip()[:96]
            batch_record: dict[str, Any] = {
                "candidate_uid": eff_uid,
                "candidate_hash": eff_uid,
                "candidate_name": exact_name or profile.get("candidate_name") or "候选人",
                "card_decision": "pass",
                "resume_view_seconds": 1.5,
                "hit_keywords": hit_keywords,
                "deduct_keywords": deduct_keywords,
                "rule_score": profile["rule_score"],
                "ai_review_decision": "",
                "ai_review_reason": f"聊天交换补录电子简历（trigger={trigger}）",
                "coworker_checked": False,
                "greet_status": "sent",
                "greeted_at": captured_dt.isoformat(),
                "client_record_id": "backfill-" + hashlib.sha256(f"{eff_uid}:{job_id or job_title}".encode("utf-8")).hexdigest()[:24],
                "stage_timings": [],
                "resume_profile_json": profile,
                "ocr_text": profile["ocr_text"],
            }
            if isinstance(resume_highlights, dict):
                batch_record["resume_highlights"] = resume_highlights
            if company_id is not None:
                batch_record["company_id"] = company_id
            if job_id is not None:
                batch_record["job_id"] = job_id

            record_id: int | None = None
            batch_fn = getattr(pc, "upload_candidates_batch", None)
            if callable(batch_fn):
                batch_res = dict(batch_fn([batch_record], enqueue_on_failure=True, candidate_owner=eff_name_owner) or {})
                r_ids = batch_res.get("record_ids") or []
                if r_ids and isinstance(r_ids[0], int):
                    record_id = r_ids[0]

            asset_url: str | None = None
            asset_fn = getattr(pc, "upload_resume_asset", None)
            if stitched_frame is not None and callable(asset_fn):
                asset_res = dict(
                    asset_fn(
                        eff_uid,
                        stitched_frame,
                        candidate_record_id=record_id,
                        candidate_owner=eff_name_owner,
                        asset_purpose="talent_archive",
                        retention_days=0,
                        resume_highlights=resume_highlights,
                    )
                    or {}
                )
                asset_url = str(asset_res.get("url") or asset_res.get("asset_url") or "") or None

            with contextlib.suppress(Exception):
                with contextlib.closing(self._open_reply_ledger_db()) as db, db:
                    db.execute(
                        """
                        INSERT OR REPLACE INTO resume_backfill_cache (
                            record_owner, dedup_key, candidate_uid, candidate_name,
                            job_id, job_title, status, resume_image_url, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'backfilled', ?, ?)
                        """,
                        (
                            str(rec_owner or ""),
                            dedup_key,
                            eff_uid,
                            exact_name,
                            int(job_id) if job_id is not None else None,
                            job_title,
                            asset_url or cached_webp_path or None,
                            now_iso,
                        ),
                    )
            self._log(
                "info",
                f"已自动补录并上传候选人电子简历：{alias}（{job_title or '未标注岗位'}，页数={len(raw_frames)}，高亮={len((resume_highlights or {}).get('items') or [])}）",
            )
            return {
                "ok": True,
                "backfilled": True,
                "candidate_uid": eff_uid,
                "pages": len(raw_frames),
                "highlights_count": len((resume_highlights or {}).get("items") or []),
                "resume_image_path": cached_webp_path or None,
                "resume_image_url": asset_url,
            }
        except Exception as exc:
            if dedup_key:
                with self._state_lock:
                    self._resume_backfill_fail_cooldowns[dedup_key] = self._monotonic() + self._resume_backfill_fail_cooldown_s
            err_msg = llm_client.redact_pii(str(exc)).strip().replace("\r", " ").replace("\n", " ")[:240]
            err_summary = f"{type(exc).__name__}: {err_msg}" if err_msg else type(exc).__name__
            self._log("warning", f"自动补录电子简历异常已安全忽略（{alias}）：{err_summary}")
            return {
                "ok": False,
                "backfilled": False,
                "reason": f"exception:{type(exc).__name__}",
                "error_detail": err_summary,
            }
        finally:
            if opened_overlay is not None or open_attempted:
                close_fn = getattr(self.boss, "close_chat_online_resume", None)
                if callable(close_fn):
                    try:
                        with be.resume_close_diagnostics(self.boss, "chat", self._log) as trace:
                            trace.closed = bool(close_fn(opened_overlay))
                    except Exception:
                        # The scoped failure log contains the exception type without resume text.
                        pass

    # ------------------------------------------------------------------ Auto Contact Exchange (WeChat -> Phone -> Resume)

    def _get_exchange_counts(self, conv_key: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        try:
            store = self._open_store()
            counts.update({str(k): int(v) for k, v in (store.exchange_counts(conv_key) or {}).items()})
        except Exception:
            pass
        with self._state_lock:
            cached = self._exchange_counts_cache.get(conv_key) or {}
            for k, v in cached.items():
                counts[k] = max(int(counts.get(k, 0)), int(v))
        return counts

    def _record_exchange_attempt(self, conv_key: str, kind: str) -> int:
        new_count = 1
        try:
            store = self._open_store()
            new_count = int(store.record_exchange(conv_key, kind))
        except Exception:
            pass
        with self._state_lock:
            entry = self._exchange_counts_cache.setdefault(conv_key, {})
            entry[kind] = max(int(entry.get(kind, 0)) + 1, new_count)
            new_count = entry[kind]
        return new_count

    @staticmethod
    def _candidate_already_provided_kinds(dialog: dict[str, Any]) -> set[str]:
        provided: set[str] = set()
        flags = detect_dialog_exchange_flags(dialog)
        if flags.get("wechat_exchanged"):
            provided.add("wechat")
        if flags.get("phone_exchanged"):
            provided.add("phone")
        if flags.get("resume_exchanged"):
            provided.add("resume")
        return provided

    def maybe_request_contact_exchange(
        self,
        *,
        dialog: dict[str, Any],
        conv_id: str,
        reply_text: str,
        gen_result: dict[str, Any] | None,
        candidate_name: str,
        job_title: str,
        native_identity: dict[str, str],
        safety_check_fn: Callable[[], dict[str, Any] | None] | None = None,
        cancel_check_fn: Callable[[], str | None] | None = None,
        force_trigger_reason: str = "",
    ) -> dict[str, Any]:
        """Execute WeChat -> Phone -> Resume exchange ladder after fallback, unknown, or WeChat-guidance reply."""
        from cloud import declined_contact
        if declined_contact([m for bucket in ("all_messages", "archive_messages", "messages")
                             for m in (dialog.get(bucket) or []) if isinstance(m, dict)]):
            return {"triggered": False, "ok": False, "state": "not_triggered", "reason": "contact_declined"}
        if force_trigger_reason:
            triggered, trigger_reason = True, force_trigger_reason
        else:
            triggered, trigger_reason = evaluate_exchange_trigger(reply_text, gen_result)
        if not triggered:
            return {"triggered": False, "ok": False, "state": "not_triggered", "reason": ""}

        conv_key = str(dialog.get("native_conversation_id") or conv_id or "").strip()
        alias = mask_candidate_alias(candidate_name)
        counts = self._get_exchange_counts(conv_key) if conv_key else {}
        provided = self._candidate_already_provided_kinds(dialog)

        ladder = [k for k in EXCHANGE_STEP_ORDER if not counts.get(k) and k not in provided]
        if not ladder:
            self._log(
                "info",
                f"跳过自动申请交换联系方式（{alias}，原因={trigger_reason}）：微信/手机号/简历均已申请或候选人已提供",
            )
            return {
                "triggered": True,
                "ok": False,
                "state": "exhausted",
                "trigger_reason": trigger_reason,
                "reason": "all_exchange_steps_completed",
                "counts": counts,
            }

        request_fn = getattr(self.boss, "request_chat_exchange", None)
        if not callable(request_fn):
            self._log(
                "warning",
                f"触发自动申请{_EXCHANGE_KIND_ZH.get(ladder[0], ladder[0])}（{alias}，原因={trigger_reason}），但当前适配器不支持交换点击",
            )
            return {
                "triggered": True,
                "ok": False,
                "state": "unsupported",
                "kind": ladder[0],
                "trigger_reason": trigger_reason,
                "reason": "adapter_missing_exchange_method",
            }

        with self._state_lock:
            self._stats["exchange_triggered"] = int(self._stats.get("exchange_triggered", 0)) + 1

        attempts: list[dict[str, Any]] = []
        pane_conv_id = str(dialog.get("conversation_id") or conv_id or "").strip()
        for kind in ladder:
            kind_zh = _EXCHANGE_KIND_ZH.get(kind, kind)
            try:
                res = dict(
                    request_fn(
                        kind,
                        expected_candidate_name=candidate_name,
                        expected_job_title=job_title,
                        expected_conversation_id=pane_conv_id,
                        **native_identity,
                        safety_check_fn=safety_check_fn,
                        cancel_check_fn=cancel_check_fn,
                    )
                    or {}
                )
            except Exception as exc:
                res = {
                    "ok": False,
                    "state": "error",
                    "kind": kind,
                    "reason": f"exchange_exception:{type(exc).__name__}",
                    "error": str(exc),
                }
            attempts.append(res)
            state = str(res.get("state") or "")
            reason = str(res.get("reason") or "")

            if state == "frozen" or reason.startswith("anomaly:"):
                self._log("warning", f"自动申请{kind_zh}期间触发异常冻结（{alias}）：{reason}")
                return {
                    **res,
                    "triggered": True,
                    "trigger_reason": trigger_reason,
                    "attempts": attempts,
                }
            if state == "cancelled" or reason.startswith("cancelled:"):
                self._log("info", f"自动申请{kind_zh}已取消（{alias}）：{reason}")
                return {
                    **res,
                    "triggered": True,
                    "trigger_reason": trigger_reason,
                    "attempts": attempts,
                }
            if res.get("ok") and state in ("exchange_sent", "exchange_clicked"):
                if conv_key:
                    self._record_exchange_attempt(conv_key, kind)
                with self._state_lock:
                    self._stats["exchange_succeeded"] = int(self._stats.get("exchange_succeeded", 0)) + 1
                self._log(
                    "info",
                    f"已自动执行「{kind_zh}」（{alias}，触发={trigger_reason}，回执={state}/{reason}，路由={res.get('route') or 'uia'}）",
                )
                return {
                    **res,
                    "triggered": True,
                    "trigger_reason": trigger_reason,
                    "attempts": attempts,
                }

            escalatable = bool(res.get("disabled")) or state in ("disabled", "unavailable") or reason in (
                "toolbar_target_disabled",
                "toolbar_target_not_found",
                "exchange_blocked_by_boss",
            )
            if escalatable:
                self._log(
                    "info",
                    f"「{kind_zh}」当前不可用（{alias}，原因={reason}），自动升级尝试下一交换动作",
                )
                continue

            with self._state_lock:
                self._stats["exchange_failed"] = int(self._stats.get("exchange_failed", 0)) + 1
            self._log(
                "warning",
                f"自动执行「{kind_zh}」失败（{alias}，触发={trigger_reason}）：{reason}",
            )
            return {
                **res,
                "triggered": True,
                "trigger_reason": trigger_reason,
                "attempts": attempts,
            }

        with self._state_lock:
            self._stats["exchange_failed"] = int(self._stats.get("exchange_failed", 0)) + 1
        last_attempt = attempts[-1] if attempts else {}
        self._log(
            "warning",
            f"自动交换动作全部不可用（{alias}，触发={trigger_reason}，已尝试={[a.get('kind') for a in attempts]}）",
        )
        return {
            "ok": False,
            "triggered": True,
            "state": "all_unavailable",
            "kind": str(last_attempt.get("kind") or ladder[-1]),
            "trigger_reason": trigger_reason,
            "reason": str(last_attempt.get("reason") or "all_exchange_buttons_unavailable"),
            "attempts": attempts,
        }

    @staticmethod
    def _recovery_snapshot(dialog):
        # Only hashes and identity fields live in the queue. Never cache a generated answer.
        messages = dialog.get("messages") or []
        history = dialog.get("all_messages") or dialog.get("archive_messages") or messages
        def signature(items):
            return [(m.get("native_id"), m.get("id"), m.get("role"), m.get("kind"),
                     m.get("text"), m.get("card_type"), m.get("exchange_state")) for m in items]
        data = (dialog.get("conversation_id"), dialog.get("candidate_name"), dialog.get("job_title"),
                be._chat_native_expectations(dialog), signature(messages), signature(history))
        return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).digest()

    @staticmethod
    def _retry_row_key(row):
        return tuple(str(row.get(k) or "") for k in (
            "candidate_name", "job_title", "conversation_id", "native_account_id",
            "native_conversation_id", "native_candidate_id", "native_geek_id"))

    @staticmethod
    def _row_safe(row, rows):
        return (not any(row.get(k) for k in ("identity_ambiguous", "native_identity_conflict",
                                              "title_conflict", "identity_conflict_source", "identity_slot"))
                and row.get("identity_collision_count", 1) == 1
                and sum((r.get("candidate_name"), r.get("job_title")) ==
                        (row.get("candidate_name"), row.get("job_title")) for r in rows) == 1)

    def _can_recover(self, meta, dialog, mapping, session):
        if (not dialog.get("ok") or dialog.get("closed") or dialog.get("draft_conflict")
                or str(dialog.get("draft") or "").strip() or be.latest_turn_recalled(dialog)
                or dialog.get("native_identity_conflict") or self.manual_cooling(dialog)
                or (dialog.get("chat_diagnostics") or {}).get("same_header_identity_count", 1) > 1):
            return False
        messages = dialog.get("messages") or []
        return bool(messages and messages[-1].get("role") == "candidate"
                    and meta["session"] == session == self._platform_reply_session()
                    and meta["mapping"] == (mapping.get("company_id"), mapping.get("job_id"))
                    and meta["snapshot"] == self._recovery_snapshot(dialog)
                    and self._inbound_key(dialog) not in self._uncertain_inbound)

    def _review_recovery(self, cid, meta, reason):
        with self._state_lock:
            self._pending_retry_conversations.pop(cid, None)
            self._recovery_reviews[cid] = {**meta, "reason": reason}
            if len(self._recovery_reviews) > 100:
                self._recovery_reviews.pop(next(iter(self._recovery_reviews)))
        self._log("warning", f"补回已停止，请在回复记录核对（{reason}）")

    def recovery_due(self):
        self._prune_pending_retry_conversations()
        with self._state_lock:
            now = self._monotonic()
            return (now >= self._next_recovery_scan and any(
                now >= m["due"] for m in self._pending_retry_conversations.values()))

    def _recovery_items(self, session):
        return [
            {"label": mask_candidate_alias(m["candidate_name"]) + " · " + m["job_title"],
             "review": review, "reason": m["reason"], "attempts": m["attempts"]}
            for review, items in ((True, self._recovery_reviews), (False, self._pending_retry_conversations))
            for m in items.values() if m["session"] == session
        ]

    def _prune_pending_retry_conversations(self) -> None:
        now_m = self._monotonic()
        with self._state_lock:
            expired = [
                cid
                for cid, meta in self._pending_retry_conversations.items()
                if (now_m - float(meta.get("updated_at") or 0.0)) > self._pending_retry_ttl_s
            ]
            for cid in expired:
                self._review_recovery(cid, self._pending_retry_conversations[cid], "超时未能核实原会话")

    def _record_pending_retry_conversation(
        self,
        conversation_id: str,
        *,
        candidate_name: str,
        job_title: str,
        question_summary: str,
        reason: str,
        name_source: dict[str, Any] | None = None,
        name_owner: str = "",
        recovery=None,
    ) -> None:
        cid = str(conversation_id or "").strip()
        if not cid:
            return
        recovery = recovery or {"session": self._platform_reply_session(), "reason": "输入未完成"}
        now = self._monotonic()
        with self._state_lock:
            prev = self._pending_retry_conversations.get(cid) or {}
            attempts = int(prev.get("attempts", 0)) + 1
            meta = {**recovery, "candidate_name": candidate_name, "job_title": job_title,
                    "attempts": attempts, "updated_at": prev.get("updated_at", now),
                    "due": now + (8 if attempts == 1 else 25)}
            exhausted = attempts >= self._pending_retry_max_attempts
            if not exhausted:
                self._pending_retry_conversations[cid] = meta
        if exhausted:
            self._review_recovery(cid, meta, "已达重试上限")
            if name_source:
                messages = [m for m in name_source.get("messages") or []
                            if not is_exchange_card_or_request_text(str(m.get("text") or ""))]
                self._exhausted_turns.add((self._manual_key(name_source), compute_turn_fingerprint("", messages)))
            self._queue_skipped_handoff(name_source or {**meta, "conversation_id": cid},
                                        meta.get("session"), "reply_retry_exhausted")
            self._skip_technical("reply_retry_exhausted", cid)

    def _clear_pending_retry_conversation(self, conversation_id: str) -> None:
        cid = str(conversation_id or "").strip()
        if not cid:
            return
        with self._state_lock:
            self._pending_retry_conversations.pop(cid, None)

    def _prune_failed_conversation_cooldowns(self) -> None:
        now_m = self._monotonic()
        with self._state_lock:
            expired = [
                cid
                for cid, meta in self._failed_conversation_cooldowns.items()
                if now_m >= float(meta.get("until") or 0.0)
            ]
            for cid in expired:
                self._failed_conversation_cooldowns.pop(cid, None)

    def _record_failed_conversation_cooldown(
        self,
        conversation_id: str,
        *,
        reason: str,
        cooldown_s: float | None = None,
    ) -> None:
        cid = str(conversation_id or "").strip()
        if not cid:
            return
        duration = max(1.0, float(self._failed_conversation_cooldown_s if cooldown_s is None else cooldown_s))
        now_m = self._monotonic()
        with self._state_lock:
            prev = self._failed_conversation_cooldowns.get(cid)
            attempts = int((prev or {}).get("attempts") or 0) + 1
            self._failed_conversation_cooldowns[cid] = {
                "until": now_m + duration,
                "reason": str(reason or "open_or_send_failed"),
                "attempts": attempts,
                "recorded_at": now_m,
            }

    def _is_conversation_in_cooldown(self, conversation_id: str) -> bool:
        cid = str(conversation_id or "").strip()
        if not cid:
            return False
        now_m = self._monotonic()
        with self._state_lock:
            meta = self._failed_conversation_cooldowns.get(cid)
            if not meta:
                return False
            if now_m >= float(meta.get("until") or 0.0):
                self._failed_conversation_cooldowns.pop(cid, None)
                return False
            return True

    def _clear_failed_conversation_cooldown(self, conversation_id: str) -> None:
        cid = str(conversation_id or "").strip()
        if not cid:
            return
        with self._state_lock:
            self._failed_conversation_cooldowns.pop(cid, None)

    def _inbound_key(self, dialog):
        # Row IDs, history length and outgoing bubbles can change after submission.
        last = next((m for m in reversed(dialog.get("messages") or []) if m.get("role") == "candidate"), {})
        body = " ".join(str(last.get("text") or "").split())
        return (self._manual_key(dialog), hashlib.sha256(body.encode()).digest())

    def _receipt_locked(self, dialog, turn_fp):
        return turn_fp in self._unconfirmed_turns or self._inbound_key(dialog) in self._uncertain_inbound

    _SKIP_HANDOFF_REASONS = {
        "missing_job_title": "未识别到沟通岗位，请核对岗位后处理",
        "missing_job_identity": "对话中的岗位不完整，请核对岗位后处理",
        "job_not_mapped": "岗位未映射，请配置映射或手动回复",
        "job_mapping_required": "未能确认岗位映射，请核对后处理",
        "ambiguous_job_title": "存在多个同名岗位，请核对映射",
        "conversation_identity_incomplete": "会话身份不完整，请在 BOSS 核对",
        "conversation_identity_ambiguous": "会话身份不唯一，请在 BOSS 核对",
        "missing_candidate_identity": "未识别到候选人，请在 BOSS 核对",
        "missing_conversation_id": "未获取到会话标识，请在 BOSS 核对",
        "conversation_mismatch": "会话身份发生变化，请核对原会话",
        "conversation_account_mismatch": "会话账号发生变化，请核对原会话",
        "conversation_id_mismatch": "会话标识不一致，请核对原会话",
        "conversation_selection_mismatch": "选中的会话发生变化，请核对原会话",
        "conversation_candidate_mismatch": "候选人信息发生变化，请核对原会话",
        "conversation_job_mismatch": "沟通岗位发生变化，请核对原会话",
        "conversation_changed_before_send": "发送前会话发生变化，请核对原会话",
        "conversation_changed_before_submit": "提交前会话发生变化，请核对原会话",
        "conversation_open_failed": "未能打开会话，请在 BOSS 核对",
        "chat_editor_missing": "未找到回复输入框，请在 BOSS 核对",
        "chat_editor_ambiguous": "无法确认回复输入框，请在 BOSS 核对",
        "no_messages_extracted": "未能读取聊天消息，请核对原会话",
        "reply_policy_blocked": "未能生成可安全发送的回复，请核对后手动处理",
        "reply_retry_exhausted": "自动补回已达上限，请核对后手动处理",
        "reply_receipt_unconfirmed": "回复回执不明，请先核对聊天记录，避免重复发送",
    }

    def _review_skipped_result(self, row, session, result):
        if (result.get("pending_verification") or result.get("action") == "unconfirmed"
                or result.get("reason") == "pending_receipt_verification"):
            self._queue_skipped_handoff(row, session, "reply_receipt_unconfirmed")
        elif result.get("action") == "skipped" and not result.get("ok"):
            self._queue_skipped_handoff(row, session, result.get("reason"))

    def _queue_skipped_handoff(self, row, session, reason):
        """Record an operator reminder only. Never mark the thread manual or schedule a send."""
        try:
            label = self._SKIP_HANDOFF_REASONS.get(reason)
            if not label or not session or not session[0] or self._platform_reply_session() != session:
                return
            owner = self._business_record_owner(session[0], None)
            if not owner:
                return
            # Always use the original list row, never the pane that replaced it.
            native = str(row.get("native_account_id") or "")
            thread = str(row.get("native_conversation_id") or row.get("conversation_id") or "")
            name = str(row.get("candidate_name") or "").strip()
            job = str(row.get("job_title") or "").strip()
            ambiguous = (not row.get("ok", True) or row.get("identity_ambiguous")
                         or row.get("native_identity_conflict"))
            if ambiguous or name in be._PLACEHOLDER_CHAT_CANDIDATE_NAMES:
                name = ""
            if not row.get("ok", True) or row.get("title_conflict") or job in be._PLACEHOLDER_CHAT_JOB_TITLES:
                job = ""
            def digest(parts):
                return hashlib.sha256(json.dumps(parts, ensure_ascii=False, default=str).encode()).hexdigest()

            key = "handoff-skip-" + digest((owner, native, thread or (name, job, row.get("identity_slot"))))
            last = next((m for m in reversed(row.get("messages") or []) if m.get("role") == "candidate"), {})
            turn = digest((reason, last.get("native_id"), row.get("preview") or last.get("text"), row.get("date")))
            if self._skip_handoff_turns.get(key) == turn:
                return
            created = self._write_skip_handoff(owner, key, turn, name, job, label)
            if len(self._skip_handoff_turns) >= 512:
                self._skip_handoff_turns.pop(next(iter(self._skip_handoff_turns)))
            self._skip_handoff_turns[key] = turn
            if created:
                with self._state_lock:
                    self._stats["handoffs"] += 1
                self._log("info", f"已加入人工待办，继续托管 skip_issue={reason}")
        except Exception as exc:
            self._log("warning", f"人工待办写入失败，继续托管 error={type(exc).__name__}")

    def _write_skip_handoff(self, owner, key, turn, name, job, label):
        # Use the normal reminder tables, including their account and clear semantics.
        # Bound busy waits on the polling path. No changes to manual controls or reply history.
        self.reply_db_path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(self.reply_db_path, timeout=.05)) as db:
            cols = {r[1] for r in db.execute("PRAGMA table_info(handoffs)")}
            if not cols:
                self._open_store()
                cols = {r[1] for r in db.execute("PRAGMA table_info(handoffs)")}
            with db:
                db.execute("BEGIN IMMEDIATE")
                if "candidate_name" not in cols:
                    db.execute("ALTER TABLE handoffs ADD COLUMN candidate_name TEXT")
                if "cleared_at" not in cols:
                    db.execute("ALTER TABLE handoffs ADD COLUMN cleared_at REAL")
                prior = db.execute("SELECT request, cleared_at FROM handoffs WHERE conversation=?", (key,)).fetchone()
                if prior and prior[0] == turn:
                    return False
                now = time.time()
                db.execute(
                    """INSERT INTO handoffs(conversation, reason, source, request, created, updated, candidate_name)
                       VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(conversation) DO UPDATE SET reason=excluded.reason, source=excluded.source,
                       request=excluded.request, updated=excluded.updated, candidate_name=excluded.candidate_name,
                       cleared_at=NULL""",
                    (key, label, llm_client.redact_pii(job)[:128] or "待确认岗位", turn, now, now,
                     llm_client.redact_pii(name)[:128]),
                )
                db.execute("INSERT OR REPLACE INTO handoff_owners(conversation,owner) VALUES(?,?)", (key, owner))
                return not prior or prior[1] is not None

    def _skip_technical(self, reason, *ids, open_detail=""):
        for cid in set(ids):
            if cid:
                self._clear_pending_retry_conversation(cid)
                self._record_failed_conversation_cooldown(cid, reason=reason)
        with self._state_lock:
            self._stats["skipped"] += 1
        detail = f" open_detail={open_detail}" if open_detail else ""
        self._log("warning", f"已跳过当前会话，继续托管{detail} skip_issue={reason}")
        return {"ok": False, "action": "skipped", "reason": reason, "technical_skip": True}

    def _track_delivery(self, dialog, result):
        self._health_attempts += 1
        key = self._manual_key(dialog)
        if result.get("ok"):
            self._health_success += 1
            self._input_failures.clear()
            return
        if (not key or result.get("sent_texts") or result.get("pending_verification")
                or result.get("reason") not in {"chat_editor_write_failed", "chat_editor_not_found",
                                                "chat_send_button_not_found", "chat_submit_unavailable"}):
            self._input_failures.clear()
            return
        self._input_failures.add(key)
        if len(self._input_failures) >= 3:
            self._input_failures.clear()
            self._health_stage = ("重新定位聊天控件", self._monotonic())
            try:
                self.boss.invalidate_operation_session()
                state = self.boss.detect_state(ax_timeout_s=1.0)
                ok = state.get("state") == "workbench_ready" and self._read_name_account() == key[1]
            except Exception:
                ok = False
            self._log("info" if ok else "warning", "连续三个会话输入异常，" +
                      ("已重新识别 BOSS 窗口，下轮重新核验会话" if ok else "重新识别窗口未通过，等待重新核验"))

    def _execute_dialog_reply(
        self,
        dialog: dict[str, Any],
        mapping_info: dict[str, Any],
        *,
        force: bool = False,
        preview_only: bool = False,
        followup: bool = False,
        allow_active_mapping_fallback: bool = False,
        cancel_check_fn: Callable[[], str | None] | None = None,
        trace_id: str = "",
        archive_scope: str = "",
        name_owner: str = "",
        run_id: str | None = None,
        target_row: dict[str, Any] | None = None,
        platform_session: tuple[str, int] | None = None,
        operation_session: OperationSession | None = None,
    ) -> dict[str, Any]:
        if not force and not preview_only and self.manual_cooling(dialog):
            return {"ok": True, "action": "skipped", "reason": "manual_cooldown"}
        if platform_session is None:
            platform_session = self._platform_reply_session()

        def session_is_current() -> bool:
            return self._platform_reply_session() == platform_session

        def check_cancel(*, check_run: bool = True) -> str | None:
            if not session_is_current():
                return "platform_session_changed"
            return cancel_check_fn() if check_run and cancel_check_fn is not None else None

        messages = list(dialog.get("messages") or [])
        archive_messages = list(dialog.get("archive_messages") or [])
        last = (archive_messages or messages or [{}])[-1]
        last_role = last.get("role")
        last_kind = last.get("kind") or ("text" if last.get("text") else None)
        card_kinds = ("attachment", "contact_exchange")
        skipped_empty = dialog.get("empty_body_skipped_count")
        if type(skipped_empty) is not int or skipped_empty < 0:
            skipped_empty = sum(not str(message.get("text") or "").strip() for message in (
                archive_messages or messages
            ))

        def log_request(*, ok: bool, **fields: Any) -> None:
            self._log_job_diagnostic(
                trace_id, "reply_request", ok=ok, messages_count=len(messages),
                archive_messages_count=len(archive_messages),
                last_role=last_role if last_role in ("candidate", "recruiter", "system") else "unknown",
                last_kind=last_kind if last_kind in ("text", "system", *card_kinds) else "unknown",
                has_attachment_or_exchange=any(message.get("kind") in card_kinds for message in archive_messages)
                or any(message.get("kind") in card_kinds for message in messages),
                empty_body_skipped_count=skipped_empty, **fields,
            )

        valid_id, id_reason = be._has_valid_chat_identity(dialog)
        native_identity = be._chat_native_expectations(dialog)
        # Row IDs and pane IDs can be exposed by different providers. Keep the
        # original pane evidence mandatory and compare row-only IDs when visible.
        row_identity = be._chat_native_expectations(target_row or {})
        if row_identity["expected_native_account_id"]:
            native_identity["expected_native_account_id"] = row_identity["expected_native_account_id"]
        row_only_ids = {key: value for key, value in row_identity.items() if value and not native_identity[key]}
        # The cloud request must carry the mapping resolved for this exact
        # conversation. Never let a partially populated mapping fall through to
        # the platform client's active-job context.
        if not mapping_info.get("mapped") or mapping_info.get("job_id") is None:
            log_request(
                ok=False, reason="job_mapping_required",
                has_job_id=mapping_info.get("job_id") is not None,
            )
            return {
                "ok": False,
                "action": "skipped",
                "reason": str(mapping_info.get("unmapped_reason") or "job_mapping_required"),
                "message": "当前会话未解析到明确岗位映射，已跳过，未发送",
            }
        candidate_name = " ".join(str(dialog.get("candidate_name") or "").split()).strip()
        alias = mask_candidate_alias(candidate_name)
        job_title = " ".join(str(dialog.get("job_title") or "").split()).strip()
        # Same masked name + same job can legitimately appear twice on one screen;
        # the unique row identity (native id or composite position slot) must key
        # dedupe fingerprints and pending retries instead of the shared base id.
        conv_id = (
            str(dialog.get("selected_row_id") or "").strip()
            or str(dialog.get("conversation_id") or "").strip()
        )
        if not valid_id:
            log_request(ok=False, reason=_chat_diagnostic_reason(id_reason))
            msg = f"聊天会话身份不完整（{id_reason}），为防止错发已中止自动回复"
            self._log("warning", msg)
            return {"ok": False, "action": "skipped", "reason": id_reason, "message": msg}

        if not preview_only:
            self._observe_chat_name(name_owner, dialog)
        selected_row_id = str(dialog.get("selected_row_id") or "").strip()
        pane_conversation_id = str(dialog.get("conversation_id") or "").strip()
        message_identity = be._chat_message_identity(dialog)
        draft = str(dialog.get("draft") or "").strip()

        if dialog.get("closed"):
            log_request(ok=False, reason="conversation_closed")
            msg = f"会话已关闭（{alias}），无法发送回复"
            self._log("warning", msg)
            return {"ok": False, "action": "skipped", "reason": "conversation_closed", "message": msg}

        if not preview_only and be.latest_turn_recalled(dialog):
            if force:
                return {"ok": False, "action": "skipped", "reason": "message_recalled",
                        "candidate_alias": alias, "job_title": job_title,
                        "message": "检测到消息撤回，本次未发送，请核对最新对话。"}
            return self._skip_technical("message_recalled", conv_id)

        if draft and not preview_only:
            if not force:
                return self._skip_technical("human_draft_present", conv_id)
            log_request(ok=False, reason="human_draft_present")
            msg = f"检测到聊天输入框内已有人工草稿（{alias}），为避免误发已保留草稿"
            self._log("warning", msg)
            return {"ok": False, "action": "skipped", "reason": "human_draft_present", "message": msg}

        clean_messages = [
            m for m in messages
            if not (
                isinstance(m, dict)
                and is_exchange_card_or_request_text(str(m.get("text") or ""))
            )
        ]

        # Req 8: If WeChat was just exchanged (agreed to candidate's request or WeChat result card
        # observed alongside a lingering request card), NEVER send card text to RAG; send a natural
        # rotating ask-candidate-to-add-us message once and mark wechat_exchanged = True.
        linkage_pre = sent_reply_chat_linkage(dialog, name_owner or archive_scope)
        conv_ack_keys = [
            str(linkage_pre.get("conversation_key") or ""),
            str(dialog.get("native_conversation_id") or ""),
            conv_id,
        ]
        ack_already_sent = self._has_sent_wechat_ack(*conv_ack_keys)
        if has_unacknowledged_wechat_exchange(dialog, ack_already_sent=ack_already_sent):
            if not preview_only and self._manual_key(dialog) in self._uncertain_acks:
                return {"ok": False, "action": "unconfirmed", "reason": "pending_receipt_verification",
                        "message": "收微引导上次发送结果待核对，已停止重复发送。"}
            recruiter_recent = [
                str(m.get("text") or "")
                for m in clean_messages
                if isinstance(m, dict) and m.get("role") == "recruiter"
            ]
            with self._state_lock:
                rot_idx = self._wechat_ack_rotation_counter
                self._wechat_ack_rotation_counter += 1
            ack_reply = select_wechat_exchanged_ack_reply(
                conv_key=str(linkage_pre.get("conversation_key") or conv_id),
                recent_recruiter_texts=recruiter_recent,
                rotation_index=rot_idx,
            )
            ack_flags = detect_dialog_exchange_flags(dialog, existing={"wechat_exchanged": True})
            if preview_only:
                self._log("info", f"[预览] 检测到已换微信，拟发送自然收微引导（{alias}）")
                return {
                    "ok": True,
                    "preview_only": True,
                    "action": "preview",
                    "reason": "wechat_exchanged_ack",
                    "candidate_alias": alias,
                    "job_title": job_title,
                    "question_summary": "[已交换微信]",
                    "reply_text": llm_client.redact_pii(ack_reply),
                    "segments": [llm_client.redact_pii(ack_reply)],
                    "needs_verification": False,
                    "wechat_exchanged": True,
                    "message": f"检测到已交换微信，已生成自然收微引导预览（{alias}）",
                }
            if creason := check_cancel():
                return {
                    "ok": False,
                    "action": "cancelled",
                    "reason": f"cancelled:{creason}",
                    "candidate_alias": alias,
                    "job_title": job_title,
                    "message": f"发送收微引导前已取消（{creason}）",
                }
            alert = self._safety_check(preflight=force, allow_recent_scan=False)
            if alert is not None:
                return {
                    "ok": False,
                    "action": "frozen",
                    "reason": f"anomaly:{alert.get('code')}",
                    "active_alert": alert,
                    "message": f"发送收微引导前检测到异常/人机验证（{alert.get('code')}），已立即冻结",
                }
            safety_check = lambda: self._safety_check(preflight=force, allow_recent_scan=True)
            send_options_ack: dict[str, Any] = {}
            if row_only_ids:
                send_options_ack["expected_row_identity"] = row_only_ids
            operation_id = uuid.uuid4().hex
            send_res = self.boss.send_chat_reply_segments(
                [ack_reply],
                expected_candidate_name=candidate_name,
                expected_job_title=job_title,
                expected_conversation_id=pane_conversation_id,
                expected_selected_row_id=selected_row_id,
                expected_messages=message_identity,
                **native_identity,
                safety_check_fn=safety_check,
                cancel_check_fn=check_cancel,
                **send_options_ack,
            )
            self._track_delivery(dialog, send_res)
            if not send_res.get("ok"):
                err_reason = str(send_res.get("reason") or "send_failed")
                if (send_res.get("pending_verification") or send_res.get("submit_unconfirmed")
                        or send_res.get("sent_texts") or err_reason == "send_receipt_unconfirmed"):
                    self._uncertain_acks.add(self._manual_key(dialog))
                    self._queue_skipped_handoff(target_row or dialog, platform_session, "reply_receipt_unconfirmed")
                    self._skip_technical("reply_receipt_unconfirmed", conv_id)
                if send_res.get("frozen") or err_reason.startswith("anomaly:"):
                    return {
                        "ok": False,
                        "action": "frozen",
                        "reason": err_reason,
                        "active_alert": send_res.get("active_alert") or self.anomaly_monitor.active_alert_dict(),
                        "message": f"发送收微引导期间触发异常冻结（{err_reason}）",
                    }
                return {
                    "ok": False,
                    "action": "error",
                    "reason": err_reason,
                    "message": f"发送收微引导失败（{alias}）：{err_reason}",
                }
            if self.operation_counts and session_is_current():
                self.operation_counts.confirm(operation_session, "replied", operation_id)
            rec_owner_ack = self._business_record_owner(name_owner, dialog)
            ack_details = extract_dialog_exchange_details(dialog, existing=ack_flags)
            self.record_auto_sent_ledger(
                dialog=dialog,
                conv_id=conv_id,
                segments=[ack_reply],
                full_text=ack_reply,
                reply_source="auto_rag",
                record_owner=rec_owner_ack,
                name_owner=name_owner,
                candidate_uid=str(linkage_pre.get("candidate_uid") or ""),
                candidate_name=str(linkage_pre.get("candidate_name") or ""),
                job_title=job_title,
            )
            self._update_conversation_exchange_flags(
                keys=[*conv_ack_keys, str(linkage_pre.get("candidate_uid") or "")],
                flags=ack_details,
                record_owner=rec_owner_ack,
                wechat_ack_sent=True,
                candidate_uid=str(linkage_pre.get("candidate_uid") or ""),
                candidate_name=str(linkage_pre.get("candidate_name") or ""),
                job_title=job_title,
            )
            ack_fp = compute_turn_fingerprint(conv_id, [*clean_messages, {"role": "recruiter", "text": ack_reply}])
            with self._state_lock:
                self._replied_fingerprints.add(ack_fp)
                self._stats["replied"] += 1
            self._persist_sent_reply(
                candidate_alias=alias,
                candidate_name=linkage_pre["candidate_name"],
                source_name_masked=linkage_pre["source_name_masked"],
                account_key=linkage_pre["account_key"],
                conversation_key=linkage_pre["conversation_key"],
                conversation_id=conv_id,
                candidate_uid=linkage_pre["candidate_uid"],
                job_title=job_title,
                question_summary="[已交换微信]",
                reply_text=ack_reply,
                needs_verification=False,
                turn_fingerprint=ack_fp,
                run_id=run_id,
                name_source=dialog,
                name_owner=name_owner,
                exchange_flags=ack_details,
                reply_source="auto_rag",
            )
            with contextlib.suppress(Exception):
                self.maybe_backfill_electronic_resume_on_exchange(
                    dialog=dialog,
                    mapping_info=mapping_info,
                    name_owner=name_owner,
                    exchange_details=ack_details,
                    cancel_check_fn=check_cancel,
                    trigger="wechat_exchanged_ack",
                )
            self._log("info", f"检测到已换微信，已向 {alias}（{job_title}）发送自然收微引导并标记已换微信")
            return {
                "ok": True,
                "preview_only": False,
                "action": "replied",
                "reason": "wechat_exchanged_ack",
                "candidate_alias": alias,
                "job_title": job_title,
                "question_summary": "[已交换微信]",
                "reply_text": llm_client.redact_pii(ack_reply),
                "segments": [llm_client.redact_pii(ack_reply)],
                "needs_verification": False,
                "wechat_exchanged": True,
                "message": f"已向 {alias} 发送自然收微引导（请对方主动添加微信）",
            }

        question = extract_latest_candidate_question(clean_messages, allow_fallback=force)
        last_text_role = clean_messages[-1].get("role") if clean_messages else None
        unverified_empty_turn = (not clean_messages and not archive_messages and not selected_row_id
                                 and not native_identity["expected_native_conv_id"])
        if unverified_empty_turn or (not force and (not question or last_text_role != "candidate" or last_kind in card_kinds)):
            if not clean_messages and not archive_messages:
                skip_reason = "no_messages_extracted"
                detail = "未读取到聊天消息"
            elif clean_messages and last_text_role != "candidate":
                skip_reason = "latest_message_not_candidate"
                detail = "最新文本消息不是候选人发送"
            else:
                skip_reason = "latest_message_non_text_only"
                detail = "未读取到可回复的文本"
            log_request(ok=False, reason=skip_reason)
            return {
                "ok": False,
                "action": "skipped",
                "reason": skip_reason,
                "message": f"会话 {alias} {detail}，已跳过自动回复",
            }

        if not preview_only and (self._manual_key(dialog), compute_turn_fingerprint("", clean_messages)) in self._exhausted_turns:
            return {"ok": False, "action": "skipped", "reason": "reply_retry_exhausted",
                    "message": "本轮重试已达上限，等待新消息。"}
        turn_fp = compute_turn_fingerprint(conv_id, clean_messages)
        if not preview_only:
            if turn_fp in self._replied_fingerprints:
                log_request(ok=False, reason="already_replied_turn")
                return {
                    "ok": False,
                    "action": "skipped",
                    "reason": "already_replied_turn",
                    "message": f"会话 {alias} 当前轮次已回复过，防重跳过",
                }
        if not preview_only:
            if self._receipt_locked(dialog, turn_fp):
                log_request(ok=False, reason="pending_receipt_verification")
                return {
                    "ok": False,
                    "action": "skipped",
                    "reason": "pending_receipt_verification",
                    "message": f"会话 {alias} 上次发送回执待核对，避免盲目重复发送",
                }

        if creason := check_cancel():
            log_request(ok=False, reason="cancelled")
            return {
                "ok": False,
                "action": "cancelled",
                "reason": f"cancelled:{creason}",
                "question_summary": llm_client.redact_pii(question)[:160],
                "message": f"自动回复已取消（{creason}）",
            }

        effective_messages = (
            clean_messages
            if clean_messages
            else [{"id": "synthetic-force-0", "role": "candidate", "text": question or "您好，我想了解这个岗位", "kind": "text"}]
        )
        snapshot = {
            "_candidate_owner": name_owner,
            "conversation_id": conv_id,
            "candidate_name": candidate_name,
            "candidate_uid": str(
                dialog.get("native_candidate_id")
                or dialog.get("native_geek_id")
                or conv_id
            ),
            "native_candidate_id": str(dialog.get("native_candidate_id") or ""),
            "native_geek_id": str(dialog.get("native_geek_id") or ""),
            "candidate_gender": str(dialog.get("candidate_gender") or ""),
            "job_id": str(mapping_info.get("job_id") or "global"),
            "job_title": job_title,
            "platform_job_id": mapping_info.get("job_id"),
            "platform_company_id": mapping_info.get("company_id"),
            "job_recruiting_active": self.boss_job_recruiting_status(job_title),
            "messages": effective_messages,
            "draft": "" if preview_only else draft,
        }
        conv_key_for_exchange = str(dialog.get("native_conversation_id") or conv_id or "").strip()
        exchange_counts = self._get_exchange_counts(conv_key_for_exchange) if conv_key_for_exchange else {}
        invited, exchanged, has_wechat = (False, False, False) if preview_only else self._observe_semantic_exchange(
            name_owner, linkage_pre, dialog, with_wechat=True)
        if not exchanged:
            confirmed = detect_dialog_exchange_flags(dialog, candidate_contacts_only=True)
            has_wechat = bool(confirmed["wechat_exchanged"] or dialog.get("exchanged_wechat"))
            exchanged = bool(has_wechat or confirmed["phone_exchanged"] or dialog.get("exchanged_phone"))
        from cloud import declined_contact
        exchange_messages = [m for bucket in ("all_messages", "archive_messages", "messages")
                             for m in (dialog.get(bucket) or []) if isinstance(m, dict)]
        refused = declined_contact(exchange_messages)
        pending = any(m.get("card_type") == "wechat_exchange" and m.get("role") != "candidate"
                      and m.get("exchange_state") in ("request", "pending", "rejected", "declined")
                      for m in exchange_messages)
        request = {
            "conversation_id": conv_id,
            "snapshot": snapshot,
            "force_reply": bool(force),
            "preview_only": bool(preview_only),
            "defer_side_effects": True,
            "allow_active_mapping_fallback": bool(allow_active_mapping_fallback),
            "platform_job_id": mapping_info.get("job_id"),
            "platform_company_id": mapping_info.get("company_id"),
            "wechat_already_requested": invited or pending or refused or bool(exchange_counts.get("wechat")),
            "_contact_declined": refused,
            "_contact_available": exchanged,
            "_wechat_available": has_wechat,
            "allow_opportunistic_wechat_guidance": True,
        }
        log_request(
            ok=True, title_state=_chat_title_state(snapshot["job_title"]),
            has_job_id=request["platform_job_id"] is not None,
            has_company_id=request["platform_company_id"] is not None,
            snapshot_has_job_id=snapshot["platform_job_id"] is not None,
            snapshot_has_company_id=snapshot["platform_company_id"] is not None,
            scope_matches_snapshot=(request["platform_job_id"], request["platform_company_id"])
            == (snapshot["platform_job_id"], snapshot["platform_company_id"]),
            allow_active_fallback=request["allow_active_mapping_fallback"], preview_only=preview_only,
        )

        self._emit_queue_event(pending_count=1, candidate_label=f"{alias} · {job_title}")
        self._log("info", f"正在为 {alias}（{job_title}）检索云端公开轨知识库生成回复...")

        cloud_cli, cleanup = self._build_cloud_engine()
        hooks_flushed = False
        try:
            try:
                generation_start = self._monotonic()
                self._health_stage = ("生成回复", generation_start)
                gen_result = dict(cloud_cli.generate(request) or {})
                # In explicit force-current-dialog mode, never silently skip courtesy/greeting openers ("您好")
                if (force and gen_result.get("action") == "skip"
                        and session_is_current()
                        and hasattr(cloud_cli, "_generate_via_platform_knowledge")):
                    if cloud_cli.use_platform_knowledge():
                        gen_result = dict(cloud_cli._generate_via_platform_knowledge(request) or {})
            except Exception as exc:
                # Cloud.generate wraps gateway exceptions with ValueError("cloud_unavailable").
                cause = exc.__cause__ if isinstance(exc, ValueError) and exc.__cause__ else exc
                transient = isinstance(cause, (TimeoutError, ConnectionError)) or (
                    isinstance(cause, platform_mod.PlatformClientError)
                    and cause.status_code not in (401, 403)
                    and (cause.retryable or cause.status_code in (408, 429, 500, 502, 503, 504)))
                diag = platform_mod.format_platform_error_diag(cause)
                root = cause.__cause__
                timed_out = isinstance(cause, TimeoutError) or isinstance(root, TimeoutError) or isinstance(
                    getattr(root, "reason", None), TimeoutError)
                self._log_job_diagnostic(trace_id, "cloud_generate", ok=False, reason="cloud_generate_failed",
                    elapsed_ms=int((self._monotonic()-generation_start)*1000),
                    timeout=timed_out, transient=transient, diagnostic=diag)
                err_msg = f"云端知识库生成回复失败（{alias}）：{diag}"
                self._log("error", "云端知识库生成回复失败 skip_issue=reply_generation_failed")
                return {
                    "ok": False,
                    "action": "error",
                    "reason": "cloud_generate_failed",
                    "transient": transient,
                    "safe_retry": transient or (type(cause) is RuntimeError and "timeout" in str(cause).lower()),
                    "question_summary": llm_client.redact_pii(question)[:160],
                    "message": err_msg,
                }

            action = str(gen_result.get("action") or "manual")
            self._log_job_diagnostic(
                trace_id, "cloud_generate", ok=True, outcome=action if action in {"reply", "skip"} else "manual",
                elapsed_ms=int((self._monotonic()-generation_start)*1000),
            )

            # Discard stale generations before displaying them or acting on them.
            creason = check_cancel(check_run=not preview_only)
            current = None
            if not creason and (preview_only or action != "reply") and "pane_native_conversation_id" in dialog:
                current = self.boss.read_current_chat_dialog(known_job_titles=self._known_boss_job_titles())
                creason = check_cancel(check_run=not preview_only)
            if creason:
                msg = f"自动回复已在生成返回后取消（{creason}）"
                self._log("info", msg)
                return {
                    "ok": False,
                    "action": "cancelled",
                    "reason": f"cancelled:{creason}",
                    "candidate_alias": alias,
                    "job_title": job_title,
                    "question_summary": llm_client.redact_pii(question)[:160],
                    "message": msg,
                }

            if current is not None:
                if not preview_only and not force and be.latest_turn_recalled(current):
                    return self._skip_technical("message_recalled", conv_id)
                matched, reason = be._chat_dialog_matches_expected(
                    current, expected_name=candidate_name, expected_job=job_title,
                    expected_conv_id=pane_conversation_id, require_native_ids=True, **native_identity,
                )
                if target_row and be._chat_native_conflict(target_row, current):
                    matched, reason = False, "conversation_id_mismatch"
                if not current.get("ok") or not matched:
                    if not preview_only and not force and current.get("ok"):
                        return self._skip_technical("conversation_mismatch", conv_id)
                    return {
                        "ok": False,
                        "action": "skipped",
                        "reason": (current.get("reason") or reason) if not current.get("ok") else reason,
                        "message": "回复生成期间会话身份发生变化，已跳过，未发送",
                    }

            if action == "skip":
                skip_reason = str(gen_result.get("reason") or "skipped_by_policy")
                with self._state_lock:
                    self._stats["skipped"] += 1
                self._replied_fingerprints.add(turn_fp)
                self._log("info", f"会话 {alias} 无需自动追发")
                return {"ok": True, "action": "skipped", "reason": skip_reason, "candidate_alias": alias, "job_title": job_title}

            if action != "reply":
                # Keep genuine business escalations, but never send a blocked
                # answer or ask an HR user to fix platform/identity errors.
                blocked = str(gen_result.get("text") or "")
                if (gen_result.get("reason") in {"job_mapping_required", "job_not_mapped", "cloud_generate_failed"}
                        or gen_result.get("blocked_internal_sources")
                        or blocked.startswith(("会话岗位映射未核实", "当天的岗位招聘状态未核实", "生成内容包含内部提示"))
                        or not gen_result):
                    if not preview_only:
                        self._replied_fingerprints.add(turn_fp)
                        self._skip_technical("reply_policy_blocked", conv_id)
                    return {"ok": False, "action": "skipped", "reason": "reply_policy_blocked",
                            "message": "岗位或回复内容未通过核验，已跳过，未发送。"}
                handoff_reason = str(gen_result.get("text") or gen_result.get("reason") or "需人工确认后回复")
                with self._state_lock:
                    self._stats["handoffs"] += 1
                if not preview_only:
                    self._replied_fingerprints.add(turn_fp)
                    self._persist_handoff(
                        conversation_id=conv_id,
                        candidate_alias=alias,
                        job_title=job_title,
                        question_summary=question,
                        reason=handoff_reason,
                        name_source=dialog,
                        name_owner=name_owner,
                    )
                self._log("warning", f"已转人工回复 {alias}（{job_title}）")
                return {
                    "ok": False,
                    "action": "manual",
                    "reason": str(gen_result.get("reason") or "manual_handoff"),
                    "candidate_alias": alias,
                    "job_title": job_title,
                    "question_summary": llm_client.redact_pii(question)[:160],
                    "reply_text": "",
                    "message": f"已转人工处理（{alias}）：{handoff_reason}",
                }

            raw_segments = gen_result.get("segments")
            if isinstance(raw_segments, list) and raw_segments:
                segments = [str(s).strip() for s in raw_segments if str(s).strip()]
            else:
                txt = str(gen_result.get("text") or "").strip()
                segments = [txt] if txt else []
            if not segments:
                return {
                    "ok": False,
                    "action": "error",
                    "reason": "empty_reply_segments",
                    "question_summary": llm_client.redact_pii(question)[:160],
                    "message": f"知识库未返回可发送的回复文本（{alias}）",
                }
            from segmentation import balance_reply_segments

            size = sum(len(s) for s in segments)
            if not gen_result.get("verbatim_fallback"):
                segments = balance_reply_segments(segments, max_segments=1 if size <= 30 else 2 if size <= 80 else 3)

            full_reply_text = " ".join(segments)
            needs_verification = bool(gen_result.get("needs_verification", False))

            if preview_only:
                self._log("info", f"[预览] 已生成 {alias}（{job_title}）的回复")
                return {
                    "ok": True,
                    "preview_only": True,
                    "action": "preview",
                    "candidate_alias": alias,
                    "job_title": job_title,
                    "question_summary": llm_client.redact_pii(question)[:160],
                    "reply_text": llm_client.redact_pii(full_reply_text),
                    "segments": [llm_client.redact_pii(s) for s in segments],
                    "needs_verification": needs_verification,
                    "message": f"已生成预览回复（{alias}）：{llm_client.redact_pii(full_reply_text)[:120]}",
                }

            if creason := check_cancel():
                msg = f"发送前收到取消/暂停信号（{creason}），已中止发送"
                self._log("info", msg)
                return {
                    "ok": False,
                    "action": "cancelled",
                    "reason": f"cancelled:{creason}",
                    "candidate_alias": alias,
                    "job_title": job_title,
                    "question_summary": llm_client.redact_pii(question)[:160],
                    "message": msg,
                }

            alert = self._safety_check(preflight=force, allow_recent_scan=False)
            safety_check = lambda: self._safety_check(preflight=force, allow_recent_scan=True)
            if alert is not None:
                msg = f"发送前检测到异常/人机验证（{alert.get('code')}），已立即安全冻结"
                self._log("warning", msg)
                return {
                    "ok": False,
                    "action": "frozen",
                    "reason": f"anomaly:{alert.get('code')}",
                    "active_alert": alert,
                    "question_summary": llm_client.redact_pii(question)[:160],
                    "message": msg,
                }

            def archive_receipt(after, automatic_ids):
                if (
                    after.get("native_account_id") == dialog.get("native_account_id")
                    and after.get("native_conversation_id") == dialog.get("native_conversation_id")
                ):
                    self._capture_chat_archive(
                        archive_scope, after, cancel_check_fn=check_cancel, automatic_ids=automatic_ids,
                    )

            send_options: dict[str, Any] = {"on_archive_receipt": archive_receipt} if archive_scope else {}
            if row_only_ids:
                send_options["expected_row_identity"] = row_only_ids
            operation_id = uuid.uuid4().hex
            self._health_stage = ("输入回复并核验发送", self._monotonic())
            send_res = self.boss.send_chat_reply_segments(
                segments,
                expected_candidate_name=candidate_name,
                expected_job_title=job_title,
                expected_conversation_id=pane_conversation_id,
                expected_selected_row_id=selected_row_id,
                expected_messages=message_identity,
                **native_identity,
                safety_check_fn=safety_check,
                cancel_check_fn=check_cancel,
                **send_options,
            )
            self._track_delivery(dialog, send_res)
            if not send_res.get("ok"):
                err_reason = str(send_res.get("reason") or "send_failed")
                partial_sent = list(send_res.get("sent_texts") or [])
                if partial_sent:
                    self.record_auto_sent_ledger(dialog=dialog, conv_id=conv_id, segments=partial_sent,
                        full_text=" ".join(partial_sent), reply_source="fallback" if needs_verification else "auto_rag",
                        name_owner=name_owner, candidate_name=candidate_name, job_title=job_title)
                if err_reason == "chat_turn_changed" or send_res.get("detail_reason") == "chat_turn_changed":
                    if partial_sent:
                        self._replied_fingerprints.add(turn_fp)
                    return {"ok": False, "action": "skipped", "reason": "chat_turn_changed",
                            "sent_texts": partial_sent, "message": f"对话有新消息，已确认 {len(partial_sent)} 段，已停止旧回复。"}
                pending_verification = (
                    bool(send_res.get("pending_verification"))
                    or bool(send_res.get("submit_unconfirmed"))
                    or err_reason == "send_receipt_unconfirmed"
                    or bool(partial_sent)
                )
                if pending_verification:
                    with self._state_lock:
                        self._uncertain_inbound.add(self._inbound_key(dialog))
                        self._unconfirmed_turns[turn_fp] = {
                            "conversation_id": conv_id,
                            "candidate_alias": alias,
                            "job_title": job_title,
                            "reason": err_reason,
                            "sent_texts": partial_sent,
                            "recorded_at": self._monotonic(),
                        }
                    self._skip_technical("reply_receipt_unconfirmed", conv_id)
                if send_res.get("frozen") or err_reason.startswith("anomaly:"):
                    active_al = send_res.get("active_alert") or self.anomaly_monitor.active_alert_dict()
                    msg = f"分段发送期间检测到异常/人机验证（{err_reason}），已立即阻断后续发送并冻结"
                    self._log("warning", msg)
                    return {
                        "ok": False,
                        "action": "frozen",
                        "reason": err_reason,
                        "active_alert": active_al,
                        "sent_texts": partial_sent,
                        "pending_verification": pending_verification,
                        "candidate_alias": alias,
                        "job_title": job_title,
                        "question_summary": llm_client.redact_pii(question)[:160],
                        "message": msg,
                    }
                if send_res.get("cancelled") or err_reason.startswith("cancelled:"):
                    msg = f"分段发送期间收到停止/取消信号（{err_reason}），已立即终止后续发送"
                    self._log("info", msg)
                    return {
                        "ok": False,
                        "action": "cancelled",
                        "reason": err_reason,
                        "sent_texts": partial_sent,
                        "pending_verification": pending_verification,
                        "candidate_alias": alias,
                        "job_title": job_title,
                        "question_summary": llm_client.redact_pii(question)[:160],
                        "message": msg,
                    }
                if not pending_verification and not force and err_reason == "message_recalled":
                    return self._skip_technical("message_recalled", conv_id)
                if not pending_verification and err_reason in (
                    "conversation_changed_before_send", "conversation_changed_before_submit",
                    "conversation_selection_mismatch", "conversation_account_mismatch",
                    "conversation_identity_ambiguous",
                ):
                    detail = _chat_diagnostic_reason(send_res.get("detail_reason") or err_reason)
                    self._log_job_diagnostic(trace_id, "before_send", ok=False, reason=detail)
                    outcome = self._skip_technical("conversation_mismatch", conv_id)
                    if force:
                        outcome.update(reason=detail if detail != "other" else err_reason,
                                       message="无法核对当前会话，已跳过，未发送。")
                    return outcome
                if not pending_verification:
                    self._log("warning", "回复输入或提交未完成 skip_issue=reply_input_failed")
                state = str(send_res.get("receipt_state") or "unknown")
                msg = (f"共 {len(segments)} 段，已确认 {len(partial_sent)} 段。"
                       + ("发送结果未确认，请在 BOSS 核对后再操作。" if pending_verification else
                          {"draft_conflict": "输入框内容与读回值不一致，已停止发送。",
                           "submit_disabled": "发送按钮不可用，已停止发送。",
                           "draft_mismatch": "输入框内容不匹配，已停止发送。",
                           "draft_empty": "输入框仍为空，已停止发送。"}.get(state, "发送未完成，请检查当前对话。")))
                self._log("warning", f"发送回复未确认成功（{alias}）：{_chat_diagnostic_reason(err_reason)} "
                          f"segments={len(segments)} confirmed={len(partial_sent)} state={state} "
                          f"polls={send_res.get('receipt_polls', 0)}")
                return {
                    "ok": False,
                    "action": "unconfirmed" if pending_verification else "error",
                    "reason": err_reason,
                    "sent_texts": partial_sent,
                    "pending_verification": pending_verification,
                    "segments": [llm_client.redact_pii(s) for s in segments],
                    "safe_retry": (not pending_verification and not partial_sent and (
                        state == "draft_empty" or err_reason in ("chat_editor_not_found", "chat_send_button_not_found"))),
                    "candidate_alias": alias,
                    "job_title": job_title,
                    "question_summary": llm_client.redact_pii(question)[:160],
                    "reply_text": llm_client.redact_pii(full_reply_text),
                    "message": msg,
                }

            # Persist to local SQLite auto_sent_ledger immediately upon verified send receipt
            # so any subsequent backfill / read-only poll recognizes every segment as auto_rag (托管回复).
            self.record_auto_sent_ledger(
                dialog=dialog,
                conv_id=conv_id,
                segments=list(send_res.get("sent_texts") or segments),
                full_text=full_reply_text,
                reply_source="fallback" if needs_verification else "auto_rag",
                name_owner=name_owner,
                candidate_name=candidate_name,
                job_title=job_title,
                native_msg_ids=tuple(send_res.get("automatic_ids") or ()),
            )
            receipt = gen_result.get("semantic_receipt")
            if receipt and session_is_current() and not preview_only and linkage_pre.get("conversation_key"):
                with contextlib.suppress(Exception):
                    self.platform_client.fallback_cache.remember(
                        name_owner, linkage_pre["conversation_key"], sent=receipt)
            # Commit cloud side effects (chats/ingest(sent) & unanswered-questions) ONLY after verified send receipt!
            if self.operation_counts and session_is_current():
                self.operation_counts.confirm(operation_session, "replied", operation_id)
            if session_is_current() and hasattr(cloud_cli, "commit_deferred_side_effects"):
                with contextlib.suppress(Exception):
                    effects = gen_result.get("deferred_platform_effects")
                    if archive_scope and isinstance(effects, dict):
                        effects["ingest_chat"] = False
                    cloud_cli.commit_deferred_side_effects(
                        gen_result,
                        sent_reply_text=full_reply_text,
                        sent_reply_segments=segments,
                    )
            if hasattr(cloud_cli, "flush_platform_hooks"):
                with contextlib.suppress(Exception):
                    cloud_cli.flush_platform_hooks(timeout=1.5)
                    hooks_flushed = True
        finally:
            if not hooks_flushed and hasattr(cloud_cli, "flush_platform_hooks"):
                with contextlib.suppress(Exception):
                    cloud_cli.flush_platform_hooks(timeout=1.5)
            cleanup()

        # Task 1: Auto-exchange WeChat -> Phone -> Resume after fallback, unknown, or WeChat-guidance reply.
        exchange_result = self.maybe_request_contact_exchange(
            dialog=dialog,
            conv_id=conv_id,
            reply_text=full_reply_text,
            gen_result=gen_result,
            candidate_name=candidate_name,
            job_title=job_title,
            native_identity=native_identity,
            safety_check_fn=safety_check,
            cancel_check_fn=check_cancel,
        )
        post_dialog_for_flags: dict[str, Any] = dialog
        if not preview_only and session_is_current():
            with contextlib.suppress(Exception):
                post_dialog = self.boss.read_current_chat_dialog(known_job_titles=self._known_boss_job_titles())
                if post_dialog.get("ok") and not post_dialog.get("native_identity_conflict"):
                    post_dialog_for_flags = post_dialog
                    self.sync_opened_dialog_history(
                        followup_snapshot(dialog, post_dialog) if followup else post_dialog,
                        mapping_info=mapping_info,
                        archive_scope=archive_scope,
                        name_owner=name_owner,
                        cancel_check_fn=check_cancel,
                        sent_reply_texts=tuple(segments),
                        trigger="post_reply",
                    )

        self._clear_pending_retry_conversation(conv_id)
        with self._state_lock:
            self._unconfirmed_turns.pop(turn_fp, None)
            self._replied_fingerprints.add(turn_fp)
            self._stats["replied"] += 1
            if needs_verification:
                self._stats["fallback_replied"] += 1
        linkage = sent_reply_chat_linkage(dialog, name_owner or archive_scope)
        merged_ex_flags = extract_dialog_exchange_details(
            post_dialog_for_flags,
            exchange_result=exchange_result,
            existing=extract_dialog_exchange_details(dialog),
        )
        self._persist_sent_reply(
            candidate_alias=alias,
            candidate_name=linkage["candidate_name"],
            source_name_masked=linkage["source_name_masked"],
            account_key=linkage["account_key"],
            conversation_key=linkage["conversation_key"],
            conversation_id=conv_id,
            candidate_uid=linkage["candidate_uid"],
            job_title=job_title,
            question_summary=question,
            reply_text=full_reply_text,
            needs_verification=needs_verification,
            turn_fingerprint=turn_fp,
            run_id=run_id,
            name_source=dialog,
            name_owner=name_owner,
            exchange_result=exchange_result,
            exchange_flags=merged_ex_flags,
            reply_source="fallback" if needs_verification else "auto_rag",
        )
        self._emit_queue_event(pending_count=0, candidate_label=None)

        if needs_verification:
            log_msg = f"知识库待核实，已向 {alias}（{job_title}）发送保底话术并上报未答问题单"
        else:
            log_msg = f"已自动回复 {alias}（{job_title}）"
        self._log("info", log_msg)

        return {
            "ok": True,
            "preview_only": False,
            "action": "replied",
            "candidate_alias": alias,
            "job_title": job_title,
            "question_summary": llm_client.redact_pii(question)[:160],
            "reply_text": llm_client.redact_pii(full_reply_text),
            "segments": [llm_client.redact_pii(s) for s in segments],
            "needs_verification": needs_verification,
            "exchange": exchange_result,
            "message": llm_client.redact_pii(log_msg),
        }

    # ------------------------------------------------------------------ Public Operations

    def process_unread_round(
        self,
        *,
        trigger: str = "poll",
        run_id: str | None = None,
        max_conversations: int = 6,
        cancel_check_fn: Callable[[], str | None] | None = None,
    ) -> dict[str, Any]:
        """Scan BOSS「消息」unread conversations and reply to all eligible threads in one round."""
        with self.ui_lock:
            if trigger == "standalone_poll":
                self.last_empty_poll = None
            if cancel_check_fn is not None:
                creason = cancel_check_fn()
                if creason:
                    return {
                        "ok": False,
                        "reason": f"cancelled:{creason}",
                        "replied_count": 0,
                        "navigated_chat": False,
                    }

            alert = self._safety_check()
            if alert is not None:
                return {
                    "ok": False,
                    "reason": f"anomaly:{alert.get('code')}",
                    "active_alert": alert,
                    "replied_count": 0,
                    "navigated_chat": False,
                }

            self._prune_pending_retry_conversations()
            self._prune_failed_conversation_cooldowns()
            now = self._monotonic()
            for key, (_, seen) in list(self._manual_turns.items()):
                if now - seen > 1800:
                    self._manual_turns.pop(key, None)
                    self._manual_until.pop(key, None)
                    self._manual_pending.discard(key)
            platform_session = self._platform_reply_session()
            archive_scope = self._chat_archive_scope()
            name_owner = platform_session[0]
            badge_count = 0
            with contextlib.suppress(Exception):
                badge_count = max(0, int(self.boss.read_unread_chat_badge(refresh_state=False) or 0))

            nav_res = self.boss.ensure_chat_page()
            if not nav_res.get("ok"):
                if trigger != "standalone_poll":
                    self._log("warning", f"自动回复切换「消息」页未就绪：{_chat_diagnostic_reason(nav_res.get('reason'))}")
                return {
                    "ok": False,
                    "reason": str(nav_res.get("reason") or "chat_page_unavailable"),
                    "replied_count": 0,
                    "navigated_chat": bool(nav_res.get("navigated")),
                }

            navigated_chat = bool(nav_res.get("navigated")) or nav_res.get("previous_module") != "chat"
            known_titles = self._known_boss_job_titles()
            operation_session = self.operation_counts.observe() if self.operation_counts else None
            name_account = self._read_name_account()
            conversations = self.boss.scan_chat_conversations(
                recover_unread_tab=(badge_count > 0), known_job_titles=known_titles,
            )
            if name_account != self._read_name_account():
                return {"ok": False, "reason": "conversation_account_mismatch", "replied_count": 0}
            if name_account:
                for row in conversations:
                    row["native_account_id"] = name_account
            unread_items = [c for c in conversations if c.get("is_unread")]

            with self._state_lock:
                self._stats["scanned_rounds"] += 1
                self._stats["unread_detected"] += len(unread_items)
                self._last_scan_at = self._clock().astimezone(CN_TZ).strftime("%H:%M:%S")
                rounds = self._stats["scanned_rounds"]
                pending_retry_ids = set(self._pending_retry_conversations.keys())

            if unread_items or pending_retry_ids or badge_count > 0 or trigger != "standalone_poll" or rounds == 1 or rounds % 15 == 0:
                self._log(
                    "info",
                    f"扫描消息列表（{trigger}）：未读红点={badge_count}，可见会话={len(conversations)}，待处理未读={len(unread_items)}",
                )

            # A previous failure may have cleared the badge. Never reuse an old UI element.
            cooldown_skipped_count = 0
            targets: list[dict[str, Any]] = []
            # Standalone polling already sees the inbox. Ignore only an unchanged row,
            # never a new preview, another account, or an explicit recovery attempt.
            if trigger == "standalone_poll":
                now = self._monotonic()
                self._unmapped_rows = {k: due for k, due in self._unmapped_rows.items() if due > now}
            def unmapped_key(row):
                return (platform_session, str(row.get("conversation_id") or ""),
                        str(row.get("job_title") or ""), str(row.get("preview") or row.get("last_message") or ""),
                        str(row.get("unread_count") or ""))
            for row in unread_items:
                if (trigger == "standalone_poll" and row.get("conversation_id")
                        and row.get("conversation_id") not in pending_retry_ids
                        and unmapped_key(row) in self._unmapped_rows):
                    cooldown_skipped_count += 1
                    continue
                if self.manual_cooling(row):
                    key = self._manual_key(row)
                    if key:
                        self._manual_pending.add(key)
                    cooldown_skipped_count += 1
                    continue
                cid = str(row.get("conversation_id") or "").strip()
                if cid in pending_retry_ids:
                    # Treat a retained dot as the same failed attempt until a fresh turn is verified.
                    continue
                if cid and self._is_conversation_in_cooldown(cid):
                    cooldown_skipped_count += 1
                    continue
                targets.append(row)
            target_ids = {str(t.get("conversation_id") or "") for t in targets if t.get("conversation_id")}
            # A conversation opened during the pause may have lost its unread dot.
            # Require the same account and native thread, then revalidate the live turn.
            if self._manual_pending:
                for row in conversations:
                    cid = str(row.get("conversation_id") or "").strip()
                    if (cid and cid not in pending_retry_ids and cid not in target_ids and row.get("native_conversation_id")
                            and not row.get("identity_ambiguous") and not row.get("native_identity_conflict")
                            and self._manual_key(row) in self._manual_pending
                            and not self.manual_cooling(row) and not self._is_conversation_in_cooldown(cid)):
                        targets.append({**row, "_manual_resume": True})
                        target_ids.add(cid)
            if pending_retry_ids:
                now = self._monotonic()
                if self.recovery_due():
                    self._next_recovery_scan = now + 12
                retries = []
                for row in conversations:
                    cid = str(row.get("conversation_id") or "").strip()
                    meta = self._pending_retry_conversations.get(cid)
                    if not meta or cid in target_ids:
                        continue
                    if (meta["session"] != platform_session or meta["row"] != self._retry_row_key(row)
                            or not meta["unique"] or not self._row_safe(row, conversations)):
                        self._review_recovery(cid, meta, "身份或账号不唯一")
                        continue
                    if (self.manual_cooling(row) or self._is_conversation_in_cooldown(cid)
                            or (now < meta["due"] and not row.get("is_selected"))):
                        cooldown_skipped_count += 1
                        continue
                    if not (row.get("is_selected") or meta["anchor"]):
                        # Without a native identifier, never click a read row based solely on its name.
                        if meta["attempts"] >= 2:
                            self._review_recovery(cid, meta, "缺少唯一会话或消息标识")
                        continue
                    retries.append({**row, "_recovery": meta})
                    target_ids.add(cid)
                # Reserve a slot for the oldest eligible retry even under sustained unread traffic.
                retries.sort(key=lambda r: r["_recovery"]["due"])
                targets = retries[:1] + targets + retries[1:]
            all_unread_cooled_down = bool(
                (unread_items or pending_retry_ids) and not targets and cooldown_skipped_count > 0
            )
            if all_unread_cooled_down and trigger != "standalone_poll":
                self._log(
                    "info",
                    f"未读会话处于冷却期（{cooldown_skipped_count} 条），暂不重复切页重试",
                )

            selected_item = next(
                (
                    c
                    for c in conversations
                    if c.get("is_selected")
                    and not c.get("is_unread")
                    and str(c.get("conversation_id") or "") not in target_ids | pending_retry_ids
                ),
                None,
            )
            if (archive_scope or name_owner) and (cancel_check_fn is None or not cancel_check_fn()):
                selected_rows = [row for row in conversations if row.get("is_selected")]
                if len(selected_rows) == 1 and selected_rows[0].get("native_conversation_id") and self._safety_check() is None:
                    current = self._read_dialog_full_history(
                        known_job_titles=known_titles,
                        cancel_check_fn=cancel_check_fn,
                        safety_check_fn=self._safety_check,
                    )
                    if (not selected_rows[0].get("native_identity_conflict")
                            and current.get("native_conversation_id") == selected_rows[0]["native_conversation_id"]
                            and not be._chat_native_conflict(selected_rows[0], current)):
                        self.sync_opened_dialog_history(
                            current,
                            archive_scope=archive_scope,
                            name_owner=name_owner,
                            cancel_check_fn=cancel_check_fn,
                            trigger="selected_poll",
                        )
                        if current.get("ok"):
                            self._observe_chat_name(name_owner, current)
            if selected_item is not None and not targets:
                cur_dlg = self._read_dialog_full_history(
                    known_job_titles=known_titles,
                    cancel_check_fn=cancel_check_fn,
                    safety_check_fn=self._safety_check,
                )
                if cur_dlg.get("ok"):
                    self.sync_opened_dialog_history(
                        cur_dlg,
                        archive_scope=archive_scope,
                        name_owner=name_owner,
                        cancel_check_fn=cancel_check_fn,
                        trigger="selected_idle",
                    )
                if (cur_dlg.get("ok") and not cur_dlg.get("closed") and not self.manual_cooling(cur_dlg)
                        and not str(cur_dlg.get("draft") or "").strip()):
                    msgs = cur_dlg.get("messages") or []
                    cur_cid = str(cur_dlg.get("conversation_id") or "")
                    cur_ack_done = self._has_sent_wechat_ack(
                        str(cur_dlg.get("native_conversation_id") or ""),
                        cur_cid,
                    )
                    if has_unacknowledged_wechat_exchange(cur_dlg, ack_already_sent=cur_ack_done):
                        targets.append(selected_item)
                    elif msgs and msgs[-1].get("role") == "candidate":
                        fp = compute_turn_fingerprint(cur_cid, msgs)
                        if (fp not in self._replied_fingerprints and not self._receipt_locked(cur_dlg, fp)
                                and (self._manual_key(cur_dlg), compute_turn_fingerprint("", msgs)) not in self._exhausted_turns):
                            targets.append(selected_item)

            replied_count = 0
            aborted_reason: str | None = None
            active_alert_out: dict[str, Any] | None = None
            outcomes: list[dict[str, Any]] = []
            # A retained unread badge must not consume the budget for other jobs.
            open_budget = max(1, int(max_conversations))
            for idx, item in enumerate(targets):
                retry = item.get("_recovery")
                if open_budget <= 0 and not item.get("_in_place"):
                    break
                if retry and self._pending_retry_conversations.get(item["conversation_id"]) is not retry:
                    continue
                if cancel_check_fn is not None:
                    creason = cancel_check_fn()
                    if creason:
                        aborted_reason = f"cancelled:{creason}"
                        break
                alert = self._safety_check()
                if alert is not None:
                    aborted_reason = f"anomaly:{alert.get('code')}"
                    active_alert_out = alert
                    break

                cand_name = " ".join(str(item.get("candidate_name") or "").split()).strip()
                row_job = " ".join(str(item.get("job_title") or "").split()).strip()
                row_conv_id = str(item.get("conversation_id") or "").strip()
                alias = mask_candidate_alias(cand_name)
                trace_id = uuid.uuid4().hex[:8]

                has_name = bool(cand_name) and cand_name not in be._PLACEHOLDER_CHAT_CANDIDATE_NAMES
                identity_ok = has_name and bool(row_conv_id) and not item.get("identity_ambiguous")
                diagnostics = item.get("chat_diagnostics") or {}
                self._log_job_diagnostic(
                    trace_id, "conversation_row", ok=bool(identity_ok),
                    reason="ok" if identity_ok else "conversation_identity_incomplete",
                    selected=bool(item.get("is_selected")), unread=bool(item.get("is_unread")),
                    has_name=has_name, has_conversation_id=bool(row_conv_id),
                    identity_ambiguous=bool(item.get("identity_ambiguous")),
                    identity_source=str(item.get("identity_source") or "unknown"),
                    identity_conflict_source=str(item.get("identity_conflict_source") or ""),
                    identity_slot=int(item.get("identity_slot") or 0),
                    has_native_row_id=bool(item.get("native_conversation_id")),
                    title_state=_chat_title_state(row_job),
                    title_source=str(diagnostics.get("title_source") or "none"),
                    title_conflict=bool(item.get("title_conflict")),
                    parser=diagnostics,
                )
                if not identity_ok:
                    self._queue_skipped_handoff(item, platform_session, "conversation_identity_incomplete")
                    outcomes.append(self._skip_technical("conversation_identity_incomplete", row_conv_id))
                    continue

                self._observe_chat_name(name_owner, item)

                if not row_job and item.get("is_selected"):
                    current = self.boss.read_current_chat_dialog(known_job_titles=known_titles)
                    valid, id_reason = be._has_valid_chat_identity(current)
                    same_row = current.get("selected_row_id") == row_conv_id
                    same_name = current.get("candidate_name") == cand_name
                    recovered = bool(current.get("ok") and valid and same_row and same_name)
                    reason = current.get("reason") if not current.get("ok") else id_reason
                    if current.get("ok") and valid and not recovered:
                        reason = "conversation_selection_mismatch"
                    self._log_job_diagnostic(
                        trace_id, "selected_dialog_read", ok=recovered, reason=_chat_diagnostic_reason(reason),
                        same_row=same_row, same_name=same_name, parser=current.get("chat_diagnostics", {}),
                        title_state=_chat_title_state(str(current.get("job_title") or "").strip()),
                    )
                    if recovered:
                        row_job = str(current["job_title"])
                        item = {**item, "job_title": row_job}
                        diagnostics["title_source"] = str((current.get("chat_diagnostics") or {}).get("title_source") or "selected_row")

                if not row_job or row_job in be._PLACEHOLDER_CHAT_JOB_TITLES:
                    self._log_job_diagnostic(
                        trace_id, "job_handoff", ok=False, reason="missing_job_title",
                        title_state=_chat_title_state(row_job), mapping_attempted=False,
                        identity_source=str(item.get("identity_source") or "unknown"),
                        title_source=str(diagnostics.get("title_source") or "none"),
                        title_conflict=bool(item.get("title_conflict")),
                        has_preview=bool(str(item.get("preview") or "").strip()),
                    )
                    self._clear_pending_retry_conversation(row_conv_id)
                    self._queue_skipped_handoff(item, platform_session, "missing_job_title")
                    outcomes.append(self._skip_technical("missing_job_title", row_conv_id))
                    continue

                mapping_info = self._resolve_job_mapping(
                    row_job, trace_id=trace_id, stage="row_mapping", allow_active_fallback=False,
                )
                if not mapping_info.get("mapped"):
                    if retry:
                        self._review_recovery(row_conv_id, retry, "岗位已关闭或映射不可用")
                    self._clear_pending_retry_conversation(row_conv_id)
                    if mapping_info.get("unmapped_reason") == "job_closed":
                        self._log("info", f"跳过已下架岗位会话：{alias}（{row_job}）")
                        continue
                    if trigger == "standalone_poll" and row_conv_id:
                        self._unmapped_rows[unmapped_key(item)] = self._monotonic() + 60
                    # Leave the unread badge and open budget untouched.
                    self._queue_skipped_handoff(item, platform_session,
                                                mapping_info.get("unmapped_reason") or "job_not_mapped")
                    outcomes.append({"ok": True, "action": "skipped",
                                     "reason": mapping_info.get("unmapped_reason") or "job_not_mapped"})
                    continue

                if not mapping_info.get("reply_enabled"):
                    if retry:
                        self._review_recovery(row_conv_id, retry, "岗位已停用自动回复")
                    self._clear_pending_retry_conversation(row_conv_id)
                    self._log("info", f"跳过未启用自动回复的岗位会话：{alias}（{row_job}）")
                    continue

                if cancel_check_fn is not None:
                    creason = cancel_check_fn()
                    if creason:
                        aborted_reason = f"cancelled:{creason}"
                        break

                self._ensure_chat_space()
                if cancel_check_fn is not None and (cancel := cancel_check_fn()):
                    aborted_reason = f"cancelled:{cancel}"
                    break
                if retry and (retry["session"] != self._platform_reply_session()
                              or retry["mapping"] != (mapping_info.get("company_id"), mapping_info.get("job_id"))
                              or name_account != self._read_name_account()):
                    self._review_recovery(row_conv_id, retry, "账号或岗位映射变化")
                    continue
                self._emit_queue_event(pending_count=max(1, len(targets) - idx), candidate_label=f"{alias} · {row_job}")
                self._log("info", f"{'核对待补回复' if retry else '进入未读候选人会话'}：{alias}（{row_job}）")
                if self.manual_cooling(item):
                    cooldown_skipped_count += 1
                    continue
                if item.get("_in_place") or (item.get("is_selected") and not item.get("is_unread")):
                    dialog = self._read_dialog_full_history(
                        known_job_titles=known_titles,
                        cancel_check_fn=cancel_check_fn,
                        safety_check_fn=self._safety_check,
                    )
                else:
                    open_budget -= 1
                    dialog = self.boss.open_chat_conversation(
                        {**item, "require_unread": not (retry or item.get("_manual_resume"))}, known_job_titles=known_titles, cancel_check_fn=cancel_check_fn,
                    )
                    if dialog.get("ok") and callable(getattr(self.boss, "read_full_chat_dialog", None)):
                        full_dlg = self._read_dialog_full_history(
                            known_job_titles=known_titles,
                            cancel_check_fn=cancel_check_fn,
                            safety_check_fn=self._safety_check,
                        )
                        if full_dlg.get("ok") and not be._chat_native_conflict(dialog, full_dlg):
                            dialog = full_dlg
                if not dialog.get("ok"):
                    open_reason = str(dialog.get("reason") or "conversation_switch_timeout")
                    self._log_job_diagnostic(
                        trace_id, "dialog_identity", ok=False, reason=_chat_diagnostic_reason(open_reason),
                        detail_reason=_chat_diagnostic_reason(dialog.get("detail_reason")),
                        parser=dialog.get("chat_diagnostics", {}),
                    )
                    if open_reason.startswith("cancelled:"):
                        aborted_reason = open_reason
                        break
                    if open_reason == "boss_app_error" or open_reason.startswith("anomaly:"):
                        code = open_reason.removeprefix("anomaly:")
                        if open_reason == "boss_app_error":
                            inspection = self.anomaly_monitor.report_boss_app_error(dialog.get("boss_error") or {})
                            alert = inspection.alert.to_dict()
                            self._log("warning", "检测到 BOSS 客户端自身异常弹窗，已暂停自动化")
                        else:
                            alert = self._safety_check()
                        msg = f"BOSS 环境异常（{code}），已冻结自动回复等待人工处理"
                        self._log("warning", msg)
                        aborted_reason = f"anomaly:{code}"
                        active_alert_out = alert
                        outcomes.append({
                            "ok": False, "action": "frozen", "reason": aborted_reason,
                            "candidate_alias": alias, "job_title": row_job, "active_alert": alert, "message": msg,
                        })
                        break
                    issue = dialog.get("detail_reason") or open_reason
                    if issue not in ("chat_editor_missing", "chat_editor_ambiguous"):
                        issue = "conversation_open_failed"
                    detail = dialog.get("detail_reason") or open_reason
                    if detail not in ("resume_overlay_blocked", "conversation_row_not_clickable",
                                      "conversation_switch_timeout", "conversation_not_opened",
                                      "no_open_chat_dialog", "chat_document_missing",
                                      "conversation_identity_incomplete", "foreground_input_deferred",
                                      "missing_job_identity", "chat_editor_missing", "chat_editor_ambiguous",
                                      "conversation_account_mismatch", "conversation_id_mismatch",
                                      "conversation_mismatch", "conversation_selection_mismatch"):
                        detail = _chat_diagnostic_reason(open_reason)
                    if retry:
                        self._review_recovery(row_conv_id, retry, "无法重新打开原会话")
                    self._queue_skipped_handoff(item, platform_session, issue)
                    outcomes.append(self._skip_technical(issue, row_conv_id, open_detail=detail))
                    continue

                # Strict post-open identity verification: dialog MUST match the clicked row item!
                matched_open, mismatch_reason = be._chat_dialog_matches_expected(
                    dialog,
                    expected_name=cand_name,
                    expected_job=row_job,
                    expected_conv_id=row_conv_id,
                    **be._chat_native_expectations(item),
                )
                dlg_job = " ".join(str(dialog.get("job_title") or "").split()).strip()
                self._log_job_diagnostic(
                    trace_id, "dialog_identity", ok=matched_open, reason=_chat_diagnostic_reason(mismatch_reason),
                    title_state=_chat_title_state(dlg_job), title_changed=dlg_job != row_job,
                    has_conversation_id=bool(dialog.get("conversation_id")), parser=dialog.get("chat_diagnostics", {}),
                )
                if not matched_open:
                    if retry:
                        self._review_recovery(row_conv_id, retry, "打开后身份不符")
                        self._queue_skipped_handoff(item, platform_session, "conversation_mismatch")
                        continue
                    if dialog.get("ok") and not dialog.get("native_identity_conflict"):
                        self.sync_opened_dialog_history(
                            dialog,
                            archive_scope=archive_scope,
                            name_owner=name_owner,
                            cancel_check_fn=cancel_check_fn,
                            trigger="opened_mismatch",
                        )
                    self._queue_skipped_handoff(item, platform_session, "conversation_mismatch")
                    outcomes.append(self._skip_technical("conversation_mismatch", row_conv_id))
                    continue

                dlg_conv_id = str(dialog.get("conversation_id") or row_conv_id).strip()
                if retry and not self._can_recover(retry, dialog, mapping_info, platform_session):
                    self._review_recovery(row_conv_id, retry, "消息、草稿或会话状态变化")
                    continue
                prior_review = self._recovery_reviews.get(row_conv_id)
                if prior_review and prior_review["session"] == platform_session:
                    if prior_review.get("snapshot") == self._recovery_snapshot(dialog):
                        outcomes.append({"ok": False, "action": "skipped", "reason": "review_pending"})
                        continue
                    with self._state_lock:
                        self._recovery_reviews.pop(row_conv_id, None)
                sync_start = self._monotonic()
                sync_result = {}
                if not item.get("_in_place"):
                    sync_result = self.sync_opened_dialog_history(
                        dialog,
                        mapping_info=mapping_info,
                        archive_scope=archive_scope,
                        name_owner=name_owner,
                        cancel_check_fn=cancel_check_fn,
                        trigger="recovery" if retry else "unread_open",
                    )
                self._log_job_diagnostic(trace_id, "history_sync", ok=bool((sync_result or {}).get("ok", True)), recovery=bool(retry),
                                         elapsed_ms=int((self._monotonic()-sync_start)*1000))
                self._observe_chat_name(name_owner, dialog)
                if self.manual_cooling(dialog):
                    cooldown_skipped_count += 1
                    outcomes.append({"ok": True, "action": "skipped", "reason": "manual_cooldown"})
                    continue
                self._manual_pending.discard(self._manual_key(dialog))
                if not dlg_job or dlg_job in be._PLACEHOLDER_CHAT_JOB_TITLES:
                    self._clear_pending_retry_conversation(row_conv_id)
                    self._clear_pending_retry_conversation(dlg_conv_id)
                    self._queue_skipped_handoff(item, platform_session, "missing_job_identity")
                    outcomes.append(self._skip_technical("missing_job_identity", row_conv_id, dlg_conv_id))
                    continue

                # Re-resolve mapping if dialog header revealed full (untruncated) job title; NEVER keep stale mapping on miss!
                if dlg_job != row_job:
                    mapping_info = self._resolve_job_mapping(
                        dlg_job, trace_id=trace_id, stage="dialog_mapping", allow_active_fallback=False,
                    )
                    if not mapping_info.get("mapped"):
                        self._clear_pending_retry_conversation(row_conv_id)
                        self._clear_pending_retry_conversation(dlg_conv_id)
                        if mapping_info.get("unmapped_reason") == "job_closed":
                            self._log("info", f"跳过已下架岗位会话：{alias}（{dlg_job}）")
                            continue
                        self._queue_skipped_handoff(item, platform_session, "job_not_mapped")
                        outcomes.append(self._skip_technical("job_not_mapped", row_conv_id, dlg_conv_id))
                        continue
                    if not mapping_info.get("reply_enabled"):
                        self._clear_pending_retry_conversation(row_conv_id)
                        self._clear_pending_retry_conversation(dlg_conv_id)
                        continue

                res = self._execute_dialog_reply(
                    dialog,
                    mapping_info,
                    force=False,
                    preview_only=False,
                    allow_active_mapping_fallback=False,
                    cancel_check_fn=cancel_check_fn,
                    trace_id=trace_id,
                    archive_scope=archive_scope,
                    name_owner=name_owner,
                    run_id=run_id,
                    target_row=item,
                    platform_session=platform_session,
                    operation_session=operation_session,
                )
                outcomes.append(res)
                self._review_skipped_result(item, platform_session, res)
                if res.get("ok") and res.get("action") == "replied":
                    replied_count += 1
                    with self._state_lock:
                        self._recovery_reviews.pop(row_conv_id, None)
                    self._clear_pending_retry_conversation(row_conv_id)
                    self._clear_pending_retry_conversation(dlg_conv_id)
                    self._clear_failed_conversation_cooldown(row_conv_id)
                    self._clear_failed_conversation_cooldown(dlg_conv_id)
                elif res.get("pending_verification") or res.get("sent_texts") or res.get("action") == "unconfirmed":
                    self._review_recovery(row_conv_id, {
                        "candidate_name": cand_name, "job_title": dlg_job, "session": platform_session,
                        "attempts": (retry or {}).get("attempts", 0) + 1,
                        "snapshot": self._recovery_snapshot(dialog),
                    }, "部分发送或回执不明，不再补发")
                elif res.get("action") == "error" and res.get("safe_retry"):
                    msgs = dialog.get("messages") or []
                    native = be._chat_native_expectations(dialog)
                    anchor = any(v for k, v in native.items() if k != "expected_native_account_id")
                    # A generated msg-* id alone cannot distinguish two identical greetings.
                    anchor = anchor or any(m.get("native_id") for m in msgs)
                    unique = self._row_safe(item, conversations)
                    recovery = {
                        "snapshot": self._recovery_snapshot(dialog), "session": platform_session,
                        "mapping": (mapping_info.get("company_id"), mapping_info.get("job_id")),
                        "row": self._retry_row_key(item), "unique": unique,
                        "anchor": anchor and bool(name_account or name_owner),
                        "reason": "云端生成失败" if res.get("reason") == "cloud_generate_failed" else "输入未完成",
                    }
                    self._record_pending_retry_conversation(
                        row_conv_id, candidate_name=cand_name, job_title=dlg_job, question_summary="",
                        reason=res["reason"], name_source=dialog, name_owner=name_owner, recovery=recovery,
                    )
                    pending = self._pending_retry_conversations.get(row_conv_id)
                    if pending and not retry and unique and (res.get("transient") or res.get("reason") != "cloud_generate_failed"):
                        # One retry in the same pane, without another click. All gates run again.
                        self._sleep(0.6)
                        targets.insert(idx+1, {**item, "_in_place": True, "_recovery": pending})
                elif res.get("action") == "error" or res.get("reason") == "conversation_closed":
                    self._review_recovery(row_conv_id, {
                        "candidate_name": cand_name, "job_title": dlg_job, "session": platform_session,
                        "attempts": (retry or {}).get("attempts", 0) + 1,
                        "snapshot": self._recovery_snapshot(dialog),
                    }, "会话关闭" if res.get("reason") == "conversation_closed" else "无法确认可安全重试")
                elif res.get("action") in ("skipped", "manual"):
                    self._clear_pending_retry_conversation(row_conv_id)
                    self._clear_pending_retry_conversation(dlg_conv_id)
                    if res.get("action") == "skipped" and not res.get("technical_skip"):
                        self._clear_failed_conversation_cooldown(row_conv_id)
                        self._clear_failed_conversation_cooldown(dlg_conv_id)

                if res.get("action") == "frozen" or str(res.get("reason") or "").startswith("anomaly:"):
                    aborted_reason = str(res.get("reason") or "anomaly:active")
                    active_alert_out = res.get("active_alert") or self.anomaly_monitor.active_alert_dict()
                    break
                if res.get("action") == "cancelled" or str(res.get("reason") or "").startswith("cancelled:"):
                    aborted_reason = str(res.get("reason") or "cancelled:requested")
                    break

            self._emit_queue_event(pending_count=0, candidate_label=None)
            out: dict[str, Any] = {
                "ok": aborted_reason is None,
                "badge_count": badge_count,
                "scanned_count": len(conversations),
                "unread_count": len(unread_items),
                "replied_count": replied_count,
                "cooldown_skipped_count": cooldown_skipped_count,
                "all_unread_cooled_down": all_unread_cooled_down,
                "navigated_chat": navigated_chat,
                "outcomes": outcomes,
            }
            if aborted_reason is not None:
                out["reason"] = aborted_reason
            if active_alert_out is not None:
                out["active_alert"] = active_alert_out
            return out

    def force_reply_current_dialog(
        self,
        *,
        preview_only: bool = False,
        active_run_id: str | None = None,
    ) -> dict[str, Any]:
        """Force-generate and send (or preview) a reply directly in the currently open BOSS chat dialog."""
        with self.ui_lock:
            clear_res = clear_stale_anomalies_safely(self.anomaly_monitor, run_id=active_run_id)
            if clear_res["cleared_codes"]:
                self._log("info", f"已自动清理残留异常状态：{', '.join(clear_res['cleared_codes'])}")
            if not clear_res["ok"]:
                alert = clear_res["active_alert"] or {}
                code = str(alert.get("code") or "anomaly_active")
                msg = f"检测到未解除的真实异常/人机验证（{alert.get('title') or code}），已按安全红线保持冻结"
                self._log("warning", msg)
                return {
                    "ok": False,
                    "action": "frozen",
                    "reason": f"anomaly_active:{code}",
                    "active_alert": alert,
                    "cleared_anomalies": clear_res["cleared_codes"],
                    "message": msg,
                }

            state_info = self.boss.detect_state(ax_timeout_s=0.4)
            if state_info.get("state") != "workbench_ready":
                msg = f"BOSS 客户端当前未就绪（{state_info.get('state')}），请先登录并打开聊天对话框"
                self._log("warning", msg)
                return {
                    "ok": False,
                    "action": "error",
                    "reason": f"boss_not_ready:{state_info.get('state')}",
                    "cleared_anomalies": clear_res["cleared_codes"],
                    "message": msg,
                }

            platform_session = self._platform_reply_session()
            self._ensure_chat_space()
            archive_scope = "" if preview_only else self._chat_archive_scope()
            name_owner = platform_session[0]
            operation_session = self.operation_counts.observe() if self.operation_counts and not preview_only else None
            trace_id = uuid.uuid4().hex[:8]
            if preview_only:
                dialog = self.boss.read_current_chat_dialog(known_job_titles=self._known_boss_job_titles())
            else:
                dialog = self._read_dialog_full_history(
                    known_job_titles=self._known_boss_job_titles(),
                    safety_check_fn=self._safety_check,
                )
            valid_id, id_reason = be._has_valid_chat_identity(dialog)
            self._log_job_diagnostic(
                trace_id, "force_dialog_read", ok=bool(dialog.get("ok") and valid_id),
                reason=_chat_diagnostic_reason(id_reason if dialog.get("ok") else dialog.get("reason")),
                title_state=_chat_title_state(str(dialog.get("job_title") or "").strip()),
                has_conversation_id=bool(dialog.get("conversation_id")), parser=dialog.get("chat_diagnostics", {}),
            )
            if not dialog.get("ok"):
                msg = str(
                    dialog.get("message")
                    or "未读取到当前打开的 BOSS 聊天对话框，请先在 BOSS「消息」页点开目标候选人对话"
                )
                self._log("warning", msg)
                if not preview_only and str(dialog.get("reason") or "").startswith("conversation_"):
                    self._queue_skipped_handoff(dialog, platform_session, dialog["reason"])
                return {
                    "ok": False,
                    "action": "skipped" if str(dialog.get("reason") or "").startswith("conversation_") else "error",
                    "reason": str(dialog.get("reason") or "no_open_chat_dialog"),
                    "cleared_anomalies": clear_res["cleared_codes"],
                    "message": msg,
                }

            mapping_info = self._resolve_job_mapping(
                str(dialog.get("job_title") or ""),
                allow_active_fallback=False,
                trace_id=trace_id,
            )
            if not preview_only:
                self.sync_opened_dialog_history(
                    dialog,
                    mapping_info=mapping_info,
                    archive_scope=archive_scope,
                    name_owner=name_owner,
                    trigger="force_dialog_open",
                )
            if not valid_id or not mapping_info.get("mapped"):
                reason = id_reason if not valid_id else str(mapping_info.get("unmapped_reason") or "job_not_mapped")
                if not preview_only:
                    self._queue_skipped_handoff(dialog, platform_session, reason)
                msg = "当前会话身份或岗位映射无法确认，已跳过，未发送"
                self._log("warning", f"{msg}（{reason}）")
                return {
                    "ok": False, "action": "skipped", "reason": reason, "message": msg,
                    "cleared_anomalies": clear_res["cleared_codes"],
                    "candidate_name": self._dialog_display_name(name_owner, dialog) if valid_id else "",
                }
            res = self._execute_dialog_reply(
                dialog,
                mapping_info,
                force=True,
                preview_only=preview_only,
                allow_active_mapping_fallback=False,
                trace_id=trace_id,
                archive_scope=archive_scope,
                name_owner=name_owner,
                run_id=active_run_id or self._latest_run_id,
                platform_session=platform_session,
                operation_session=operation_session,
            )
            if not preview_only:
                self._review_skipped_result(dialog, platform_session, res)
            res["cleared_anomalies"] = clear_res["cleared_codes"]
            res["candidate_name"] = self._dialog_display_name(name_owner, dialog)
            return res

    # ------------------------------------------------------------------ Standalone Background Hosting

    def is_standalone_active_or_stopping(self) -> bool:
        with self._state_lock:
            return bool(self._standalone_state != "idle" or (self._thread is not None and self._thread.is_alive()))

    def note_combined_run(self, run_id: str) -> None:
        with self._state_lock:
            self._latest_run_id = run_id

    def _reply_active_seconds(self) -> float:
        # Called with _state_lock held. Keep fractional seconds across pauses.
        if self._reply_running_since is None:
            return self._reply_elapsed
        return self._reply_elapsed + max(0.0, self._monotonic() - self._reply_running_since)

    def _pause_standalone_locked(self) -> None:
        self._reply_elapsed = self._reply_active_seconds()
        self._reply_running_since = None
        self._pause_event.set()
        self._standalone_state = "paused"

    def status(self, *, combined_active: bool = False) -> dict[str, Any]:
        session = self._platform_reply_session()
        with self._state_lock:
            st = self._standalone_state
            stopping = bool(st == "idle" and self._thread is not None and self._thread.is_alive())
            effective_state = "combined" if (combined_active and st == "idle") else st
            return {
                "ok": True,
                "state": effective_state,
                "recovery_items": self._recovery_items(session),
                "latest_run_id": self._latest_run_id,
                "standalone_state": st,
                "active_seconds": int(self._reply_active_seconds()) if st != "idle" else 0,
                "stopping": stopping,
                "combined_active": bool(combined_active),
                "poll_interval_sec": self.poll_interval_s,
                "last_scan_at": self._last_scan_at,
                "last_activity": self._last_activity,
                "active_candidate_label": self._active_candidate_label,
                "stats": dict(self._stats),
            }

    def start_standalone(self, *, elapsed_before: int = 0) -> dict[str, Any]:
        stale_thread: threading.Thread | None = None
        with self._state_lock:
            if (
                self._thread is not None
                and self._thread.is_alive()
                and self._run_cancel_event is not None
                and self._run_cancel_event.is_set()
            ):
                stale_thread = self._thread
        if stale_thread is not None and stale_thread is not threading.current_thread():
            stale_thread.join(timeout=0.05)

        with self.anomaly_monitor.hosting_transition(), self._state_lock:
            live_thread = self._thread is not None and self._thread.is_alive()
            token_active = self._run_cancel_event is not None and not self._run_cancel_event.is_set()
            if live_thread:
                if self._standalone_state == "running" and token_active:
                    return self.status()
                if self._standalone_state == "paused" and token_active:
                    self._pause_event.clear()
                    self._reply_running_since = self._monotonic()
                    self._standalone_state = "running"
                    self._wake_event.set()
                    self._log("info", "已恢复独立自动回复托管监听")
                    return self.status()
                # Previous thread has been cancelled via stop_standalone() but is still exiting — refuse second thread!
                if self._run_cancel_event is not None:
                    self._run_cancel_event.set()
                st = self.status()
                st["ok"] = False
                st["reason"] = "previous_worker_still_stopping"
                st["stopping"] = True
                st["message"] = "上一轮自动回复线程正在安全退出中，请稍候再试"
                return st

            # Allocate a brand-new per-run cancellation event (NEVER clear() an old run's Event!)
            run_cancel = threading.Event()
            self._latest_run_id = uuid.uuid4().hex
            self._run_cancel_event = run_cancel
            if self.hosting_stop_event is not None and self.hosting_stop_event.is_set():
                run_cancel.set()
            self._pause_event.clear()
            self._wake_event.clear()
            self._reply_elapsed = float(elapsed_before)
            self._reply_running_since = self._monotonic()
            self._standalone_state = "running"
            t = threading.Thread(
                target=self._standalone_worker,
                args=(run_cancel, self._latest_run_id),
                name="electron-auto-reply-loop",
                daemon=True,
            )
            self._thread = t
            t.start()
        self._log("info", f"已启动独立自动回复托管 v{self.app_version}：高频监听 BOSS「消息」未读红点与候选人新消息")
        self._emit_queue_event(pending_count=0, candidate_label=None)
        return self.status()

    def pause_standalone(self) -> dict[str, Any]:
        with self.anomaly_monitor.hosting_transition(), self._state_lock:
            if self._standalone_state == "running":
                self._pause_standalone_locked()
                self._wake_event.set()
                self._log("info", "独立自动回复托管已暂停")
        self._emit_queue_event(pending_count=0, candidate_label=None)
        return self.status()

    def resume_standalone(self) -> dict[str, Any]:
        return self.start_standalone()

    hosting_stop_event: threading.Event | None = None

    def signal_stop(self) -> None:
        # No UI/transition lock or join on the urgent control path.
        cancel = self._run_cancel_event
        if cancel is not None:
            cancel.set()
        self._wake_event.set()

    def stop_standalone(self, *, join_timeout: float = 2.0) -> dict[str, Any]:
        t: threading.Thread | None = None
        with self.anomaly_monitor.hosting_transition(), self._state_lock:
            was_active = self._standalone_state != "idle" or (self._thread is not None and self._thread.is_alive())
            if self._run_cancel_event is not None:
                self._run_cancel_event.set()
            self._pause_event.clear()
            self._wake_event.set()
            self._standalone_state = "idle"
            t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=max(0.05, float(join_timeout)))
        with self._state_lock:
            if self._thread is t and (t is None or not t.is_alive()):
                self._thread = None
        if was_active:
            self._log("info", "独立自动回复托管已终止")
        self._emit_queue_event(pending_count=0, candidate_label=None)
        return self.status()

    def _standalone_worker(self, run_cancel: threading.Event, run_id: str) -> None:
        current = threading.current_thread()

        def _check_cancel() -> str | None:
            if run_cancel.is_set():
                return "standalone_stopped"
            with self._state_lock:
                if self._thread is not current:
                    return "standalone_superseded"
                if self._pause_event.is_set() or self._standalone_state != "running":
                    return "standalone_paused"
            return None

        try:
            while not run_cancel.is_set():
                with self._state_lock:
                    if self._thread is not current:
                        break
                    is_paused = self._pause_event.is_set() or self._standalone_state == "paused"
                if is_paused:
                    self._wake_event.wait(timeout=0.4)
                    self._wake_event.clear()
                    continue
                try:
                    res = self.process_unread_round(
                        trigger="standalone_poll",
                        run_id=run_id,
                        cancel_check_fn=_check_cancel,
                    )
                    if run_cancel.is_set():
                        break
                    if res.get("ok") and res.get("badge_count") == 0 and res.get("unread_count") == 0 and not res.get("outcomes"):
                        self.last_empty_poll = time.monotonic()
                    if str(res.get("reason") or "").startswith("anomaly:"):
                        with self._state_lock:
                            if not run_cancel.is_set() and self._thread is current:
                                self._pause_standalone_locked()
                        self._log("warning", f"自动回复检测到异常冻结，已自动暂停：{res.get('reason')}")
                        self._emit_queue_event(pending_count=0, candidate_label=None)
                except Exception as exc:
                    if run_cancel.is_set():
                        break
                    self._log("warning", f"自动回复轮询异常：{type(exc).__name__}")
                if run_cancel.is_set():
                    break
                self._wake_event.wait(timeout=self.poll_interval_s)
                self._wake_event.clear()
        finally:
            with self._state_lock:
                if self._thread is current:
                    self._thread = None
                    if run_cancel.is_set():
                        self._standalone_state = "idle"
