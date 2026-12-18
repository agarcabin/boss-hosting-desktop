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
import state_paths  # noqa: E402
import updater  # noqa: E402

CN_TZ = timezone(timedelta(hours=8))

WECHAT_GUIDANCE_RE = re.compile(
    r"加微|加微信|加个?微信|加下微信|加一下微信|加我的?微信|加上微信|"
    r"换微信|换个?微信|换一下微信|交换微信|互换微信|"
    r"微信号|发微信|发个?微信|微信发|微信聊|微信联系|微信沟通|微信上|在微信|"
    r"绿泡泡|加个?[vV]|加下[vV]|加[vV][xX]?|留个?[vV]|留微信|[vV]上(?:聊|联系)|(?<![A-Za-z])[vVwW][xX](?![A-Za-z])|"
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


def detect_dialog_exchange_flags(
    dialog: dict[str, Any] | None,
    *,
    exchange_result: dict[str, Any] | None = None,
    existing: dict[str, Any] | None = None,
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

            contacts = extract_contacts(all_items)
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
    "foreground_input_deferred",
    "conversation_mismatch", "conversation_candidate_mismatch", "conversation_job_mismatch",
    "conversation_account_mismatch",
    "conversation_id_mismatch", "missing_candidate_identity", "missing_job_identity",
    "missing_conversation_id", "anomaly:human_verification_required", "anomaly:login_expired",
    "boss_app_error", "anomaly:boss_app_error", "boss_error_dialog_blocks_chat_pane",
    "send_receipt_unconfirmed", "conversation_changed_during_send",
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
        self._standalone_state: str = "idle"  # "idle" | "running" | "paused"
        self._run_cancel_event: threading.Event | None = None
        self._pause_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._replied_fingerprints: set[str] = set()
        self._unconfirmed_turns: dict[str, dict[str, Any]] = {}
        self._pending_retry_conversations: dict[str, dict[str, Any]] = {}
        self._pending_retry_ttl_s: float = 600.0
        self._pending_retry_max_attempts: int = 3
        self._failed_conversation_cooldowns: dict[str, dict[str, Any]] = {}
        self._failed_conversation_cooldown_s: float = 75.0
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
        self._load_persisted_fingerprints()

    # ------------------------------------------------------------------ Persistence & Logging

    def _open_preferences(self):
        import preferences

        return preferences.Preferences(root=self.reply_prefs_root)

    def _open_store(self):
        import engine as reply_engine

        return reply_engine.Store(self.reply_db_path)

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
        flags: dict[str, bool],
        record_owner: str = "",
        wechat_ack_sent: bool = False,
    ) -> None:
        clean_keys = [str(k or "").strip() for k in keys if str(k or "").strip()]
        if not clean_keys:
            return
        if not any(flags.values()) and not wechat_ack_sent:
            return
        if wechat_ack_sent:
            with self._state_lock:
                for k in clean_keys:
                    self._wechat_ack_sent_convs.add(k)
        try:
            prefs = self._open_preferences()
            ex_map = prefs.data.setdefault("conversation_exchange_status", {})
            if not isinstance(ex_map, dict):
                ex_map = {}
                prefs.data["conversation_exchange_status"] = ex_map
            changed = False
            for k in clean_keys:
                prev = ex_map.get(k) if isinstance(ex_map.get(k), dict) else {}
                updated = {
                    "wechat_exchanged": bool(prev.get("wechat_exchanged")) or bool(flags.get("wechat_exchanged")),
                    "phone_exchanged": bool(prev.get("phone_exchanged")) or bool(flags.get("phone_exchanged")),
                    "resume_exchanged": bool(prev.get("resume_exchanged")) or bool(flags.get("resume_exchanged")),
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
            if isinstance(sent_list, list) and any(flags.values()):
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

    def _emit_queue_event(self, *, pending_count: int = 0, candidate_label: str | None = None) -> None:
        with self._state_lock:
            self._active_candidate_label = candidate_label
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
        if latched is not None and latched.get("requires_manual_resume"):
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
        if latched is not None and latched.get("requires_manual_resume"):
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
            m.get("job_id") != active_map.get("job_id") for m in raw_candidates if isinstance(m, dict)
        )
        if active_included:
            raw_candidates.insert(0, active_map)

        candidates = [
            m for m in raw_candidates
            if isinstance(m, dict)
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
        candidate_uid: str | None = None,
        run_id: str | None = None,
        name_source: dict[str, Any] | None = None,
        name_owner: str = "",
        exchange_result: dict[str, Any] | None = None,
        exchange_flags: dict[str, bool] | None = None,
    ) -> None:
        now_dt = self._clock().astimezone()
        now_cn = now_dt.astimezone(CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        sent_at_iso = now_dt.replace(microsecond=0).isoformat()
        record_id = f"reply-{uuid.uuid4().hex[:12]}"
        if name_source is not None:
            self._observe_chat_name(name_owner, name_source, record=record_id)
        record_owner = self._business_record_owner(name_owner, name_source)
        resolved_flags = detect_dialog_exchange_flags(
            name_source,
            exchange_result=exchange_result,
            existing=exchange_flags,
        )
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
                    "candidate_uid": candidate_uid or None,
                    "job_title": str(job_title or ""),
                    "question_summary": llm_client.redact_pii(question_summary)[:160],
                    "reply_text": llm_client.redact_pii(reply_text)[:260],
                    "knowledge_track": track_label,
                    "needs_verification": bool(needs_verification),
                    "turn_fingerprint": turn_fingerprint,
                    "wechat_exchanged": bool(resolved_flags.get("wechat_exchanged")),
                    "phone_exchanged": bool(resolved_flags.get("phone_exchanged")),
                    "resume_exchanged": bool(resolved_flags.get("resume_exchanged")),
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
            keys=[conversation_key or "", candidate_uid or ""],
            flags=resolved_flags,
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
                if "candidate_name" in handoff_cols:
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

    def _capture_chat_archive(self, scope, dialog, *, cancel_check_fn=None, automatic_ids=()) -> int:
        if not scope or not can_archive_chat_dialog(dialog):
            return 0
        try:
            if (cancel_check_fn is not None and cancel_check_fn()) or self._safety_check() is not None:
                return 0
            return int(self.platform_client.capture_chat_archive(scope, dialog, automatic_ids=automatic_ids) or 0)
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
            time_anchor = sent_at or sent_at_text or ""

            if native_id:
                seed = f"{conv_id}|native|{native_id}"
            else:
                occ_key = (role, kind, norm_content, time_anchor)
                occ_idx = occ_counts.get(occ_key, 0)
                occ_counts[occ_key] = occ_idx + 1
                seed = f"{conv_id}|seq:{occ_idx}|{role}|{kind}|{norm_content}|{time_anchor}"
            client_msg_id = "boss-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]

            is_auto = bool(
                (native_id and native_id in auto_id_set)
                or (role == "recruiter" and kind == "text" and norm_content in sent_norm_set)
            )
            if role == "candidate":
                sent_status = "received"
                source = "manual"
            elif is_auto:
                sent_status = "sent"
                source = "auto_rag"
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

        with contextlib.suppress(Exception):
            obs_flags = detect_dialog_exchange_flags(dialog)
            if any(obs_flags.values()):
                obs_owner = self._business_record_owner(name_owner or self._candidate_name_scope(), dialog)
                obs_linkage = sent_reply_chat_linkage(dialog, name_owner or archive_scope or self._candidate_name_scope())
                self._update_conversation_exchange_flags(
                    keys=[
                        str(obs_linkage.get("conversation_key") or ""),
                        str(obs_linkage.get("candidate_uid") or ""),
                        str(dialog.get("native_conversation_id") or ""),
                        str(dialog.get("conversation_id") or ""),
                    ],
                    flags=obs_flags,
                    record_owner=obs_owner,
                )

        d06_captured = 0
        d06_eligible = bool(archive_scope and can_archive_chat_dialog(dialog))
        if d06_eligible:
            d06_captured = self._capture_chat_archive(
                archive_scope,
                dialog,
                cancel_check_fn=cancel_check_fn,
                automatic_ids=automatic_ids,
            )

        raw_all = list(dialog.get("all_messages") or dialog.get("archive_messages") or dialog.get("messages") or [])
        d06_covers_all = bool(
            d06_eligible
            and raw_all
            and all(bool(str(m.get("native_id") or "").strip()) for m in raw_all if isinstance(m, dict))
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
            conv_id = (
                str(dialog.get("native_conversation_id") or "").strip()
                or str(dialog.get("selected_row_id") or "").strip()
                or str(dialog.get("conversation_id") or "").strip()
            )
            payload_msgs = self._build_full_ingest_messages(
                dialog,
                conv_id=conv_id or "conv-unknown",
                automatic_ids=automatic_ids,
                sent_reply_texts=sent_reply_texts,
            )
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
                try:
                    resp = pc.ingest_chat(
                        exact_name,
                        payload_msgs,
                        candidate_uid=candidate_uid,
                        company_id=company_id,
                        job_id=job_id,
                        job_title=job_title,
                        enqueue_on_failure=True,
                        candidate_owner=name_owner or self._candidate_name_scope(),
                    )
                    ingest_called = True
                    ingest_count = len(payload_msgs)
                    ingest_queued = bool(isinstance(resp, dict) and resp.get("queued"))
                except Exception as exc:
                    diag = platform_mod.format_platform_error_diag(exc)
                    ingest_error = diag
                    self._log("warning", f"全量聊天记录上传异常（trigger={trigger}）：{diag}")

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

    def _prune_pending_retry_conversations(self) -> None:
        now_m = self._monotonic()
        with self._state_lock:
            expired = [
                cid
                for cid, meta in self._pending_retry_conversations.items()
                if (now_m - float(meta.get("updated_at") or 0.0)) > self._pending_retry_ttl_s
            ]
            for cid in expired:
                self._pending_retry_conversations.pop(cid, None)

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
    ) -> None:
        cid = str(conversation_id or "").strip()
        if not cid:
            return
        alias = mask_candidate_alias(candidate_name)
        escalate_handoff = False
        with self._state_lock:
            prev = self._pending_retry_conversations.get(cid)
            attempts = int((prev or {}).get("attempts") or 0) + 1
            if attempts >= self._pending_retry_max_attempts:
                self._pending_retry_conversations.pop(cid, None)
                self._stats["handoffs"] += 1
                escalate_handoff = True
            else:
                self._pending_retry_conversations[cid] = {
                    "conversation_id": cid,
                    "candidate_name": candidate_name,
                    "job_title": job_title,
                    "attempts": attempts,
                    "last_reason": reason,
                    "updated_at": self._monotonic(),
                }
        if escalate_handoff:
            self._persist_handoff(
                conversation_id=cid,
                candidate_alias=alias,
                job_title=job_title,
                question_summary=question_summary,
                reason=f"已读会话自动重试达到上限（{reason}），转人工跟进",
                name_source=name_source,
                name_owner=name_owner,
            )
            self._log("warning", f"会话 {alias}（{job_title}）重试已达上限，已转人工跟进")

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

    def _execute_dialog_reply(
        self,
        dialog: dict[str, Any],
        mapping_info: dict[str, Any],
        *,
        force: bool = False,
        preview_only: bool = False,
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
                "action": "manual",
                "reason": str(mapping_info.get("unmapped_reason") or "job_mapping_required"),
                "message": "当前会话未解析到明确岗位映射，已转人工处理",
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
            return {"ok": False, "action": "manual", "reason": id_reason, "message": msg}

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

        if draft and not preview_only:
            log_request(ok=False, reason="human_draft_present")
            msg = f"检测到聊天输入框内已有人工草稿（{alias}），为避免误发已保留草稿"
            self._log("warning", msg)
            return {"ok": False, "action": "manual", "reason": "human_draft_present", "message": msg}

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
            if not send_res.get("ok"):
                err_reason = str(send_res.get("reason") or "send_failed")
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
            self._update_conversation_exchange_flags(
                keys=[*conv_ack_keys, str(linkage_pre.get("candidate_uid") or "")],
                flags=ack_flags,
                record_owner=rec_owner_ack,
                wechat_ack_sent=True,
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
                candidate_uid=linkage_pre["candidate_uid"],
                job_title=job_title,
                question_summary="[已交换微信]",
                reply_text=ack_reply,
                needs_verification=False,
                turn_fingerprint=ack_fp,
                run_id=run_id,
                name_source=dialog,
                name_owner=name_owner,
                exchange_flags=ack_flags,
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

        turn_fp = compute_turn_fingerprint(conv_id, clean_messages)
        if not force and not preview_only:
            if turn_fp in self._replied_fingerprints:
                log_request(ok=False, reason="already_replied_turn")
                return {
                    "ok": False,
                    "action": "skipped",
                    "reason": "already_replied_turn",
                    "message": f"会话 {alias} 当前轮次已回复过，防重跳过",
                }
            if turn_fp in self._unconfirmed_turns:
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
        request = {
            "conversation_id": conv_id,
            "snapshot": snapshot,
            "force_reply": bool(force),
            "preview_only": bool(preview_only),
            "defer_side_effects": True,
            "allow_active_mapping_fallback": bool(allow_active_mapping_fallback),
            "platform_job_id": mapping_info.get("job_id"),
            "platform_company_id": mapping_info.get("company_id"),
            "wechat_already_requested": bool(exchange_counts.get("wechat")),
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
                gen_result = dict(cloud_cli.generate(request) or {})
                # In explicit force-current-dialog mode, never silently skip courtesy/greeting openers ("您好")
                if (force and gen_result.get("action") == "skip"
                        and session_is_current()
                        and hasattr(cloud_cli, "_generate_via_platform_knowledge")):
                    if cloud_cli.use_platform_knowledge():
                        gen_result = dict(cloud_cli._generate_via_platform_knowledge(request) or {})
            except Exception as exc:
                self._log_job_diagnostic(trace_id, "cloud_generate", ok=False, reason="cloud_generate_failed")
                err_msg = f"云端知识库生成回复失败（{alias}）：{llm_client.redact_pii(str(exc))[:120]}"
                self._log("error", "云端知识库生成回复失败")
                return {
                    "ok": False,
                    "action": "error",
                    "reason": f"cloud_generate_failed:{exc}",
                    "question_summary": llm_client.redact_pii(question)[:160],
                    "message": err_msg,
                }

            action = str(gen_result.get("action") or "manual")
            self._log_job_diagnostic(
                trace_id, "cloud_generate", ok=True, outcome=action if action in {"reply", "skip"} else "manual",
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
                matched, reason = be._chat_dialog_matches_expected(
                    current, expected_name=candidate_name, expected_job=job_title,
                    expected_conv_id=pane_conversation_id, require_native_ids=True, **native_identity,
                )
                if target_row and be._chat_native_conflict(target_row, current):
                    matched, reason = False, "conversation_id_mismatch"
                if not current.get("ok") or not matched:
                    return {
                        "ok": False,
                        "action": "manual",
                        "reason": (current.get("reason") or reason) if not current.get("ok") else reason,
                        "message": "回复生成期间会话身份发生变化，已转人工处理",
                    }

            if action == "skip":
                skip_reason = str(gen_result.get("reason") or "skipped_by_policy")
                with self._state_lock:
                    self._stats["skipped"] += 1
                self._replied_fingerprints.add(turn_fp)
                self._log("info", f"会话 {alias} 无需自动追发")
                return {"ok": True, "action": "skipped", "reason": skip_reason, "candidate_alias": alias, "job_title": job_title}

            if action != "reply":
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
                self._log("warning", f"已转人工接管 {alias}（{job_title}）")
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

            segments = balance_reply_segments(segments, max_segments=3)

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
            if not send_res.get("ok"):
                err_reason = str(send_res.get("reason") or "send_failed")
                partial_sent = list(send_res.get("sent_texts") or [])
                pending_verification = (
                    bool(send_res.get("pending_verification"))
                    or bool(send_res.get("submit_unconfirmed"))
                    or err_reason == "send_receipt_unconfirmed"
                    or bool(partial_sent)
                )
                if pending_verification:
                    with self._state_lock:
                        self._unconfirmed_turns[turn_fp] = {
                            "conversation_id": conv_id,
                            "candidate_alias": alias,
                            "job_title": job_title,
                            "reason": err_reason,
                            "sent_texts": partial_sent,
                            "recorded_at": self._monotonic(),
                        }
                        self._stats["handoffs"] += 1
                    self._persist_handoff(
                        conversation_id=conv_id,
                        candidate_alias=alias,
                        job_title=job_title,
                        question_summary=question,
                        reason=f"发送回执待人工核对（{err_reason}），已锁定该轮防重避免重复发信",
                        name_source=dialog,
                        name_owner=name_owner,
                    )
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
                if not pending_verification and err_reason in (
                    "conversation_changed_before_send", "conversation_changed_before_submit",
                    "conversation_selection_mismatch", "conversation_account_mismatch",
                    "conversation_identity_ambiguous",
                ):
                    detail = _chat_diagnostic_reason(send_res.get("detail_reason") or err_reason)
                    self._log_job_diagnostic(trace_id, "before_send", ok=False, reason=detail)
                    msg = "发送前无法重新确认会话身份，已转人工处理"
                    self._log("warning", msg)
                    with self._state_lock:
                        self._stats["handoffs"] += 1
                    self._persist_handoff(
                        conversation_id=conv_id, candidate_alias=alias, job_title=job_title,
                        question_summary=question, reason=msg, name_source=dialog, name_owner=name_owner,
                    )
                    reason = detail if dialog.get("pane_native_conversation_id") and detail != "other" else err_reason
                    return {"ok": False, "action": "manual", "reason": reason, "message": msg}
                msg = f"发送回复未确认成功（{alias}）：{err_reason}"
                self._log("warning", f"发送回复未确认成功（{alias}）：{_chat_diagnostic_reason(err_reason)}")
                return {
                    "ok": False,
                    "action": "unconfirmed" if pending_verification else "error",
                    "reason": err_reason,
                    "sent_texts": partial_sent,
                    "pending_verification": pending_verification,
                    "candidate_alias": alias,
                    "job_title": job_title,
                    "question_summary": llm_client.redact_pii(question)[:160],
                    "reply_text": llm_client.redact_pii(full_reply_text),
                    "message": msg,
                }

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
                        post_dialog,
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
        merged_ex_flags = detect_dialog_exchange_flags(
            post_dialog_for_flags,
            exchange_result=exchange_result,
            existing=detect_dialog_exchange_flags(dialog),
        )
        self._persist_sent_reply(
            candidate_alias=alias,
            candidate_name=linkage["candidate_name"],
            source_name_masked=linkage["source_name_masked"],
            account_key=linkage["account_key"],
            conversation_key=linkage["conversation_key"],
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

            # Retry a previously opened thread only while it remains selected.
            cooldown_skipped_count = 0
            targets: list[dict[str, Any]] = []
            for row in unread_items:
                cid = str(row.get("conversation_id") or "").strip()
                if cid and self._is_conversation_in_cooldown(cid):
                    cooldown_skipped_count += 1
                    continue
                targets.append(row)
            target_ids = {str(t.get("conversation_id") or "") for t in targets if t.get("conversation_id")}
            if pending_retry_ids:
                for conv_row in conversations:
                    cid = str(conv_row.get("conversation_id") or "").strip()
                    if cid and conv_row.get("is_selected") and cid in pending_retry_ids and cid not in target_ids:
                        if self._is_conversation_in_cooldown(cid):
                            cooldown_skipped_count += 1
                            continue
                        targets.append(conv_row)
                        target_ids.add(cid)
            all_unread_cooled_down = bool(
                (unread_items or pending_retry_ids) and not targets and cooldown_skipped_count > 0
            )
            if all_unread_cooled_down and trigger != "standalone_poll":
                self._log(
                    "info",
                    f"未读会话处于失败冷却退避中（{cooldown_skipped_count} 条），暂不重复切页重试",
                )

            selected_item = next(
                (
                    c
                    for c in conversations
                    if c.get("is_selected")
                    and not c.get("is_unread")
                    and str(c.get("conversation_id") or "") not in target_ids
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
                if cur_dlg.get("ok") and not cur_dlg.get("closed") and not str(cur_dlg.get("draft") or "").strip():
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
                        if fp not in self._replied_fingerprints and fp not in self._unconfirmed_turns:
                            targets.append(selected_item)

            replied_count = 0
            aborted_reason: str | None = None
            active_alert_out: dict[str, Any] | None = None
            outcomes: list[dict[str, Any]] = []
            for idx, item in enumerate(targets[: max(1, int(max_conversations))]):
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
                    msg = f"会话列表项缺少稳定身份标识（{alias}），已转人工处理"
                    self._log("warning", msg)
                    outcomes.append({"ok": False, "action": "manual", "reason": "conversation_identity_incomplete", "message": msg})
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
                    with self._state_lock:
                        self._stats["handoffs"] += 1
                    msg = "会话缺少职位标题，禁止静默回退其他岗位映射，已转人工处理"
                    self._persist_handoff(
                        conversation_id=row_conv_id,
                        candidate_alias=alias,
                        job_title="未识别岗位",
                        question_summary=str(item.get("preview") or item.get("snippet") or "")[:160],
                        reason="会话缺少岗位标题，禁止串岗自动回复",
                        name_source=item,
                        name_owner=name_owner,
                    )
                    self._log("warning", msg)
                    outcomes.append({"ok": False, "action": "manual", "reason": "missing_job_title", "candidate_alias": alias, "message": msg})
                    continue

                mapping_info = self._resolve_job_mapping(
                    row_job, trace_id=trace_id, stage="row_mapping", allow_active_fallback=False,
                )
                if not mapping_info.get("mapped"):
                    self._clear_pending_retry_conversation(row_conv_id)
                    if mapping_info.get("unmapped_reason") == "job_closed":
                        self._log("info", f"跳过已下架岗位会话：{alias}（{row_job}）")
                        continue
                    with self._state_lock:
                        self._stats["handoffs"] += 1
                    msg = f"会话 {alias}（{row_job}）未匹配到明确云端岗位映射，禁止回退默认岗位，已转人工处理"
                    self._persist_handoff(
                        conversation_id=row_conv_id,
                        candidate_alias=alias,
                        job_title=row_job,
                        question_summary=str(item.get("preview") or item.get("snippet") or "")[:160],
                        reason=f"岗位「{row_job}」未绑定云端映射，禁止串岗自动回复",
                        name_source=item,
                        name_owner=name_owner,
                    )
                    self._log("warning", msg)
                    outcomes.append({"ok": False, "action": "manual", "reason": "job_not_mapped", "candidate_alias": alias, "job_title": row_job, "message": msg})
                    continue

                if not mapping_info.get("reply_enabled"):
                    self._clear_pending_retry_conversation(row_conv_id)
                    self._log("info", f"跳过未启用自动回复的岗位会话：{alias}（{row_job}）")
                    continue

                if cancel_check_fn is not None:
                    creason = cancel_check_fn()
                    if creason:
                        aborted_reason = f"cancelled:{creason}"
                        break

                was_unread_or_retry = bool(item.get("is_unread")) or (row_conv_id in pending_retry_ids)
                self._emit_queue_event(pending_count=max(1, len(targets) - idx), candidate_label=f"{alias} · {row_job}")
                self._log("info", f"进入未读候选人会话：{alias}（{row_job}）")
                if item.get("is_selected") and not item.get("is_unread"):
                    dialog = self._read_dialog_full_history(
                        known_job_titles=known_titles,
                        cancel_check_fn=cancel_check_fn,
                        safety_check_fn=self._safety_check,
                    )
                else:
                    dialog = self.boss.open_chat_conversation(
                        {**item, "require_unread": True}, known_job_titles=known_titles, cancel_check_fn=cancel_check_fn,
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
                    self._record_failed_conversation_cooldown(row_conv_id, reason=open_reason)
                    self._log("warning", f"未能打开目标会话 {alias}（已拦截防错发）：{_chat_diagnostic_reason(open_reason)}")
                    outcomes.append(
                        {
                            "ok": False,
                            "action": "manual",
                            "reason": open_reason,
                            "candidate_alias": alias,
                            "job_title": row_job,
                        }
                    )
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
                    if dialog.get("ok") and not dialog.get("native_identity_conflict"):
                        self.sync_opened_dialog_history(
                            dialog,
                            archive_scope=archive_scope,
                            name_owner=name_owner,
                            cancel_check_fn=cancel_check_fn,
                            trigger="opened_mismatch",
                        )
                    msg = f"打开会话后右侧窗口身份与目标不一致（{alias}：{mismatch_reason}），已立即中止发送"
                    self._log("warning", msg)
                    outcomes.append(
                        {
                            "ok": False,
                            "action": "manual",
                            "reason": "conversation_mismatch",
                            "detail_reason": mismatch_reason,
                            "candidate_alias": alias,
                            "job_title": row_job,
                            "message": msg,
                        }
                    )
                    continue

                dlg_conv_id = str(dialog.get("conversation_id") or row_conv_id).strip()
                self.sync_opened_dialog_history(
                    dialog,
                    mapping_info=mapping_info,
                    archive_scope=archive_scope,
                    name_owner=name_owner,
                    cancel_check_fn=cancel_check_fn,
                    trigger="unread_open",
                )
                self._observe_chat_name(name_owner, dialog)
                if not dlg_job or dlg_job in be._PLACEHOLDER_CHAT_JOB_TITLES:
                    self._clear_pending_retry_conversation(row_conv_id)
                    self._clear_pending_retry_conversation(dlg_conv_id)
                    with self._state_lock:
                        self._stats["handoffs"] += 1
                    self._persist_handoff(
                        conversation_id=dlg_conv_id,
                        candidate_alias=alias,
                        job_title=row_job,
                        question_summary="",
                        reason="右侧对话窗口缺少明确职位标识，已转人工处理",
                        name_source=dialog,
                        name_owner=name_owner,
                    )
                    outcomes.append({"ok": False, "action": "manual", "reason": "missing_job_identity", "candidate_alias": alias})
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
                        with self._state_lock:
                            self._stats["handoffs"] += 1
                        msg = f"会话右侧完整岗位「{dlg_job}」未绑定云端映射，已转人工处理防止串岗"
                        self._persist_handoff(
                            conversation_id=dlg_conv_id,
                            candidate_alias=alias,
                            job_title=dlg_job,
                            question_summary="",
                            reason=msg,
                            name_source=dialog,
                            name_owner=name_owner,
                        )
                        self._log("warning", msg)
                        outcomes.append({"ok": False, "action": "manual", "reason": "job_not_mapped", "candidate_alias": alias, "job_title": dlg_job, "message": msg})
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
                if res.get("ok") and res.get("action") == "replied":
                    replied_count += 1
                    self._clear_pending_retry_conversation(row_conv_id)
                    self._clear_pending_retry_conversation(dlg_conv_id)
                    self._clear_failed_conversation_cooldown(row_conv_id)
                    self._clear_failed_conversation_cooldown(dlg_conv_id)
                elif res.get("action") in ("skipped", "manual", "unconfirmed") or res.get("pending_verification"):
                    self._clear_pending_retry_conversation(row_conv_id)
                    self._clear_pending_retry_conversation(dlg_conv_id)
                    if res.get("action") == "skipped":
                        self._clear_failed_conversation_cooldown(row_conv_id)
                        self._clear_failed_conversation_cooldown(dlg_conv_id)
                elif was_unread_or_retry and not res.get("sent_texts"):
                    # Unread badge was cleared when BOSS opened the thread, but reply did not send (e.g. cloud timeout):
                    # remember this thread so the next poll round re-checks it instead of losing follow-up!
                    err_r = str(res.get("reason") or "reply_incomplete")
                    if err_r in (
                        "chat_editor_write_failed",
                        "chat_submit_unavailable",
                        "conversation_switch_timeout",
                        "conversation_row_not_clickable",
                    ):
                        self._record_failed_conversation_cooldown(row_conv_id, reason=err_r)
                        self._record_failed_conversation_cooldown(dlg_conv_id, reason=err_r)
                    self._record_pending_retry_conversation(
                        row_conv_id,
                        candidate_name=cand_name,
                        job_title=dlg_job,
                        question_summary=str(res.get("question_summary") or ""),
                        reason=err_r,
                        name_source=dialog,
                        name_owner=name_owner,
                    )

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
                return {
                    "ok": False,
                    "action": "manual" if str(dialog.get("reason") or "").startswith("conversation_") else "error",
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
                msg = "当前会话身份或岗位映射无法确认，已转人工处理"
                self._log("warning", f"{msg}（{reason}）")
                return {
                    "ok": False, "action": "manual", "reason": reason, "message": msg,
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

    def status(self, *, combined_active: bool = False) -> dict[str, Any]:
        with self._state_lock:
            st = self._standalone_state
            stopping = bool(st == "idle" and self._thread is not None and self._thread.is_alive())
            effective_state = "combined" if (combined_active and st == "idle") else st
            return {
                "ok": True,
                "state": effective_state,
                "latest_run_id": self._latest_run_id,
                "standalone_state": st,
                "stopping": stopping,
                "combined_active": bool(combined_active),
                "poll_interval_sec": self.poll_interval_s,
                "last_scan_at": self._last_scan_at,
                "last_activity": self._last_activity,
                "active_candidate_label": self._active_candidate_label,
                "stats": dict(self._stats),
            }

    def start_standalone(self) -> dict[str, Any]:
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
            self._pause_event.clear()
            self._wake_event.clear()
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
                self._pause_event.set()
                self._standalone_state = "paused"
                self._wake_event.set()
                self._log("info", "独立自动回复托管已暂停")
        self._emit_queue_event(pending_count=0, candidate_label=None)
        return self.status()

    def resume_standalone(self) -> dict[str, Any]:
        return self.start_standalone()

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
                    if str(res.get("reason") or "").startswith("anomaly:"):
                        with self._state_lock:
                            if not run_cancel.is_set() and self._thread is current:
                                self._pause_event.set()
                                self._standalone_state = "paused"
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
