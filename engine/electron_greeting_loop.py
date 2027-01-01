"""Standalone live greeting execution loop for BOSS Zhipin official Electron client.

Designed to be invoked either from a Sidecar background thread or directly via CLI
(with ``--dry-run`` support). Enforces strict safety gates before every UI action:

1. Real-time ``AnomalyMonitor.inspect_once()`` before every UI action — on CAPTCHA,
   slider, security check, login expiry, rate limit, window loss, or black frame,
   immediately freezes the run in SQLite ledger (with ``pause_reason``), pushes
   ``event.health_alert``, and halts with zero subsequent UI actions (NEVER attempts
   to solve or bypass human verification).
2. Polite ``focus_guard`` yield when the user is composing in an IME or typing in
   another window (zero focus stealing).
3. Hard block against destructive controls (``举报``, ``不合适``, ``删除``, ``拉黑``,
   ``屏蔽``, ``不感兴趣``).
4. Complete single-candidate pipeline:
   Layer 2 ``recommend-list`` RawView card extraction + ``ScrollItemPattern`` ->
   job MD list prefilter & veto -> ``LegacyIAccessiblePattern (10018)`` zero-focus
   resume open -> ``boss-dynamic-dialog-*`` + ``AutomationId="resume"`` verification ->
   coworker communication days check (fail-closed when unreadable/error, never
   fabricates empty records) -> cropped ``PrintWindow(PW_RENDERFULLCONTENT=2)``
   capture + in-memory anti-black/anti-white assertion -> local Windows OCR ->
   job rule scoring + conditional DeepSeek ``LLMClient`` overall review (fail-closed
   to ``review`` on JSON/timeout/auth failure) -> minimum view duration & rest after
   every 5 consecutive greetings -> greet + platform receipt verification (only counts
   ``sent`` when button flips to ``继续沟通`` or confirmed signal; otherwise ``unknown``)
   -> SQLite ledger persistence + progress events -> close overlay -> repeat until
   ``target`` reached or stop/pause/anomaly.
"""
from __future__ import annotations

import argparse
import contextlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import uia_metrics
from typing import Any, Callable
import uuid

_ENGINE_ROOT = str(Path(__file__).resolve().parent)
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)

from adapters import boss_electron as be, recommend_region  # noqa: E402
from candidate_names import full_name
import anomaly_monitor as anomaly_mod  # noqa: E402
import config_provider as cfg_mod  # noqa: E402
import coworker_progress  # noqa: E402
import focus_guard  # noqa: E402
from greeting_quotas import GreetingQuotas  # noqa: E402
from operation_counts import OperationCounts
import hr_job  # noqa: E402
import sqlite3
import ledger  # noqa: E402
import llm_client  # noqa: E402
import overall_review  # noqa: E402
import powershell_host  # noqa: E402
import resume_acquisition  # noqa: E402
import resume_ocr  # noqa: E402
import resume_parser  # noqa: E402
from resume_image import encode_bgra_to_png, encode_review_image  # noqa: E402
import run_admission  # noqa: E402
import run_safety  # noqa: E402
import state_paths  # noqa: E402
from windows_process import decode_output, hidden_options  # noqa: E402

GREETED_CONFIRM_NAMES = frozenset({"继续沟通", "继续打招呼", "立即沟通", "已沟通", "已打招呼"})
SUCCESS_RECEIPT_HINTS = ("打招呼成功", "已打招呼", "已发送招呼", "已发送", "已沟通", "发送成功")


def _parse_reason_meta(raw: str) -> tuple[str, dict[str, str], list[str]]:
    parts = [p.strip() for p in str(raw or "").split("|") if p.strip()]
    if not parts:
        return "", {}, []
    head = parts[0]
    kv: dict[str, str] = {}
    rest: list[str] = []
    for token in parts[1:]:
        if "=" in token:
            k, v = token.split("=", 1)
            kv[k.strip()] = v.strip()
        else:
            rest.append(token)
    return head, kv, rest


def format_decision_reason_zh(
    reason: str,
    status: str = "",
    *,
    score_detail: dict[str, Any] | None = None,
) -> str:
    """Translate internal greeting loop reason codes into clear Chinese explanations for UI logs.

    Hard invariant: when ``status`` is not ``sent`` / ``greet`` (e.g. ``skipped``, ``review``,
    ``unknown``, ``not-sent``, ``failed``), the returned summary must state the real reason why
    greeting did not succeed and must never falsely claim the candidate passed / met requirements.
    """
    raw = str(reason or "").strip()
    norm_status = str(status or "").strip().lower()
    is_non_sent = norm_status in ("skipped", "review", "unknown", "not-sent", "failed")
    if not raw:
        return {
            "sent": "规则与复盘通过，已成功发送打招呼",
            "skipped": "未满足岗位筛选条件，已自动跳过",
            "review": "存在不确定项，已转人工复核",
            "unknown": "已触发打招呼但未收到回执确认，已标记跳过，不自动重发",
            "not-sent": "发送前已取消或条件不满足，未打招呼",
            "failed": "打招呼流程执行失败，未打招呼",
        }.get(norm_status, "已处理")
    head, meta_kv, extra_parts = _parse_reason_meta(raw)
    coworker_pass = meta_kv.get("coworker_pass", "")

    def _with_coworker_pass(base_text: str) -> str:
        if coworker_pass and coworker_pass not in base_text:
            return f"{base_text}（{coworker_pass}）"
        return base_text

    def _ineligible_score_summary() -> str:
        if isinstance(score_detail, dict):
            hits = score_detail.get("hits") if isinstance(score_detail.get("hits"), list) else []
            neg_hits = score_detail.get("negative_hits") if isinstance(score_detail.get("negative_hits"), list) else []
            score_num = score_detail.get("score")
            qual_num = score_detail.get("qualifying_score")
            if not hits:
                return "电子简历未命中正向词库关键词（0分），自动跳过"
            if score_detail.get("positive_eligible") is False:
                return "电子简历未满足正向词库全部必选分组，自动跳过"
            if neg_hits and isinstance(score_num, (int, float)) and isinstance(qual_num, (int, float)):
                return f"命中减分词后分值未达标（{int(round(score_num))}分 < {int(round(qual_num))}分），自动跳过"
            if isinstance(score_num, (int, float)) and isinstance(qual_num, (int, float)) and score_num < qual_num:
                return f"电子简历规则分值未达标（{int(round(score_num))}分 < {int(round(qual_num))}分），自动跳过"
        return "电子简历未命中正向词库或分值未达标，自动跳过"

    def _enforce_non_sent_invariant(text: str) -> str:
        if not is_non_sent:
            return text
        if ("符合要求" in text or "分值达标" in text) and not any(
            marker in text for marker in ("试运行", "未真实点击", "未收到", "未找到", "撤回", "取消", "未达标", "未命中")
        ):
            fallback = {
                "skipped": _ineligible_score_summary(),
                "review": "规则待复核，已转人工处理",
                "unknown": "已触发打招呼但未收到成功回执，已标记跳过，不自动重发",
                "not-sent": "发送前已取消或按钮不可用，未打招呼",
                "failed": "打招呼流程执行失败，未打招呼",
            }.get(norm_status, "未完成打招呼")
            return _with_coworker_pass(fallback)
        return text

    exact_map = {
        "already_greeted": "推荐页卡片已显示沟通过，自动跳过",
        "overlay_already_greeted": "简历浮层显示已沟通过，自动跳过",
        "overlay_stuck_same_candidate": "上一份简历未关闭，重新核对推荐页",
        "resume_rejection_prompt": "BOSS 显示不合适原因弹窗，已暂停，请人工复查",
        "list_veto": "命中列表卡片否决词，自动跳过",
        "list_prefilter_miss": "未命中列表卡片初筛词，自动跳过",
        "list_filter_age": "列表卡片年龄不符合岗位筛选范围，自动跳过",
        "list_filter_expected_salary": "列表卡片期望薪资不符合岗位筛选范围，自动跳过",
        "list_filter_gender": "列表卡片性别不符合岗位筛选要求，自动跳过",
        "resume_overlay_not_opened": "未能打开电子简历浮层，转人工复核",
        "resume_overlay_open_timeout": "打开电子简历浮层超时，转人工复核",
        "resume_overlay_identity_unverified": "简历浮层候选人身份核验未通过，转人工复核",
        "resume_identity_unconfirmed": "未能确认当前简历浮层与候选人卡片一致，转人工复核",
        "resume_identity_unconfirmed_before_greet": "发送前无法确认是同一份简历，已跳过",
        "resume_identity_changed_after_uia": "读取简历期间浮层候选人发生变化，转人工复核",
        "resume_identity_changed_before_capture": "截屏前浮层候选人发生变化，转人工复核",
        "resume_identity_changed_after_capture": "截屏后浮层候选人发生变化，转人工复核",
        "resume_identity_changed_after_ocr": "OCR 识别后浮层候选人发生变化，转人工复核",
        "resume_identity_changed_after_coworker": "核查同事沟通记录后浮层候选人发生变化，转人工复核",
        "resume_identity_changed_before_decision": "决策前浮层候选人发生变化，转人工复核",
        "resume_card_reacquire_unverified": "未能在推荐列表中唯一确认原候选人卡片，为避免点错人已跳过，未进行简历评分",
        "resume_open_target_unavailable": "未找到候选人卡片的安全打开区域，转人工复核",
        "resume_open_dispatch_failed": "触发打开电子简历失败，转人工复核",
        "resume_coverage_or_fields_insufficient": "电子简历有效字段或内容识别不完整，转人工复核",
        "resume_fields_unreadable": "未能从电子简历解析出有效字段，转人工复核",
        "resume_ocr_card_mismatch": "简历画布 OCR 内容与候选人卡片不匹配，转人工复核",
        "resume_ocr_anchor_unconfirmed": "简历 OCR 内容缺少可核验的身份锚点，转人工复核",
        "resume_ocr_failed": "电子简历本地 OCR 识别失败，转人工复核",
        "resume_scroll_unavailable": "电子简历滚动控件不可用，转人工复核",
        "resume_scroll_top_unconfirmed": "电子简历未能回到顶部后再截屏，转人工复核",
        "resume_scroll_position_changed": "电子简历滚动位置异常变化，转人工复核",
        "resume_scroll_failed": "电子简历翻页滚动失败，转人工复核",
        "resume_scroll_stalled": "电子简历翻页滚动停滞，转人工复核",
        "resume_scroll_page_budget": "电子简历页数超出单次采集上限，转人工复核",
        "resume_capture_bounds_changed": "电子简历截屏区域在采集中发生变动，转人工复核",
        "resume_page_overlap_unconfirmed": "电子简历多页拼接重叠未确认，转人工复核",
        "foreground_input_deferred": "检测到当前有前台输入操作，暂缓点击并转人工",
        "coworker_within_threshold": "同事近期已沟通过，按避重规则跳过",
        "coworker_time_unreadable": "同事沟通时间格式无法解析，保守转人工",
        "coworker_unreadable_review": "同事沟通记录不完整，保守转人工",
        "coworker_progress_unavailable": "同事沟通记录区域不可读，保守转人工",
        "coworker_history_incomplete_requires_fresh_lookup": "同事沟通历史尚未读全，保守转人工",
        "capture_black_frame": "简历截屏异常（黑屏/低熵），暂停并转人工",
        "ocr_empty_text": "电子简历 OCR 未识别出有效文字，转人工",
        "hr_job_eligible": "命中电子简历正向词库且分值达标，符合要求",
        "hr_job": "命中电子简历正向词库且分值达标，符合要求",
        "hr_job_positive_miss": "电子简历未命中正向词库关键词（0分），自动跳过",
        "hr_job_group_incomplete": "电子简历未满足正向词库全部必选分组，自动跳过",
        "hr_job_below_threshold": "电子简历规则分值低于岗位合格线，自动跳过",
        "hr_job_ineligible": "未满足电子简历词库条件，自动跳过",
        "negative_below_threshold": "命中减分词后低于合格线，自动跳过",
        "ai_overall_review_suitable": "AI 整体复盘判定合适，建议打招呼",
        "ai_overall_review_unsuitable": "AI 整体复盘判定不合适，自动跳过",
        "location_mismatch": "候选人偏好地点与岗位不符，自动跳过",
        "location_unknown": "未识别到候选人偏好地点，按配置跳过",
        "intent_mismatch": "候选人求职意愿不符，自动跳过",
        "intent_unknown": "未识别到候选人求职意愿，按配置跳过",
        "communication_boss_mismatch": "沟通率低于岗位门槛，自动跳过",
        "communication_boss_unknown": "沟通率未知，按配置跳过",
        "analyzer_absent": "缺少牛人分析器信息，按配置跳过",
        "greeting_button_unavailable": "未找到可点击的「打招呼」按钮，转人工",
        "greeting_dispatch_unavailable": "未找到可点击的「打招呼」按钮或发送条件不可用，未打招呼",
        "greeting_dispatch_revoked": "发送前因暂停或停止撤回打招呼，未打招呼",
        "greeting_receipt_pending": "已尝试打招呼，但暂未收到成功回执，已标记跳过，不自动重发",
        "greeting_receipt_unconfirmed": "已尝试打招呼，但页面状态未及时刷新，已标记跳过，不自动重发",
        "greeting_receipt_identity_unconfirmed": "打招呼后页面候选人信息发生变化，已标记跳过，不自动重发",
        "dry_run_eligible": "试运行模式未真实点击打招呼（规则校验通过）",
        "llm_auth_circuit_open": "AI 复盘鉴权熔断，已暂停并转人工",
    }
    if any(
        "button_flipped_to:" in p or "overlay_button_flipped_to:" in p or "card_button_flipped_to:" in p
        for p in ([head] + extra_parts)
    ):
        return _enforce_non_sent_invariant(_with_coworker_pass("规则与复盘通过，已确认打招呼成功"))
    if is_non_sent and head in ("hr_job", "hr_job_eligible", "ai_overall_review_suitable"):
        if norm_status == "skipped":
            return _with_coworker_pass(_ineligible_score_summary())
        if norm_status == "unknown":
            return _with_coworker_pass("规则通过但未收到打招呼成功回执，已标记跳过，不自动重发")
        if norm_status == "not-sent":
            return _with_coworker_pass("规则通过但发送前已取消或按钮不可用，未打招呼")
        return _with_coworker_pass("规则待复核，已转人工处理")
    if head == "ai_overall_review_unsuitable":
        ai_detail = meta_kv.get("ai_reason", "").strip()
        base_msg = f"AI 整体复盘判定不合适（{ai_detail}），自动跳过" if ai_detail else exact_map[head]
        return _with_coworker_pass(base_msg)
    if head in ("hr_job_below_threshold", "negative_below_threshold") and isinstance(score_detail, dict):
        score_num = score_detail.get("score")
        qual_num = score_detail.get("qualifying_score")
        if isinstance(score_num, (int, float)) and isinstance(qual_num, (int, float)):
            prefix = "命中减分词后低于合格线" if head == "negative_below_threshold" else "电子简历规则分值低于岗位合格线"
            return _with_coworker_pass(f"{prefix}（{int(round(score_num))}分 < {int(round(qual_num))}分），自动跳过")
    if norm_status == "skipped" and head in exact_map and "转人工" in exact_map[head]:
        return _with_coworker_pass(exact_map[head].split("转人工")[0].rstrip("，") + "，已跳过")
    if norm_status == "skipped" and head.startswith(("ai_overall_review_fail", "ai_overall_review_validation", "ai_overall_review_exception", "resume_ocr_failed:")):
        return _with_coworker_pass("识别或复盘结果不完整，已跳过")
    if head in exact_map:
        return _enforce_non_sent_invariant(_with_coworker_pass(exact_map[head]))
    if head.startswith("coworker_within_or_exactly_"):
        cw_at = meta_kv.get("coworker_at", "")
        cw_days = meta_kv.get("days_ago", "")
        m_thresh = re.match(r"coworker_within_or_exactly_([0-9.]+)_days", head)
        thresh_lbl = meta_kv.get("threshold") or (
            m_thresh.group(1) if m_thresh else head.replace("coworker_within_or_exactly_", "").replace("_days", "")
        )
        if cw_at and cw_days != "":
            return f"同事 {cw_at}（{cw_days} 天前）已沟通，{thresh_lbl} 天内自动跳过"
        return f"同事近期已沟通（{thresh_lbl} 天内），自动跳过"
    if head.startswith("ocr_exception:"):
        return _with_coworker_pass(f"电子简历 OCR 调用异常（{head.split(':', 1)[1]}），转人工")
    if head.startswith("ai_overall_review_fail_closed:"):
        return _with_coworker_pass(f"AI 复盘降级转人工（{head.split(':', 1)[1]}）")
    if head.startswith("ai_overall_review_validation_failed:"):
        return _with_coworker_pass(f"AI 复盘输出校验未通过（{head.split(':', 1)[1]}），转人工")
    if head.startswith("ai_overall_review_exception:"):
        return _with_coworker_pass(f"AI 复盘调用异常（{head.split(':', 1)[1]}），转人工")
    if head.startswith("coworker_reader_exception:"):
        return f"同事记录读取异常（{head.split(':', 1)[1]}），转人工"
    cleaned = re.sub(r"(\d+(?:\.\d+)?)_days\s*内", r"\1 天内", raw)
    cleaned = re.sub(r"(\d+(?:\.\d+)?)_days", r"\1 天", cleaned)
    return _enforce_non_sent_invariant(_with_coworker_pass(llm_client.redact_pii(cleaned)[:180]))


_NON_NAME_TOKEN_KEYWORDS: tuple[str, ...] = (
    "活跃", "刚刚", "本日", "本周", "本月", "今日", "昨日", "近一周", "近一月",
    "本科", "大专", "高中", "初中", "中专", "中技", "硕士", "博士",
    "打招呼", "继续沟通", "立即沟通", "收藏", "转发", "同事", "分析器",
    "已查看", "不合适", "举报", "求职", "期望", "离职", "在职", "到岗", "随时",
)
_DEMOGRAPHIC_TOKEN_RE = re.compile(
    r"^(?:\d{1,2}\s*岁|\d{1,2}\s*年(?:以上|经验)?|应届生|在校生|\d+\s*[-~]\s*\d+\s*[KkWw万千].*)$"
)


def _clean_boss_candidate_name_token(raw_name: str) -> str:
    """Extract the exact BOSS candidate name token without masking characters to asterisks."""
    s = " ".join(llm_client.redact_pii(str(raw_name or "")).split()).strip()
    if not s or len(s) > 32:
        return ""
    if s.startswith(("候选人#", "历史记录#", "姓名未", "未知候选人")):
        return ""
    if _DEMOGRAPHIC_TOKEN_RE.fullmatch(s):
        return ""
    if any(k in s for k in _NON_NAME_TOKEN_KEYWORDS):
        return ""
    if re.search(r"\d+\s*[-~]\s*\d+\s*[KkWw]|\d{2}\s*岁|\d+\s*年(?:经验|以上)", s):
        return ""
    return s


def _mask_candidate_name_token(raw_name: str) -> str:
    """Backward-compatible helper: now preserves exact BOSS candidate display name without masking."""
    return _clean_boss_candidate_name_token(raw_name)


def _extract_boss_candidate_name(
    card: be.RecommendCard | None = None,
    overlay: be.ResumeOverlay | None = None,
    ocr_text: str = "",
) -> str:
    """Resolve the exact candidate name shown on BOSS across Recommend card, Resume overlay, and OCR."""
    if overlay is not None:
        ov_name = _clean_boss_candidate_name_token(getattr(overlay, "candidate_name", "") or "")
        if ov_name:
            return ov_name
    if card is not None:
        card_primary = _extract_card_primary_name(card)
        if card_primary:
            return card_primary
        for txt in card.texts or ():
            tok = _clean_boss_candidate_name_token(txt)
            if tok:
                return tok
    if overlay is not None:
        for txt in getattr(overlay, "header_texts", None) or ():
            tok = _clean_boss_candidate_name_token(txt)
            if tok:
                return tok
            head = _CARD_LEADING_NAME_SPLIT_RE.split(" ".join(str(txt or "").split()), maxsplit=1)[0].strip()
            tok_head = _clean_boss_candidate_name_token(head)
            if tok_head:
                return tok_head
    if ocr_text:
        for raw_ln in str(ocr_text).splitlines()[:6]:
            ln = " ".join(raw_ln.split()).strip()
            if not ln:
                continue
            head = _CARD_LEADING_NAME_SPLIT_RE.split(ln, maxsplit=1)[0].strip()
            if (
                re.fullmatch(r"[\u4e00-\u9fa5·]{2,8}", head)
                or re.fullmatch(r"[\u4e00-\u9fa5]{1,2}(?:先生|女士|同学|师傅)", head)
            ) and not any(k in head for k in ("个人优势", "工作经历", "教育经历", "求职期望", "项目经历", "资格证书")):
                tok = _clean_boss_candidate_name_token(head)
                if tok:
                    return tok
    return ""


def _extract_candidate_alias(
    card: be.RecommendCard | None,
    candidate_id: str,
    overlay: be.ResumeOverlay | None = None,
    ocr_text: str = "",
) -> str:
    """Return the exact BOSS candidate name (falling back to candidate hash placeholder only if absent)."""
    exact = _extract_boss_candidate_name(card=card, overlay=overlay, ocr_text=ocr_text)
    if exact:
        return exact
    return f"候选人#{candidate_id[-6:]}" if candidate_id else "候选人"


class _LoopHalt(Exception):
    """Internal control-flow exception for immediate clean loop exit."""

    def __init__(self, reason: str, *, state: str = "paused", alert: dict[str, Any] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.state = state
        self.alert = alert


@dataclass
class LoopConfig:
    """Configuration for one ``ElectronGreetingLoop`` execution."""

    profile_path: Path
    target: int = 10
    max_views: int = 0  # Only explicit, bounded scans stop on a view count.
    min_score: int = 70
    dry_run: bool = False
    db_path: Path | None = None
    run_id: str | None = None
    open_overlay_timeout_s: float = 12.0
    close_overlay_timeout_s: float = 15.0
    receipt_timeout_s: float = 18.0
    poll_interval_s: float = 0.25
    focus_quiet_seconds: float = 3.0
    focus_timeout_seconds: float = 15.0
    max_scroll_rounds_without_new_cards: int = 4
    strict_coworker_require_tab: bool = False
    rest_after_greetings_override: int | None = None
    min_view_seconds_override: float | None = None
    rest_seconds_override: float | None = None
    wait_on_pause: bool = False
    pause_poll_interval_s: float = 0.2
    boss_job_title: str = ""
    recommend_ready_timeout_s: float = 8.0
    empty_cards_retry_rounds: int = 3
    start_mode: str = "normal"  # "normal" | "force_current_resume"
    quota_store: GreetingQuotas | None = None
    quota_account: str = ""
    current_quota_account: Callable[[], str] | None = None
    quota_jobs: tuple[tuple[str, Path | None, dict[str, Any]], ...] = ()
    load_quota_profile: Callable[[dict[str, Any]], Path] | None = None
    platform_record_owner: str | None = None
    greeting_record_owner: Callable[[str], str] | None = None
    on_candidate_display_name: Callable[[str, str, str, str], None] | None = None
    on_job_selected: Callable[[str, bool], None] | None = None
    auto_reply_enabled: bool = False
    reply_check_every_n: int = 3
    reply_backstop_seconds: float = 0.0  # Kept for compatibility with existing callers.
    operation_counts: OperationCounts | None = None
    # A time slot may narrow the actions enabled on the cards, never add one.
    reply_jobs_enabled: bool = True
    reply_scope: tuple = ()
    followup_jobs_enabled: bool = True


@dataclass
class LoopSummary:
    """PII-free summary returned when ``ElectronGreetingLoop.run()`` finishes."""

    run_id: str
    position: str
    state: str
    stop_reason: str
    target: int
    dry_run: bool
    viewed: int = 0
    electronic_opened: int = 0
    sent: int = 0
    skipped: int = 0
    review: int = 0
    unknown: int = 0
    replied: int = 0
    list_skipped: int = 0
    already_greeted_skipped: int = 0
    coworker_skipped: int = 0
    ai_reviews_run: int = 0
    dry_run_eligible: int = 0
    active_alert: dict[str, Any] | None = None
    pause_reason: str | None = None
    candidate_outcomes: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "position": self.position,
            "state": self.state,
            "stop_reason": self.stop_reason,
            "target": self.target,
            "dry_run": self.dry_run,
            "stats": {
                "viewed": self.viewed,
                "judged": self.viewed,
                "list_judged": self.viewed,
                "electronic_opened": self.electronic_opened,
                "resume_views": self.electronic_opened,
                "sent": self.sent,
                "skipped": self.skipped,
                "review": self.review,
                "unknown": self.unknown,
                "replied": self.replied,
                "list_skipped": self.list_skipped,
                "already_greeted_skipped": self.already_greeted_skipped,
                "coworker_skipped": self.coworker_skipped,
                "ai_reviews_run": self.ai_reviews_run,
                "dry_run_eligible": self.dry_run_eligible,
            },
            "active_alert": self.active_alert,
            "pause_reason": self.pause_reason,
            "candidate_outcomes": list(self.candidate_outcomes),
        }


# ------------------------------------------------------------------ Dual-Engine Local OCR (RapidOCR + WinRT)


_WINRT_CJK_GAP_RE = resume_ocr._WINRT_CJK_GAP_RE
_WINRT_CJK_NUM_GAP_RE = resume_ocr._WINRT_CJK_NUM_GAP_RE
normalize_winrt_ocr_text = resume_ocr.normalize_winrt_ocr_text
run_rapidocr_on_bgra = resume_ocr.run_rapidocr_on_bgra
run_windows_ocr_on_bgra = resume_ocr.run_windows_ocr_on_bgra
run_dual_ocr_on_bgra = resume_ocr.run_dual_ocr_on_bgra


# ------------------------------------------------------------------ Helpers (Fingerprints & Coworker Parsing)


def candidate_fingerprint(card: be.RecommendCard) -> str:
    """Compute a deterministic, PII-free candidate ID from card text + layout."""
    cleaned = [
        re.sub(r"\s+", " ", str(t or "")).strip()
        for t in card.texts
        if str(t or "").strip()
        and str(t).strip() != "已查看"
        and not be._is_volatile_overlay_text(t)
    ]
    if not cleaned:
        cleaned = [
            re.sub(r"\s+", " ", str(t or "")).strip()
            for t in card.texts
            if str(t or "").strip() and str(t).strip() != "已查看"
        ]
    if card.native_geek_id:
        raw = f"geek\x1f{card.native_account_id}\x1f{card.native_geek_id}"
    elif cleaned:
        raw = "\x1f".join(cleaned)
    else:
        raw = f"row={card.row_index}:col={card.card_index}:bounds={card.bounds}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"card-{digest}"


def _card_relocation_key(card: be.RecommendCard) -> tuple[str, tuple[str, ...]]:
    if card.native_identity_conflict:
        return "", ()
    if card.native_geek_id:
        return "geek", (card.native_account_id, card.native_geek_id)
    # Activity and view badges can change between the card scan and the next UIA traversal.
    facts = {
        " ".join(str(raw or "").split()) for raw in card.texts
        if not be._is_volatile_overlay_text(raw) and str(raw).strip() != "已查看"
    }
    name = _extract_card_primary_name(card)
    if not name or len(facts) < 2:
        return "", ()
    return name, (card.native_account_id, *sorted(facts))


def _card_visit_key(card: be.RecommendCard) -> str:
    name, facts = _card_relocation_key(card)
    if not name:
        return candidate_fingerprint(card)
    return hashlib.sha256("\x1f".join((name, *facts)).encode("utf-8")).hexdigest()


def _opened_resume_key(card: be.RecommendCard | be.ResumeOverlay) -> tuple[str, str] | None:
    """Scope reliable identities to one BOSS account. Never match by display name alone."""
    if card.native_identity_conflict or not card.native_account_id:
        return None
    if card.native_geek_id:
        kind = "native"
        facts = (card.native_account_id, card.native_geek_id)
    elif isinstance(card, be.RecommendCard):
        # For UIA providers without a native ID, require an exact detailed card,
        # including a dated history and organization, not a name or card position.
        name, facts = _card_relocation_key(card)
        slots = be._extract_demographic_slots(card.texts)
        if (not name or "age" not in slots or len(slots) < 2
                or not any(be._BODY_ANCHOR_SPAN_RE.search(v) for v in facts[1:])
                or not any(len(v) >= 6 and any(org in v for org in be._BODY_ORG_KEYWORDS)
                           for v in facts[1:])):
            return None
        kind = "profile"
        facts = (name, *facts)
    else:
        return None
    return kind, hashlib.sha256(json.dumps(facts, ensure_ascii=False).encode()).hexdigest()


_CARD_LEADING_NAME_SPLIT_RE = re.compile(r"[\s·|｜/、，,(\[（【]+")


def _extract_card_primary_name(card: be.RecommendCard) -> str:
    """Extract the primary candidate display name from a RecommendCard's leading text node (never substring)."""
    if card is None:
        return ""
    if card.source_candidate_name:
        return " ".join(card.source_candidate_name.split())
    for raw in card.texts or ():
        s = " ".join(str(raw or "").split()).strip()
        if not s or be._is_volatile_overlay_text(s) or s == "已查看":
            continue
        if re.fullmatch(
            r"[A-Za-z][A-Za-z'’.-]*(?: [A-Za-z][A-Za-z'’.-]*)*"
            r"|[A-Za-z][A-Za-z'’.-]*[\u4e00-\u9fa5]{1,4}"
            r"|[^\W\d_][*＊•…]+[^\W\d_]*"
            r"|[*＊]{2,}",
            s,
        ):
            return s
        if (
            re.fullmatch(r"[\u4e00-\u9fa5·]{2,10}", s)
            or re.fullmatch(r"[\u4e00-\u9fa5]{1,2}(?:先生|女士|同学|师傅|老师)", s)
        ) and not any(k in s for k in _NON_NAME_TOKEN_KEYWORDS):
            return s
        head = _CARD_LEADING_NAME_SPLIT_RE.split(s, maxsplit=1)[0].strip()
        if (
            re.fullmatch(r"[\u4e00-\u9fa5·]{2,10}", head)
            or re.fullmatch(r"[\u4e00-\u9fa5]{1,2}(?:先生|女士|同学|师傅|老师)", head)
            or re.fullmatch(r"[^\W\d_][*＊•…]+[^\W\d_]*", head)
            or re.fullmatch(r"[A-Za-z][A-Za-z'’.-]*", head)
        ) and not any(k in head for k in _NON_NAME_TOKEN_KEYWORDS) and not _DEMOGRAPHIC_TOKEN_RE.fullmatch(head):
            return head
        break
    return ""


def _confirmed_resume_identity(expected: be.ResumeOverlay, observed: be.ResumeOverlay | None) -> bool:
    """Use the content signature only with a scoped anchor and distinguishing evidence."""
    if observed is None or expected.native_identity_conflict or observed.native_identity_conflict:
        return False
    if expected.native_account_id and expected.native_account_id != observed.native_account_id:
        return False
    if expected.native_geek_id:
        return expected.native_geek_id == observed.native_geek_id
    if (
        hasattr(expected, "is_canvas_only")
        and hasattr(observed, "is_canvas_only")
        and expected.is_canvas_only()
        and observed.is_canvas_only()
    ):
        return bool(
            expected.dialog_automation_id.startswith(be.RESUME_DIALOG_AUTOMATION_ID_PREFIX)
            and expected.dialog_automation_id == observed.dialog_automation_id
            and expected.resume_anchor_id.strip()
            and expected.resume_anchor_id == observed.resume_anchor_id
            and expected.capture_bounds()
            and expected.capture_bounds() == observed.capture_bounds()
        )
    if not expected.candidate_name or not expected.resume_anchor_id:
        return False
    if not any(_is_resume_identity_anchor(value) for value in expected.body_anchors + expected.header_texts):
        return False
    return expected.identity_signature() == observed.identity_signature() and (
        expected.stable_feature_tokens() == observed.stable_feature_tokens()
    )


def _ocr_matches_card(card: be.RecommendCard, ocr_text: str) -> bool:
    """Verify canvas-only resume OCR output matches the clicked recommendation card."""
    compact_ocr = re.sub(r"\s+", "", str(ocr_text or ""))
    if not compact_ocr:
        return False
    card_slots = be._extract_demographic_slots(card.texts)
    ocr_lines = [re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", ln) for ln in str(ocr_text or "").splitlines()]
    ocr_slots = be._extract_demographic_slots(ocr_lines)
    if any(key in card_slots and card_slots[key] != value for key, value in ocr_slots.items()):
        return False
    matched_slot_count = sum(1 for key, val in card_slots.items() if ocr_slots.get(key) == val)
    card_name = _extract_card_primary_name(card)
    compact_name = re.sub(r"\s+", "", card_name)
    if compact_name:
        masked = re.fullmatch(r"([^*＊•…]+?)(?:[*＊•…]+|先生|女士|同学|师傅)", compact_name)
        name_needle = masked.group(1) if masked else compact_name
        if name_needle and name_needle not in compact_ocr:
            # Tolerate a single-character WinRT OCR typo on >=3-char Chinese names only when
            # at least 2 characters (including the surname) appear in the OCR header AND
            # demographic slots agree with zero conflicts.
            ocr_head = compact_ocr[:80]
            if not (
                len(name_needle) >= 3
                and name_needle[0] in ocr_head
                and sum(1 for ch in name_needle if ch in ocr_head) >= len(name_needle) - 1
                and matched_slot_count >= 2
            ):
                return False
    return bool(compact_name or (card_slots and matched_slot_count > 0))


def _is_resume_identity_anchor(value: str) -> bool:
    return bool(be._BODY_ANCHOR_SPAN_RE.search(value) or (
        len(value) >= 4 and any(word in value for word in be._BODY_ORG_KEYWORDS)
    ))


def _card_allows_resume(card: be.RecommendCard, overlay: be.ResumeOverlay) -> bool:
    """Allow either DOM-verified card match or a canvas-only overlay (verified later via OCR)."""
    if _card_matches_resume(card, overlay):
        return True
    if not (hasattr(overlay, "is_canvas_only") and overlay.is_canvas_only()):
        return False
    if card.native_identity_conflict or overlay.native_identity_conflict:
        return False
    if card.native_account_id and card.native_account_id != overlay.native_account_id:
        return False
    return True


def _card_matches_resume(card: be.RecommendCard, overlay: be.ResumeOverlay) -> bool:
    if card.native_identity_conflict or overlay.native_identity_conflict:
        return False
    if card.native_account_id and card.native_account_id != overlay.native_account_id:
        return False
    if card.native_geek_id and overlay.native_geek_id:
        return card.native_geek_id == overlay.native_geek_id
    if not overlay.candidate_name or _extract_card_primary_name(card) != overlay.candidate_name:
        return False
    _, overlay_slots = overlay.stable_feature_tokens()
    card_slots = be._extract_demographic_slots(card.texts)
    if any(key in card_slots and card_slots[key] != value for key, value in overlay_slots.items()):
        return False
    card_lines = {" ".join(line.split()) for line in card.texts}
    return any(" ".join(anchor.split()) in card_lines and _is_resume_identity_anchor(anchor)
               for anchor in overlay.body_anchors + overlay.header_texts + overlay.profile_facts)


_SPLIT_DATE_LINE_RE = re.compile(
    r"^(?:\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?|\d{1,2}(?:月|[-/.])\d{1,2}日?|今天|昨天|前天)$"
)
_SPLIT_TIME_LINE_RE = re.compile(r"^(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$")


def _merge_adjacent_split_date_time_lines(lines: list[str]) -> list[str]:
    """Merge sibling UIA Text nodes when BOSS splits ``YYYY-MM-DD`` and ``HH:MM`` into two nodes."""
    merged: list[str] = []
    idx = 0
    total = len(lines)
    while idx < total:
        cur = coworker_progress.normalize_time_text(lines[idx]).strip()
        if idx + 1 < total:
            nxt = coworker_progress.normalize_time_text(lines[idx + 1]).strip()
            if _SPLIT_DATE_LINE_RE.fullmatch(cur) and _SPLIT_TIME_LINE_RE.fullmatch(nxt):
                merged.append(f"{cur} {nxt}")
                idx += 2
                continue
        merged.append(lines[idx])
        idx += 1
    return merged


def parse_coworker_observation_from_overlay(
    overlay: be.ResumeOverlay,
    *,
    now_utc: datetime,
    strict_require_tab: bool = False,
) -> dict[str, Any]:
    """Build a directed coworker-progress observation from Gate 0.6 ``ResumeOverlay`` without fabricating empty.

    Strictly associates timestamps ONLY with actual coworker contact record markers (``向Ta发起沟通`` etc.),
    never polluting coworker history with unrelated right-sidebar ``活跃`` / ``牛人分析器`` / ``我的沟通进度`` nodes.
    """
    observed_iso = now_utc.isoformat()
    raw_groups = [
        [str(line or "").strip() for line in grp if str(line or "").strip()]
        for grp in (getattr(overlay, "coworker_records_raw", None) or [])
        if isinstance(grp, (list, tuple))
    ]
    raw_groups = [grp for grp in raw_groups if grp]
    texts = [str(t or "").strip() for t in (overlay.coworker_texts or []) if str(t or "").strip()]
    sidebar_texts = [str(t or "").strip() for t in (overlay.sidebar_texts or []) if str(t or "").strip()]
    all_texts = list(texts)
    for grp in raw_groups:
        for line in grp:
            if line not in all_texts:
                all_texts.append(line)
    if not all_texts:
        all_texts = list(sidebar_texts)

    coworker_groups = [
        grp for grp in raw_groups if any(coworker_progress.is_coworker_record_marker(line) for line in grp)
    ]

    # Check explicit empty hints whenever no actual coworker record groups exist (do not block on scrollable container).
    if not coworker_groups and not any(coworker_progress.is_coworker_record_marker(txt) for txt in all_texts):
        for txt in texts or all_texts:
            if coworker_progress.is_coworker_empty_text(txt) or any(hint in txt for hint in be.COWORKER_EMPTY_HINTS):
                return {
                    "state": "empty",
                    "first_greeting_at": "",
                    "evidence": "UIA:浮层同事沟通区明确显示无记录",
                    "lookup_completed": True,
                    "records": [],
                    "records_complete": True,
                    "first_record_only": True,
                    "observed_at": observed_iso,
                }

    parsed_records: list[dict[str, str]] = []
    unreadable_record_found = False

    if coworker_groups:
        # BOSS sorts coworker communication history newest-first. Only inspect the FIRST record!
        first_grp = coworker_groups[0]
        clean_lines = [
            ln for ln in _merge_adjacent_split_date_time_lines(first_grp)
            if not coworker_progress.is_coworker_chrome_or_non_record(ln)
        ]
        joined = " ".join(clean_lines)
        stamps, has_bad_date = coworker_progress.extract_greeting_timestamps_with_status(
            joined, reference_time=now_utc
        )
        if has_bad_date and not stamps:
            unreadable_record_found = True
        if stamps:
            latest_first = max(stamps)
            parsed_records.append(
                {
                    "greeting_at": coworker_progress.format_cn_timestamp(latest_first),
                    "evidence": "UIA:同事沟通首条列表项时间记录",
                }
            )
        else:
            unreadable_record_found = True
    else:
        # Tier 2: Flat text lines — only extract the FIRST (most recent) coworker contact record!
        candidate_lines: list[str] = _merge_adjacent_split_date_time_lines(
            [txt for txt in texts if not coworker_progress.is_coworker_chrome_or_non_record(txt)]
        )
        if (
            candidate_lines
            and any(coworker_progress.is_coworker_record_marker(ln) for ln in candidate_lines)
            and not any(
                coworker_progress.extract_greeting_timestamps(ln, reference_time=now_utc)
                for ln in candidate_lines
            )
            and sidebar_texts
        ):
            candidate_lines = _merge_adjacent_split_date_time_lines(
                [txt for txt in sidebar_texts if not coworker_progress.is_coworker_chrome_or_non_record(txt)]
            )

        n = len(candidate_lines)
        line_parsed = [
            coworker_progress.extract_greeting_timestamps_with_status(ln, reference_time=now_utc)
            for ln in candidate_lines
        ]
        line_stamps: list[list[datetime]] = [pair[0] for pair in line_parsed]
        line_bad_date: list[bool] = [pair[1] for pair in line_parsed]
        line_is_marker: list[bool] = [
            coworker_progress.is_coworker_record_marker(ln) for ln in candidate_lines
        ]

        for idx in range(n):
            if not line_is_marker[idx]:
                continue
            if line_stamps[idx] and not line_bad_date[idx]:
                latest_first = max(line_stamps[idx])
                parsed_records.append(
                    {
                        "greeting_at": coworker_progress.format_cn_timestamp(latest_first),
                        "evidence": "UIA:同事沟通首条时间记录",
                    }
                )
                break
            if line_bad_date[idx]:
                unreadable_record_found = True
                break

            paired_idx: int | None = None
            saw_bad_neighbor = False
            for delta in (1, -1, 2, -2):
                cand_idx = idx + delta
                if cand_idx < 0 or cand_idx >= n or line_is_marker[cand_idx]:
                    continue
                if abs(delta) == 2:
                    mid_idx = idx + (1 if delta > 0 else -1)
                    if line_is_marker[mid_idx]:
                        continue
                if line_bad_date[cand_idx]:
                    saw_bad_neighbor = True
                if line_stamps[cand_idx]:
                    paired_idx = cand_idx
                    break

            if paired_idx is not None and not line_bad_date[paired_idx] and not saw_bad_neighbor:
                latest_first = max(line_stamps[paired_idx])
                parsed_records.append(
                    {
                        "greeting_at": coworker_progress.format_cn_timestamp(latest_first),
                        "evidence": "UIA:同事沟通相邻节点首条时间记录",
                    }
                )
            else:
                unreadable_record_found = True
            break

    if parsed_records:
        return {
            "state": "records",
            "first_greeting_at": parsed_records[0]["greeting_at"],
            "evidence": "UIA:同事沟通区已读取首条最近沟通时间记录",
            "lookup_completed": True,
            "records": parsed_records[:1],
            "records_complete": True,
            "first_record_only": True,
            "observed_at": observed_iso,
        }

    if unreadable_record_found:
        return {
            "state": "records",
            "first_greeting_at": "",
            "evidence": "UIA:存在同事沟通记录但时间无法解析",
            "lookup_completed": False,
            "records": [""],
            "records_complete": False,
            "observed_at": observed_iso,
        }

    if overlay.coworker_tab is not None:
        # Tab exists but no readable records and no explicit empty hint -> fail-closed!
        return {
            "state": "unavailable",
            "first_greeting_at": "",
            "evidence": "UIA:存在同事沟通标签但未能读取明细或空态提示",
            "lookup_completed": False,
            "records": [],
            "records_complete": False,
            "observed_at": observed_iso,
        }

    # Gate 0.6 live observation: BOSS omits coworker tab/panel entirely when candidate has no coworker records.
    if not strict_require_tab and overlay.greeting_button is not None:
        return {
            "state": "not_found",
            "first_greeting_at": "",
            "evidence": "UIA:浮层右侧栏已核验，未渲染同事沟通记录区",
            "lookup_completed": True,
            "records": [],
            "records_complete": True,
            "observed_at": observed_iso,
        }

    return {
        "state": "unavailable",
        "first_greeting_at": "",
        "evidence": "UIA:浮层同事沟通区不可读",
        "lookup_completed": False,
        "records": [],
        "records_complete": False,
        "observed_at": observed_iso,
    }


# ------------------------------------------------------------------ ElectronGreetingLoop


class ElectronGreetingLoop:
    """Safe, interruptible, single-candidate greeting execution loop for BOSS Electron."""

    def __init__(
        self,
        config: LoopConfig,
        *,
        boss_adapter: be.BossElectronAdapter | None = None,
        anomaly_monitor: anomaly_mod.AnomalyMonitor | None = None,
        config_provider: cfg_mod.ConfigProvider | None = None,
        llm: llm_client.LLMClient | None = None,
        ocr_fn: Callable[[bytes, int, int], dict[str, Any] | str] | None = None,
        fallback_ocr_fn: Callable[[bytes, int, int], dict[str, Any] | str] | None = None,
        coworker_reader: Callable[[be.ResumeOverlay, be.BossElectronAdapter], dict[str, Any]] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        on_health_alert: Callable[[dict[str, Any]], None] | None = None,
        on_log: Callable[[dict[str, Any]], None] | None = None,
        auto_reply_handler: Callable[..., dict[str, Any]] | None = None,
        auto_reply_due: Callable[[], bool] | None = None,
        ui_lock: threading.RLock | None = None,
        before_capture: Callable[[threading.Event], bool] | None = None,
        smart_fallback: Callable[[Any], bool] | None = None,
        platform_reporter: Any | None = None,
        platform_client: Any | None = None,
        composition_visible_fn: Callable[[], bool] | None = None,
        foreground_window_fn: Callable[[], int] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self.profile_path = Path(config.profile_path).resolve()
        self.db_path = Path(config.db_path) if config.db_path is not None else state_paths.ledger_db_path()
        self.boss = boss_adapter or be.BossElectronAdapter()
        self.provider = config_provider or cfg_mod.LocalDesktopConfigProvider()
        self._explicit_llm = llm
        self._llm_instance: llm_client.LLMClient | None = llm
        self._ocr_fn = ocr_fn or run_dual_ocr_on_bgra
        self._fallback_ocr_fn = (
            fallback_ocr_fn
            if fallback_ocr_fn is not None
            else (run_windows_ocr_on_bgra if ocr_fn is None else None)
        )
        self._coworker_reader = coworker_reader
        self._on_progress = on_progress
        self._on_health_alert = on_health_alert
        self._on_log = on_log
        self._auto_reply_handler = auto_reply_handler
        self._auto_reply_due = auto_reply_due
        self._reply_accepts_cancel = False
        if auto_reply_handler is not None:
            try:
                inspect.signature(auto_reply_handler).bind("", cancel_check_fn=self._combined_cancel_reason)
                self._reply_accepts_cancel = True
            except (TypeError, ValueError):
                pass
        self._ui_lock = ui_lock or threading.RLock()
        self._before_capture = before_capture
        self._smart_fallback = smart_fallback
        self._platform_reporter = platform_reporter
        self._platform_client = (
            platform_client
            if platform_client is not None
            else getattr(platform_reporter, "client", None)
        )
        self._composition_visible = composition_visible_fn or focus_guard.composition_visible
        self._foreground_window = foreground_window_fn or focus_guard.foreground_window
        self._sleep = sleep_fn
        self._monotonic = monotonic_fn
        self._clock = clock_fn or (lambda: datetime.now(timezone.utc))

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_generation = 0
        self._skip_current = threading.Event()
        self._checking_receipt = False
        self._wake_event = threading.Event()
        self._config_lock = threading.RLock()
        self._active_mapping_context: dict[str, Any] | None = None
        self._active_wordbook_meta: dict[str, Any] | None = None
        self.boss_job_title: str = str(config.boss_job_title or "").strip()
        self._recommend_job_synced: bool = False
        self._last_recommend_return = -float("inf")
        self._filter_job: str | None = None
        self._recommend_filters_synced: bool = False
        self._applied_list_filters: dict[str, Any] | None = None
        self._failed_filter_sync: tuple[str, dict[str, Any]] | None = None
        self._vip_degraded_filter_fields: set[str] = set()
        self._pending_job_switch: bool = False
        self._quota_job_index = 0
        if config.quota_jobs:
            self._active_mapping_context = dict(config.quota_jobs[0][2])
        self._quota_exhausted: set[str] = set()
        self._opened_resumes: dict[tuple[str, str], str] = {}
        self._quota_seen: dict[str, set[str]] = {}
        self._quota_rotate = False
        self._quota_profiles: dict[str, Path] = {}
        self._verified_outcome_identity: tuple[str, str, str, str, str] | None = None
        self._quota_day = ""
        self._run_id: str = str(config.run_id or "")
        self._emitted_alert_codes: set[str] = set()
        self._last_processed_overlay_sig: str = ""
        self._last_processed_overlay: be.ResumeOverlay | None = None
        self._last_open_failure_reason: str = ""
        self._last_clean_gate_mono: float = -999.0
        self._health_stage = ("", 0.)
        self._health_samples = ()
        self._uia_scan_seconds = 0.
        self._retained_job_badge = 0
        self._retained_job_scope = None
        self._partial_reply_scan = None
        self._auto_reply_no_progress_until: float = 0.0
        self._auto_reply_no_progress_badge: int = 0
        self._auto_reply_no_progress_cooldown_s: float = 75.0
        self._last_auto_reply_interleave_at: float = -999.0
        self._last_interleave_no_progress: bool = False
        self._stage_judged_hashes: set[str] = set()
        self._stage_opened_hashes: set[str] = set()

        if anomaly_monitor is not None:
            self.anomaly_monitor = anomaly_monitor
        else:
            self.anomaly_monitor = anomaly_mod.AnomalyMonitor(
                boss_adapter=self.boss,
                db_path=self.db_path,
                get_active_run_id=lambda: self._run_id or None,
                on_alert=self._handle_alert_callback,
                clock_fn=self._clock,
            )

        # Parse & snapshot HR job configuration upfront (fail-fast on invalid MD)
        self.rules = self._load_job_rules(self.profile_path)
        self.job_cfg: dict[str, Any] = dict(self.rules.get("hr_job_config") or {})
        self.position = str(self.job_cfg.get("position") or self.profile_path.stem)
        self.namespace = str(self.rules.get("namespace") or self.position)

    @staticmethod
    def _load_job_rules(profile_path: Path) -> dict[str, Any]:
        if not profile_path.is_file():
            raise FileNotFoundError(f"job_profile_not_found:{profile_path}")
        raw = profile_path.read_text(encoding="utf-8-sig")
        if not hr_job.is_hr(raw):
            raise ValueError("job_profile_must_be_hr_markdown")
        return hr_job.snapshot(profile_path)

    @property
    def run_id(self) -> str:
        return self._run_id

    def _record_greet_speed(self, sent_at: float | None = None) -> None:
        # Use actual dispatch times for confirmed sends, including replies, filters and pauses.
        # Adjacent intervals telescope to last - first. Publish one immutable snapshot to the HUD.
        if sent_at is not None:
            first, _, count = getattr(self, "_greet_window", (sent_at, sent_at, 0))
            self._greet_window = (first if count else sent_at, sent_at, count + 1)
        # ETA remains a separate active-time estimate, excluding pauses.
        now = self.active_seconds()
        last, pace = getattr(self, "_greet_speed", (0, 0.0))
        interval = now - last
        if interval > 0:
            self._greet_speed = (now, interval if not pace else 0.7 * pace + 0.3 * interval)

    def greeting_average(self) -> float | None:
        first, last, count = getattr(self, "_greet_window", (0., 0., 0))
        return round((last - first) / (count - 1), 1) if count >= 2 else None

    def greeting_eta(self, remaining: int) -> int | None:
        last, pace = getattr(self, "_greet_speed", (0, 0.0))
        if remaining <= 0:
            return 0
        if pace <= 0:
            return None
        elapsed = max(0, self.active_seconds() - last)
        # Slow scans extend the estimate. Don't count down to zero before a receipt.
        adjusted = pace + max(0, elapsed - pace) * 0.3
        return max(1, round((remaining - 1) * adjusted + max(0.15 * pace, pace - elapsed)))

    def request_pause(self, reason: str = "manual_pause") -> None:
        self._pause_event.set()
        self._pause_generation += 1
        self._pause_duration(reason)
        self._wake_event.set()

    def request_skip_current(self) -> None:
        # Coalesce repeated clicks. Only the worker thread may act on the BOSS window.
        self._skip_current.set()
        self._wake_event.set()

    def request_resume(self) -> None:
        self._update_duration("resume")
        # Job selections and the signed-in account may change during a pause.
        self._retained_job_badge = 0
        self._unmapped_badge = self._auto_reply_no_progress_badge = 0
        self._partial_reply_scan = None
        if self._failed_filter_sync is not None:
            self._recommend_job_synced = False
            self._failed_filter_sync = None
        self._pause_event.clear()
        self._emitted_alert_codes.clear()
        self._wake_event.set()

    def signal_stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()

    def request_stop(self) -> None:
        self.signal_stop()
        self._update_duration("stop")

    def _update_duration(self, event_type: str, reason: str = "") -> None:
        if self._platform_reporter is not None:
            try:
                self._platform_reporter.update_duration(self._monotonic(), event_type, reason=reason)
            except Exception:
                self._emit_log("warning", "run_duration_report_failed")

    def _pause_duration(self, reason: str) -> None:
        event = (
            "captcha_alert"
            if reason == anomaly_mod.AnomalyCode.HUMAN_VERIFICATION_REQUIRED.value
            else "pause"
        )
        self._update_duration(event, reason)

    def active_seconds(self) -> int:
        if self._platform_reporter is None:
            return 0
        return self._platform_reporter.active_seconds(self._monotonic())

    def hot_swap_profile(
        self,
        profile_path: Path | str,
        *,
        job_title: str = "",
        mapping: dict[str, Any] | None = None,
        wordbook_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically hot-reload wordbook rules & cloud mapping context during an active run."""
        resolved = Path(profile_path).resolve()
        new_rules = self._load_job_rules(resolved)
        new_job_cfg = dict(new_rules.get("hr_job_config") or {})
        new_position = str(job_title or new_job_cfg.get("position") or resolved.stem)
        new_namespace = str(new_rules.get("namespace") or new_position)
        with self._config_lock:
            self.profile_path = resolved
            self.config.profile_path = resolved
            self.rules = new_rules
            self.job_cfg = new_job_cfg
            self.position = new_position
            self.namespace = new_namespace
            new_lf = self._panel_list_filters(new_job_cfg)
            if self._applied_list_filters != new_lf:
                self._recommend_filters_synced = False
                self._recommend_job_synced = False
            if mapping is not None:
                self._active_mapping_context = dict(mapping)
                mapped_boss_title = str(mapping.get("boss_published_title") or "").strip()
                if mapped_boss_title and mapped_boss_title != self.boss_job_title:
                    self.boss_job_title = mapped_boss_title
                    self.config.boss_job_title = mapped_boss_title
                    self._recommend_job_synced = False
                    self._recommend_filters_synced = False
                    self._pending_job_switch = True
            if wordbook_meta is not None:
                self._active_wordbook_meta = dict(wordbook_meta)
        self._emit_log(
            "info",
            f"已实时热切换岗位词库与云端映射：{new_position}",
            profile=str(resolved),
            job_id=(mapping or {}).get("job_id"),
            company_id=(mapping or {}).get("company_id"),
        )
        return {
            "ok": True,
            "profile_path": str(resolved),
            "position": new_position,
            "namespace": new_namespace,
            "mapping": dict(self._active_mapping_context) if self._active_mapping_context else None,
            "wordbook_meta": dict(self._active_wordbook_meta) if self._active_wordbook_meta else None,
        }

    def _quota_context(self) -> tuple[GreetingQuotas, str, str]:
        store = self.config.quota_store
        assert store is not None
        account = self.config.quota_account
        if self.config.current_quota_account:
            try:
                current_account = self.config.current_quota_account()
            except Exception as exc:
                raise _LoopHalt("quota_account_changed", state="stopped") from exc
            if current_account != account:
                raise _LoopHalt("quota_account_changed", state="stopped")
        return store, account, self.config.quota_jobs[self._quota_job_index][0]

    def _choose_quota_job(self) -> set[str] | None:
        store, account, _ = self._quota_context()
        jobs = self.config.quota_jobs
        prev_index = self._quota_job_index
        prev_key = jobs[prev_index][0] if jobs else ""
        prev_title = str(jobs[prev_index][2].get("boss_published_title") or prev_key) if jobs else ""
        self._quota_rotate = False
        # Strictly sequential top-to-bottom multi-job execution:
        # finish each checked job's remaining target (or exhaust its candidate list) before switching to the next job.
        for index in range(len(jobs)):
            job, profile, mapping = jobs[index]
            quota = store.snapshot(account, job)
            if quota["day"] != self._quota_day:
                self._quota_day = quota["day"]
                self._quota_exhausted.clear()
                self._quota_seen.clear()
            if not quota["remaining"] or job in self._quota_exhausted:
                continue
            if index != self._quota_job_index:
                if profile is None:
                    profile = self._quota_profiles.get(job)
                    if profile is None:
                        if self.config.load_quota_profile is None:
                            raise _LoopHalt("quota_profile_unavailable", state="error")
                        profile = self.config.load_quota_profile(mapping)
                        self._quota_profiles[job] = profile
                # A profile fetch may overlap a quota edit.
                refreshed = store.snapshot(account, job)
                if not refreshed["remaining"]:
                    continue
                next_title = str(mapping.get("boss_published_title") or job)
                if prev_title and prev_title != next_title:
                    switch_reason_zh = (
                        "推荐列表已无更多符合条件的未读候选人"
                        if prev_key in self._quota_exhausted
                        else "已完成设定打招呼目标"
                    )
                    self._emit_log(
                        "info",
                        f"岗位「{prev_title}」{switch_reason_zh}，按列表顺序切换至下一岗位「{next_title}」",
                    )
                self.hot_swap_profile(profile, mapping=mapping)
                self._pending_job_switch = True
                self._quota_job_index = index
            return self._quota_seen.setdefault(job, set())
        # An empty recommendation page is not proof that the target was reached.
        remaining = sum(store.snapshot(account, job)["remaining"] for job, _, _ in jobs)
        if remaining:
            if self.config.wait_on_pause:
                return None  # Live hosting keeps the ledger running and replies enabled.
            self._emit_log("warning", f"暂无可用推荐，仍需招呼 {remaining} 人，已暂停并保留剩余目标")
            raise _LoopHalt("recommendations_exhausted", state="paused")
        raise _LoopHalt("job_quotas_finished", state="completed")

    def _wait_for_recommendations(self, summary):
        """Stay responsive without turning a temporary empty batch into a manual pause."""
        store, account, _ = self._quota_context()
        def state():
            return tuple((job, q["day"], q["remaining"]) for job, _, _ in self.config.quota_jobs
                         for q in (store.snapshot(account, job),))
        initial = state()
        remaining = sum(row[2] for row in initial)
        self._emit_log("info", f"暂无新推荐，剩余 {remaining} 人，60 秒后复查，期间继续检查未读")
        deadline = self._monotonic() + 60
        while True:
            left = deadline - self._monotonic()
            if left <= 0 or self._pending_job_switch or not remaining:
                break
            self._emit_progress(summary, stage="waiting_recommendations",
                                detail=f"剩余 {remaining} 人，{max(1, round(left))} 秒后复查")
            self._interruptible_sleep(min(5., left))
            self._quota_context()
            if state() != initial or self._pending_job_switch:
                break
            if not self._wait_parked_renderer(summary):
                self._maybe_interleave_auto_reply(summary, trigger="waiting_recommendations")
        self._quota_exhausted.clear()
        self._recommend_job_synced = False
        self._fresh_batch_cards_mono = -999.
        self._emit_progress(summary, stage="running", detail="recheck_recommendations")

    def _skip_unavailable_job(self, target: str, result: dict[str, Any]) -> bool:
        """Skip only this round, never decrement quota or dispatch on the previous job."""
        if self.config.quota_store is None or not result.get("confirmed_absent"):
            return False
        self._pre_action_gate()
        _, _, key = self._quota_context()
        with self._config_lock:
            if (self.boss_job_title != target
                    or self.config.quota_jobs[self._quota_job_index][2].get("boss_published_title") != target):
                return False
            self._quota_exhausted.add(key)
            self._quota_rotate = True
            self._pending_job_switch = False
            self._recommend_job_synced = False
        self._emit_log("warning", f"多次核对推荐页岗位列表，未找到「{target}」，本轮跳过，保留剩余目标")
        return True

    def _exhaust_quota_job(self) -> bool:
        if self.config.quota_store is None:
            return False
        cur_job_key, _, cur_mapping = self.config.quota_jobs[self._quota_job_index]
        cur_title = str(cur_mapping.get("boss_published_title") or cur_job_key)
        self._quota_exhausted.add(cur_job_key)
        self._quota_rotate = True
        self._emit_log(
            "info",
            f"岗位「{cur_title}」推荐列表暂无更多未读候选人，准备按列表顺序检查下一勾选岗位",
        )
        return True

    @staticmethod
    def _prepare_greeting_dispatch(element: Any) -> Callable[[], Any] | None:
        """Resolve a UIA action before reservation. Once invoked, never try a second pattern."""
        be.assert_safe_action_target(element)
        import focus_guard

        legacy_act = be._element_legacy_default_action(element).strip().casefold()
        ancestor_only = legacy_act in ("点击祖先实体", "click ancestor")
        order = (
            (
                (be.PAT_INVOKE, "Invoke", "IUIAutomationInvokePattern", "invoke_pattern"),
                (be.PAT_LEGACY, "DoDefaultAction", "IUIAutomationLegacyIAccessiblePattern", "legacy_default_action"),
            )
            if ancestor_only
            else (
                (be.PAT_LEGACY, "DoDefaultAction", "IUIAutomationLegacyIAccessiblePattern", "legacy_default_action"),
                (be.PAT_INVOKE, "Invoke", "IUIAutomationInvokePattern", "invoke_pattern"),
            )
        )
        for pattern_id, method, interface, route_name in order:
            try:
                pattern = element.GetCurrentPattern(pattern_id)
                if not pattern:
                    continue
                if not hasattr(pattern, method):
                    from comtypes.gen import UIAutomationClient

                    pattern = pattern.QueryInterface(getattr(UIAutomationClient, interface))
                action_fn = getattr(pattern, method)

                def _dispatch(_fn: Callable[[], Any] = action_fn) -> Any:
                    with focus_guard.self_input_scope():
                        return _fn()

                setattr(_dispatch, "dispatch_route", route_name)
                setattr(_dispatch, "legacy_default_action", legacy_act)
                return _dispatch
            except Exception:
                continue
        return None

    def _view_limit_reached(self, summary: LoopSummary) -> bool:
        return self.config.max_views > 0 and summary.viewed >= self.config.max_views

    def _run_target_reached(self, summary: LoopSummary) -> bool:
        return self.config.quota_store is None and summary.sent >= self.config.target

    # ------------------------------------------------------------------ Events & Logging

    def _emit_log(self, level: str, message: str, **meta: Any) -> None:
        entry = {
            "at": self._clock().isoformat(),
            "level": level,
            "component": "electron_greeting_loop",
            "run_id": self._run_id,
            "message": llm_client.redact_pii(message),
            "meta": llm_client.redact_payload(meta) if meta else {},
        }
        if self._on_log is not None:
            try:
                self._on_log(entry)
            except Exception:
                pass

    def _emit_progress(self, summary: LoopSummary, *, stage: str, detail: str = "") -> None:
        if self._on_progress is None:
            return
        payload = summary.to_dict()
        payload["stage"] = stage
        payload["detail"] = llm_client.redact_pii(detail)
        try:
            self._on_progress(payload)
        except Exception:
            pass

    def _handle_alert_callback(self, alert: dict[str, Any]) -> None:
        code = str(alert.get("code") or "")
        if code:
            self._emitted_alert_codes.add(code)
        if self._on_health_alert is not None:
            try:
                self._on_health_alert(alert)
            except Exception:
                pass

    def _ensure_alert_pushed(self, alert: dict[str, Any] | None) -> None:
        if not alert:
            return
        code = str(alert.get("code") or "")
        if code and code in self._emitted_alert_codes:
            return
        self._handle_alert_callback(alert)

    # ------------------------------------------------------------------ SQLite Ledger Helpers

    def _ensure_run_record(self) -> str:
        with contextlib.closing(ledger.connect(self.db_path)) as db:
            if self._run_id:
                try:
                    ledger.run_row(db, self._run_id)
                    return self._run_id
                except ValueError:
                    pass
            run_id = self._run_id or uuid.uuid4().hex
            at_iso = ledger.iso(self._clock())
            prof_hash = ledger.profile_hash(self.profile_path)
            with run_admission.start(db):
                db.execute(
                    """INSERT INTO runs(
                           run_id, started_at, deadline_at, target, profile_path,
                           profile_hash, min_score, max_views, admission_build_id,
                           candidate_namespace, evaluation_mode, rule_snapshot
                       ) VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, ?, 'resume', ?)""",
                    (
                        run_id,
                        at_iso,
                        int(self.config.target),
                        str(self.profile_path),
                        prof_hash,
                        int(self.config.min_score),
                        int(self.config.max_views),
                        run_admission.BUILD_ID,
                        self.namespace,
                        json.dumps(self.rules, ensure_ascii=False),
                    ),
                )
                db.execute(
                    """INSERT OR REPLACE INTO run_control(run_id, state, updated_at)
                       VALUES (?, 'running', ?)""",
                    (run_id, at_iso),
                )
            self._run_id = run_id
            return run_id

    def _ledger_control_state(self) -> str:
        if not self._run_id or not self.db_path.exists():
            return "running"
        try:
            # The run already exists. Re-read live pause/stop state without
            # running all schema migrations during every identity check.
            uri = self.db_path.resolve().as_uri() + "?mode=ro"
            with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
                db.row_factory = sqlite3.Row
                return ledger.control_state(db, self._run_id)
        except (sqlite3.Error, OSError):
            try:
                with contextlib.closing(ledger.connect(self.db_path)) as db:
                    return ledger.control_state(db, self._run_id)
            except (sqlite3.Error, OSError, ValueError):
                return "paused"
        except ValueError:
            return "paused"

    def _current_display_info(self) -> tuple[str, str]:
        disp_fn = getattr(self.boss, "current_display_info", None)
        if callable(disp_fn):
            try:
                side, zh = disp_fn()
                return str(side), str(zh)
            except Exception:
                pass
        on_sec = bool(getattr(self.boss, "is_on_secondary_display", lambda: False)())
        return ("secondary", "副屏") if on_sec else ("primary", "主屏")

    def _cache_resume_capture_image(
        self,
        candidate_id: str,
        capture_frame: tuple[bytes, int, int] | None,
    ) -> str:
        """Persist one identity-verified WebP resume screenshot in the 7-day local capture cache."""
        if capture_frame is None:
            return ""
        try:
            raw, _mime, ext = encode_review_image(*capture_frame)
            if not raw:
                return ""
            cache_dir = state_paths.resume_capture_cache_dir()
            cache_dir.mkdir(parents=True, exist_ok=True)
            run_tag = re.sub(r"[^A-Za-z0-9_-]", "", str(self._run_id or "run"))[:24] or "run"
            digest = hashlib.sha256(f"{self._run_id}\x00{candidate_id}".encode("utf-8")).hexdigest()[:16]
            out_path = cache_dir / f"resume_{run_tag}_{digest}.{ext}"
            tmp_path = out_path.with_suffix(f".{ext}.tmp")
            tmp_path.write_bytes(raw)
            os.replace(tmp_path, out_path)
            return str(out_path)
        except Exception:
            return ""

    @staticmethod
    def _build_resume_highlights(
        evidence: resume_acquisition.Evidence | None,
        score_detail: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if evidence is None:
            return None
        boxes = getattr(evidence, "ocr_boxes", None)
        size = getattr(evidence, "ocr_image_size", None)
        if not boxes or not isinstance(size, tuple) or len(size) != 2:
            return None
        return resume_ocr.build_resume_highlights(
            ocr_boxes=boxes,
            image_width=int(size[0]),
            image_height=int(size[1]),
            score_detail=score_detail,
        )

    def _candidate_run_digest(self, candidate_id: str) -> str:
        return hashlib.sha256(f"{self._run_id}\x00{candidate_id}".encode("utf-8")).hexdigest()

    def _record_stage_list_judged(
        self,
        candidate_id: str,
        summary: LoopSummary,
        *,
        emit: bool = True,
    ) -> bool:
        """Idempotently record `列表判断 +1` immediately when list prefilter finishes and push real-time progress."""
        digest = self._candidate_run_digest(candidate_id)
        if digest in self._stage_judged_hashes:
            return False
        self._stage_judged_hashes.add(digest)
        summary.viewed += 1
        stamp = ledger.iso(self._clock())
        with contextlib.suppress(Exception):
            with contextlib.closing(ledger.connect(self.db_path)) as db:
                with run_safety.action_lock(db):
                    ordinal = (
                        db.execute(
                            "SELECT COALESCE(MAX(ordinal), 0) + 1 FROM candidate_progress WHERE run_id=?",
                            (self._run_id,),
                        ).fetchone()[0]
                    )
                    db.execute(
                        "INSERT OR IGNORE INTO candidate_visits(run_id, candidate_id, candidate_hash, ordinal) VALUES (?, ?, ?, ?)",
                        (self._run_id, candidate_id, digest, ordinal),
                    )
                    db.execute(
                        """INSERT OR IGNORE INTO candidate_progress(
                               run_id, candidate_hash, ordinal, started_at
                           ) VALUES (?, ?, ?, ?)""",
                        (self._run_id, digest, ordinal, stamp),
                    )
        if emit:
            self._emit_progress(summary, stage="list_judged")
        return True

    def _rollback_aborted_preopen_judge(self, candidate_id: str, summary: LoopSummary) -> None:
        """Rollback tentative list-judge count ONLY if pre-open discovered card was already viewed or previous overlay stuck."""
        digest = self._candidate_run_digest(candidate_id)
        if digest not in self._stage_judged_hashes or digest in self._stage_opened_hashes:
            return
        self._stage_judged_hashes.discard(digest)
        summary.viewed = max(0, summary.viewed - 1)
        with contextlib.suppress(Exception):
            with contextlib.closing(ledger.connect(self.db_path)) as db:
                with run_safety.action_lock(db):
                    db.execute(
                        "DELETE FROM candidate_progress WHERE run_id=? AND candidate_hash=? AND electronic_opened_at IS NULL",
                        (self._run_id, digest),
                    )
                    db.execute(
                        "DELETE FROM candidate_visits WHERE run_id=? AND candidate_hash=?",
                        (self._run_id, digest),
                    )

    def _record_stage_resume_opened(
        self,
        candidate_id: str,
        summary: LoopSummary,
        *,
        emit: bool = True,
    ) -> bool:
        """Idempotently record `消耗查看次数 +1` immediately when resume overlay opens and push real-time progress."""
        self._record_stage_list_judged(candidate_id, summary, emit=False)
        digest = self._candidate_run_digest(candidate_id)
        if digest in self._stage_opened_hashes:
            return False
        self._stage_opened_hashes.add(digest)
        summary.electronic_opened += 1
        stamp = ledger.iso(self._clock())
        with contextlib.suppress(Exception):
            with contextlib.closing(ledger.connect(self.db_path)) as db:
                with run_safety.action_lock(db):
                    ordinal = (
                        db.execute(
                            "SELECT COALESCE(MAX(ordinal), 0) + 1 FROM candidate_progress WHERE run_id=?",
                            (self._run_id,),
                        ).fetchone()[0]
                    )
                    db.execute(
                        """INSERT INTO candidate_progress(
                               run_id, candidate_hash, ordinal, started_at, electronic_opened_at
                           ) VALUES (?, ?, ?, ?, ?)
                           ON CONFLICT(run_id, candidate_hash) DO UPDATE SET
                               electronic_opened_at = COALESCE(candidate_progress.electronic_opened_at, excluded.electronic_opened_at)""",
                        (self._run_id, digest, ordinal, stamp, stamp),
                    )
        if emit:
            self._emit_progress(summary, stage="resume_opened")
        return True

    def _ledger_record_candidate(
        self,
        candidate_id: str,
        *,
        status: str,
        electronic_opened: bool = False,
        filter_detail: str = "",
        reason: str = "",
        card: be.RecommendCard | None = None,
        overlay: be.ResumeOverlay | None = None,
        score_detail: dict[str, Any] | None = None,
        duration_seconds: float | None = None,
        ai_decision: str = "",
        ocr_text: str = "",
        resume_image_path: str = "",
        resume_highlights: dict[str, Any] | None = None,
    ) -> None:
        if status not in ("pending", "sent", "not-sent", "unknown", "skipped", "review"):
            status = "review"
        stamp = ledger.iso(self._clock())
        reason_clean = llm_client.redact_pii(str(reason or ""))[:240]
        reason_zh = (llm_client.redact_pii(filter_detail)[:200] if filter_detail and reason_clean.startswith("list_filter_")
                     else format_decision_reason_zh(reason_clean, status, score_detail=score_detail))
        exact_boss_name = _extract_boss_candidate_name(card=card, overlay=overlay, ocr_text=ocr_text)
        alias = exact_boss_name or _extract_candidate_alias(card, candidate_id, overlay=overlay, ocr_text=ocr_text)
        account = self._read_display_name_account()
        owner = self.config.greeting_record_owner(account) if self.config.greeting_record_owner else ""
        if display := self.config.on_candidate_display_name:
            if overlay is not None and self._verified_outcome_identity:
                observed_id, signature, observed_account, name, geek_id = self._verified_outcome_identity
                if (observed_id, signature, observed_account) == (candidate_id, overlay.identity_signature(), account):
                    display(
                        candidate_id,
                        full_name(name or exact_boss_name),
                        account,
                        geek_id or (card.native_geek_id if card else ""),
                    )
        disp_side, disp_zh = self._current_display_info()
        score_val = (
            int(score_detail["score"])
            if isinstance(score_detail, dict) and isinstance(score_detail.get("score"), (int, float))
            else None
        )
        pos_hits = [
            str(h.get("word") or "")
            for h in ((score_detail or {}).get("hits") or [])
            if isinstance(h, dict) and h.get("word")
        ]
        neg_hits = [
            str(h.get("word") or "")
            for h in ((score_detail or {}).get("negative_hits") or [])
            if isinstance(h, dict) and h.get("word")
        ]
        pos_hits = list(dict.fromkeys(pos_hits))[:12]
        neg_hits = list(dict.fromkeys(neg_hits))[:12]
        with self._config_lock:
            job_label = str(self.boss_job_title or self.position or "")
        detail_meta = {
            "candidate_id": candidate_id,
            "candidate_name": exact_boss_name,
            "candidate_alias": alias,
            "job_title": job_label,
            "decision": status,
            "score": score_val,
            "hits": pos_hits,
            "negative_hits": neg_hits,
            "reason_code": reason_clean,
            "reason_zh": reason_zh,
            "duration_seconds": round(max(0.0, float(duration_seconds)), 2) if duration_seconds is not None else None,
            "ai_decision": str(ai_decision or ""),
            "display": disp_side,
            "display_label": disp_zh,
            "resume_image_path": str(resume_image_path or "") or None,
            "resume_highlights": resume_highlights if isinstance(resume_highlights, dict) else None,
        }
        status_label = {
            "sent": "已打招呼",
            "skipped": "已跳过",
            "review": "转人工复核",
            "unknown": "回执待确认",
        }.get(status, status)
        log_alias = exact_boss_name or alias or "候选人"
        self._emit_log(
            "info",
            f"[{disp_zh}] {log_alias} -> {status_label}",
            display=disp_side,
            decision=status,
        )
        with contextlib.closing(ledger.connect(self.db_path)) as db:
            with run_safety.action_lock(db):
                digest = hashlib.sha256(f"{self._run_id}\x00{candidate_id}".encode("utf-8")).hexdigest()
                ordinal = (
                    db.execute(
                        "SELECT COALESCE(MAX(ordinal), 0) + 1 FROM candidate_progress WHERE run_id=?",
                        (self._run_id,),
                    ).fetchone()[0]
                )
                db.execute(
                    "INSERT OR IGNORE INTO candidate_visits(run_id, candidate_id, candidate_hash, ordinal) VALUES (?, ?, ?, ?)",
                    (self._run_id, candidate_id, digest, ordinal),
                )
                db.execute(
                    """INSERT INTO candidate_progress(
                           run_id, candidate_hash, ordinal, started_at, electronic_opened_at, finished_at
                       ) VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(run_id, candidate_hash) DO UPDATE SET
                           electronic_opened_at = COALESCE(candidate_progress.electronic_opened_at, excluded.electronic_opened_at),
                           finished_at = excluded.finished_at""",
                    (
                        self._run_id,
                        digest,
                        ordinal,
                        stamp,
                        stamp if electronic_opened else None,
                        stamp,
                    ),
                )
                sent_at = stamp if status == "sent" else None
                db.execute(
                    """INSERT INTO candidates(
                           candidate_hash, project, run_id, status, token, created_at, sent_at, updated_at
                       ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?)
                       ON CONFLICT(candidate_hash) DO UPDATE SET
                           status = excluded.status,
                           sent_at = COALESCE(candidates.sent_at, excluded.sent_at),
                           updated_at = excluded.updated_at""",
                    (digest, self.namespace, self._run_id, status, stamp, sent_at, stamp),
                )
                if reason_clean:
                    audit = db.execute(
                        "INSERT INTO run_audit(run_id, at, event, detail) VALUES (?, ?, ?, ?)",
                        (self._run_id, stamp, f"candidate_{status}", reason_clean),
                    )
                    db.execute("INSERT INTO greeting_record_owners VALUES (?, ?, ?)",
                               (self._run_id, f"audit:{audit.lastrowid}", owner))
                previous = db.execute(
                    "SELECT owner FROM greeting_record_owners WHERE run_id=? AND record_key=?",
                    (self._run_id, digest),
                ).fetchone()
                if previous and previous[0] and previous[0] != owner:
                    return
                try:
                    db.execute(
                        """CREATE TABLE IF NOT EXISTS assessments (
                               run_id TEXT NOT NULL,
                               candidate_hash TEXT NOT NULL,
                               candidate_name TEXT NOT NULL,
                               started_at TEXT NOT NULL,
                               ended_at TEXT NOT NULL,
                               list_score INTEGER,
                               list_evidence TEXT,
                               electronic_score INTEGER,
                               electronic_evidence TEXT,
                               attachment_score INTEGER,
                               attachment_evidence TEXT,
                               overall_score INTEGER NOT NULL DEFAULT 0,
                               hard_requirements TEXT NOT NULL DEFAULT '',
                               decision TEXT NOT NULL,
                               pros TEXT NOT NULL DEFAULT '',
                               cons TEXT NOT NULL DEFAULT '',
                               electronic_enabled INTEGER NOT NULL DEFAULT 1,
                               send_status TEXT NOT NULL,
                               pdf_status TEXT NOT NULL DEFAULT 'not_applicable',
                               pdf_path TEXT,
                               pdf_note TEXT,
                               updated_at TEXT NOT NULL,
                               report_written INTEGER NOT NULL DEFAULT 0,
                               hard_requirement_override TEXT NOT NULL DEFAULT 'false',
                               hard_requirement_override_note TEXT,
                               assessed_at TEXT,
                               PRIMARY KEY(run_id, candidate_hash)
                           )"""
                    )
                    existing_cols = {
                        row[1] for row in db.execute("PRAGMA table_info(assessments)").fetchall()
                    }
                    if "assessed_at" not in existing_cols:
                        db.execute("ALTER TABLE assessments ADD COLUMN assessed_at TEXT")
                    if "hard_requirements" not in existing_cols:
                        db.execute("ALTER TABLE assessments ADD COLUMN hard_requirements TEXT NOT NULL DEFAULT ''")
                    if "resume_image_path" not in existing_cols:
                        db.execute("ALTER TABLE assessments ADD COLUMN resume_image_path TEXT")
                    hard_req = "pass" if status == "sent" else (reason_clean[:120] or status)
                    overall_score_not_null = score_val if score_val is not None else 0
                    stored_image_path = str(resume_image_path or "") or None
                    db.execute(
                        """INSERT INTO assessments(
                               run_id, candidate_hash, candidate_name, started_at, ended_at,
                               electronic_score, electronic_evidence, overall_score, hard_requirements,
                               decision, pros, cons, electronic_enabled, send_status, resume_image_path,
                               updated_at, assessed_at
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(run_id, candidate_hash) DO UPDATE SET
                               candidate_name = excluded.candidate_name,
                               ended_at = excluded.ended_at,
                               electronic_score = excluded.electronic_score,
                               electronic_evidence = excluded.electronic_evidence,
                               overall_score = excluded.overall_score,
                               hard_requirements = excluded.hard_requirements,
                               decision = excluded.decision,
                               pros = excluded.pros,
                               cons = excluded.cons,
                               electronic_enabled = MAX(assessments.electronic_enabled, excluded.electronic_enabled),
                               send_status = excluded.send_status,
                               resume_image_path = COALESCE(excluded.resume_image_path, assessments.resume_image_path),
                               updated_at = excluded.updated_at,
                               assessed_at = excluded.assessed_at""",
                        (
                            self._run_id,
                            digest,
                            alias,
                            stamp,
                            stamp,
                            score_val,
                            json.dumps(detail_meta, ensure_ascii=False),
                            overall_score_not_null,
                            hard_req,
                            status,
                            "、".join(pos_hits),
                            reason_zh,
                            1 if electronic_opened else 0,
                            status,
                            stored_image_path,
                            stamp,
                            stamp,
                        ),
                    )
                    db.execute("INSERT OR REPLACE INTO greeting_record_owners VALUES (?, ?, ?)",
                               (self._run_id, digest, owner))
                except Exception:
                    pass

    def _freeze_run_with_reason(
        self, pause_reason: str, alert: dict[str, Any] | None = None, *, only_running: bool = False,
    ) -> None:
        self._pause_duration(pause_reason)
        if not self._run_id or not self.db_path.exists():
            return
        at_iso = ledger.iso(self._clock())
        try:
            with contextlib.closing(ledger.connect(self.db_path)) as db:
                with run_safety.action_lock(db):
                    db.execute("BEGIN IMMEDIATE")
                    try:
                        if only_running and ledger.control_state(db, self._run_id) != "running":
                            db.rollback()
                            return
                        db.execute(
                            """INSERT INTO run_control
                               (run_id, state, updated_at, pause_reason, paused_at, paused_seconds)
                               VALUES (?, 'paused', ?, ?, ?, 0)
                               ON CONFLICT(run_id) DO UPDATE SET
                                   state='paused',
                                   updated_at=excluded.updated_at,
                                   pause_reason=excluded.pause_reason,
                                   paused_at=COALESCE(run_control.paused_at, excluded.paused_at)""",
                            (self._run_id, at_iso, pause_reason, at_iso),
                        )
                        db.execute("UPDATE runs SET generation=generation+1 WHERE run_id=?", (self._run_id,))
                        db.execute(
                            "INSERT INTO run_audit(run_id, at, event, detail) VALUES (?, ?, 'loop_freeze', ?)",
                            (self._run_id, at_iso, pause_reason),
                        )
                        if alert:
                            db.execute(
                                "INSERT OR REPLACE INTO settings VALUES (?, ?)",
                                (
                                    f"anomaly_active_alert/{self._run_id}",
                                    json.dumps(alert, ensure_ascii=False),
                                ),
                            )
                        db.commit()
                    except Exception:
                        db.rollback()
                        raise
        except Exception:
            pass

    # ------------------------------------------------------------------ Safety Gates

    def _is_zero_focus_background_mode(self) -> bool:
        """Return True when BOSS runs off primary or via zero-focus noactivate UIA/PrintWindow."""
        try:
            if self._current_display_info()[0] == "secondary":
                return True
        except Exception:
            pass
        backend = getattr(self.boss, "backend", None)
        if callable(getattr(backend, "noactivate_window_scope", None)):
            win = getattr(self.boss, "bound_window", None)
            hwnd = int(getattr(win, "hwnd", 0) or 0) if win is not None else 0
            if hwnd:
                try:
                    return int(self._foreground_window() or 0) != hwnd
                except Exception:
                    return True
            return True
        return False

    def _wait_focus_guard(self, *, require_foreground_focus: bool = False) -> bool:
        """Politely wait while user is composing in IME / typing only when action needs foreground focus."""
        if not focus_guard.ENABLED:
            return True
        zero_focus_bg = self._is_zero_focus_background_mode()
        if zero_focus_bg and not require_foreground_focus:
            return True
        timeout_s = (
            min(2.0, max(0.0, float(self.config.focus_timeout_seconds)))
            if zero_focus_bg
            else max(0.0, float(self.config.focus_timeout_seconds))
        )
        deadline = self._monotonic() + timeout_s
        waited = 0.0
        while True:
            if self._stop_event.is_set():
                raise _LoopHalt("manual_stop", state="stopped")
            if self._pause_event.is_set():
                raise _LoopHalt("manual_pause", state="paused")
            ime_active = bool(self._composition_visible())
            if not ime_active:
                return True
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                if zero_focus_bg:
                    return False
                self._emit_log("warning", "focus_guard_yield_timeout", waited_seconds=round(waited, 2))
                raise _LoopHalt("focus_guard_timeout", state="paused")
            step = min(0.1, remaining)
            self._sleep(step)
            waited += step

    def _is_window_lost_check_enabled(self) -> bool:
        fn = getattr(self.anomaly_monitor, "window_lost_check_enabled", None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:
                return True
        return True

    def _finish_at_greeting_cap(self, close):
        # Never press Enter, Escape, or click a coordinate on a payment surface.
        try:
            self.boss.dispatch_action_once(close)
        except be.BossElectronError:
            pass  # A stale UIA element can also mean the click already took effect.
        for _ in range(3):
            self._sleep(0.35)
            if self._stop_event.is_set() or self._ledger_control_state() == "stopped":
                raise _LoopHalt("manual_stop", state="stopped")
            if self._pause_event.is_set() or self._ledger_control_state() != "running":
                raise _LoopHalt("manual_pause")
            check = self.anomaly_monitor.inspect_once(run_id=self._run_id)
            if check.anomaly_detected or self.anomaly_monitor.active_alert_dict():
                raise _LoopHalt("anomaly:" + (check.alert.code.value if check.alert else "active"))
            if check.cap_close is None and check.screen_clear:
                self._emit_log("info", "BOSS 招呼额度已用完，充值弹窗已关闭，本轮不再打招呼")
                raise _LoopHalt("greeting_cap_reached", state="completed")
        self._freeze_run_with_reason("greeting_cap_dialog_stuck")
        raise _LoopHalt("greeting_cap_dialog_stuck")

    def _pre_action_gate(self, *, check_screenshot: bool = False, allow_recent_scan: bool = False,
                         passive_read: bool = False) -> None:
        """Mandatory pre-step safety check executed before EVERY UI action."""
        if self._stop_event.is_set():
            raise _LoopHalt("manual_stop", state="stopped")
        if self._pause_event.is_set():
            raise _LoopHalt("manual_pause", state="paused")

        db_state = self._ledger_control_state()
        if db_state == "stopped":
            raise _LoopHalt("ledger_stopped", state="stopped")
        if db_state in ("paused", "login_required"):
            reason = None
            try:
                with contextlib.closing(ledger.connect(self.db_path)) as db:
                    reason = ledger.pause_reason(db, self._run_id)
            except Exception:
                pass
            raise _LoopHalt(reason or f"ledger_{db_state}", state="paused")

        last_clean = getattr(self, "_last_clean_gate_mono", -999.0)
        skip_heavy = (
            allow_recent_scan
            and not check_screenshot
            # Comparing two samples does not act on BOSS. Keep the live
            # stop/alert gates; never mark a passive observation as a clean scan.
            and (passive_read or (self._monotonic() - last_clean) < 2.5)
        )
        if not skip_heavy:
            # Real-time read-only anomaly check (human verification, login expired, rate limit, window lost, etc.)
            scan_start = time.perf_counter()
            with be.uia_observation(self.boss, signals_only=True):
                inspection = self.anomaly_monitor.inspect_once(
                    check_screenshot=check_screenshot, check_selectors=False, run_id=self._run_id,
                )
                inspected = time.perf_counter()
                reason_prompt = getattr(self.boss, "has_resume_rejection_prompt", None)
                rejected = not inspection.anomaly_detected and callable(reason_prompt) and reason_prompt()
            scan_time = time.perf_counter() - scan_start
            self._uia_scan_seconds = max(scan_time, getattr(self, "_uia_scan_seconds", 0.) * 0.7)
            if scan_time > 1 and getattr(self, "_on_log", None):
                self._emit_log("info", f"页面异常及弹窗检查耗时 {scan_time:.2f}s"
                               f"（异常检测 {inspected-scan_start:.2f}s，拒绝弹窗 {scan_time-(inspected-scan_start):.2f}s）")
            if inspection.anomaly_detected and inspection.alert is not None:
                self._pause_duration(inspection.alert.code.value)
                alert_dict = inspection.alert.to_dict()
                if not inspection.frozen:
                    self._freeze_run_with_reason(inspection.alert.code.value, alert_dict)
                if not (self.anomaly_monitor._on_alert is not None and (inspection.emitted or inspection.deduplicated)):
                    self._ensure_alert_pushed(alert_dict)
                self._emit_log("warning", f"anomaly_halt code={inspection.alert.code.value}")
                raise _LoopHalt(
                    f"anomaly:{inspection.alert.code.value}",
                    state="paused",
                    alert=alert_dict,
                )

        # Also honor any latched unresolved manual-resume alert
        latched = self.anomaly_monitor.active_alert_dict()
        if (
            latched is not None
            and latched.get("requires_manual_resume")
            and not (str(latched.get("code") or "") == "window_lost" and not self._is_window_lost_check_enabled())
        ):
            self._freeze_run_with_reason(str(latched.get("code") or "anomaly_active"), latched)
            if self.anomaly_monitor._on_alert is None:
                self._ensure_alert_pushed(latched)
            raise _LoopHalt(
                f"anomaly:{latched.get('code')}",
                state="paused",
                alert=latched,
            )

        # Polite focus_guard yield (skip heavy desktop EnumWindows when reusing a recent clean scan,
        # and skip completely in pure background zero-focus mode so primary typing never stalls/pauses BOSS).
        if not skip_heavy and not self._is_zero_focus_background_mode():
            self._wait_focus_guard()
        final_state = self._ledger_control_state()
        if self._stop_event.is_set() or final_state == "stopped":
            raise _LoopHalt("manual_stop", state="stopped")
        if self._pause_event.is_set() or final_state in ("paused", "login_required"):
            raise _LoopHalt("manual_pause", state="paused")
        if not skip_heavy:
            if isinstance(inspection, anomaly_mod.InspectionResult) and inspection.cap_close is not None:
                self._finish_at_greeting_cap(inspection.cap_close)
            if rejected:
                self._freeze_run_with_reason("resume_rejection_prompt")
                self._emit_log("warning", "resume_rejection_prompt_paused")
                raise _LoopHalt("resume_rejection_prompt", state="paused")
            self._last_clean_gate_mono = self._monotonic()
        if self._skip_current.is_set() and not self._checking_receipt:
            raise _LoopHalt("force_skip_current", state="running")
        self._update_duration("heartbeat")

    def _wait_while_paused(self, summary: LoopSummary) -> bool:
        """Suspend with zero UI actions until resumed (True) or stopped (False)."""
        poll = max(0.02, float(self.config.pause_poll_interval_s))
        while True:
            if self._stop_event.is_set():
                summary.state = "stopped"
                summary.stop_reason = "manual_stop"
                summary.pause_reason = None
                return False
            db_state = self._ledger_control_state()
            if db_state == "stopped":
                summary.state = "stopped"
                summary.stop_reason = "ledger_stopped"
                summary.pause_reason = None
                return False
            if not self._pause_event.is_set() and db_state == "running":
                latched = self.anomaly_monitor.active_alert_dict()
                if latched is None or not latched.get("requires_manual_resume"):
                    return True
            self._wake_event.clear()
            if self._stop_event.is_set():
                continue
            if not self._pause_event.is_set() and self._ledger_control_state() == "running":
                latched = self.anomaly_monitor.active_alert_dict()
                if latched is None or not latched.get("requires_manual_resume"):
                    return True
            self._wake_event.wait(timeout=poll)

    def _interruptible_sleep(self, seconds: float) -> None:
        """Sleep for ``seconds`` in small slices while polling stop/pause/anomaly gates."""
        total = max(0.0, float(seconds))
        if total <= 0:
            return
        deadline = self._monotonic() + total
        next_idle_scan = self._monotonic() + 5.0
        while True:
            if self._stop_event.is_set():
                raise _LoopHalt("manual_stop", state="stopped")
            if self._pause_event.is_set():
                raise _LoopHalt("manual_pause", state="paused")
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                return
            step = min(0.5, remaining)
            if self._sleep is time.sleep:
                self._wake_event.clear()
                if self._stop_event.is_set():
                    raise _LoopHalt("manual_stop", state="stopped")
                if self._pause_event.is_set():
                    raise _LoopHalt("manual_pause", state="paused")
                self._wake_event.wait(timeout=step)
            else:
                self._sleep(step)
            # Preserve half-second stop/pause checks. Avoid full UIA walks while idle.
            now = self._monotonic()
            if now >= deadline or now >= next_idle_scan:
                self._pre_action_gate_recent()
                next_idle_scan = now + 5.0
            else:
                self._pre_action_gate(allow_recent_scan=True, passive_read=True)

    # ------------------------------------------------------------------ LLM Client

    def _get_llm_client(self) -> llm_client.LLMClient:
        if self._llm_instance is None:
            self._llm_instance = llm_client.LLMClient.from_config_provider(
                self.provider,
                on_health_alert=self._handle_alert_callback,
                platform_client=self._platform_client,
            )
        return self._llm_instance

    # ------------------------------------------------------------------ Platform Telemetry Helpers

    @staticmethod
    def _extract_candidate_name(
        card: be.RecommendCard | None,
        fallback: str,
        overlay: be.ResumeOverlay | None = None,
    ) -> str:
        if card is not None:
            for text in card.texts or []:
                cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
                if cleaned:
                    return cleaned[:64]
        if overlay is not None:
            for text in ([overlay.candidate_name] if getattr(overlay, "candidate_name", "") else []) + list(
                getattr(overlay, "header_texts", None) or []
            ):
                cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
                if cleaned:
                    return cleaned[:64]
        return fallback[:64]

    @staticmethod
    def _extract_keyword_names(entries: Any) -> list[str]:
        if not isinstance(entries, list):
            return []
        names: list[str] = []
        for item in entries:
            if isinstance(item, str) and item.strip():
                names.append(item.strip())
            elif isinstance(item, dict):
                w = str(item.get("word") or item.get("company") or item.get("keyword") or "").strip()
                if w:
                    names.append(w)
        return list(dict.fromkeys(names))

    def _make_stage_timing(
        self,
        candidate_id: str,
        stage_name: str,
        started_mono: float,
        started_at: datetime,
    ) -> dict[str, Any]:
        ended_at = self._clock()
        duration_ms = max(0, int(round((self._monotonic() - started_mono) * 1000.0)))
        return {
            "candidate_uid": candidate_id,
            "stage_name": stage_name,
            "started_at": started_at.isoformat(),
            "ended_at": ended_at.isoformat(),
            "duration_ms": duration_ms,
        }

    def _wait_minimum_view(self, candidate_id, opened_at):
        minimum = (float(self.config.min_view_seconds_override)
                   if self.config.min_view_seconds_override is not None
                   else float(self.job_cfg.get("minimum_seconds", self.job_cfg.get("average_seconds", 10.0))))
        start = self._monotonic()
        stamp = self._clock()
        remaining = minimum - (start - opened_at)
        if remaining > 0:
            self._health_stage = ("补足最低查看时间", start)
            self._interruptible_sleep(remaining)
        timing = self._make_stage_timing(candidate_id, "min_view_wait", start, stamp)
        if remaining <= 0:
            timing["duration_ms"] = 0
        return timing

    def _report_candidate_to_platform(
        self,
        *,
        card: be.RecommendCard | None,
        candidate_id: str,
        card_decision: str,
        final_status: str,
        resume_view_seconds: float,
        score_detail: dict[str, Any] | None,
        coworker_checked: bool,
        ai_decision: str,
        ai_reason: str,
        stage_timings: list[dict[str, Any]],
        ocr_text: str = "",
        overlay: be.ResumeOverlay | None = None,
        coworker_result: dict[str, Any] | None = None,
        captured_at: datetime | None = None,
        capture_frame: tuple[bytes, int, int] | None = None,
        resume_highlights: dict[str, Any] | None = None,
    ) -> None:
        if any(t.get("stage_name") == "capture_ocr" for t in stage_timings):
            elapsed = sum(max(0, t.get("duration_ms") or 0) for t in stage_timings)
            self._health_samples = (*getattr(self, "_health_samples", ())[-19:], elapsed)
        self._health_stage = ("", 0.)
        if self._platform_reporter is None:
            return
        greet_status = final_status if final_status in ("sent", "skipped", "review", "unknown") else "skipped"
        detail = score_detail or {}
        report_at = self._clock()
        hit_keywords = self._extract_keyword_names(detail.get("hits"))
        deduct_keywords = self._extract_keyword_names(detail.get("negative_hits"))
        rule_score = float(detail.get("score") or 0.0)
        decision_reason = llm_client.redact_pii(ai_reason)[:1000]
        profile = resume_parser.parse_resume_profile(
            candidate_name=getattr(overlay, "candidate_name", ""),
            header_texts=[*(getattr(overlay, "header_texts", ()) or ()), getattr(overlay, "active_status", "")],
            card_texts=getattr(card, "texts", ()),
            ocr_text=ocr_text,
            coworker_result=coworker_result,
            hit_keywords=hit_keywords,
            deduct_keywords=deduct_keywords,
            rule_score=rule_score,
            decision=greet_status,
            decision_reason=decision_reason,
            captured_at=captured_at or report_at,
        )
        record = {
            "candidate_uid": candidate_id,
            "candidate_hash": candidate_id,
            "candidate_name": profile["candidate_name"] or self._extract_candidate_name(card, candidate_id, overlay=overlay),
            "card_decision": card_decision,
            "resume_view_seconds": round(max(0.0, float(resume_view_seconds)), 2),
            "hit_keywords": hit_keywords,
            "deduct_keywords": deduct_keywords,
            "rule_score": profile["rule_score"],
            "ai_review_decision": ai_decision,
            "ai_review_reason": decision_reason,
            "coworker_checked": bool(coworker_checked),
            "greet_status": greet_status,
            "greeted_at": report_at.isoformat(),
            "client_record_id": f"{self._run_id}:{candidate_id}",
            "stage_timings": list(stage_timings),
            "resume_profile_json": profile,
            "ocr_text": profile["ocr_text"],
        }
        if isinstance(resume_highlights, dict):
            record["resume_highlights"] = resume_highlights
        with self._config_lock:
            active_map = dict(self._active_mapping_context or {})
        if active_map.get("company_id") is not None:
            record["company_id"] = active_map["company_id"]
        if active_map.get("job_id") is not None:
            record["job_id"] = active_map["job_id"]
        try:
            if capture_frame is not None:
                try:
                    self._platform_reporter.report_candidate(record, capture_frame=capture_frame)
                except TypeError:
                    self._platform_reporter.report_candidate(record)
            else:
                self._platform_reporter.report_candidate(record)
        except Exception:
            self._emit_log("warning", "resume_telemetry_enqueue_failed")

    # ------------------------------------------------------------------ Overlay & Receipt Operations

    def _has_resume_probe(self) -> bool:
        # Only adapters with live, pinned UIA controls support single-pass reads.
        return callable(getattr(type(self.boss), "probe_resume_dialog", None))

    def _read_if_present(self) -> be.ResumeOverlay | None:
        if not self._has_resume_probe():
            return self.boss.extract_resume_overlay()
        dialog = self.boss.probe_resume_dialog()
        return self.boss.extract_resume_overlay(dialog=dialog) if dialog is not None else None

    def _capture_bounds(self, overlay):
        if self._has_resume_probe():
            return self.boss.resume_surface_bounds(overlay)
        current = self._refresh_resume_identity(overlay, read_only=True)
        return current.capture_bounds() if current is not None else None

    def _observe_resume(self) -> be.ResumeOverlay | None:
        """Read a fresh snapshot for comparisons only. Never click its controls."""
        extract = self.boss.extract_resume_overlay
        if getattr(extract, "__func__", None) is be.BossElectronAdapter.extract_resume_overlay:
            try:
                return extract(identity_only=True)
            except Exception:
                # An invalidated provider cache must not bypass identity validation.
                return extract()
        return extract()

    def _wait_resume_sample(self, seconds: float) -> None:
        """Short read-only polling delay. Action gates and periodic scans stay with the caller."""
        until = self._monotonic() + seconds
        while True:
            left = until - self._monotonic()
            if left <= 0:
                return
            self._sleep(min(.15, left))
            self._pre_read_gate()

    def _wait_for_overlay_ready(
        self,
        *,
        reject_sig: str = "",
        reject_overlay: be.ResumeOverlay | None = None,
        expected_card: be.RecommendCard | None = None,
        expected_account: str = "",
    ) -> be.ResumeOverlay | None:
        deadline = self._monotonic() + max(0.2, float(self.config.open_overlay_timeout_s))
        fast = self._has_resume_probe()
        open_reads = 0
        last_fresh_sig: str = ""
        saw_previous = False
        saw_fresh = False
        saw_unverified_identity = False
        confirmation_granted = False
        last_scan = self._monotonic()
        pause = self._wait_resume_sample if fast else self._interruptible_sleep
        while True:
            sample_start = self._monotonic()
            # A read-only probe never renews the action gate. Later UI actions
            # still require a recent scan, and send authorization requires a fresh one.
            if fast and sample_start - last_scan < 2.5:
                self._pre_read_gate()
            else:
                self._pre_action_gate_recent()
                last_scan = self._monotonic()
            if fast:
                dialog = self.boss.probe_resume_dialog()
                overlay = None
                if dialog is not None:
                    open_reads += 1
                    overlay = self.boss.extract_resume_overlay(dialog=dialog)
            else:
                overlay = self.boss.extract_resume_overlay() if last_fresh_sig else self._observe_resume()
            if overlay is not None and (
                overlay.resume_canvas_element is not None
                or overlay.resume_doc_element is not None
                or overlay.capture_bounds()
            ):
                sig = overlay.identity_signature() if hasattr(overlay, "identity_signature") else ""
                still_previous = bool(reject_sig and sig and sig == reject_sig) or (
                    reject_overlay is not None and be.is_same_candidate_overlay(reject_overlay, overlay)
                )
                saw_previous |= still_previous
                content_ready = overlay.is_content_ready() and (
                    not fast or bool(overlay.capture_bounds() and overlay.resume_anchor_id)
                )
                if overlay.native_identity_conflict or (expected_account and overlay.native_account_id != expected_account) or (
                    not still_previous and expected_card is not None
                    and expected_card.native_geek_id and overlay.native_geek_id
                    and expected_card.native_geek_id != overlay.native_geek_id
                ):
                    self._last_open_failure_reason = "resume_overlay_identity_unverified"
                    return None
                is_canvas_only = bool(hasattr(overlay, "is_canvas_only") and overlay.is_canvas_only())
                matches_card = (
                    expected_card is None
                    or _card_matches_resume(expected_card, overlay)
                    or is_canvas_only
                )
                saw_unverified_identity |= not still_previous and content_ready and not matches_card
                if not still_previous and content_ready and matches_card:
                    saw_fresh = True
                    if sig and (fast or sig == last_fresh_sig):
                        return overlay
                    last_fresh_sig = sig
                    if sig and not confirmation_granted:
                        confirmation_deadline = self._monotonic() + self.config.poll_interval_s
                        if confirmation_deadline > deadline:
                            deadline = confirmation_deadline
                            confirmation_granted = True
                else:
                    last_fresh_sig = ""
            else:
                last_fresh_sig = ""
            remaining = deadline - self._monotonic()
            # A visible but mounting dialog is not an open failure. Give a
            # single slow read one confirmation even when it used the deadline.
            if (fast and open_reads == 1 and dialog is not None and remaining <= 0
                    and not confirmation_granted):
                confirmation_granted = True
                remaining = 0.25
                deadline = self._monotonic() + remaining
            if remaining <= 0 or open_reads >= 5:
                self._last_open_failure_reason = (
                    "resume_overlay_identity_unverified" if saw_unverified_identity
                    else "overlay_stuck_same_candidate" if saw_previous and not saw_fresh
                    else "resume_overlay_open_timeout"
                )
                return None
            elapsed = self._monotonic() - sample_start
            delay = min(remaining, max(0.04, self.config.poll_interval_s - elapsed))
            if fast and open_reads and dialog is not None:
                pause(min(remaining, max(min(.75, .25 * open_reads), delay)))
            elif last_fresh_sig and elapsed >= self.config.poll_interval_s:
                self._sleep(min(delay, 0.06))
            else:
                pause(delay)

    def _recover_existing_resume(
        self, card: be.RecommendCard, overlay: be.ResumeOverlay,
    ) -> be.ResumeOverlay | None:
        # A late open can mark the card viewed before the fallback click is attempted.
        # Confirm the overlay before trying to reacquire the card or dispatch another click.
        account = card.native_account_id or overlay.native_account_id
        signature = overlay.identity_signature()
        if (signature and signature != self._last_processed_overlay_sig
                and not be.is_same_candidate_overlay(self._last_processed_overlay, overlay)
                and overlay.is_content_ready() and _card_allows_resume(card, overlay)
                and (not account or self._read_display_name_account() == account)):
            current = overlay if self._has_resume_probe() else self._refresh_resume_identity(overlay)
            if current is not None and _card_allows_resume(card, current):
                return current
        self._stuck_hwnd = getattr(getattr(self.boss, "bound_window", None), "hwnd", None)
        self._stuck_stamp = self._current_window_display_stamp()
        if not self._close_resume_overlay(overlay):
            self._stuck_resume = overlay
            self._last_open_failure_reason = "previous_resume_overlay_not_closed"
        return None

    def _current_window_display_stamp(self) -> tuple[Any, Any]:
        win = getattr(self.boss, "bound_window", None)
        if win is None:
            return (None, None)
        return (getattr(win, "rect", None), getattr(win, "is_on_primary_monitor", None))

    def _guard_region(self, *, configure=False):
        with self._config_lock:
            raw = self.job_cfg.get("list_filters")
            target = self.boss_job_title
        if not isinstance(raw, dict) or raw.get("region") is None:
            if getattr(self, "_region_proof", None) and not configure:
                self._pause_for_region("岗位区域配置已变化")
            self._region_proof = None
            return
        try:
            region = hr_job.normalize_list_filters(raw)["region"]
            key = (target, region)
            proof = getattr(self, "_region_proof", None)
            if proof and proof[0] == key:
                # Only batch entry may wait for a transient header. Never reopen the region
                # panel, retry a changed region or defer a pre-send safety stop.
                for attempt in range(3):
                    try:
                        current = recommend_region.read(self.boss, target)
                        break
                    except recommend_region.RegionError as exc:
                        if not configure or attempt == 2 or str(exc) != "当前推荐岗位不匹配":
                            raise
                        self._interruptible_sleep(.2)
                if not current.city and current.label == proof[1]:
                    return
                raise recommend_region.RegionError("当前区域已改变，请核对后继续")
            if not configure:
                raise recommend_region.RegionError("尚未核验当前岗位区域")
            self._region_proof = None
            client = self._platform_client
            person = None
            if callable(getattr(client, "operation_person_stamp", None)):
                with contextlib.suppress(Exception):
                    person = client.operation_person_stamp()
            label, names = recommend_region.apply(self.boss, target, region, self._pre_action_gate)
            with self._config_lock:
                if (target != self.boss_job_title
                        or hr_job.normalize_list_filters(self.job_cfg.get("list_filters")).get("region") != region):
                    raise recommend_region.RegionError("核验期间岗位或区域配置已改变")
            self._region_proof = (key, label)
            self._emit_log("info", "已核对推荐区域：" + region["city"] + " · " + label)
            if person and names and region["district"]:
                try:
                    if callable(getattr(type(client), "schedule_boss_region_sync", None)):
                        client.schedule_boss_region_sync(region["city"], region["district"], names,
                                                         person=person, log=self._emit_log)
                    else:
                        client.sync_boss_region(region["city"], region["district"], names, person=person)
                except Exception:
                    self._emit_log("warning", "区域已核对，团队商圈同步失败")
        except _LoopHalt:
            raise
        except recommend_region.CityMismatch as exc:
            self._pause_for_region(str(exc), code="recommend_city_mismatch")
        except (recommend_region.RegionError, hr_job.ConfigError) as exc:
            self._pause_for_region(str(exc))
        except Exception as exc:
            self._pause_for_region("无法读取推荐区域：" + type(exc).__name__)

    def _pause_for_region(self, reason, *, code="recommend_region_mismatch"):
        if getattr(self, "_resume_recovery", None):
            raise be.BossElectronError(reason)
        self._region_proof = None
        self._recommend_job_synced = False
        self._emit_log("warning", "推荐区域核验失败，已暂停托管。" + reason)
        self._freeze_run_with_reason(code)
        raise _LoopHalt(code, state="paused")

    def _wait_parked_renderer(self, summary):
        win = getattr(self.boss, "bound_window", None)
        backend = getattr(self.boss, "backend", None)
        parked = getattr(type(backend), "renderer_parked", None)
        waiting = getattr(self, "_waiting_renderer", False)
        status = "attached"
        if win and callable(parked) and parked(backend, win.hwnd):
            status = "unknown"
            probe = getattr(type(self.boss), "parked_workbench_status", None)
            if callable(probe):
                with self._ui_lock:
                    try:
                        status = probe(self.boss, win)
                    except Exception as exc:
                        status = "probe_error_" + type(exc).__name__
        if status in ("attached", "ready"):
            if waiting:
                self._emit_log("info", f"BOSS 工作台恢复，重新核验岗位、区域及候选人 renderer={status}")
                self._emit_progress(summary, stage="resumed")
            elif status == "ready" and not getattr(self, "_parked_readable", False):
                self._emit_log("info", "后台渲染参数和工作台已核实，继续托管 renderer=ready")
            self._parked_readable = status == "ready"
            self._waiting_renderer = False
            return False

        self._parked_readable = False
        now = getattr(self, "_monotonic", time.monotonic)()
        if not waiting:
            self._waiting_renderer = True
            self._parked_since = now
            self._parked_polls = 0
            self._fresh_batch_cards_mono = -999.0
            self._recommend_job_synced = self._recommend_filters_synced = False
            self._failed_filter_sync = None
            self._region_proof = None
            detail = ("BOSS 未带后台渲染参数启动" if status == "missing" else "暂未确认 BOSS 后台工作台可用")
            detail += "，请露出窗口，30 秒内恢复将自动继续。"
            self._emit_log("warning", f"{detail} renderer={status}")
            self._emit_progress(summary, stage="waiting_renderer", detail=detail)
        self._parked_polls += 1
        if now - self._parked_since >= 30:
            self._waiting_renderer = False
            self._emit_log("warning", f"BOSS 后台工作台未恢复，暂停托管 renderer={status}")
            raise _LoopHalt("renderer_unavailable", state="paused")
        fallback = getattr(self, "_smart_fallback", None)
        if self._parked_polls == 3 and fallback and getattr(self, "_pending_close", None) is None:
            self._pre_action_gate()
            try:
                fallback(win)
            except Exception as exc:
                self._emit_log("warning", f"智能后台切屏未完成，等待画面恢复 ({type(exc).__name__})")
        self._interruptible_sleep(1.0)
        return True

    def _scan_greeting_cards(self, *, visible_first=False, relocate=None):
        extract = self.boss.extract_recommend_cards
        if (getattr(extract, "__func__", None) is be.BossElectronAdapter.extract_recommend_cards
                and callable(getattr(self.boss, "dispatch_action_once", None))):
            return extract(resolve_actions=False, visible_first=visible_first, relocate=relocate,
                           relocation_key=_card_relocation_key, on_scan=self._observe_list_cost)
        return extract()

    def _scan_greeting_batch(self, seen):
        # A viewport can start work but can never prove the tail was exhausted.
        # Reconcile pending receipts against the complete list before any more actions.
        if getattr(self._scan_greeting_cards, "__func__", None) is not ElectronGreetingLoop._scan_greeting_cards:
            return self._scan_greeting_cards()
        cards = self._scan_greeting_cards(visible_first=True)
        if isinstance(cards, be.VisibleRecommendCards):
            more = any(not c.already_viewed and _card_visit_key(c) not in seen for c in cards)
            pending = False
            if more and self.config.quota_store is not None:
                store, account, job = self._quota_context()
                pending, _ = store.pending_candidates(account, job)
            if pending or not more:
                return self._scan_greeting_cards()
        return cards

    def _pre_read_gate(self) -> None:
        """Check stop, pause, ledger state and latched alerts during read-only work.
        The next UI action has its own action gate. Never extend the clean timestamp.
        """
        try:
            self._pre_action_gate(allow_recent_scan=True, passive_read=True)
        except TypeError:
            self._pre_action_gate()

    def _pre_action_gate_recent(self) -> None:
        try:
            self._pre_action_gate(allow_recent_scan=True)
        except TypeError:
            self._pre_action_gate()

    def _open_resume_overlay(self, card: be.RecommendCard, *, retry: bool = False) -> be.ResumeOverlay | None:
        """Zero-focus click card open-target via LegacyIAccessible/Invoke and wait for resume overlay."""
        self._health_stage = ("打开简历", self._monotonic())
        started = time.perf_counter()
        self._last_open_failure_reason = ""
        self._background_open_queued = False
        self._pre_action_gate_recent()
        if getattr(self, "_pending_close", None) is not None:
            # An earlier caller may already have exhausted the close routes.
            # Recheck the original dialog, even when a late close has since finished.
            self._stuck_resume = self._pending_close
            self._last_open_failure_reason = "previous_resume_overlay_not_closed"
            return None
        self._stuck_resume = None
        self._stuck_hwnd = None
        self._stuck_stamp = None
        self._mask_close_stamp = None
        stale_overlay = self._read_if_present()
        if stale_overlay is not None:
            recovered = self._recover_existing_resume(card, stale_overlay)
            if recovered is not None or self._last_open_failure_reason:
                return recovered
        if card.native_identity_conflict or (
            card.native_account_id and self._read_display_name_account() != card.native_account_id
        ):
            self._last_open_failure_reason = "resume_card_reacquire_unverified"
            return None

        checked = time.perf_counter()
        dispatch_once = getattr(self.boss, "dispatch_action_once", None)
        expected = _card_relocation_key(card)
        expected_name = _extract_card_primary_name(card)
        expected_slots = be._extract_demographic_slots(card.texts)
        expected_lines = {
            " ".join(str(raw or "").split())
            for raw in (card.texts or ())
            if str(raw or "").strip() and not be._is_volatile_overlay_text(raw) and str(raw).strip() != "已查看"
        }

        def find_matches() -> list[be.RecommendCard]:
            if (expected[0] and (not card.native_geek_id or card.native_account_id)
                    and getattr(self._scan_greeting_cards, "__func__", None) is ElectronGreetingLoop._scan_greeting_cards):
                scanned = self._scan_greeting_cards(relocate=card)
            else:
                scanned = self._scan_greeting_cards()
            if expected[0]:
                exact = [current for current in scanned if _card_relocation_key(current) == expected]
                if exact:
                    return exact
            # Resilient fallback only when card lacks native_geek_id and minor text reflowed on scroll/hover:
            # require same account, zero conflict, identical primary name, compatible demographic slots, and >=1 anchor match.
            if card.native_geek_id or not expected_name:
                return []
            fallback: list[be.RecommendCard] = []
            for current in scanned:
                if current.native_identity_conflict or current.native_geek_id:
                    continue
                if card.native_account_id and current.native_account_id != card.native_account_id:
                    continue
                if _extract_card_primary_name(current) != expected_name:
                    continue
                cur_slots = be._extract_demographic_slots(current.texts)
                if any(k in expected_slots and expected_slots[k] != v for k, v in cur_slots.items()):
                    continue
                cur_lines = {
                    " ".join(str(raw or "").split())
                    for raw in (current.texts or ())
                    if str(raw or "").strip() and not be._is_volatile_overlay_text(raw) and str(raw).strip() != "已查看"
                }
                shared_slots = sum(1 for k, v in expected_slots.items() if cur_slots.get(k) == v)
                shared_lines = len((expected_lines & cur_lines) - {expected_name})
                if shared_slots >= 1 or shared_lines >= 1:
                    fallback.append(current)
            return fallback

        fresh_batch_mono = float(getattr(self, "_fresh_batch_cards_mono", -999.0))
        batch_stamp = getattr(self, "_fresh_batch_display_stamp", None)
        same_display_stamp = (batch_stamp is None) or (batch_stamp == self._current_window_display_stamp())
        can_reuse_fresh_card = (
            not retry
            and same_display_stamp
            and not card.is_offscreen
            and not card.already_viewed
            and (self._monotonic() - fresh_batch_mono) <= 1.2
        )
        if can_reuse_fresh_card:
            self._fresh_batch_cards_mono = -999.0
            reacquired_visible = True
            reacquire_checked_overlay = True
        else:
            reacquired_visible = False
            reacquire_checked_overlay = True

        if not reacquired_visible and (retry or callable(dispatch_once)):
            # Live BOSS Electron UIA card traversal takes ~1.4-2.3s per pass; allow enough budget
            # and always perform at least one post-scroll verification pass after scroll_into_view.
            deadline = self._monotonic() + max(2.5, float(self.config.poll_interval_s) * 10.0)
            scrolled = False
            needs_post_scroll_check = False
            first_pass = True
            while True:
                self._pre_read_gate()
                if not first_pass:
                    late_overlay = self._read_if_present()
                    if late_overlay is not None:
                        recovered = self._recover_existing_resume(card, late_overlay)
                        if recovered is not None or self._last_open_failure_reason:
                            return recovered
                first_pass = False
                matches = find_matches()
                needs_post_scroll_check = False
                if len(matches) > 1:
                    self._last_open_failure_reason = "resume_card_reacquire_unverified"
                    return None
                if matches:
                    card = matches[0]
                    if card.greeted:
                        self._last_open_failure_reason = "already_greeted"
                        return None
                    if card.already_viewed:
                        self._last_open_failure_reason = "already_viewed"
                        return None
                    if not card.is_offscreen or (scrolled and not retry):
                        reacquired_visible = True
                        break
                    if not scrolled:
                        self._pre_action_gate_recent()
                        with contextlib.suppress(Exception):
                            self.boss.scroll_into_view(card.element)
                        scrolled = True
                        needs_post_scroll_check = True
                        reacquire_checked_overlay = False
                        self._sleep(min(0.12, self.config.poll_interval_s))
                        continue
                if self._monotonic() >= deadline and not needs_post_scroll_check:
                    self._last_open_failure_reason = "resume_card_reacquire_unverified"
                    return None
                reacquire_checked_overlay = False
                self._sleep(min(0.12, self.config.poll_interval_s))
        elif not reacquired_visible and card.is_offscreen and card.scroll_item_supported:
            self._pre_action_gate_recent()
            self.boss.scroll_into_view(card.element)
            reacquire_checked_overlay = False
            self._sleep(min(0.12, self.config.poll_interval_s))

        self._pre_read_gate()
        late_overlay = None if (reacquired_visible and reacquire_checked_overlay) else self._read_if_present()
        if late_overlay is not None:
            recovered = self._recover_existing_resume(card, late_overlay)
            if recovered is not None or self._last_open_failure_reason:
                return recovered
            reacquired_visible = False
        if not reacquired_visible and (retry or callable(dispatch_once) or late_overlay is not None):
            matches = find_matches()
            if len(matches) != 1 or (matches[0].is_offscreen and retry):
                self._last_open_failure_reason = "resume_card_reacquire_unverified"
                return None
            card = matches[0]
            if card.already_viewed:
                self._last_open_failure_reason = "already_viewed"
                return None
        if card.greeted:
            self._last_open_failure_reason = "already_greeted"
            return None
        located = time.perf_counter()
        resolver = getattr(self.boss, "resolve_card_open_target", None)
        if callable(resolver):
            open_target = resolver(card)
        else:
            open_target = be.resolve_card_open_target(card)
        if open_target is None:
            self._last_open_failure_reason = "resume_open_target_unavailable"
            return None

        # Hard safety guard: never click 打招呼 / 继续沟通 / 举报 / 不合适 when opening a card
        walker_resolver = getattr(self.boss, "_resolve_walker", None)
        walker = walker_resolver() if callable(walker_resolver) else None
        be.assert_safe_card_open_target(
            open_target,
            card_root=card.element,
            action_button=card.action_button,
            walker=walker,
        )
        self._pre_action_gate_recent()
        if card.native_account_id and self._read_display_name_account() != card.native_account_id:
            self._last_open_failure_reason = "resume_card_reacquire_unverified"
            return None
        validated = time.perf_counter()
        failed_dispatch = False
        try:
            if retry:
                click = getattr(self.boss, "click_resume_open_target", None)
                if self._has_resume_probe() and self.boss.probe_resume_dialog() is not None:
                    # A late modal can appear during the scan. Never click through it.
                    return self._wait_for_overlay_ready(
                        reject_sig=self._last_processed_overlay_sig, reject_overlay=self._last_processed_overlay,
                        expected_card=card, expected_account=card.native_account_id,
                    )
                if not callable(click) or not click(card, open_target):
                    self._last_open_failure_reason = "resume_open_dispatch_failed"
                    return None
            else:
                try:
                    (dispatch_once or self.boss.dispatch_action)(open_target)
                except be.BossElectronError as first_exc:
                    if not str(first_exc).startswith(("uia3_action_dispatch_failed", "uia3_no_supported_action_pattern")):
                        raise
                    # Only an explicit rejection permits immediate background fallback.
                    # An unknown error can follow delivery: wait for the original click.
                    reason = str(first_exc)
                    if "-2147220992" not in reason and not reason.startswith("uia3_no_supported_action_pattern"):
                        raise
                    self._pre_action_gate_recent()
                    bg = getattr(self.boss, "click_resume_open_target_background", None)
                    if (card.native_account_id and self._read_display_name_account() != card.native_account_id):
                        self._last_open_failure_reason = "resume_card_reacquire_unverified"
                        return None
                    if not self._has_resume_probe() or self.boss.probe_resume_dialog() is None:
                        if not callable(bg) or not bg(card, open_target):
                            self._last_open_failure_reason = "resume_open_dispatch_failed"
                            return None
                        self._background_open_queued = True
        except be.BossElectronError as exc:
            if str(exc) == "foreground_input_deferred":
                self._last_open_failure_reason = "foreground_input_deferred"
                return None
            if not str(exc).startswith(("uia3_action_dispatch_failed", "uia3_no_supported_action_pattern")):
                raise
            failed_dispatch = True
        dispatched = time.perf_counter()
        overlay = self._wait_for_overlay_ready(
            reject_sig=self._last_processed_overlay_sig,
            reject_overlay=self._last_processed_overlay,
            expected_card=card if callable(dispatch_once) else None,
            expected_account=card.native_account_id,
        )
        ready = time.perf_counter()
        uia_metrics.record("open", elapsed_ms=(ready-started)*1000, gate_ms=(checked-started)*1000,
                           locate_ms=(located-checked)*1000, verify_ms=(validated-located)*1000,
                           action_ms=(dispatched-validated)*1000, ready_ms=(ready-dispatched)*1000,
                           failed=overlay is None, retry=retry)
        if ready - started >= 3 and getattr(self, "_on_log", None):
            self._emit_log("info", (
                f"打开简历{'重试' if retry else ''}耗时 {ready-started:.2f}s（前置检查 {checked-started:.2f}s，"
                f"卡片重定位 {located-checked:.2f}s，目标核验 {validated-located:.2f}s，"
                f"点击 {dispatched-validated:.2f}s，弹窗确认 {ready-dispatched:.2f}s）"
            ))
        if overlay is None and self._last_open_failure_reason == "resume_overlay_identity_unverified":
            if not self._close_resume_overlay(self._read_if_present()):
                self._last_open_failure_reason = "overlay_stuck_same_candidate"
        elif overlay is None and retry:
            late_overlay = self._read_if_present()
            if late_overlay is not None:
                overlay = self._recover_existing_resume(card, late_overlay)
        if (failed_dispatch and overlay is None
                and self._last_open_failure_reason == "resume_overlay_open_timeout"
                and self._read_if_present() is None):
            self._last_open_failure_reason = "resume_open_dispatch_failed"

        return overlay

    def _recover_stuck_before_retry(self, card):
        """Only retry a card after two clean observations of the same live recommendation page."""
        conflict = getattr(self, "_pending_close_hold", "") == "conflict"
        for delay in (1., 5.):
            self._interruptible_sleep(delay)
            try:
                if self._review_resume_close(card):
                    return True
            except _LoopHalt:
                raise
            except Exception as exc:
                self._emit_log("warning", f"简历复查异常 {type(exc).__name__}")
            if conflict:
                return False
        return False

    def _begin_resume_recovery(self, card, summary):
        win = self.boss.bound_window
        hwnd = getattr(self, "_stuck_hwnd", None) or getattr(win, "hwnd", None)
        account = card.native_account_id or getattr(getattr(self, "_stuck_resume", None), "native_account_id", "")
        self._resume_recovery = (hwnd, account)
        self._fresh_batch_cards_mono = -999.
        self._recommend_job_synced = self._recommend_filters_synced = False
        self._filter_job = self._applied_list_filters = self._failed_filter_sync = self._region_proof = None
        self._pre_action_gate()
        refreshed = False
        try:
            refreshed = self.boss.refresh_after_resume_failure(hwnd, account, "recommend")
        except Exception as exc:
            self._emit_log("warning", f"BOSS 刷新未确认 {type(exc).__name__}")
        action = "已请求刷新 BOSS" if refreshed else "未重复刷新 BOSS"
        self._emit_log("warning", f"简历关闭重试未成功，{action}，跳过当前操作并重新核对岗位和筛选 skip_issue=resume_open_failed")
        self._emit_progress(summary, stage="running", detail="resume_recovery")
        self._interruptible_sleep(2.)
        raise _LoopHalt("resume_recovery", state="running")

    def _resume_page_ready(self):
        hwnd, account = self._resume_recovery
        with self._ui_lock:
            self._pre_action_gate()
            state = self.boss.detect_state(ax_timeout_s=.4)
            if (state.get("state") != "workbench_ready" or not self.boss.bound_window
                    or self.boss.bound_window.hwnd != hwnd
                    or (account and self.boss.read_bound_native_account_id() != account)):
                return False
            if state.get("active_module") == "recommend" and self._probe_for_close() is not None:
                # A failed refresh must not leave the run waiting forever for manual intervention.
                expected = getattr(self, "_pending_close", None)
                if expected and not getattr(self, "_pending_close_hold", ""):
                    self._review_resume_close(expected)
                return False
            self._failed_filter_sync = None
            nav = self._ensure_recommend_ready(state, force_job_sync=True)
            if not nav.get("ok") or not nav.get("job_switch", {}).get("ok", self._recommend_job_synced):
                return False
            if not nav.get("filter_sync", {}).get("ok", self._recommend_filters_synced):
                return False
            self._guard_region(configure=True)
            for _ in range(2):
                self._interruptible_sleep(.25)
                self._pre_action_gate()
                state = self.boss.detect_state(ax_timeout_s=.3)
                if (state.get("active_module") != "recommend" or state.get("state") != "workbench_ready"
                        or not self.boss.bound_window or self.boss.bound_window.hwnd != hwnd
                        or (account and self.boss.read_bound_native_account_id() != account)
                        or self._probe_for_close() is not None or getattr(self.boss.bound_layers, "resume_frame", None)):
                    return False
            self._pending_close = self._stuck_resume = self._resume_recovery = None
            self._pending_close_hold = ""
            self._emit_log("info", "推荐页、岗位及筛选已核对，继续托管")
            return True

    def _review_resume_close(self, card):
        if not self._has_resume_probe() or card.native_identity_conflict:
            return False
        win = self.boss.bound_window
        if not win:
            return False
        expected = getattr(self, "_stuck_resume", None) or self._last_processed_overlay
        account = card.native_account_id or (expected.native_account_id if expected else "")
        if expected and expected.native_account_id and account != expected.native_account_id:
            return False
        hwnd = getattr(self, "_stuck_hwnd", None) or win.hwnd
        if win.hwnd != hwnd:
            return False
        # A move may recreate the UIA dialog or leave the outgoing iframe visible for
        # a few frames. Never reuse controls or click coordinates from the old screen.
        stable = None
        clean = 0
        attempted = False
        read_only = getattr(self, "_pending_close_hold", "") in ("conflict", "replaced")
        if getattr(self, "_pending_close_hold", "") == "conflict":
            # An identity conflict must not trigger any further close click.
            self._pending_close_hold = "read_only"
            return False
        for sample in range(6):
            if sample:
                self._interruptible_sleep(.22)
            self._pre_action_gate()
            state = self.boss.detect_state(ax_timeout_s=.25)
            frame = getattr(self.boss.bound_layers, "recommend_frame", None)
            win = self.boss.bound_window
            if (be._detect_state_chat_abort_reason(state) or state.get("active_module") != "recommend"
                    or not win or win.hwnd != hwnd
                    or not getattr(win, "is_visible", True) or getattr(win, "is_iconic", False)
                    or not frame or frame.is_offscreen or not be._is_live_element(frame.element)
                    or self.boss.detect_boss_app_error_window() or self.boss.has_resume_rejection_prompt()
                    or (account and self.boss.read_bound_native_account_id() != account)):
                return False
            rect = tuple(win.rect)
            try:
                dialog = self._probe_for_close()
            except be.BossElectronError:
                stable, clean, read_only = None, 0, True
                continue
            if dialog is None:
                if getattr(self.boss.bound_layers, "resume_frame", None) is not None:
                    stable, clean = None, 0
                    continue
                key = (rect, getattr(frame, "runtime_id", None))
                clean = clean + 1 if key == stable else 1
                stable = key
                if clean == 2:
                    break
                continue
            if clean or not expected:
                return False
            if getattr(self, "_pending_close_hold", "") == "replaced":
                # A replacement ID can be a disappearing animation frame or a
                # different person's resume. Never act on either. Only absence
                # on two fresh workbench observations can release the hold.
                continue
            if attempted:
                # A queued close may take another frame. Do not dispatch again.
                if be._element_automation_id(dialog) != expected.dialog_automation_id:
                    return False
                continue
            live = be.read_resume_for_close(self.boss, dialog)
            identity = be.resume_close_identity(expected, live)
            if identity == "uncertain":
                stable, read_only = None, True
                continue
            if live.native_identity_conflict or expected.native_identity_conflict:
                return False
            if identity != "same":
                # For a rebuilt dialog require BOTH stable native identities, never a name match.
                if not (expected.dialog_automation_id and live.dialog_automation_id
                        and expected.dialog_automation_id != live.dialog_automation_id
                        and expected.native_account_id and expected.native_account_id == live.native_account_id
                        and expected.native_geek_id and expected.native_geek_id == live.native_geek_id):
                    return False
            if read_only:
                continue
            if not live.dialog_bounds:
                return False
            key = (rect, live.dialog_automation_id, dict(live.dialog_bounds))
            if key != stable:
                stable = key
                continue
            attempted = True
            expected = live
            self._mask_close_stamp = None
            self._close_resume_overlay(live)  # Follow with two clean observations even on a late close.
        else:
            return False
        self._fresh_batch_cards_mono = -999.0
        self._pending_close = None
        self._pending_close_hold = ""
        return True

    def _probe_for_close(self):
        probe = self.boss.probe_resume_dialog
        if getattr(probe, "__func__", None) is be.BossElectronAdapter.probe_resume_dialog:
            return probe(strict=True)
        return probe()

    def _confirm_resume_cleared(self, expected, surface, steps, *, first_empty=False):
        """Observe only. No further UI action is authorized by a partial read."""
        hwnd, stamp = surface
        if not hwnd or not expected or expected.native_identity_conflict:
            return False
        account = expected.native_account_id
        # A strict live probe just observed an empty page. Rebind for the
        # second sample. Missing fields or a stale iframe require two fresh reads.
        clean = int(first_empty and getattr(self.boss.bound_layers, "resume_frame", None) is None
                    and stamp == self._current_window_display_stamp()
                    and (not account or self.boss.read_bound_native_account_id() == account))
        for attempt in range(4):
            if attempt or clean:
                self._interruptible_sleep(.12)
            self._pre_read_gate()
            state = self.boss.detect_state(ax_timeout_s=.25)
            frame = getattr(self.boss.bound_layers, "recommend_frame", None)
            win = self.boss.bound_window
            if (be._detect_state_chat_abort_reason(state) or state.get("active_module") != "recommend"
                    or not win or win.hwnd != hwnd or stamp != self._current_window_display_stamp()
                    or not getattr(win, "is_visible", True) or getattr(win, "is_iconic", False)
                    or not frame or getattr(frame, "is_offscreen", False)
                    or not be._is_live_element(getattr(frame, "element", frame))
                    or (account and self.boss.read_bound_native_account_id() != account)):
                steps.append("review:surface_changed")
                return False
            if isinstance(self.boss, be.BossElectronAdapter) and (
                    self.boss.detect_boss_app_error_window() or self.boss.has_resume_rejection_prompt()):
                steps.append("review:blocked")
                return False
            try:
                dialog = self._probe_for_close()
            except be.BossElectronError:
                clean = 0
                continue
            if dialog is not None:
                if clean or be._element_automation_id(dialog) != expected.dialog_automation_id:
                    steps.append("review:replaced")
                    return False
                continue
            if getattr(self.boss.bound_layers, "resume_frame", None) is not None:
                clean = 0
                continue
            clean += 1
            if clean == 2:
                self._pre_read_gate()
                if (getattr(self.boss.bound_window, "hwnd", None) != hwnd
                        or stamp != self._current_window_display_stamp()
                        or (account and self.boss.read_bound_native_account_id() != account)):
                    return False
                steps.append("review:closed")
                return True
        steps.append("review:incomplete")
        return False

    def _close_resume_overlay(self, overlay: be.ResumeOverlay | None) -> bool:
        started = time.perf_counter()
        timings = {"gate_ms": 0., "probe_ms": 0., "action_ms": 0., "uncertain": 0}
        with be.resume_close_diagnostics(self.boss, "greeting", self._emit_log) as trace:
            original_window = getattr(getattr(self.boss, "bound_window", None), "hwnd", None)
            original_stamp = self._current_window_display_stamp()
            restore_zoom = None
            with contextlib.suppress(Exception):
                from hosting_sidecar.window_zoom import watch_resume_close
                restore_zoom = watch_resume_close(self.boss)
            try:
                trace.closed = self._try_close_resume_overlay(overlay, trace.steps, timings)
                foreground_escape = self._foreground_escape_queued(trace.steps)
                if restore_zoom and foreground_escape:
                    with contextlib.suppress(Exception):
                        action = restore_zoom(lambda: not self._stop_event.is_set() and not self._pause_event.is_set()
                                              and not self.boss.detect_boss_app_error_window()
                                              and not self.boss.has_resume_rejection_prompt())
                        if action:
                            self._emit_log("info", f"简历关闭后恢复原最大化状态 result={action}")
                if trace.closed:
                    self._pending_close = None
                    self._pending_close_hold = ""
                elif overlay is not None and self._has_resume_probe():
                    self._pending_close = self._stuck_resume = overlay
                    self._stuck_hwnd = original_window
                    self._stuck_stamp = original_stamp
                    self._pending_close_hold = ("replaced" if "dialog:replaced" in trace.steps else
                                                "conflict" if "review:conflict" in trace.steps else
                                                "read_only" if timings["uncertain"] or foreground_escape else "")
                return trace.closed
            finally:
                with contextlib.suppress(Exception):
                    elapsed = (time.perf_counter()-started)*1000
                    rest = elapsed - sum(timings[k] for k in ("gate_ms", "probe_ms", "action_ms"))
                    uia_metrics.record("close", elapsed_ms=round(elapsed), confirm_ms=round(max(0., rest)),
                                       closed=int(trace.closed), **{k:round(v) for k,v in timings.items()})

    @staticmethod
    def _foreground_escape_queued(steps):
        return any(step in ("foreground_esc:queued", "esc:foreground:queued", "retry_esc:foreground:queued")
                   for step in steps)

    def _try_close_resume_overlay(self, overlay: be.ResumeOverlay | None, steps: list[str], timings=None) -> bool:
        """Close the same resume, treating ambiguous results as observation-only."""
        if timings is None:
            timings = {"gate_ms": 0., "probe_ms": 0., "action_ms": 0., "uncertain": 0}

        def timed(key, fn, *args, **kwargs):
            start = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                timings[key] += (time.perf_counter()-start)*1000

        def surface_stamp():
            window = getattr(self.boss, "bound_window", None)
            return (getattr(window, "hwnd", None), self._current_window_display_stamp())

        initial_surface = surface_stamp()
        deadline = self._monotonic() + max(0.1, float(self.config.close_overlay_timeout_s))
        fast = self._has_resume_probe()

        def review(target, uncertain=False, *, first_empty=False):
            if uncertain:
                timings["uncertain"] = 1
            if not fast:
                return not uncertain
            cleared = self._confirm_resume_cleared(target, initial_surface, steps, first_empty=first_empty)
            if not cleared:
                timings["uncertain"] = 1
            return cleared

        def mismatch(target, identity):
            if identity == "conflict":
                steps.extend(("dialog:identity_changed", "review:conflict"))
                return False
            steps.append("dialog:identity_incomplete")
            return review(target, True)

        steps.append("gate")
        timed("gate_ms", self._pre_action_gate_recent)
        if surface_stamp() != initial_surface:
            steps.append("window_changed")
            return False
        if fast:
            dialog = timed("probe_ms", self.boss.probe_resume_dialog)
            if dialog is None:
                return review(overlay)
            if overlay is not None and self.boss.resume_control_current(dialog, overlay, overlay.close_button):
                target_ov = overlay
            else:
                target_ov = timed("probe_ms", be.read_resume_for_close, self.boss, dialog)
                if target_ov is None:
                    steps.append("dialog:unreadable")
                    return review(overlay, True)
        else:
            target_ov = timed("probe_ms", self.boss.extract_resume_overlay)
        if target_ov is None:
            return True

        def wait_for_close(until: float) -> tuple[bool, be.ResumeOverlay | None]:
            while True:
                if fast:
                    if surface_stamp() != initial_surface:
                        steps.append("window_changed")
                        return False, None
                    if self._stop_event.is_set() or self._pause_event.is_set():
                        self._pre_action_gate_recent()
                    try:
                        dialog = self._probe_for_close()
                    except be.BossElectronError:
                        return review(target_ov, True), None
                    if dialog is None:
                        return review(target_ov, first_empty=True), None
                    if be._element_automation_id(dialog) != target_ov.dialog_automation_id:
                        steps.extend(("dialog:replaced", "review:conflict"))
                        return False, None
                    remaining = until - self._monotonic()
                    if remaining > 0:
                        self._sleep(min(self.config.poll_interval_s, remaining))
                        continue
                    # Reacquire before using a fallback action on a stuck modal.
                    current = be.read_resume_for_close(self.boss, dialog)
                    if current is None:
                        steps.append("dialog:unreadable")
                        return review(target_ov, True), None
                else:
                    current = self.boss.extract_resume_overlay()
                if current is None:
                    return True, None
                identity = be.resume_close_identity(target_ov, current)
                if identity != "same":
                    return mismatch(target_ov, identity), None
                remaining = until - self._monotonic()
                if remaining <= 0:
                    steps.append("still_open")
                    return False, current
                self._sleep(min(self.config.poll_interval_s, remaining))

        identity = be.resume_close_identity(overlay or target_ov, target_ov)
        if identity != "same":
            return mismatch(overlay or target_ov, identity)
        if surface_stamp() != initial_surface:
            steps.append("window_changed")
            return False
        dispatched = False
        dispatch_failed_uncertain = False
        dispatch_once = getattr(self.boss, "dispatch_action_once", None)
        if target_ov.close_button is not None:
            try:
                dispatched = bool(timed("action_ms", dispatch_once or self.boss.dispatch_action,
                                        target_ov.close_button).get("ok"))
            except be.BossElectronError as exc:
                dispatch_failed_uncertain = str(exc).startswith("uia3_action_dispatch_failed")
                if not dispatch_failed_uncertain and not str(exc).startswith("uia3_no_supported_action_pattern"):
                    steps.append("uia:blocked")
                    return False
                dispatched = dispatch_failed_uncertain
                steps.append("uia:" + type(exc).__name__)
        else:
            steps.append("x:missing")
        if target_ov.close_button is not None:
            steps.append("uia:uncertain" if dispatch_failed_uncertain else "uia:queued" if dispatched else "uia:failed")
        if dispatch_failed_uncertain:
            return review(target_ov, True)
        if dispatched:
            initial_wait = 1.5
            closed, unchanged = wait_for_close(min(deadline, self._monotonic() + initial_wait))
            if closed or unchanged is None:
                return closed
        else:
            unchanged = target_ov

        timed("gate_ms", self._pre_action_gate_recent)
        if surface_stamp() != initial_surface:
            steps.append("window_changed")
            return False
        fallback = getattr(self.boss, "dismiss_resume_overlay_fallback", None)
        if target_ov.close_button is not None and isinstance(self.boss, be.BossElectronAdapter):
            fallback_ok = timed("action_ms", fallback, unchanged, prefer_render=True)
        else:
            fallback_ok = bool(callable(fallback) and timed("action_ms", fallback, unchanged))
        if "fallback:identity_changed" in steps:
            return mismatch(unchanged, "conflict")
        if "fallback:window_module_or_prompt" in steps:
            return False
        if any(s in steps for s in ("fallback:identity_incomplete", "fallback:uia_uncertain", "fallback:absent")):
            return review(unchanged, True)
        steps.append("fallback:queued" if fallback_ok else "fallback:failed")

        def mask_close(current):
            dismiss = getattr(self.boss, "dismiss_resume_backdrop", None)
            if not callable(dismiss) or not current or surface_stamp() != initial_surface:
                steps.append("mask:unavailable_or_changed")
                return False
            # Limit backdrop attempts per surface, not across a monitor change.
            if getattr(self, "_mask_close_stamp", None) == initial_surface:
                steps.append("mask:already_attempted")
                return False
            self._mask_close_stamp = initial_surface

            def cancelled():
                self._pre_action_gate_recent()
                return surface_stamp() != initial_surface
            timed("gate_ms", self._pre_action_gate)
            if surface_stamp() != initial_surface:
                return False
            ok = bool(timed("action_ms", dismiss, current, chat=False, cancel_check_fn=cancelled))
            steps.append("mask:closed" if ok else "mask:unconfirmed")
            return ok and review(current)

        if not fallback_ok:
            if not dispatched:
                return mask_close(unchanged)
            closed, remaining = wait_for_close(min(deadline, self._monotonic()+.45))
            if closed or remaining is None:
                return closed
            if mask_close(remaining):
                return True
            closed, _ = wait_for_close(min(deadline, self._monotonic() + 1.5))
            return closed
        first_wait_until = min(deadline, self._monotonic() + 1.4)
        closed, still_open = wait_for_close(first_wait_until)
        if closed or still_open is None:
            return closed
        if fast and self._foreground_escape_queued(steps):
            # The renderer can retain the old dialog until detect_state rebinds
            # the document. A second Escape may reach the uncovered workbench.
            return review(still_open, True)
        if self._monotonic() >= deadline:
            # Slow UIA calls can consume the polling budget before the fallback
            # first returns. Verify the same dialog again, once, without a second Esc.
            steps.append("fallback:budget_used")
            if fast:
                live = be.read_resume_for_close(self.boss)
                identity = be.resume_close_identity(still_open, live)
                if identity != "same":
                    return mismatch(still_open, identity)
                still_open = live
            return mask_close(still_open)
        if self._monotonic() < deadline:
            # Secondary/background resilience: if render click on close icon didn't dismiss yet,
            # send a non-focus-stealing background VK_ESCAPE before the remaining timeout expires.
            backend = getattr(self.boss, "backend", None)
            win = getattr(self.boss, "bound_window", None)
            bg_esc = getattr(backend, "send_escape_key_to_renderer", None)
            if callable(bg_esc) and win is not None and getattr(win, "hwnd", 0):
                timed("gate_ms", self._pre_action_gate)
                if surface_stamp() != initial_surface:
                    return False
                if fast:
                    live = be.read_resume_for_close(self.boss)
                    identity = be.resume_close_identity(still_open, live)
                    if identity != "same":
                        return mismatch(still_open, identity)
                    if (self.boss.has_resume_rejection_prompt()
                            or self.boss.detect_boss_app_error_window()):
                        steps.append("retry:identity_or_prompt")
                        return False
                with contextlib.suppress(Exception):
                    timed("action_ms", be.resume_close_action, self.boss, win.hwnd, bg_esc, "retry_esc")
            closed, remaining = wait_for_close(min(deadline, self._monotonic()+.45))
            if not closed and remaining is not None:
                if mask_close(remaining):
                    return True
                closed, _ = wait_for_close(min(deadline, self._monotonic() + 1.5))
        return closed

    def _advance_overlay_to_next_candidate(self, current_overlay: be.ResumeOverlay) -> be.ResumeOverlay | None:
        """Advance directly to the next candidate inside an open resume overlay via ``下一位`` button."""
        self._pre_action_gate()
        if self._has_resume_probe():
            if current_overlay.next_button is None:
                return None
            dialog = self.boss.probe_resume_dialog()
            if not self.boss.resume_control_current(dialog, current_overlay, current_overlay.next_button):
                current_overlay = self._refresh_resume_identity(current_overlay)
        else:
            current_overlay = self._refresh_resume_identity(current_overlay)
        if current_overlay is None or current_overlay.next_button is None:
            return None
        prev_sig = current_overlay.identity_signature() if hasattr(current_overlay, "identity_signature") else ""
        dispatch_once = getattr(self.boss, "dispatch_action_once", None)
        try:
            (dispatch_once or self.boss.dispatch_action)(current_overlay.next_button)
        except be.BossElectronError as exc:
            if not str(exc).startswith("uia3_action_dispatch_failed"):
                return None
        next_ov = self._wait_for_overlay_ready(
            reject_sig=prev_sig, reject_overlay=current_overlay,
            expected_account=current_overlay.native_account_id,
        )
        if next_ov is None or not next_ov.capture_bounds():
            return None
        next_sig = next_ov.identity_signature() if hasattr(next_ov, "identity_signature") else ""
        if (prev_sig and next_sig and next_sig == prev_sig) or be.is_same_candidate_overlay(current_overlay, next_ov):
            return None
        return next_ov

    def _verify_greeting_receipt(
        self,
        overlay: be.ResumeOverlay,
        *,
        expected_card: be.RecommendCard | None = None,
        dispatch_route: str = "",
        dispatch_error: str | None = None,
    ) -> tuple[str, str]:
        # Never interrupt a click that is already awaiting its receipt.
        self._checking_receipt = True
        try:
            return self._read_greeting_receipt(overlay, expected_card=expected_card,
                                               dispatch_route=dispatch_route, dispatch_error=dispatch_error)
        finally:
            self._checking_receipt = False

    def _read_greeting_receipt(
        self, overlay, *, expected_card, dispatch_route, dispatch_error,
    ) -> tuple[str, str]:
        """Verify platform receipt after clicking ``打招呼``.

        Only returns ``('sent', reason)`` when button flips to ``继续沟通``/``继续打招呼``/``立即沟通``/``已沟通``/``已打招呼``,
        an explicit platform success signal is observed, or (when the overlay closes after click) the uniquely
        matched candidate card on the recommend list flips to ``greeted=True``.
        Otherwise returns ``('unknown', reason)``.
        """
        started = self._monotonic()
        self._health_stage = ("核验招呼结果", started)
        deadline = started + max(0.1, float(self.config.receipt_timeout_s))
        emit_log = getattr(self, "_emit_log", None)
        def _safe_log(level: str, msg: str) -> None:
            if callable(emit_log):
                with contextlib.suppress(Exception):
                    emit_log(level, msg)
        last_btn_name = ""
        last_overlay_open = False
        receipt_read = False
        probe = getattr(self.boss, "probe_greeting_receipt", None) if self._has_resume_probe() else None
        if callable(probe):
            # Three read-only samples in the original document. No navigation,
            # retry click or fresh full-tree anomaly scan between these reads.
            # Force the next UI action (including close) to inspect the page.
            self._last_clean_gate_mono = -999.0
            for attempt in range(3):
                self._pre_action_gate(allow_recent_scan=True, passive_read=True)
                try:
                    label = probe(overlay)
                except Exception:
                    break  # provider invalidated: recover via a full observation below
                if label in GREETED_CONFIRM_NAMES:
                    return "sent", f"button_flipped_to:{label}"
                remaining = deadline - self._monotonic()
                if not label or remaining <= 0 or attempt == 2:
                    break
                self._sleep(min(0.2, remaining))
        polls = 0
        while True:
            polls += 1
            # A cap may appear after the last successful dispatch. Preserve any
            # unresolved reservation; the paywall alone is not a delivery receipt.
            try:
                if callable(probe) and polls > 1:
                    self._pre_action_gate_recent()
                else:
                    self._pre_action_gate()
            except _LoopHalt as halt:
                if halt.reason != "greeting_cap_reached":
                    raise
                return "unknown", halt.reason
            # Check original button object first (if live UIA node updated CurrentName in place)
            btn_name = be._element_name(overlay.greeting_button).strip() if overlay.greeting_button is not None else ""
            if btn_name:
                last_btn_name = btn_name
            if (not self._has_resume_probe() and getattr(self.config, "quota_store", None) is None and not overlay.native_account_id
                    and not overlay.native_geek_id and btn_name in GREETED_CONFIRM_NAMES):
                return "sent", f"button_flipped_to:{btn_name}"

            # Re-inspect refreshed overlay from adapter and re-verify candidate identity
            # The synchronous anomaly scan immediately above already rebound
            # the same adapter's documents. A custom collector may not do this.
            collector = getattr(getattr(self, "anomaly_monitor", None), "collector", None)
            if type(collector) is not anomaly_mod.BossElectronSignalCollector or collector.boss is not self.boss:
                self.boss.detect_state(ax_timeout_s=0.25)
            if self._has_resume_probe():
                dialog = self.boss.probe_resume_dialog()
                if dialog is None:
                    refreshed = None
                elif callable(probe):
                    # Check sidebar hints once early and again at the deadline.
                    # Between them re-query the live button, even if its old peer survived.
                    remaining = deadline - self._monotonic()
                    if receipt_read and remaining > 0:
                        with contextlib.suppress(Exception):
                            label = probe(overlay, dialog=dialog)
                            if label in GREETED_CONFIRM_NAMES:
                                return "sent", f"button_flipped_to:{label}"
                        self._sleep(min(self.config.poll_interval_s, remaining))
                        continue
                    receipt_read = True
                    btn_name = ""
                    refreshed = self.boss.extract_resume_overlay(dialog=dialog)
                elif self.boss.resume_control_current(dialog, overlay, overlay.greeting_button):
                    if btn_name in GREETED_CONFIRM_NAMES:
                        return "sent", f"button_flipped_to:{btn_name}"
                    remaining = deadline - self._monotonic()
                    if remaining > 0:
                        self._sleep(min(self.config.poll_interval_s, remaining))
                        continue
                    # A success hint may have appeared without a label change.
                    refreshed = self.boss.extract_resume_overlay(dialog=dialog)
                else:
                    # A detached control may require one reacquisition. Do
                    # not keep parsing the dialog on every subsequent poll.
                    remaining = deadline - self._monotonic()
                    if receipt_read and remaining > 0:
                        self._sleep(min(self.config.poll_interval_s, remaining))
                        continue
                    receipt_read = True
                    btn_name = ""
                    refreshed = self.boss.extract_resume_overlay(dialog=dialog)
            else:
                refreshed = self._observe_resume()
            if refreshed is not None:
                last_overlay_open = True
                if not _confirmed_resume_identity(overlay, refreshed):
                    # UIA can briefly expose an incomplete tree after dispatch. Only re-read.
                    remaining = deadline - self._monotonic()
                    conflict = overlay.native_identity_conflict or refreshed.native_identity_conflict or any(
                        old and new and old != new for old, new in (
                            (overlay.native_account_id, refreshed.native_account_id),
                            (overlay.native_geek_id, refreshed.native_geek_id),
                            (overlay.candidate_name, refreshed.candidate_name),
                        )
                    )
                    if not conflict and polls < 5 and remaining > 0.4:
                        self._sleep(min(remaining, max(0.4, self.config.poll_interval_s)))
                        continue
                    _safe_log(
                        "warning",
                        f"greeting_receipt_identity_unconfirmed route={dispatch_route or 'uia'} "
                        f"dispatch_err={dispatch_error or 'none'} polls={polls} "
                        f"elapsed={round(max(0.0, self._monotonic() - started), 2)}s",
                    )
                    return "unknown", "greeting_receipt_identity_unconfirmed"
                if self._has_resume_probe():
                    overlay = refreshed
                refreshed_btn = be._element_name(refreshed.greeting_button).strip()
                if refreshed_btn:
                    last_btn_name = refreshed_btn
                elif refreshed.greeting_button_name:
                    last_btn_name = refreshed.greeting_button_name
                if refreshed_btn in GREETED_CONFIRM_NAMES:
                    if dispatch_error:
                        _safe_log(
                            "info",
                            f"greeting_receipt_confirmed_after_dispatch_error route={dispatch_route or 'uia'} "
                            f"dispatch_err={dispatch_error} flipped_to={refreshed_btn}",
                        )
                    return "sent", f"button_flipped_to:{refreshed_btn}"
                if refreshed.greeted or refreshed.greeting_button_name in GREETED_CONFIRM_NAMES:
                    if dispatch_error:
                        _safe_log(
                            "info",
                            f"greeting_receipt_confirmed_after_dispatch_error route={dispatch_route or 'uia'} "
                            f"dispatch_err={dispatch_error} flipped_to={refreshed.greeting_button_name}",
                        )
                    return "sent", f"overlay_button_flipped_to:{refreshed.greeting_button_name}"
                if btn_name in GREETED_CONFIRM_NAMES:
                    return "sent", f"button_flipped_to:{btn_name}"
                for txt in (*refreshed.sidebar_texts, *refreshed.header_texts):
                    if any(hint in txt for hint in SUCCESS_RECEIPT_HINTS):
                        return "sent", "overlay_success_hint"
            else:
                last_overlay_open = False
                # If clicking「打招呼」auto-closed the overlay, verify on recommend cards ONLY when
                # the same candidate card is uniquely identified and explicitly flipped to greeted.
                if expected_card is not None and callable(getattr(self.boss, "extract_recommend_cards", None)):
                    try:
                        cards_now = self._scan_greeting_cards() or []
                    except Exception:
                        cards_now = []
                    expected_geek = str(
                        getattr(overlay, "native_geek_id", "") or getattr(expected_card, "native_geek_id", "") or ""
                    ).strip()
                    expected_key = _card_visit_key(expected_card)
                    matched_cards: list[be.RecommendCard] = []
                    for c in cards_now:
                        c_geek = str(getattr(c, "native_geek_id", "") or "").strip()
                        if expected_geek:
                            if c_geek == expected_geek:
                                matched_cards.append(c)
                        elif expected_key and _card_visit_key(c) == expected_key:
                            matched_cards.append(c)
                    if len(matched_cards) == 1:
                        mc = matched_cards[0]
                        mc_btn = str(
                            getattr(mc, "action_name", "") or getattr(mc, "greeting_button_name", "") or ""
                        ).strip()
                        if mc_btn:
                            last_btn_name = mc_btn
                        if bool(getattr(mc, "greeted", False)) or mc_btn in GREETED_CONFIRM_NAMES:
                            _safe_log(
                                "info",
                                f"greeting_receipt_confirmed_on_card route={dispatch_route or 'uia'} "
                                f"dispatch_err={dispatch_error or 'none'} card_btn={mc_btn or 'greeted'}",
                            )
                            return "sent", f"card_button_flipped_to:{mc_btn or '继续沟通'}"

            remaining = deadline - self._monotonic()
            if remaining <= 0:
                _safe_log(
                    "warning",
                    f"greeting_receipt_unconfirmed route={dispatch_route or 'uia'} "
                    f"dispatch_err={dispatch_error or 'none'} last_btn={last_btn_name or 'none'} "
                    f"overlay_open={last_overlay_open} polls={polls} "
                    f"elapsed={round(max(0.0, self._monotonic() - started), 2)}s",
                )
                return "unknown", "greeting_receipt_unconfirmed"
            self._sleep(min(getattr(self.config, "poll_interval_s", 0.25), remaining))

    # ------------------------------------------------------------------ Single-Candidate Evaluation

    def _evaluate_coworker(self, overlay: be.ResumeOverlay) -> dict[str, Any]:
        if coworker_progress.disabled(self.rules):
            return {
                "state": "disabled",
                "action": "not_applicable",
                "may_continue": True,
                "skip": False,
                "reason": "coworker_check_disabled_by_config",
            }
        now_utc = self._clock()
        threshold_days = float(self.job_cfg.get("coworker_days", 7))
        deadline = self._monotonic() + 5.0

        def same_resume(refreshed: be.ResumeOverlay | None) -> bool:
            if refreshed is None or not be.is_same_candidate_overlay(overlay, refreshed):
                return False
            if overlay.resume_anchor_id and overlay.resume_anchor_id == refreshed.resume_anchor_id:
                return True
            before, _ = overlay.stable_feature_tokens()
            after, _ = refreshed.stable_feature_tokens()
            return bool(set(before).intersection(after))
        try:
            if self._coworker_reader is not None:
                obs = self._coworker_reader(overlay, self.boss)
            else:
                obs = parse_coworker_observation_from_overlay(
                    overlay,
                    now_utc=now_utc,
                    strict_require_tab=self.config.strict_coworker_require_tab,
                )
        except Exception as exc:
            # Never fabricate empty coworker records on exception -> fail-closed to review
            return {
                "state": "unavailable",
                "action": "review",
                "may_continue": False,
                "skip": False,
                "reason": f"coworker_reader_exception:{type(exc).__name__}",
            }

        # If both 同事沟通进度 and 我的沟通进度 tabs exist and 我的沟通进度 is currently obscuring coworker records,
        # select 同事沟通进度 once and re-read cleanly.
        ui_interacted = False
        if (
            self._coworker_reader is None
            and obs.get("state") == "unavailable"
            and overlay.coworker_tab is not None
            and getattr(overlay, "my_progress_tab", None) is not None
        ):
            self._pre_action_gate_recent()
            ui_interacted = True
            with contextlib.suppress(Exception):
                self.boss.dispatch_action(overlay.coworker_tab)
                self._sleep(min(0.2, self.config.poll_interval_s))
                self.boss.detect_state(ax_timeout_s=0.25)
                refreshed = self.boss.extract_resume_overlay()
                if same_resume(refreshed) and (not self._has_resume_probe() or _confirmed_resume_identity(overlay, refreshed)):
                    overlay = refreshed
                    obs = parse_coworker_observation_from_overlay(
                        refreshed,
                        now_utc=now_utc,
                        strict_require_tab=self.config.strict_coworker_require_tab,
                    )

        # The right panel renders separately from the resume. Give the first
        # record one more read, with no further tab changes or page expansion.
        if (self._coworker_reader is None and not obs.get("lookup_completed")
                and obs.get("state") in ("unavailable", "records")
                and self._monotonic() + .35 < deadline):
            self._interruptible_sleep(.35)
            self._pre_action_gate_recent()
            try:
                fresh = self.boss.extract_resume_overlay()
                if _confirmed_resume_identity(overlay, fresh) and self._monotonic() <= deadline:
                    settled = parse_coworker_observation_from_overlay(
                        fresh, now_utc=now_utc, strict_require_tab=True)
                    # A vanished record cannot be reinterpreted as no history.
                    if (settled.get("lookup_completed") and
                            (settled["state"] == "records" or
                             (settled["state"] == "empty" and obs["state"] == "unavailable"))):
                        obs = settled
            except Exception:
                # Preserve the original incomplete evidence and review policy.
                pass

        # Evaluate using ONLY the first (most recent) coworker contact record — never paginate or expand full history.
        res = coworker_progress.evaluate(obs, at=now_utc, threshold_days=threshold_days)
        res["ui_interacted"] = ui_interacted
        if res.get("skip") and res.get("matched_display") is not None:
            res["detailed_reason"] = (
                f"{res['reason']}|coworker_at={res['matched_display']}"
                f"|days_ago={res.get('matched_days_ago', 0)}|threshold={threshold_days:g}"
            )
        elif res.get("may_continue") and res.get("latest_display"):
            res["pass_note"] = str(res.get("reason_zh") or "")
        return res

    def _record_resume_attempt(
        self, candidate_id: str, attempt_id: str, evidence: resume_acquisition.Evidence
    ) -> None:
        group = hashlib.sha256(f"{self._run_id}:{candidate_id}".encode()).hexdigest()
        with contextlib.closing(ledger.connect(self.db_path)) as db, db:
            resume_acquisition.record_attempt(
                db, attempt_id=attempt_id, retry_group_id=group, evidence=evidence,
            )

    def _read_display_name_account(self) -> str:
        read_account = getattr(self.boss, "read_bound_native_account_id", None)
        if callable(read_account):
            with contextlib.suppress(Exception):
                return str(read_account() or "")
        return ""

    def _refresh_resume_identity(self, overlay: be.ResumeOverlay, *, read_only: bool = False, for_send: bool = False) -> be.ResumeOverlay | None:
        try:
            self._pre_action_gate(allow_recent_scan=True, passive_read=read_only)
        except TypeError:
            self._pre_action_gate()
        if for_send and getattr(self.boss.extract_resume_overlay, "__func__", None) is be.BossElectronAdapter.extract_resume_overlay:
            current = self.boss.extract_resume_overlay(for_send=True)
        else:
            current = self._observe_resume() if read_only else self.boss.extract_resume_overlay()
        return current if _confirmed_resume_identity(overlay, current) else None

    def _greeting_surface(self):
        win = getattr(self.boss, "bound_window", None)
        return getattr(win, "hwnd", None), self._current_window_display_stamp()

    def _recheck_before_greet(self, expected, card, original_text, surface):
        """Only return a new, live control. A display move never proves identity."""
        fresh = self._refresh_resume_identity(expected, for_send=True)
        if (fresh is not None and self._greeting_surface() == surface
                and fresh.capture_bounds() == expected.capture_bounds()
                and fresh.dialog_automation_id == expected.dialog_automation_id):
            return fresh
        self._emit_log("info", "窗口位置变化或简历读取不完整，重新核验后再招呼")
        self._interruptible_sleep(.25)
        self._pre_action_gate()
        # A display switch may have rebuilt the bound Electron documents.
        if getattr(self.boss.extract_resume_overlay, "__func__", None) is be.BossElectronAdapter.extract_resume_overlay:
            state = self.boss.detect_state(ax_timeout_s=.3)
            if state.get("state") != "workbench_ready" or self._infer_active_module(state) != "recommend":
                return None
        stable = self._greeting_surface()
        if stable[0] != surface[0]:
            return None
        live = self._read_if_present()
        if live is None or live.native_identity_conflict or expected.native_identity_conflict:
            return None
        if expected.native_account_id != live.native_account_id:
            return None
        if expected.is_canvas_only() and live.is_canvas_only():
            # Screen coordinates can change, but never use geometry alone to
            # rebind a canvas. Require the same dialog, anchor and full text.
            if (not original_text.strip() or not expected.resume_anchor_id.strip()
                    or expected.resume_anchor_id != live.resume_anchor_id
                    or not be.same_resume_dialog_for_close(expected, live)):
                return None
            evidence = self._capture_and_ocr_resume(live, expected_card=card)
            if (evidence.status != "complete"
                    or evidence.text.split() != original_text.split()):
                return None
        elif not _confirmed_resume_identity(expected, live):
            return None
        if card is not None and not _card_allows_resume(card, live):
            return None
        self._interruptible_sleep(.15)
        current = self._refresh_resume_identity(live, for_send=True)
        if (current is None or self._greeting_surface() != stable
                or current.capture_bounds() != live.capture_bounds()
                or current.dialog_automation_id != live.dialog_automation_id):
            return None
        return current

    def _leave_unverified_resume(self, overlay):
        # Do not advance a forced-open dialog or reuse a stale batch after a move.
        self._fresh_batch_cards_mono = -999.0
        self._emit_log("warning", "发送前核验未通过，未点击招呼，跳过并重新读取推荐列表")
        self._pre_action_gate_recent()
        current = self._read_if_present()
        if current is not None and be.same_resume_dialog_for_close(overlay, current):
            self._close_resume_overlay(current)
        return "resume_skipped"

    def _review_unconfirmed_resume(self, candidate_id, card, summary, opened_at, attempt_id, reason):
        self._record_resume_attempt(
            candidate_id, attempt_id, resume_acquisition.Evidence("unknown", "identity", reason)
        )
        self._emit_log("warning", "已跳过当前候选人，继续托管 skip_issue=resume_identity")
        summary.skipped += 1
        self._ledger_record_candidate(
            candidate_id, status="skipped", reason=reason, card=card,
            duration_seconds=self._monotonic() - opened_at,
        )
        summary.candidate_outcomes.append(
            {"candidate_id": candidate_id, "status": "skipped", "reason": reason}
        )
        return "skipped"

    def _capture_and_ocr_resume(
        self,
        overlay: be.ResumeOverlay,
        *,
        expected_card: be.RecommendCard | None = None,
        checked_at: float | None = None,
    ) -> resume_acquisition.Evidence:
        """Read accessibility first, then use checked local window OCR as needed."""
        started = time.perf_counter()
        elapsed: dict[str, float] = {}
        def timed(label, fn, *args, **kwargs):
            before = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                elapsed[label] = elapsed.get(label, 0.0) + time.perf_counter() - before

        try:
            return self._read_resume_evidence(overlay, expected_card, timed, checked_at=checked_at)
        finally:
            total = time.perf_counter() - started
            if total >= 3 and getattr(self, "_on_log", None):
                elapsed["其他"] = max(0, total - sum(elapsed.values()))
                detail = "，".join(f"{label} {value:.2f}s" for label, value in elapsed.items())
                self._emit_log("info", f"简历采集耗时 {total:.2f}s（{detail}）")

    def _read_resume_evidence(self, overlay, expected_card, timed, *, checked_at=None) -> resume_acquisition.Evidence:
        Evidence = resume_acquisition.Evidence
        canvas_only = bool(hasattr(overlay, "is_canvas_only") and overlay.is_canvas_only())
        card_primary_name = _extract_card_primary_name(expected_card) if expected_card is not None else ""
        expected_name = overlay.candidate_name or card_primary_name
        # A pure in-memory coworker decision can hand its live, checked
        # overlay straight to the reader. Recheck on any slow gate or delay.
        if checked_at is not None:
            self._pre_action_gate(allow_recent_scan=True, passive_read=True)
        fast = self._has_resume_probe()
        if fast or (checked_at is not None and 0 <= self._monotonic() - checked_at <= 0.35):
            current = overlay
        else:
            current = timed("核验", self._refresh_resume_identity, overlay)
        if current is None:
            return Evidence("unknown", "identity", "resume_identity_unconfirmed")
        reader = getattr(self.boss, "read_resume_accessibility", None)
        pure_canvas_bitmap = canvas_only and not getattr(overlay, "body_anchors", None)
        complete_sample = None
        def complete_native(text):
            nonlocal complete_sample
            _, footer = resume_acquisition.body_lines(text)
            if not footer:
                return False
            sample = resume_acquisition.inspect_text(
                text, "uia_text", covered=True, candidate_name=expected_name,
            )
            if sample.status == "complete":
                complete_sample = sample
                return True
            return False

        samples = []
        if not pure_canvas_bitmap and callable(reader):
            options = {"accept_text": complete_native} if (
                getattr(reader, "__func__", None) is be.BossElectronAdapter.read_resume_accessibility
            ) else {}
            samples = timed("读取文本", reader, current, **options)
        # A bitmap-only resume had no native text read to validate. Still
        # require a new observation immediately before and after each capture.
        if not pure_canvas_bitmap and callable(reader):
            if timed("核验", self._capture_bounds, overlay) is None:
                return Evidence("unknown", "identity", "resume_identity_changed_after_uia")
            if complete_sample is not None:
                return complete_sample
        best = Evidence("failed", "parse", "resume_fields_unreadable")
        for source, text, full_range in samples:
            _, footer = resume_acquisition.body_lines(text)
            evidence = resume_acquisition.inspect_text(
                text, source, covered=full_range and footer, candidate_name=expected_name,
            )
            if evidence.status == "complete":
                return evidence
            if len(evidence.fields) > len(best.fields):
                best = evidence

        scroll_reader = getattr(self.boss, "resume_scroll_pattern", None)
        scroll = scroll_reader(current) if callable(scroll_reader) else None
        position = None
        if scroll is not None:
            try:
                if float(scroll.CurrentVerticalScrollPercent) != 0:
                    self._pre_action_gate()
                    scroll.SetScrollPercent(-1, 0)
                    self._interruptible_sleep(min(0.2, self.config.poll_interval_s))
                position = float(scroll.CurrentVerticalScrollPercent)
            except _LoopHalt:
                raise
            except Exception:
                return Evidence(best.status, "capture", "resume_scroll_unavailable", best.fields, best.text)
            if position != 0:
                return Evidence(best.status, "capture", "resume_scroll_top_unconfirmed", best.fields, best.text)

        captured_frame: tuple[bytes, int, int] | None = None
        captured_ocr_boxes: list[dict[str, Any]] = []
        captured_ocr_size: tuple[int, int] | None = None

        def _attach_frame(ev: resume_acquisition.Evidence) -> resume_acquisition.Evidence:
            if captured_frame is not None and not (ev.status == "unknown" and ev.stage == "identity"):
                ev.capture_frame = captured_frame
                if captured_ocr_boxes and captured_ocr_size is not None:
                    ev.ocr_boxes = list(captured_ocr_boxes)
                    ev.ocr_image_size = captured_ocr_size
            return ev

        def _evaluate_ocr_text(
            text_val: str,
            prev_pages: list[str],
            *,
            at_end: bool,
        ) -> tuple[list[str] | None, resume_acquisition.Evidence | None, bool, str]:
            lines, footer = resume_acquisition.body_lines(text_val)
            if not lines:
                return None, None, False, "ocr_empty_text"
            merged = resume_acquisition.merge_pages(prev_pages, lines) if prev_pages else lines
            if not merged:
                return None, None, False, "resume_page_overlap_unconfirmed"
            ocr_body = "\n".join(merged)
            if canvas_only:
                if expected_card is not None:
                    anchored = _ocr_matches_card(expected_card, ocr_body)
                else:
                    anchored = True
            else:
                anchors = [
                    value for value in overlay.body_anchors + overlay.header_texts
                    if _is_resume_identity_anchor(value)
                ]
                identity_lines = {
                    re.sub(r"^(?:公司|企业|学校|院校|时间)\s*[:：]\s*", "", line) for line in merged
                }
                anchored = any(anchor in identity_lines for anchor in anchors)
            ev = resume_acquisition.inspect_text(
                ocr_body, "ocr",
                covered=footer and at_end,
                candidate_name=expected_name,
                canvas_only=canvas_only,
            )
            return merged, ev, anchored, ""

        pages: list[str] = []
        for page_idx in range(16):
            # Re-evaluate anomalies on a fresh capture after any lengthy OCR/scroll.
            restore = getattr(self, "_before_capture", None)
            for attempt in range(2):
                self._pre_action_gate_recent()
                restored = bool(restore and restore(self._stop_event))
                if restored or attempt:
                    # PrintWindow may briefly return a flat bitmap after a monitor
                    # move. Never reuse crop coordinates or mix identities.
                    self._interruptible_sleep(.35 if restored else .22)
                    self._pre_action_gate()
                    if attempt and self._refresh_resume_identity(overlay, read_only=True) is None:
                        return Evidence("unknown", "identity", "resume_identity_changed_before_capture")
                bounds = timed("核验", self._capture_bounds, overlay)
                if bounds is None:
                    return Evidence("unknown", "identity", "resume_identity_changed_before_capture")
                cap = timed("截图", self.boss.capture_region_frame, bounds, flags=be.PW_RENDERFULLCONTENT)
                if cap.get("ok"):
                    break
                reason = str(cap.get("reason") or "").partition(":")[0]
                if reason not in {"blank_or_flat_frame", "crop_outside_window_bounds",
                                  "ambiguous_dpi_crop_bounds", "invalid_crop_bounds"}:
                    break
                if not attempt:
                    self._emit_log("info", f"画面未稳定，复核身份与位置后重采一次 reason={reason}")
            if not cap.get("ok"):
                insp = self.anomaly_monitor.report_capture_failure(
                    cap, boss_on_secondary_display=self.boss.is_on_secondary_display(), run_id=self._run_id,
                )
                alert = insp.alert.to_dict() if insp.alert is not None else None
                if alert and not insp.frozen:
                    self._freeze_run_with_reason(anomaly_mod.AnomalyCode.CAPTURE_BLACK_FRAME.value, alert)
                if not (self.anomaly_monitor._on_alert is not None and (insp.emitted or insp.deduplicated)):
                    self._ensure_alert_pushed(alert)
                raise _LoopHalt("anomaly:capture_black_frame", state="paused", alert=alert)

            after_capture = timed("核验", self._capture_bounds, overlay)
            if after_capture is None:
                return Evidence("unknown", "identity", "resume_identity_changed_after_capture")
            if after_capture != bounds:
                return Evidence(best.status, "capture", "resume_capture_bounds_changed", best.fields, best.text)

            cap_bgra = cap.get("bgra")
            cap_w = int(cap.get("width") or 0)
            cap_h = int(cap.get("height") or 0)
            if (
                captured_frame is None
                and isinstance(cap_bgra, (bytes, bytearray))
                and cap_w > 0
                and cap_h > 0
                and len(cap_bgra) >= cap_w * cap_h * 4
            ):
                captured_frame = (bytes(cap_bgra), cap_w, cap_h)

            try:
                raw = timed("OCR", self._ocr_fn, cap_bgra, cap_w, cap_h)
            except Exception:
                return _attach_frame(Evidence(best.status, "parse", "resume_ocr_failed", best.fields, best.text))
            if isinstance(raw, dict) and raw.get("ok") is False:
                return _attach_frame(Evidence(
                    best.status, "parse", str(raw.get("reason") or "ocr_empty_text"),
                    best.fields, best.text,
                ))
            text = raw if isinstance(raw, str) else str(raw.get("text") or "") if isinstance(raw, dict) else ""
            raw_boxes = raw.get("boxes") if isinstance(raw, dict) and isinstance(raw.get("boxes"), list) else []
            if page_idx == 0 and raw_boxes and cap_w > 0 and cap_h > 0:
                captured_ocr_boxes = [dict(b) for b in raw_boxes if isinstance(b, dict)]
                captured_ocr_size = (cap_w, cap_h)
            if not fast:
                after_ocr = timed("核验", self._refresh_resume_identity, overlay, read_only=True)
                if after_ocr is None:
                    return Evidence("unknown", "identity", "resume_identity_changed_after_ocr")
                if after_ocr.capture_bounds() != bounds:
                    return _attach_frame(Evidence(best.status, "capture", "resume_capture_bounds_changed", best.fields, best.text))

            at_end = position in (None, 100)
            merged, evidence, has_identity_anchor, eval_err = _evaluate_ocr_text(text, pages, at_end=at_end)

            # Complementary WinRT fallback: when resident RapidOCR succeeded on this frame
            # (fallback_available=True) but yielded empty/partial/unanchored output, run WinRT OCR
            # on the same PrintWindow frame and adopt whichever result is stronger.
            fallback_fn = getattr(self, "_fallback_ocr_fn", None)
            needs_fallback = (
                isinstance(raw, dict)
                and bool(raw.get("fallback_available"))
                and callable(fallback_fn)
                and (merged is None or evidence is None or evidence.status != "complete" or not has_identity_anchor)
            )
            if needs_fallback:
                try:
                    fb_raw = timed("补充识别", fallback_fn, cap_bgra, cap_w, cap_h)
                except Exception:
                    fb_raw = None
                if not fast:
                    after_fb = timed("核验", self._refresh_resume_identity, overlay, read_only=True)
                    if after_fb is None:
                        return Evidence("unknown", "identity", "resume_identity_changed_after_ocr")
                    if after_fb.capture_bounds() != bounds:
                        return _attach_frame(Evidence(best.status, "capture", "resume_capture_bounds_changed", best.fields, best.text))
                if isinstance(fb_raw, str):
                    fb_text = fb_raw
                elif isinstance(fb_raw, dict) and fb_raw.get("ok") is not False:
                    fb_text = str(fb_raw.get("text") or "")
                else:
                    fb_text = ""
                if fb_text.strip():
                    fb_merged, fb_ev, fb_anchored, fb_err = _evaluate_ocr_text(fb_text, pages, at_end=at_end)
                    if fb_merged is not None and fb_ev is not None:
                        primary_rank = (
                            1 if (evidence is not None and evidence.status == "complete" and has_identity_anchor) else 0,
                            1 if has_identity_anchor else 0,
                            len(evidence.fields) if evidence is not None else -1,
                        )
                        fb_rank = (
                            1 if (fb_ev.status == "complete" and fb_anchored) else 0,
                            1 if fb_anchored else 0,
                            len(fb_ev.fields),
                        )
                        if fb_rank > primary_rank:
                            merged, evidence, has_identity_anchor, eval_err = fb_merged, fb_ev, fb_anchored, fb_err
                            if page_idx == 0:
                                fb_boxes = fb_raw.get("boxes") if isinstance(fb_raw, dict) and isinstance(fb_raw.get("boxes"), list) else []
                                captured_ocr_boxes = [dict(b) for b in fb_boxes if isinstance(b, dict)]
                                captured_ocr_size = (cap_w, cap_h) if captured_ocr_boxes else None

            if merged is None or evidence is None:
                stage = "capture" if eval_err == "resume_page_overlap_unconfirmed" else "parse"
                return _attach_frame(Evidence(best.status, stage, eval_err or "ocr_empty_text", best.fields, best.text))

            pages = merged
            if canvas_only and expected_card is not None and not has_identity_anchor and (scroll is None or position == 100):
                return Evidence("unknown", "identity", "resume_ocr_card_mismatch")
            if evidence.status == "complete" and has_identity_anchor:
                return _attach_frame(evidence)
            if has_identity_anchor and len(evidence.fields) >= len(best.fields) and evidence.fields:
                best = evidence
            if scroll is None or position == 100:
                if evidence.fields and not has_identity_anchor and not best.fields:
                    return Evidence("unknown", "identity", "resume_ocr_anchor_unconfirmed")
                return _attach_frame(best)
            try:
                if float(scroll.CurrentVerticalScrollPercent) != position:
                    return _attach_frame(Evidence(best.status, "capture", "resume_scroll_position_changed", best.fields, best.text))
                step = float(scroll.CurrentVerticalViewSize) * 0.55
                self._pre_action_gate()
                if fast and self._capture_bounds(overlay) != bounds:
                    return Evidence("unknown", "identity", "resume_identity_changed_after_ocr")
                scroll.SetScrollPercent(-1, min(100, position + step))
                self._interruptible_sleep(min(0.2, self.config.poll_interval_s))
                next_position = float(scroll.CurrentVerticalScrollPercent)
            except _LoopHalt:
                raise
            except Exception:
                return _attach_frame(Evidence(best.status, "capture", "resume_scroll_failed", best.fields, best.text))
            if not position < next_position <= 100:
                return _attach_frame(Evidence(best.status, "capture", "resume_scroll_stalled", best.fields, best.text))
            position = next_position
        return _attach_frame(Evidence(best.status, "capture", "resume_scroll_page_budget", best.fields, best.text))

    def _score_and_ai_review(
        self,
        *,
        card_text: str,
        ocr_text: str,
        summary: LoopSummary,
        candidate_id: str = "",
        stage_timings: list[dict[str, Any]] | None = None,
    ) -> tuple[str, str, dict[str, Any]]:
        """Run job rule scoring + conditional DeepSeek overall review (fail-closed to ``review``)."""
        payload: dict[str, Any] = {
            "keyword_text": ocr_text,
            "read_complete": True,
            "card": {"readable_text": card_text},
        }
        rule_started_mono = self._monotonic()
        rule_started_dt = self._clock()
        rules = self.rules
        result, req = hr_job.assess_with_review(rules, payload)
        if stage_timings is not None:
            stage_timings.append(
                self._make_stage_timing(candidate_id, "rule_score", rule_started_mono, rule_started_dt)
            )

        # Hard non-keyword filters (location / intent / communication_boss / analyzer_absent) reject immediately
        if result.get("trigger") in (
            "intent_mismatch",
            "intent_unknown",
            "communication_boss_mismatch",
            "communication_boss_unknown",
            "location_mismatch",
            "location_unknown",
            "analyzer_absent",
        ):
            return "skipped", str(result.get("trigger")), result

        if req is not None:
            summary.ai_reviews_run += 1
            ai_started_mono = self._monotonic()
            self._health_stage = ("AI 复核", ai_started_mono)
            ai_started_dt = self._clock()
            try:
                client = self._get_llm_client()
                outcome = client.resolve_handoff("overall_review", req)
            except llm_client.LLMCircuitOpenError as exc:
                if stage_timings is not None:
                    stage_timings.append(
                        self._make_stage_timing(candidate_id, "ai_review", ai_started_mono, ai_started_dt)
                    )
                alert_dict = dict(exc.alert)
                self._freeze_run_with_reason("llm_auth_circuit_open", alert_dict)
                if getattr(client, "_on_health_alert", None) is None:
                    self._ensure_alert_pushed(alert_dict)
                raise _LoopHalt("anomaly:llm_auth_circuit_open", state="paused", alert=alert_dict) from None
            except Exception as exc:
                if stage_timings is not None:
                    stage_timings.append(
                        self._make_stage_timing(candidate_id, "ai_review", ai_started_mono, ai_started_dt)
                    )
                return "review", f"ai_overall_review_exception:{type(exc).__name__}", result
            if stage_timings is not None:
                stage_timings.append(
                    self._make_stage_timing(candidate_id, "ai_review", ai_started_mono, ai_started_dt)
                )

            if outcome.degraded or not outcome.ok:
                return "review", f"ai_overall_review_fail_closed:{outcome.reason}", result

            try:
                # A hot reload replaces the rules object. Never apply a response
                # from the previous job, even if the new job has the same title.
                if self.rules is not rules or not outcome.data:
                    raise ValueError("overall_review_stale_response")
                applied = overall_review.apply_prepared(rules, req, outcome.data, result)
            except ValueError as exc:
                return "review", f"ai_overall_review_validation_failed:{exc}", result

            if applied.get("eligible"):
                return "greet", "ai_overall_review_suitable", applied
            ai_reject_detail = llm_client.redact_pii(str(applied.get("ai_review_reason") or "")).replace("|", "；").strip()[:100]
            reject_reason = (
                f"ai_overall_review_unsuitable|ai_reason={ai_reject_detail}"
                if ai_reject_detail
                else "ai_overall_review_unsuitable"
            )
            return "skipped", reject_reason, applied

        if result.get("eligible"):
            return "greet", str(result.get("trigger") or "hr_job_eligible"), result
        raw_trigger = str(result.get("trigger") or "").strip()
        if raw_trigger in ("", "hr_job", "hr_job_eligible"):
            hits = result.get("hits") if isinstance(result.get("hits"), list) else []
            neg_hits = result.get("negative_hits") if isinstance(result.get("negative_hits"), list) else []
            if not result.get("positive_eligible", True):
                raw_trigger = "hr_job_positive_miss" if not hits else "hr_job_group_incomplete"
            elif neg_hits:
                raw_trigger = "negative_below_threshold"
            else:
                raw_trigger = "hr_job_below_threshold"
        return "skipped", raw_trigger, result

    def _remember_open_resume(self, card, overlay):
        """Only verified openings enter the per-run index. No UI handles or raw IDs."""
        keys = []
        if (card is None or (not card.native_identity_conflict and
                card.native_account_id == overlay.native_account_id and
                not (card.native_geek_id and overlay.native_geek_id and
                     card.native_geek_id != overlay.native_geek_id))):
            native = _opened_resume_key(overlay)
            if native:
                keys.append(native)
            if card is not None and not overlay.native_identity_conflict:
                key = _opened_resume_key(card)
                if key and key not in keys:
                    keys.append(key)
        # Only a confirmed native identity can suppress an already open card
        # that had no usable identifier until the dialog was read.
        known = next((self._opened_resumes[k] for k in keys if k[0] == "native"
                      and k in self._opened_resumes), None)
        tag = known or uuid.uuid4().hex[:12]
        for key in keys:
            self._opened_resumes[key] = tag
        mode = keys[0][0] if keys else "unavailable"
        self._emit_log("info", f"resume_visit event=opened ref={tag} match={mode}")
        return known

    def _skip_opened_resume(self, card):
        if not self._opened_resumes:
            return False
        key = _opened_resume_key(card)
        tag = self._opened_resumes.get(key) if key else None
        if tag:
            self._emit_log("info", f"resume_visit event=skip_open ref={tag} match={key[0]}")
            return True
        return False

    def _evaluate_open_overlay(
        self,
        overlay: be.ResumeOverlay,
        *,
        card: be.RecommendCard | None,
        candidate_id: str,
        summary: LoopSummary,
        opened_at: float,
        stage_timings: list[dict[str, Any]],
        card_text: str = "",
        close_when_done: bool = True,
        attempt_id: str | None = None,
    ) -> str:
        """Evaluate an already-open ``ResumeOverlay``, greet if eligible, record outcome, and optionally close."""
        checks_started = time.perf_counter()
        pause_generation = self._pause_generation
        self._record_stage_resume_opened(candidate_id, summary, emit=True)
        attempt_id = attempt_id or uuid.uuid4().hex
        counts = self.config.operation_counts
        operation_session = counts.observe() if counts and not self.config.dry_run else None
        self._verified_outcome_identity = None
        verified_surface = self._greeting_surface()
        raw_ov_name = be._chat_source_name_metadata(overlay.candidate_name)[0] or _extract_boss_candidate_name(card=card, overlay=overlay)
        name = full_name(raw_ov_name) or raw_ov_name
        # The native adapter already compares the account before and after
        # each live read. Other adapters retain the explicit account guards.
        native = getattr(self.boss.extract_resume_overlay, "__func__", None) is be.BossElectronAdapter.extract_resume_overlay
        name_account = None if native else self._read_display_name_account()
        fast = self._has_resume_probe()
        refreshed = None
        if not overlay.native_identity_conflict and (card is None or _card_allows_resume(card, overlay)):
            refreshed = overlay if fast else self._refresh_resume_identity(overlay)
        checked_at = self._monotonic()
        if refreshed is None or (card is not None and not _card_allows_resume(card, refreshed)):
            if close_when_done:
                self._close_resume_overlay(overlay)
            return self._review_unconfirmed_resume(
                candidate_id, card, summary, opened_at, attempt_id, "resume_identity_unconfirmed",
            )
        if native:
            name_account = refreshed.native_account_id
        if native or name_account == self._read_display_name_account():
            geek_id = overlay.native_geek_id if overlay.native_geek_id == refreshed.native_geek_id else ""
            self._verified_outcome_identity = (candidate_id, overlay.identity_signature(), name_account, name, geek_id)
        # A canvas without a verifiable identity must first pass the OCR checks.
        defer_identity = bool(card is not None and not _card_matches_resume(card, refreshed))
        if not defer_identity:
            known = self._remember_open_resume(card, refreshed)
            if known and card is not None and close_when_done:
                self._emit_log("info", f"resume_visit event=skip_capture ref={known} match=native")
                summary.skipped += 1
                self._close_resume_overlay(refreshed)
                return "skipped"
        if not overlay.greeted:
            overlay = refreshed
        self._last_processed_overlay = overlay
        ov_sig = overlay.identity_signature() if hasattr(overlay, "identity_signature") else ""
        if ov_sig:
            self._last_processed_overlay_sig = ov_sig

        score_detail: dict[str, Any] | None = None
        coworker_checked = False
        card_decision = "eligible"
        ai_decision = ""
        ai_reason = ""
        coworker_pass_note = ""

        def _with_pass_note(base_reason: str) -> str:
            if coworker_pass_note and "coworker_pass=" not in base_reason:
                return f"{base_reason}|coworker_pass={coworker_pass_note}"
            return base_reason

        # Guard if overlay button already shows greeted
        if overlay.greeted:
            self._record_resume_attempt(
                candidate_id, attempt_id, resume_acquisition.Evidence("unknown", reason="overlay_already_greeted"),
            )
            summary.skipped += 1
            summary.already_greeted_skipped += 1
            self._ledger_record_candidate(
                candidate_id,
                status="skipped",
                electronic_opened=True,
                reason="overlay_already_greeted",
                card=card,
                overlay=overlay,
                duration_seconds=self._monotonic() - opened_at,
            )
            summary.candidate_outcomes.append(
                {"candidate_id": candidate_id, "status": "skipped", "reason": "overlay_already_greeted"}
            )
            self._report_candidate_to_platform(
                card=card,
                overlay=overlay,
                candidate_id=candidate_id,
                card_decision="overlay_already_greeted",
                final_status="skipped",
                resume_view_seconds=self._monotonic() - opened_at,
                score_detail=None,
                coworker_checked=False,
                ai_decision="",
                ai_reason="overlay_already_greeted",
                stage_timings=stage_timings,
            )
            if close_when_done:
                self._close_resume_overlay(overlay)
            return "skipped"

        # 4. Coworker communication check (first/latest record only — pure in-memory unless tab switch occurred)
        coworker_checked = True
        coworker_started = time.perf_counter()
        coworker_res = self._evaluate_coworker(overlay)
        if coworker_res.get("ui_interacted") and not fast and self._refresh_resume_identity(overlay) is None:
            if close_when_done:
                self._close_resume_overlay(overlay)
            return self._review_unconfirmed_resume(
                candidate_id, card, summary, opened_at, attempt_id, "resume_identity_changed_after_coworker",
            )
        checks_done = time.perf_counter()
        if checks_done - checks_started >= 3 and getattr(self, "_on_log", None):
            self._emit_log("info", (
                f"简历打开后检查耗时 {checks_done-checks_started:.2f}s（进度与身份 {coworker_started-checks_started:.2f}s，"
                f"同事沟通 {checks_done-coworker_started:.2f}s）"
            ))
        if coworker_res.get("skip"):
            reason = str(
                coworker_res.get("detailed_reason") or coworker_res.get("reason") or "coworker_within_threshold"
            )
            summary.skipped += 1
            summary.coworker_skipped += 1
            self._record_resume_attempt(
                candidate_id, attempt_id, resume_acquisition.Evidence("unknown", reason="coworker_skip_before_read"),
            )
            self._ledger_record_candidate(
                candidate_id,
                status="skipped",
                electronic_opened=True,
                reason=reason,
                card=card,
                overlay=overlay,
                duration_seconds=self._monotonic() - opened_at,
            )
            summary.candidate_outcomes.append(
                {
                    "candidate_id": candidate_id,
                    "status": "skipped",
                    "reason": str(coworker_res.get("reason") or reason),
                }
            )
            self._report_candidate_to_platform(
                card=card,
                overlay=overlay,
                candidate_id=candidate_id,
                card_decision=card_decision,
                final_status="skipped",
                resume_view_seconds=self._monotonic() - opened_at,
                score_detail=None,
                coworker_checked=True,
                coworker_result=coworker_res,
                ai_decision="",
                ai_reason=reason,
                stage_timings=stage_timings,
            )
            if close_when_done:
                self._close_resume_overlay(overlay)
            return "skipped"
        if not coworker_res.get("may_continue"):
            reason = str(coworker_res.get("reason") or "coworker_unreadable_review")
            self._record_resume_attempt(
                candidate_id, attempt_id, resume_acquisition.Evidence("unknown", reason="coworker_review_before_read"),
            )
            detail = "time_unreadable" if coworker_res.get("state") == "records" else "panel_unavailable"
            self._emit_log("warning", f"已跳过当前候选人，继续托管 coworker_detail={detail} skip_issue=coworker_incomplete")
            summary.skipped += 1
            self._ledger_record_candidate(
                candidate_id,
                status="skipped",
                electronic_opened=True,
                reason=reason,
                card=card,
                overlay=overlay,
                duration_seconds=self._monotonic() - opened_at,
            )
            summary.candidate_outcomes.append(
                {"candidate_id": candidate_id, "status": "skipped", "reason": reason}
            )
            self._report_candidate_to_platform(
                card=card,
                overlay=overlay,
                candidate_id=candidate_id,
                card_decision=card_decision,
                final_status="skipped",
                resume_view_seconds=self._monotonic() - opened_at,
                score_detail=None,
                coworker_checked=True,
                coworker_result=coworker_res,
                ai_decision="",
                ai_reason=reason,
                stage_timings=stage_timings,
            )
            if close_when_done:
                self._close_resume_overlay(overlay)
            return "skipped"

        coworker_pass_note = str(coworker_res.get("pass_note") or "").strip()
        if coworker_pass_note:
            _, disp_zh = self._current_display_info()
            cand_lbl = _extract_boss_candidate_name(card=card, overlay=overlay) or "候选人"
            self._emit_log("info", f"[{disp_zh}] {cand_lbl}：{coworker_pass_note}")

        # 5. Cropped PrintWindow(PW_RENDERFULLCONTENT=2) + anti-black/white assertion + Windows OCR
        # Include initial identity and coworker checks in the opening stage.
        if stage_timings and stage_timings[-1]["stage_name"] == "open_resume":
            opening = stage_timings[-1]
            opening["ended_at"] = self._clock().isoformat()
            opening["duration_ms"] = max(0, round((self._monotonic() - opened_at) * 1000))
        ocr_started_mono = self._monotonic()
        self._health_stage = ("采集简历及 OCR", ocr_started_mono)
        ocr_started_dt = self._clock()
        try:
            share_check = (not coworker_res.get("ui_interacted") and self._coworker_reader is None
                           and pause_generation == self._pause_generation)
            evidence = self._capture_and_ocr_resume(
                overlay, expected_card=card, checked_at=checked_at if share_check else None,
            )
            # Retry one inconclusive acquisition, never a dispatch. A changed
            # candidate, pause, black frame or coworker block must not retry.
            if (fast and evidence.status != "complete" and evidence.reason in {
                    "resume_ocr_failed", "ocr_empty_text", "resume_fields_unreadable",
                    "resume_coverage_or_fields_insufficient", "resume_capture_bounds_changed",
            } and pause_generation == self._pause_generation and not self._skip_current.is_set()):
                retry = overlay
                if evidence.reason == "resume_capture_bounds_changed" or not self._capture_bounds(overlay):
                    retry = self._refresh_resume_identity(overlay)
                if retry is None or retry.greeted:
                    evidence = resume_acquisition.Evidence("unknown", "identity", "resume_identity_unconfirmed")
                else:
                    self._record_resume_attempt(candidate_id, attempt_id, evidence)
                    attempt_id = uuid.uuid4().hex
                    overlay = retry
                    self._emit_log("info", "简历采集未完成，重新采集一次")
                    evidence = self._capture_and_ocr_resume(overlay, expected_card=card)
        except _LoopHalt as halt:
            failed = str(halt) == "anomaly:capture_black_frame"
            reason = "capture_black_frame" if failed else "resume_acquisition_interrupted"
            self._record_resume_attempt(candidate_id, attempt_id, resume_acquisition.Evidence(
                "failed" if failed else "unknown", "capture", reason,
            ))
            stage_timings.append(
                self._make_stage_timing(candidate_id, "capture_ocr", ocr_started_mono, ocr_started_dt)
            )
            summary.skipped += 1
            self._ledger_record_candidate(
                candidate_id,
                status="skipped",
                electronic_opened=True,
                reason=reason,
                card=card,
                overlay=overlay,
                duration_seconds=self._monotonic() - opened_at,
            )
            summary.candidate_outcomes.append(
                {"candidate_id": candidate_id, "status": "skipped", "reason": reason}
            )
            raise
        stage_timings.append(
            self._make_stage_timing(candidate_id, "capture_ocr", ocr_started_mono, ocr_started_dt)
        )
        if evidence.status == "unknown" and evidence.stage == "identity":
            if close_when_done:
                self._close_resume_overlay(overlay)
            return self._review_unconfirmed_resume(
                candidate_id, card, summary, opened_at, attempt_id, evidence.reason,
            )
        if defer_identity and evidence.status == "complete":
            known = self._remember_open_resume(card, overlay)
            if known and close_when_done:
                self._emit_log("info", f"resume_visit event=skip_send ref={known} match=native")
                summary.skipped += 1
                self._close_resume_overlay(overlay)
                return "skipped"
        # Report the verified resume text regardless of whether UIA/MSAA or local OCR supplied it.
        source_ocr_text = evidence.text
        if source_ocr_text and self._verified_outcome_identity and not self._verified_outcome_identity[3]:
            ocr_resolved_name = _extract_boss_candidate_name(card=card, overlay=overlay, ocr_text=source_ocr_text)
            if ocr_resolved_name:
                oid, osig, oacc, _, ogeek = self._verified_outcome_identity
                self._verified_outcome_identity = (oid, osig, oacc, ocr_resolved_name, ogeek)
        cached_resume_image_path = self._cache_resume_capture_image(candidate_id, evidence.capture_frame)
        if evidence.status != "complete":
            self._record_resume_attempt(candidate_id, attempt_id, evidence)
            ocr_reason = evidence.reason
            self._emit_log("warning", "已跳过当前候选人，继续托管 skip_issue=resume_unreadable")
            summary.skipped += 1
            self._ledger_record_candidate(
                candidate_id,
                status="skipped",
                electronic_opened=True,
                reason=_with_pass_note(ocr_reason),
                card=card,
                overlay=overlay,
                duration_seconds=self._monotonic() - opened_at,
                ocr_text=source_ocr_text,
                resume_image_path=cached_resume_image_path,
            )
            summary.candidate_outcomes.append(
                {"candidate_id": candidate_id, "status": "skipped", "reason": ocr_reason}
            )
            self._report_candidate_to_platform(
                card=card,
                overlay=overlay,
                candidate_id=candidate_id,
                card_decision=card_decision,
                final_status="skipped",
                resume_view_seconds=self._monotonic() - opened_at,
                score_detail=None,
                coworker_checked=coworker_checked,
                coworker_result=coworker_res,
                ai_decision="",
                ai_reason=ocr_reason,
                stage_timings=stage_timings,
                captured_at=ocr_started_dt,
                capture_frame=evidence.capture_frame,
            )
            if close_when_done:
                self._close_resume_overlay(overlay)
            return "skipped"

        # 6. Job rule scoring + conditional DeepSeek AI overall review
        try:
            decision, reason, score_detail = self._score_and_ai_review(
                card_text=card_text,
                ocr_text=evidence.text,
                summary=summary,
                candidate_id=candidate_id,
                stage_timings=stage_timings,
            )
        except _LoopHalt:
            self._record_resume_attempt(candidate_id, attempt_id, evidence)
            summary.skipped += 1
            self._ledger_record_candidate(
                candidate_id,
                status="skipped",
                electronic_opened=True,
                reason="llm_auth_circuit_open",
                card=card,
                overlay=overlay,
                score_detail=score_detail,
                duration_seconds=self._monotonic() - opened_at,
                ai_decision="circuit_open",
                resume_image_path=cached_resume_image_path,
            )
            summary.candidate_outcomes.append(
                {"candidate_id": candidate_id, "status": "skipped", "reason": "llm_auth_circuit_open"}
            )
            self._report_candidate_to_platform(
                card=card,
                overlay=overlay,
                candidate_id=candidate_id,
                card_decision=card_decision,
                final_status="skipped",
                resume_view_seconds=self._monotonic() - opened_at,
                score_detail=score_detail,
                coworker_checked=coworker_checked,
                coworker_result=coworker_res,
                ai_decision="circuit_open",
                ai_reason="llm_auth_circuit_open",
                stage_timings=stage_timings,
                ocr_text=source_ocr_text,
                captured_at=ocr_started_dt,
                capture_frame=evidence.capture_frame,
            )
            raise

        resume_highlights = self._build_resume_highlights(evidence, score_detail)
        if reason.startswith("ai_overall_review"):
            ai_decision = decision
            ai_reason = reason
        else:
            ai_reason = reason

        # Emit an explicit zero even when the review already satisfied the minimum.
        if decision == "greet" and not self.config.dry_run:
            wait_timing = self._wait_minimum_view(candidate_id, opened_at)
            stage_timings.append(wait_timing)
            greet_started_mono = self._monotonic()
            greet_started_dt = self._clock()
            self._health_stage = ("核对身份及招呼", greet_started_mono)
            if self.config.quota_store is None:
                self._guard_region()
            # With quotas the authoritative read happens after authorization.
            if (not fast or self.config.quota_store is None or overlay.greeting_button is None
                    or overlay.greeting_button_name != "打招呼"):
                fresh = self._recheck_before_greet(overlay, card, source_ocr_text, verified_surface)
                if fresh is None:
                    self._review_unconfirmed_resume(
                        candidate_id, card, summary, opened_at, attempt_id, "resume_identity_unconfirmed_before_greet",
                    )
                    return self._leave_unverified_resume(overlay)
                overlay = fresh
                verified_surface = self._greeting_surface()
        if decision != "greet" or self.config.dry_run or (
            overlay.greeting_button is None or overlay.greeting_button_name != "打招呼"
        ):
            self._record_resume_attempt(candidate_id, attempt_id, evidence)

        if decision == "review":
            self._emit_log("warning", "已跳过当前候选人，继续托管 skip_issue=decision_uncertain")
            summary.skipped += 1
            self._ledger_record_candidate(
                candidate_id,
                status="skipped",
                electronic_opened=True,
                reason=_with_pass_note(reason),
                card=card,
                overlay=overlay,
                score_detail=score_detail,
                duration_seconds=self._monotonic() - opened_at,
                ai_decision=ai_decision,
                ocr_text=source_ocr_text,
                resume_image_path=cached_resume_image_path,
                resume_highlights=resume_highlights,
            )
            summary.candidate_outcomes.append(
                {
                    "candidate_id": candidate_id,
                    "status": "skipped",
                    "reason": reason,
                    "score": score_detail.get("score"),
                }
            )
            self._report_candidate_to_platform(
                card=card,
                overlay=overlay,
                candidate_id=candidate_id,
                card_decision=card_decision,
                final_status="skipped",
                resume_view_seconds=self._monotonic() - opened_at,
                score_detail=score_detail,
                coworker_checked=coworker_checked,
                coworker_result=coworker_res,
                ai_decision=ai_decision,
                ai_reason=ai_reason,
                stage_timings=stage_timings,
                ocr_text=source_ocr_text,
                captured_at=ocr_started_dt,
                capture_frame=evidence.capture_frame,
                resume_highlights=resume_highlights,
            )
            if close_when_done:
                self._close_resume_overlay(overlay)
            return "skipped"

        if decision != "greet":
            summary.skipped += 1
            self._ledger_record_candidate(
                candidate_id,
                status="skipped",
                electronic_opened=True,
                reason=_with_pass_note(reason),
                card=card,
                overlay=overlay,
                score_detail=score_detail,
                duration_seconds=self._monotonic() - opened_at,
                ai_decision=ai_decision,
                ocr_text=source_ocr_text,
                resume_image_path=cached_resume_image_path,
                resume_highlights=resume_highlights,
            )
            summary.candidate_outcomes.append(
                {
                    "candidate_id": candidate_id,
                    "status": "skipped",
                    "reason": reason,
                    "score": score_detail.get("score"),
                }
            )
            self._report_candidate_to_platform(
                card=card,
                overlay=overlay,
                candidate_id=candidate_id,
                card_decision=card_decision,
                final_status="skipped",
                resume_view_seconds=self._monotonic() - opened_at,
                score_detail=score_detail,
                coworker_checked=coworker_checked,
                coworker_result=coworker_res,
                ai_decision=ai_decision,
                ai_reason=ai_reason,
                stage_timings=stage_timings,
                ocr_text=source_ocr_text,
                captured_at=ocr_started_dt,
                capture_frame=evidence.capture_frame,
                resume_highlights=resume_highlights,
            )
            if close_when_done:
                self._close_resume_overlay(overlay)
            return "skipped"

        # 8. Eligible -> Dry-run or Live Greet + Receipt Verification
        if self.config.dry_run:
            summary.dry_run_eligible += 1
            self._ledger_record_candidate(
                candidate_id,
                status="skipped",
                electronic_opened=True,
                reason=_with_pass_note("dry_run_eligible"),
                card=card,
                overlay=overlay,
                score_detail=score_detail,
                duration_seconds=self._monotonic() - opened_at,
                ai_decision=ai_decision,
                ocr_text=source_ocr_text,
                resume_image_path=cached_resume_image_path,
                resume_highlights=resume_highlights,
            )
            summary.candidate_outcomes.append(
                {
                    "candidate_id": candidate_id,
                    "status": "dry_run_eligible",
                    "reason": reason,
                    "score": score_detail.get("score"),
                }
            )
            self._report_candidate_to_platform(
                card=card,
                overlay=overlay,
                candidate_id=candidate_id,
                card_decision=card_decision,
                final_status="skipped",
                resume_view_seconds=self._monotonic() - opened_at,
                score_detail=score_detail,
                coworker_checked=coworker_checked,
                coworker_result=coworker_res,
                ai_decision=ai_decision,
                ai_reason=f"dry_run_eligible:{ai_reason}",
                stage_timings=stage_timings,
                ocr_text=source_ocr_text,
                captured_at=ocr_started_dt,
                capture_frame=evidence.capture_frame,
                resume_highlights=resume_highlights,
            )
            if close_when_done:
                self._close_resume_overlay(overlay)
            return "dry_run_eligible"

        if overlay.greeting_button is None or overlay.greeting_button_name != "打招呼":
            self._emit_log("warning", "已跳过当前候选人，继续托管 skip_issue=greet_button_missing")
            summary.skipped += 1
            self._ledger_record_candidate(
                candidate_id,
                status="skipped",
                electronic_opened=True,
                reason=_with_pass_note("greeting_button_unavailable"),
                card=card,
                overlay=overlay,
                score_detail=score_detail,
                duration_seconds=self._monotonic() - opened_at,
                ai_decision=ai_decision,
                ocr_text=source_ocr_text,
                resume_image_path=cached_resume_image_path,
                resume_highlights=resume_highlights,
            )
            summary.candidate_outcomes.append(
                {"candidate_id": candidate_id, "status": "skipped", "reason": "greeting_button_unavailable"}
            )
            self._report_candidate_to_platform(
                card=card,
                overlay=overlay,
                candidate_id=candidate_id,
                card_decision=card_decision,
                final_status="skipped",
                resume_view_seconds=self._monotonic() - opened_at,
                score_detail=score_detail,
                coworker_checked=coworker_checked,
                coworker_result=coworker_res,
                ai_decision=ai_decision,
                ai_reason="greeting_button_unavailable",
                stage_timings=stage_timings,
                ocr_text=source_ocr_text,
                captured_at=ocr_started_dt,
                capture_frame=evidence.capture_frame,
                resume_highlights=resume_highlights,
            )
            if close_when_done:
                self._close_resume_overlay(overlay)
            return "skipped"

        token = None
        try:
            if self.config.quota_store is None:
                dispatch_once = getattr(self.boss, "dispatch_action_once", None)
                non_quota_err: str | None = None
                click_started = self._monotonic()
                try:
                    (dispatch_once or self.boss.dispatch_action)(overlay.greeting_button)
                except be.BossElectronError as exc:
                    if not str(exc).startswith("uia3_action_dispatch_failed"):
                        raise
                    non_quota_err = type(exc).__name__
                click_done = self._monotonic()
                final_status, receipt_reason = self._verify_greeting_receipt(
                    overlay,
                    expected_card=card,
                    dispatch_route="dispatch_action_once",
                    dispatch_error=non_quota_err,
                )
                receipt_done = self._monotonic()
            else:
                store, account, job = self._quota_context()
                read_title = getattr(self.boss, "read_current_recommend_job_title", None)
                title = read_title() if callable(read_title) else ""
                if be.match_recommend_job_title(title, self.boss_job_title) < 3:
                    with self._config_lock:
                        expected_boss_job = str(self.boss_job_title or "").strip()
                        self._recommend_job_synced = False
                        self._pending_job_switch = True
                    if close_when_done:
                        with contextlib.suppress(Exception):
                            self._close_resume_overlay(overlay)
                    self._emit_log(
                        "warning",
                        (
                            f"打招呼前检测到 BOSS 推荐页当前岗位「{title or '未知'}」与目标托管岗位「{expected_boss_job}」不一致，"
                            "已关闭当前旧岗简历并自动触发切岗纠偏重试"
                        ),
                    )
                    recovered, rec_res = self._recover_recommend_job_sync(
                        expected_boss_job,
                        lock_held=True,
                        require_exact_score=3,
                    )
                    if recovered:
                        with self._config_lock:
                            self._recommend_job_synced = True
                            self._pending_job_switch = False
                        self._emit_log(
                            "info",
                            (
                                f"切岗自动纠偏成功（目标岗位「{expected_boss_job}」，"
                                f"当前岗位「{rec_res.get('current_job_title') or expected_boss_job}」），"
                                "已跳过旧岗候选人并重新扫描目标岗位列表"
                            ),
                        )
                        return "job_resynced"
                    if self._skip_unavailable_job(expected_boss_job, rec_res):
                        return "job_resynced"
                    fail_reason = str(rec_res.get("reason") or "recommend_job_mapping_mismatch")
                    self._emit_log(
                        "warning",
                        (
                            f"自动切岗纠偏多轮重试均失败（目标岗位「{expected_boss_job}」，原因={fail_reason}），"
                            "已安全暂停防止串岗打招呼；请确认 BOSS「推荐」页顶部岗位下拉可正常展开后点击「继续托管」"
                        ),
                    )
                    self._freeze_run_with_reason("recommend_job_mapping_mismatch")
                    raise _LoopHalt("recommend_job_mapping_mismatch", state="paused")
                if not fast:
                    dispatch = self._prepare_greeting_dispatch(overlay.greeting_button)
                    if dispatch is None:
                        summary.skipped += 1
                        self._ledger_record_candidate(
                            candidate_id, status="not-sent", electronic_opened=True,
                            reason=_with_pass_note("greeting_dispatch_unavailable"), card=card, overlay=overlay,
                            score_detail=score_detail, duration_seconds=self._monotonic() - opened_at,
                            ai_decision=ai_decision, ocr_text=source_ocr_text,
                            resume_image_path=cached_resume_image_path, resume_highlights=resume_highlights,
                        )
                        if close_when_done:
                            self._close_resume_overlay(overlay)
                        return "not-sent"
                # A reservation performs no UI action. Keep the unconditional
                # live anomaly check immediately after it, before authorization.
                if fast:
                    self._pre_action_gate(allow_recent_scan=True, passive_read=True)
                else:
                    self._pre_action_gate_recent()
                self._quota_context()
                # A forced open resume can later reappear in the regular card list.
                # Use the same account-scoped native fingerprint in both routes.
                receipt_id = candidate_id
                if card is None and overlay.native_account_id and overlay.native_geek_id:
                    raw = f"geek\x1f{overlay.native_account_id}\x1f{overlay.native_geek_id}"
                    receipt_id = "card-" + hashlib.sha256(raw.encode()).hexdigest()[:24]
                token, blocked = store.reserve(account, job, receipt_id, defer_dispatch=True)
                if blocked:
                    if close_when_done:
                        self._close_resume_overlay(overlay)
                    return blocked
                try:
                    self._pre_action_gate()
                    self._guard_region()
                    self._quota_context()
                except Exception:
                    store.resolve(account, token, "not-sent")
                    raise
                revoked_before_authorization = pause_generation != self._pause_generation
                if not revoked_before_authorization:
                    blocked = store.authorize_dispatch(account, token)
                if blocked:
                    if close_when_done:
                        self._close_resume_overlay(overlay)
                    return blocked
                # The reservation may take time. Send only against the same
                # candidate and a freshly resolved control after authorization.
                try:
                    if revoked_before_authorization:
                        raise _LoopHalt("greeting_dispatch_revoked")
                    refreshed = self._recheck_before_greet(overlay, card, source_ocr_text, verified_surface)
                    if refreshed is None:
                        raise _LoopHalt("resume_identity_unconfirmed_before_greet")
                    if fast and refreshed.greeting_button is None and not refreshed.greeted:
                        # No dispatch has been attempted. Give a remounting CTA one chance.
                        self._interruptible_sleep(0.25)
                        refreshed = self._recheck_before_greet(overlay, card, source_ocr_text, verified_surface)
                        if refreshed is None:
                            raise _LoopHalt("resume_identity_unconfirmed_before_greet")
                    if refreshed.greeted or refreshed.greeting_button is None or refreshed.greeting_button_name != "打招呼":
                        raise _LoopHalt("greeting_dispatch_unavailable")
                    overlay = refreshed
                    dispatch_surface = self._greeting_surface()
                    dispatch = self._prepare_greeting_dispatch(refreshed.greeting_button)
                    if dispatch is None:
                        raise _LoopHalt("greeting_dispatch_unavailable")
                    self._quota_context()
                    # A resume can clear the event while the UIA read is in flight.
                    if (
                        self._stop_event.is_set()
                        or self._pause_event.is_set()
                        or self._skip_current.is_set()
                        or pause_generation != self._pause_generation
                    ):
                        raise _LoopHalt("greeting_dispatch_revoked")
                    if self._greeting_surface() != dispatch_surface:
                        raise _LoopHalt("resume_identity_unconfirmed_before_greet")
                except _LoopHalt as halt:
                    store.resolve(account, token, "not-sent")
                    revoked = halt.reason in ("manual_pause", "manual_stop", "greeting_dispatch_revoked")
                    reason = "greeting_dispatch_revoked" if revoked else halt.reason
                    status = "not-sent" if revoked else "skipped"
                    summary.skipped += 1
                    self._ledger_record_candidate(
                        candidate_id, status=status, electronic_opened=True, reason=_with_pass_note(reason),
                        card=card, overlay=overlay, score_detail=score_detail,
                        duration_seconds=self._monotonic() - opened_at,
                        ai_decision=ai_decision, ocr_text=source_ocr_text,
                        resume_image_path=cached_resume_image_path, resume_highlights=resume_highlights,
                    )
                    summary.candidate_outcomes.append(
                        {"candidate_id": candidate_id, "status": status, "reason": reason}
                    )
                    if halt.reason in ("resume_identity_unconfirmed_before_greet", "greeting_dispatch_unavailable"):
                        return self._leave_unverified_resume(overlay)
                    if revoked:
                        return reason
                    raise
                except Exception:
                    store.resolve(account, token, "not-sent")
                    raise
                dispatch_route = str(getattr(dispatch, "dispatch_route", "uia_action") or "uia_action")
                dispatch_error: str | None = None
                click_started = self._monotonic()
                try:
                    dispatch()
                except Exception as exc:
                    # Chromium/Electron UIA DoDefaultAction/Invoke can raise a COMError mid-DOM-mutation
                    # even when the click actually triggered the greeting. NEVER blindly retry clicking
                    # (anti-double-greet red line), and ALWAYS verify the real receipt before moving on.
                    dispatch_error = type(exc).__name__
                    self._emit_log(
                        "warning",
                        f"greeting_dispatch_exception route={dispatch_route} error={dispatch_error}",
                    )
                click_done = self._monotonic()
                try:
                    final_status, receipt_reason = self._verify_greeting_receipt(
                        refreshed,
                        expected_card=card,
                        dispatch_route=dispatch_route,
                        dispatch_error=dispatch_error,
                    )
                except BaseException:
                    # An account-level abort must still propagate, without allowing a second click.
                    store.defer_receipt(account, token)
                    raise
                receipt_done = self._monotonic()
                if final_status in ("sent", "not-sent"):
                    store.resolve(account, token, final_status)
                else:
                    store.defer_receipt(account, token)
        finally:
            self._record_resume_attempt(candidate_id, attempt_id, evidence)
        stage_timings.append(
            self._make_stage_timing(candidate_id, "greet_click_verify", greet_started_mono, greet_started_dt)
        )
        if getattr(self, "_on_log", None):
            self._emit_log("info", (
                f"招呼阶段耗时（补足查看时间 {wait_timing['duration_ms']/1000:.2f}s，"
                f"发送前核验 {click_started-greet_started_mono:.2f}s，点击 {click_done-click_started:.2f}s，"
                f"确认回执 {receipt_done-click_done:.2f}s，记录 {self._monotonic()-receipt_done:.2f}s）"
            ))
        if final_status == "sent":
            summary.sent += 1
            self._record_greet_speed(click_done)
            if counts:
                counts.confirm(operation_session, "greeted", attempt_id)
        else:
            summary.unknown += 1

        self._ledger_record_candidate(
            candidate_id,
            status=final_status,
            electronic_opened=True,
            reason=_with_pass_note(f"{reason}|{receipt_reason}"),
            card=card,
            overlay=overlay,
            score_detail=score_detail,
            duration_seconds=self._monotonic() - opened_at,
            ai_decision=ai_decision,
            ocr_text=source_ocr_text,
            resume_image_path=cached_resume_image_path,
            resume_highlights=resume_highlights,
        )
        summary.candidate_outcomes.append(
            {
                "candidate_id": candidate_id,
                "status": final_status,
                "reason": receipt_reason,
                "score": score_detail.get("score"),
            }
        )
        self._report_candidate_to_platform(
            card=card,
            overlay=overlay,
            candidate_id=candidate_id,
            card_decision=card_decision,
            final_status=final_status,
            resume_view_seconds=self._monotonic() - opened_at,
            score_detail=score_detail,
            coworker_checked=coworker_checked,
            coworker_result=coworker_res,
            ai_decision=ai_decision,
            ai_reason=f"{ai_reason}|{receipt_reason}" if ai_reason else receipt_reason,
            stage_timings=stage_timings,
            ocr_text=source_ocr_text,
            captured_at=ocr_started_dt,
            capture_frame=evidence.capture_frame,
            resume_highlights=resume_highlights,
        )
        if receipt_reason == "greeting_cap_reached":
            self._close_resume_overlay(overlay)
            raise _LoopHalt(receipt_reason, state="completed")
        if token and final_status not in ("sent", "not-sent"):
            self._emit_log("warning", "打招呼回执未确认，已记录并跳过该候选人，不自动重发")
        if close_when_done:
            self._close_resume_overlay(overlay)
        return final_status

    def _process_single_card(
        self,
        card: be.RecommendCard,
        candidate_id: str,
        summary: LoopSummary,
    ) -> str:
        """Process one candidate card end-to-end and return final status."""
        if card.already_viewed:
            return "skipped"
        stage_timings: list[dict[str, Any]] = []
        card_decision = "eligible"

        # 1. Skip already greeted cards immediately (zero clicks)
        list_started_mono = self._monotonic()
        list_started_dt = self._clock()
        if card.greeted:
            stage_timings.append(
                self._make_stage_timing(candidate_id, "list_screen", list_started_mono, list_started_dt)
            )
            self._record_stage_list_judged(candidate_id, summary, emit=False)
            summary.skipped += 1
            summary.already_greeted_skipped += 1
            self._ledger_record_candidate(
                candidate_id, status="skipped", reason="already_greeted", card=card, duration_seconds=0.0
            )
            summary.candidate_outcomes.append(
                {"candidate_id": candidate_id, "status": "skipped", "reason": "already_greeted"}
            )
            self._report_candidate_to_platform(
                card=card,
                candidate_id=candidate_id,
                card_decision="already_greeted",
                final_status="skipped",
                resume_view_seconds=0.0,
                score_detail=None,
                coworker_checked=False,
                ai_decision="",
                ai_reason="already_greeted",
                stage_timings=stage_timings,
            )
            return "skipped"

        # 2. List prefilter & Stage-2 list_filters (age / expected salary / VIP-fallback gender) (zero clicks if rejected)
        card_text = "\n".join(card.texts)
        with self._config_lock:
            current_list_filters = dict(self.job_cfg.get("list_filters") or {})
        card_filter_res = hr_job.evaluate_card_list_filters(
            card.texts,
            current_list_filters,
            enforce_gender=True,
        )
        if not card_filter_res.get("eligible", True):
            reason = str(card_filter_res.get("reason") or "list_filter_age")
            detail_zh = str(card_filter_res.get("detail_zh") or "")
            stage_timings.append(
                self._make_stage_timing(candidate_id, "list_screen", list_started_mono, list_started_dt)
            )
            if detail_zh:
                _, disp_zh = self._current_display_info()
                cand_lbl = _extract_boss_candidate_name(card=card) or _extract_card_primary_name(card) or "候选人"
                self._emit_log("info", f"[{disp_zh}] {cand_lbl}：{detail_zh}")
            self._record_stage_list_judged(candidate_id, summary, emit=False)
            summary.skipped += 1
            summary.list_skipped += 1
            self._ledger_record_candidate(
                candidate_id, status="skipped", filter_detail=detail_zh, reason=reason, card=card, duration_seconds=0.0
            )
            summary.candidate_outcomes.append(
                {"candidate_id": candidate_id, "status": "skipped", "reason": reason, "detail_zh": detail_zh}
            )
            self._report_candidate_to_platform(
                card=card,
                candidate_id=candidate_id,
                card_decision=reason,
                final_status="skipped",
                resume_view_seconds=0.0,
                score_detail=None,
                coworker_checked=False,
                ai_decision="",
                ai_reason=detail_zh or reason,
                stage_timings=stage_timings,
            )
            return "skipped"

        list_res = hr_job.list_assessment(self.rules, {"raw_text": card_text})
        stage_timings.append(
            self._make_stage_timing(candidate_id, "list_screen", list_started_mono, list_started_dt)
        )
        if not list_res.get("eligible"):
            reason = "list_veto" if list_res.get("vetoed") else "list_prefilter_miss"
            self._record_stage_list_judged(candidate_id, summary, emit=False)
            summary.skipped += 1
            summary.list_skipped += 1
            self._ledger_record_candidate(
                candidate_id, status="skipped", reason=reason, card=card, duration_seconds=0.0
            )
            summary.candidate_outcomes.append(
                {"candidate_id": candidate_id, "status": "skipped", "reason": reason}
            )
            self._report_candidate_to_platform(
                card=card,
                candidate_id=candidate_id,
                card_decision=reason,
                final_status="skipped",
                resume_view_seconds=0.0,
                score_detail=None,
                coworker_checked=False,
                ai_decision="",
                ai_reason=reason,
                stage_timings=stage_timings,
            )
            return "skipped"

        # List prefilter passed: record `列表判断 +1` immediately and push real-time progress
        self._record_stage_list_judged(candidate_id, summary, emit=True)

        # 3. Open electronic resume overlay (zero-focus LegacyIAccessible/Invoke)
        opened_at = self._monotonic()
        open_started_dt = self._clock()
        close_rechecked = False
        for retry in (False, True):
            attempt_id = uuid.uuid4().hex
            try:
                overlay = self._open_resume_overlay(card, retry=retry)
            except _LoopHalt:
                self._record_resume_attempt(
                    candidate_id, attempt_id, resume_acquisition.Evidence("unknown", "open", "resume_open_interrupted"),
                )
                raise
            if overlay is not None:
                break
            fail_reason = self._last_open_failure_reason or "resume_overlay_not_opened"
            if not retry and fail_reason in ("resume_card_reacquire_unverified", "resume_open_target_unavailable"):
                self._record_resume_attempt(
                    candidate_id, attempt_id, resume_acquisition.Evidence("failed", "open", fail_reason),
                )
                if not card.native_identity_conflict and not (card.native_account_id and
                        card.native_account_id != self._read_display_name_account()):
                    self._fresh_batch_cards_mono = -999.0
                    self._interruptible_sleep(.18)
                    continue
                break
            # Two adjacent jobs can surface the same person without a list ID.
            # Never authorize a new greeting from a rejected/stale dialog.
            if (fail_reason == "overlay_stuck_same_candidate" and not card.native_geek_id
                    and card.native_account_id and self._opened_resumes):
                current = self._read_if_present()
                previous = self._last_processed_overlay
                if (current and previous and current.native_geek_id
                        and current.native_geek_id == previous.native_geek_id
                        and current.native_account_id == previous.native_account_id == card.native_account_id
                        and _card_matches_resume(card, current)
                        and _confirmed_resume_identity(previous, current)):
                    tag = self._opened_resumes.get(_opened_resume_key(current))
                    if tag and self._close_resume_overlay(current):
                        self._emit_log("info", f"resume_visit event=skip_capture ref={tag} match=native")
                        self._rollback_aborted_preopen_judge(candidate_id, summary)
                        return "skipped"
            if not close_rechecked and fail_reason in ("previous_resume_overlay_not_closed", "overlay_stuck_same_candidate"):
                # A late modal may first appear on the opening retry. Keep one
                # separate close review; it can never grant a third opening.
                close_rechecked = True
                try:
                    recovered = self._recover_stuck_before_retry(card)
                except _LoopHalt:
                    raise
                except Exception as exc:
                    self._emit_log("warning", f"简历关闭复查失败 error={type(exc).__name__}")
                    recovered = False
                if recovered:
                    if retry:
                        self._emit_log("info", "已确认上一张简历关闭，本次开卡已重试，跳过当前卡片")
                        fail_reason = "resume_open_retry_exhausted"
                        break
                    self._emit_log("info", "已确认上一张简历关闭，重新定位当前卡片，仅重试一次")
                    continue
            if fail_reason in ("previous_resume_overlay_not_closed", "overlay_stuck_same_candidate"):
                self._rollback_aborted_preopen_judge(candidate_id, summary)
                self._begin_resume_recovery(card, summary)
            if fail_reason == "already_greeted":
                break
            if fail_reason == "already_viewed":
                self._rollback_aborted_preopen_judge(candidate_id, summary)
                return "skipped"
            if fail_reason == "resume_overlay_identity_unverified":
                return self._review_unconfirmed_resume(
                    candidate_id, card, summary, opened_at, attempt_id, "resume_identity_unconfirmed",
                )
            if retry and fail_reason in (
                "resume_card_reacquire_unverified", "resume_open_target_unavailable",
            ):
                break
            self._record_resume_attempt(
                candidate_id, attempt_id, resume_acquisition.Evidence("failed", "open", fail_reason),
            )
            if (fail_reason not in ("resume_open_dispatch_failed", "resume_overlay_open_timeout")
                    or getattr(self, "_background_open_queued", False)):
                break
        stage_timings.append(
            self._make_stage_timing(candidate_id, "open_resume", opened_at, open_started_dt)
        )
        if overlay is None:
            if fail_reason == "already_greeted":
                summary.already_greeted_skipped += 1
                card_decision = fail_reason
            else:
                self._emit_log("warning", f"已跳过当前候选人，继续托管 skip_issue=resume_open_failed reason={fail_reason}")
            summary.skipped += 1
            self._ledger_record_candidate(
                candidate_id,
                status="skipped",
                reason=fail_reason,
                card=card,
                duration_seconds=self._monotonic() - opened_at,
            )
            summary.candidate_outcomes.append(
                {"candidate_id": candidate_id, "status": "skipped", "reason": fail_reason}
            )
            self._report_candidate_to_platform(
                card=card,
                candidate_id=candidate_id,
                card_decision=card_decision,
                final_status="skipped",
                resume_view_seconds=self._monotonic() - opened_at,
                score_detail=None,
                coworker_checked=False,
                ai_decision="",
                ai_reason=fail_reason,
                stage_timings=stage_timings,
            )
            return "skipped"

        return self._evaluate_open_overlay(
            overlay,
            card=card,
            candidate_id=candidate_id,
            summary=summary,
            opened_at=opened_at,
            stage_timings=stage_timings,
            card_text=card_text,
            close_when_done=True,
            attempt_id=attempt_id,
        )

    def _infer_active_module(self, state_info: dict[str, Any]) -> str:
        layers = getattr(self.boss, "bound_layers", None)
        explicit = str(state_info.get("active_module") or "").strip()
        if explicit and explicit != "unknown":
            return explicit
        if layers is not None and getattr(layers, "active_module", None) and layers.active_module != "unknown":
            return str(layers.active_module)
        for doc in state_info.get("documents") or []:
            url = str(doc.get("url") or "") if isinstance(doc, dict) else str(getattr(doc, "url", "") or "")
            if "/recommend" in url:
                return "recommend"
            if "/job/list" in url:
                return "jobs"
            if "/data-recruit" in url:
                return "data"
            if "/client/index" in url or "/chat/index" in url:
                return "chat"
        return "unknown"

    @staticmethod
    def _panel_list_filters(job_cfg):
        # Region has its own live guard. Expected pay is checked on each card.
        filters = hr_job.normalize_list_filters(job_cfg.get("list_filters"))
        for field in ("region", "expected_salary_min", "expected_salary_max"):
            filters.pop(field, None)
        return filters

    def _halt_bad_return(self, reason):
        if getattr(self, "_resume_recovery", None):
            raise be.BossElectronError(reason)
        self._recommend_job_synced = False
        self._emit_log("warning", f"推荐页岗位未确认，已暂停托管。{reason}")
        self._freeze_run_with_reason("recommend_job_mapping_mismatch")
        raise _LoopHalt("recommend_job_mapping_mismatch", state="paused")

    def _verify_return_title(self, target, selected, *, recovering=False, switch=None):
        """Require two consecutive strong title matches. Never click while the header remounts."""
        read = getattr(self.boss, "read_current_recommend_job_title", None)
        if not callable(read):
            # Adapters without an independent live reader can still reject an explicit mismatch.
            if selected and be.match_recommend_job_title(selected, target) < 3:
                if recovering:
                    return None
                self._halt_bad_return("所选岗位与目标岗位不符")
            return selected or ""
        matched = be.match_recommend_job_title(selected, target) >= 3
        for attempt, delay in enumerate((0, .15, .25, .35, .4)):
            if delay:
                self._interruptible_sleep(delay)
            try:
                title = str(read() or "").strip()
            except be.BossElectronError:
                title = ""
            strong = be.match_recommend_job_title(title, target) >= 3
            if matched and strong:
                if attempt:
                    self._emit_log("info", f"推荐页岗位标题已稳定 retries={attempt}")
                return title
            matched = strong
        info = switch or {}
        self._emit_log("warning", f"recommend_title_unconfirmed target={target!r} current={title!r} "
                       f"score={be.match_recommend_job_title(title, target)} "
                       f"popup_scroll={info.get('popup_scroll', '-')} pages={info.get('popup_pages', 0)}")
        if recovering:
            return None
        self._halt_bad_return("连续读取未能确认完整岗位标题，请检查当前推荐岗位")

    def _ensure_recommend_ready(
        self,
        state_info: dict[str, Any],
        *,
        force_job_sync: bool = False,
    ) -> dict[str, Any]:
        """Ensure BOSS is on「推荐」page and switched to the mapped BOSS job before scanning cards."""
        # Reply rounds use this same lock through their final identity check and send.
        with self._ui_lock:
            self._pre_action_gate()
            layers = getattr(self.boss, "bound_layers", None)
            active_module = self._infer_active_module(state_info)
            has_rec_frame = bool(layers is not None and layers.recommend_frame is not None)
            needs_nav = (active_module != "recommend") or (layers is not None and not has_rec_frame)
            clock = getattr(self, "_monotonic", time.monotonic)
            observed_return = False
            if needs_nav:
                # The reply handler may just have returned successfully. UIA sometimes reports
                # the old chat document for one frame. Re-observe before any second navigation.
                self._recommend_job_synced = False
                self._fresh_batch_cards_mono = -999.0
                if (not force_job_sync and clock() - getattr(self, "_last_recommend_return", -float("inf")) < 5
                        and callable(getattr(self.boss, "detect_state", None))):
                    for delay in (.15, .3):
                        self._interruptible_sleep(delay)
                        state_info = self.boss.detect_state(ax_timeout_s=.25)
                        if state_info.get("state") != "workbench_ready":
                            self._halt_bad_return("返回时工作台状态已变更")
                        layers = getattr(self.boss, "bound_layers", None)
                        active_module = self._infer_active_module(state_info)
                        has_rec_frame = bool(layers is not None and layers.recommend_frame is not None)
                        if active_module == "recommend" and (layers is None or has_rec_frame):
                            needs_nav = False
                            observed_return = True
                            self._emit_log("info", "已确认推荐页恢复，无需再次切页")
                            break
                    self._pre_action_gate()

            nav_result: dict[str, Any] = {
                "ok": True,
                "navigated": False,
                "active_module": active_module,
            }
            if needs_nav and callable(getattr(self.boss, "ensure_recommend_page", None)):
                self._emit_log(
                    "info",
                    f"navigating_to_recommend_page from_module={active_module} has_recommend_frame={has_rec_frame}",
                )
                nav_result = self.boss.ensure_recommend_page(
                    timeout_s=float(self.config.recommend_ready_timeout_s),
                    poll_interval_s=max(0.1, min(0.4, float(self.config.poll_interval_s))),
                    wait_for_cards=True,
                    cards_wait_timeout_s=min(4.5, float(self.config.recommend_ready_timeout_s)),
                )
                self._emit_log(
                    "info" if nav_result.get("ok") else "warning",
                    (
                        f"recommend_page_ready ok={nav_result.get('ok')} navigated={nav_result.get('navigated')} "
                        f"module={nav_result.get('active_module')} header_found={nav_result.get('header_found')} "
                        f"cards={nav_result.get('cards_count')} elapsed={nav_result.get('elapsed_s')}s "
                        f"reason={nav_result.get('reason')}"
                    ),
                )

                if not nav_result.get("ok"):
                    self._halt_bad_return("未能确认已回到推荐页")
                self._last_recommend_return = clock()

            with self._config_lock:
                target_boss_job = self.boss_job_title
            if (
                target_boss_job
                and (force_job_sync or not self._recommend_job_synced)
                and callable(getattr(self.boss, "select_recommend_job", None))
            ):
                self._recommend_job_synced = False
                if observed_return and callable(getattr(self.boss, "read_current_recommend_job_title", None)):
                    # Avoid opening the dropdown or re-reading every card on a recovered frame.
                    sw_res = {"ok": True, "switched": False, "already_selected": True,
                              "reason": "return_rechecked"}
                else:
                    sw_res = self.boss.select_recommend_job(
                        target_boss_job,
                        wait_cards_timeout_s=min(6.0, float(self.config.recommend_ready_timeout_s)),
                        poll_interval_s=max(0.1, min(0.4, float(self.config.poll_interval_s))),
                    )
                if sw_res.get("ok"):
                    title = self._verify_return_title(target_boss_job, sw_res.get("current_job_title"), switch=sw_res)
                    if title:
                        sw_res = {**sw_res, "current_job_title": title}
                    with self._config_lock:
                        if self.boss_job_title != target_boss_job:
                            self._halt_bad_return("核验期间托管岗位已变化")
                        self._recommend_job_synced = True
                    on_selected = getattr(self.config, "on_job_selected", None)
                    if title and on_selected and not self.config.dry_run:
                        try:
                            on_selected(target_boss_job, bool(sw_res.get("switched")))
                        except Exception:
                            self._emit_log("warning", "切岗提醒未确认，托管继续运行")
                    if nav_result.get("navigated"):
                        self._last_recommend_return = clock()
                opt_labels_suffix = (
                    f" popup_scroll={sw_res.get('popup_scroll') or '-'} popup_close={sw_res.get('popup_close') or '-'} "
                    f"pages={sw_res.get('popup_pages', 0)} complete={int(bool(sw_res.get('popup_complete')))} "
                    f"escape={sw_res.get('popup_escape') or '-'} option_labels={sw_res.get('option_labels')!r}"
                    if (not sw_res.get("ok") and sw_res.get("option_labels"))
                    else ""
                )
                self._emit_log(
                    "info" if sw_res.get("ok") else "warning",
                    (
                        f"recommend_job_sync ok={sw_res.get('ok')} switched={sw_res.get('switched')} "
                        f"already={sw_res.get('already_selected')} target={target_boss_job!r} "
                        f"current={sw_res.get('current_job_title')!r} cards={sw_res.get('cards_count')} "
                        f"options={sw_res.get('options_count', 0)} open_route={sw_res.get('open_route') or '-'} "
                        f"search={sw_res.get('popup_search', '-')} search_ms={sw_res.get('popup_search_ms', 0)} "
                        f"option_route={sw_res.get('option_route') or '-'} elapsed={sw_res.get('elapsed_s', 0)}s "
                        f"reason={sw_res.get('reason')}{opt_labels_suffix}"
                    ),
                )
                nav_result["job_switch"] = sw_res

            # Navigation is not a configuration change. _guard_region always re-reads
            # the live job and region label before scanning or sending.
            # Stage 1: Sync wordbook list_filters onto BOSS Recommend top-right「筛选」panel
            sw_info = nav_result.get("job_switch") if isinstance(nav_result.get("job_switch"), dict) else {}
            job_ok = bool(sw_info.get("ok")) if sw_info else (not target_boss_job or self._recommend_job_synced)
            if job_ok and callable(getattr(self.boss, "apply_recommend_filters", None)):
                with self._config_lock:
                    desired_filters = self._panel_list_filters(self.job_cfg)
                job_switched = bool(sw_info.get("switched"))
                needs_filter_sync = (
                    needs_nav
                    or force_job_sync
                    or job_switched
                    or getattr(self, "_filter_job", None) != target_boss_job
                    or not self._recommend_filters_synced
                    or self._applied_list_filters != desired_filters
                )
                if needs_filter_sync:
                    # Same job after a chat round: never override a user's changed filters.
                    if (getattr(self, "_filter_job", None) == target_boss_job
                            and self._applied_list_filters == desired_filters):
                        self._recommend_filters_synced = True
                        nav_result["filter_sync"] = {"ok": True, "applied": False,
                                                     "reason": "preserve_user_filters"}
                        return nav_result
                    # A partial sync (e.g. an unsupported age control) is not a
                    # success. Keep the independent card filters active, but do not
                    # open the same panel after every message or batch refresh.
                    if getattr(self, "_failed_filter_sync", None) == (target_boss_job, desired_filters):
                        nav_result["filter_sync"] = {"ok": False, "applied": False,
                                                     "reason": "preserve_card_fallback"}
                        return nav_result
                    self._failed_filter_sync = None
                    force_clear = bool(
                        job_switched
                        or (self._applied_list_filters is not None and self._applied_list_filters != desired_filters)
                    )
                    apply_filters = self.boss.apply_recommend_filters
                    timings: dict[str, int] = {}
                    # Preserve the existing call contract for other backends.
                    extra = {}
                    if getattr(apply_filters, "__func__", None) is be.BossElectronAdapter.apply_recommend_filters:
                        extra = {"include_cards_count": False, "timings": timings}
                    started = time.perf_counter()
                    try:
                        flt_res = dict(
                            apply_filters(
                                desired_filters,
                                force_clear=force_clear,
                                timeout_s=min(6.0, float(self.config.recommend_ready_timeout_s)),
                                poll_interval_s=max(0.08, min(0.3, float(self.config.poll_interval_s))),
                                **extra,
                            )
                            or {}
                        )
                    except Exception as exc:
                        flt_res = {"ok": False, "reason": f"apply_filters_exception:{type(exc).__name__}", "vip_degraded": []}
                    elapsed_ms = round((time.perf_counter() - started) * 1000)
                    self._emit_log(
                        "info", f"recommend_filter_timing ok={int(bool(flt_res.get('ok')))} total_ms={elapsed_ms} "
                        + " ".join(f"{key}={value}" for key, value in timings.items()),
                    )
                    nav_result["filter_sync"] = flt_res
                    _, disp_zh = self._current_display_info()
                    if flt_res.get("ok"):
                        self._recommend_filters_synced = True
                        self._filter_job = target_boss_job
                        self._applied_list_filters = dict(desired_filters)
                        self._vip_degraded_filter_fields = {str(x) for x in (flt_res.get("vip_degraded") or ()) if x}
                        if self._vip_degraded_filter_fields:
                            zh_map = {"gender": "性别", "activity": "活跃度"}
                            deg_zh = "、".join(zh_map.get(k, k) for k in sorted(self._vip_degraded_filter_fields))
                            self._emit_log(
                                "warning",
                                f"[{disp_zh}] 推荐筛选面板「{deg_zh}」触发非 VIP 限制，已安全关闭提示窗并降级至列表卡片兜底筛选",
                            )
                        elif flt_res.get("reason") == "previous_filters_applied":
                            self._emit_log("info", f"[{disp_zh}] 已沿用 BOSS 上次筛选条件")
                        elif flt_res.get("applied"):
                            self._emit_log(
                                "info",
                                f"[{disp_zh}] 已同步推荐页「筛选」面板条件：{flt_res.get('selected') or '清除重置为不限'}",
                            )
                    else:
                        # A failed attempt can leave the previous panel partially changed.
                        # Retry when the job or panel requirements change, or on resume.
                        self._failed_filter_sync = (target_boss_job, desired_filters)
                        self._filter_job = None
                        self._applied_list_filters = None
                        self._recommend_filters_synced = False
                        self._emit_log(
                            "warning",
                            f"[{disp_zh}] 推荐页「筛选」面板同步未完成（{flt_res.get('reason')}），本岗继续逐卡核对年龄、期望薪资和性别。暂停后恢复可重试筛选",
                        )
            return nav_result

    def _recover_recommend_job_sync(
        self,
        target_boss_job: str,
        *,
        initial_result: dict[str, Any] | None = None,
        max_outer_rounds: int = 2,
        lock_held: bool = False,
        require_exact_score: int = 1,
    ) -> tuple[bool, dict[str, Any]]:
        """Run progressive outer recovery rounds to sync BOSS Recommend job before ever scanning/greeting."""
        target = " ".join(str(target_boss_job or "").split()).strip()
        if not target:
            return True, {"ok": True, "already_selected": True, "reason": "no_target_job_specified"}
        select_fn = getattr(self.boss, "select_recommend_job", None)
        if not callable(select_fn):
            return False, dict(initial_result or {"ok": False, "reason": "select_recommend_job_unavailable"})

        last_res: dict[str, Any] = dict(initial_result or {"ok": False, "reason": "recommend_job_sync_failed"})
        rounds = max(1, int(max_outer_rounds))
        missing_options = []

        for round_idx in range(1, rounds + 1):
            self._pre_action_gate()
            if round_idx > 1 or initial_result is not None:
                backoff_s = min(1.0, max(0.05, float(self.config.poll_interval_s) * 2.0 * round_idx))
                self._interruptible_sleep(backoff_s)

            def _do_round() -> tuple[bool, dict[str, Any]]:
                self._pre_action_gate()
                state_now = self.boss.detect_state(ax_timeout_s=0.4)
                if isinstance(state_now, dict) and str(state_now.get("state") or "workbench_ready") != "workbench_ready":
                    return False, {
                        "ok": False,
                        "reason": f"boss_not_ready:{state_now.get('state')}",
                        "current_job_title": "",
                    }
                ensure_fn = getattr(self.boss, "ensure_recommend_page", None)
                # Do not re-click the left navigation when the failed switch is already on a
                # live Recommend frame.  Re-navigation causes the dock/window synchronizer to
                # observe a transient non-maximized frame and can restore a fullscreen BOSS
                # window while the dropdown is open.
                live_layers = getattr(self.boss, "bound_layers", None)
                live_rec = getattr(live_layers, "recommend_frame", None) if live_layers is not None else None
                state_module = str(state_now.get("active_module") or "")
                need_recommend_refresh = state_module != "recommend" or live_rec is None
                if callable(ensure_fn) and need_recommend_refresh:
                    try:
                        ensure_fn(
                            timeout_s=min(6.0, float(self.config.recommend_ready_timeout_s)),
                            poll_interval_s=max(0.1, min(0.4, float(self.config.poll_interval_s))),
                            wait_for_cards=False,
                            force_refresh=True,
                        )
                    except TypeError:
                        with contextlib.suppress(Exception):
                            ensure_fn(
                                timeout_s=min(6.0, float(self.config.recommend_ready_timeout_s)),
                                poll_interval_s=max(0.1, min(0.4, float(self.config.poll_interval_s))),
                                wait_for_cards=False,
                            )
                    except Exception:
                        pass
                sw_res = select_fn(
                    target,
                    wait_cards_timeout_s=min(6.0, float(self.config.recommend_ready_timeout_s)),
                    poll_interval_s=max(0.1, min(0.4, float(self.config.poll_interval_s))),
                )
                if not isinstance(sw_res, dict):
                    sw_res = {"ok": False, "reason": "invalid_select_recommend_job_response"}
                opt_labels_suffix = (
                    f" popup_scroll={sw_res.get('popup_scroll') or '-'} popup_close={sw_res.get('popup_close') or '-'} "
                    f"pages={sw_res.get('popup_pages', 0)} complete={int(bool(sw_res.get('popup_complete')))} "
                    f"escape={sw_res.get('popup_escape') or '-'} option_labels={sw_res.get('option_labels')!r}"
                    if (not sw_res.get("ok") and sw_res.get("option_labels"))
                    else ""
                )
                self._emit_log(
                    "info" if sw_res.get("ok") else "warning",
                    (
                        f"recommend_job_sync_recovery round={round_idx}/{rounds} ok={sw_res.get('ok')} "
                        f"switched={sw_res.get('switched')} already={sw_res.get('already_selected')} "
                        f"target={target!r} current={sw_res.get('current_job_title')!r} "
                        f"cards={sw_res.get('cards_count')} options={sw_res.get('options_count', 0)} "
                        f"open_route={sw_res.get('open_route') or '-'} option_route={sw_res.get('option_route') or '-'} "
                        f"elapsed={sw_res.get('elapsed_s', 0)}s reason={sw_res.get('reason')}{opt_labels_suffix}"
                    ),
                )
                if not sw_res.get("ok"):
                    return False, sw_res
                live_title = self._verify_return_title(target, sw_res.get("current_job_title"), recovering=True, switch=sw_res)
                if live_title is None:
                    return False, {**sw_res, "ok": False, "reason": "recommend_job_verify_mismatch"}
                if live_title:
                    score = be.match_recommend_job_title(live_title, target)
                    if score < max(1, int(require_exact_score)):
                        return False, {
                            **sw_res,
                            "ok": False,
                            "current_job_title": live_title,
                            "reason": f"recommend_job_verify_mismatch:current={live_title}",
                        }
                    sw_res = {**sw_res, "current_job_title": live_title}
                return True, sw_res

            if lock_held:
                ok, res = _do_round()
            else:
                with self._ui_lock:
                    ok, res = _do_round()
            last_res = res
            labels = tuple(sorted(str(label).strip() for label in res.get("option_labels") or ()
                                  if str(label or "").strip()))
            if (res.get("reason") == "target_job_not_in_dropdown" and labels
                    and res.get("popup_complete") is True
                    and len(labels) == res.get("options_count")
                    and not any(be.match_recommend_job_title(label, target) for label in labels)):
                missing_options.append(labels)
            else:
                missing_options.clear()
            if ok:
                self._recommend_job_synced = True
                return True, res
            if str(res.get("reason") or "").startswith("boss_not_ready:"):
                break

        self._recommend_job_synced = False
        if len(missing_options) >= 2 and missing_options[-1] == missing_options[-2]:
            last_res = {**last_res, "confirmed_absent": True}
        return False, last_res

    def _observe_list_cost(self, account, mounted, elapsed_ms):
        """Observe only actual card reads, never infer a large list from OCR or elapsed run time."""
        # Two slow reads on a medium list, or one large live list. Only schedule
        # here: there may still be an active resume/receipt during relocation.
        if (mounted < 25 or (mounted < 30 and elapsed_ms < 1200)
                or not getattr(self, "boss_job_title", "")):
            self._slow_list = None
            return
        now = self._monotonic()
        window = getattr(self.boss, "bound_window", None)
        scope = (self.boss_job_title, account, getattr(window, "hwnd", None), getattr(window, "pid", None))
        previous = getattr(self, "_slow_list", None)
        consecutive = (previous and previous[0] == scope and now - previous[1] <= 120)
        count = (previous[2] + 1 if consecutive else 1) if elapsed_ms >= 1200 else 0
        self._slow_list = (scope, now, count, mounted, elapsed_ms)

    @staticmethod
    def _scroll_signature(cards):
        # No handles or names across observations. Track viewport movement separately
        # from new rows, including identities replaced in place by a virtualized list.
        keys = tuple(_card_visit_key(c) for c in cards)
        viewport = tuple((index, (card.bounds or {}).get("y")) for index, card in enumerate(cards)
                         if not card.is_offscreen)
        return keys, viewport

    def _refresh_slow_list(self, pending):
        sample = getattr(self, "_slow_list", None)
        if not sample or (sample[3] < 30 and sample[2] < 2):
            return False
        now = self._monotonic()
        if now - sample[1] > 120 or now - getattr(self, "_last_list_refresh", -float("inf")) < 120:
            return False
        if pending and self.config.quota_store is None:
            self._emit_log("info", "recommend_tail_refresh blocked=receipt_unverified")
            return False
        if not self._recommend_job_synced:
            self._emit_log("info", "recommend_tail_refresh blocked=job_not_synced")
            return False
        self._slow_list = None
        return self._refresh_exhausted_recommendations(slow=sample)

    def _refresh_exhausted_recommendations(self, *, slow=None) -> bool:
        def blocked(reason):
            self._emit_log("info", f"recommend_tail_refresh blocked={reason}")
            return False

        refresh = getattr(self.boss, "refresh_recommend_tab", None)
        if not callable(refresh):
            return blocked("unsupported")
        with self._ui_lock:
            self._pre_action_gate()
            with self._config_lock:
                target = self.boss_job_title
                if self._pending_job_switch:
                    return blocked("job_switch")
            if self._checking_receipt:
                return blocked("checking_receipt")
            if getattr(self, "_pending_close", None) is not None:
                return blocked("pending_close")
            if self.config.quota_store is not None:
                store, account, job = self._quota_context()
                if isinstance(store, GreetingQuotas):
                    reason = store.refresh_blocker(account, getattr(self, "_prior_pending", ()))
                    if reason:
                        return blocked(reason)
                elif store.pending_candidates(account, job)[0]:
                    return blocked("receipt_unverified")
            if slow is None and self.config.quota_store is not None and self._has_resume_probe():
                if getattr(getattr(self.boss, "bound_layers", None), "resume_frame", None) is not None:
                    return blocked("resume_frame")
                try:
                    if self._probe_for_close() is not None:
                        return blocked("resume_open")
                except be.BossElectronError:
                    return blocked("probe_unavailable")
            if slow is not None:
                window = getattr(self.boss, "bound_window", None)
                layers = getattr(self.boss, "bound_layers", None)
                if (not window or not layers or layers.active_module != "recommend"
                        or layers.resume_frame is not None or not self._has_resume_probe()
                        or (target, self._read_display_name_account(), window.hwnd, window.pid) != slow[0]):
                    return blocked("scope_or_resume")
                try:
                    if self._probe_for_close() is not None:
                        return blocked("resume_open")
                except be.BossElectronError:
                    return blocked("probe_unavailable")
                self._last_list_refresh = self._monotonic()
            self._guard_region()
            try:
                if not refresh(target):
                    self._emit_log("info", "recommend_tail_refresh skipped=tab_or_job_unavailable")
                    return False
            except be.BossElectronError as exc:
                self._emit_log("warning", f"recommend_tail_refresh failed={type(exc).__name__}")
                # Never keep stale cards or repeat a click whose delivery is unknown.
                if not str(exc).startswith("uia3_action_dispatch_failed"):
                    return False
                self._recommend_job_synced = False
                self._fresh_batch_cards_mono = -999.0
                return True
            # Only UI handles are stale. The next batch still verifies the live job
            # and region label before reading cards. Do not reapply on every refresh.
            self._recommend_job_synced = False
            self._fresh_batch_cards_mono = -999.0
            self._last_list_refresh = self._monotonic()
            self._slow_list = None
        if slow is not None:
            reason = "推荐列表达到换批数量" if slow[3] >= 30 else "推荐列表连续慢读"
            self._emit_log("info", f"{reason}，已点击顶部「推荐」重新加载 mounted={slow[3]} elapsed_ms={slow[4]}")
        else:
            self._emit_log("info", "本批推荐已处理，已刷新列表并重新核对岗位和筛选条件")
        self._interruptible_sleep(1.2)
        return True

    def _emit_no_cards_diagnostic(self, state_info: dict[str, Any]) -> None:
        """Emit rich read-only diagnostics whenever recommend cards are genuinely empty."""
        diag_fn = getattr(self.boss, "diagnose_recommend_page", None)
        if callable(diag_fn):
            try:
                diag = diag_fn()
                self._emit_log(
                    "warning",
                    (
                        f"no_recommend_cards_diagnostic active_module={diag.get('active_module')} "
                        f"selected_job={diag.get('current_job_title')!r} target_boss_job={self.boss_job_title!r} "
                        f"docs={diag.get('document_count')} recommend_frame={diag.get('recommend_frame_found')} "
                        f"header_found={diag.get('header_found')} recommend_list={diag.get('recommend_list_found')} "
                        f"list_rows={diag.get('list_row_count')} buttons={diag.get('button_count')} "
                        f"greeting_buttons={diag.get('greeting_button_count')} empty_hint={diag.get('empty_hint')!r} "
                        f"doc_urls={diag.get('doc_urls')}"
                    ),
                )
                return
            except Exception:
                pass
        self._emit_log(
            "warning",
            (
                f"no_recommend_cards_diagnostic active_module={state_info.get('active_module')} "
                f"target_boss_job={self.boss_job_title!r} docs={len(state_info.get('documents') or [])}"
            ),
        )

    # ------------------------------------------------------------------ Combined Auto-Reply & Force-Current Entry

    before_greeting: Callable[..., str] | None = None
    interval_followup: Callable[..., str | None] | None = None

    def _run_before_greeting(self, summary):
        callback = self.before_greeting
        if not callback:
            return
        self._pre_action_gate()
        self.before_greeting = None  # Once per new hosting run, including across job switches and resume.
        self._emit_progress(summary, stage="before_greeting", detail="招呼前跟进回复")
        outcome = callback(self._combined_cancel_reason)
        self._pre_action_gate()
        if outcome == "stopped":
            raise _LoopHalt("manual_stop", state="stopped")
        if outcome != "completed":
            self._emit_log("warning", "招呼前跟进中断，已暂停托管，请核对后继续")
            raise _LoopHalt("before_greeting_interrupted")
        self._recommend_job_synced = False
        self._fresh_batch_cards_mono = 0.
        self._ensure_recommend_ready(self.boss.detect_state(ax_timeout_s=0.4), force_job_sync=True)

    def _combined_cancel_reason(self) -> str | None:
        if self._stop_event.is_set():
            return "greeting_loop_stopped"
        if self._pause_event.is_set():
            return "greeting_loop_paused"
        db_state = self._ledger_control_state()
        if db_state in ("stopped", "paused", "login_required"):
            return f"greeting_ledger_{db_state}"
        return None

    def _reply_badge_scope(self):
        """Local account and reply settings only. Never navigate or fetch a catalog here."""
        client = getattr(self, "_platform_client", None)
        session = getattr(client, "reply_session_stamp", None)
        mappings = getattr(client, "daily_mappings_list", None)
        try:
            enabled = frozenset(
                (m.get("boss_account_label"), m.get("boss_published_title"), m.get("company_id"), m.get("job_id"))
                for m in (mappings() if callable(mappings) else ())
                if m.get("auto_reply", m.get("reply_enabled", True))
            )
            publications = getattr(self, "_reply_publications_scope", None)
            return (self._read_display_name_account(), session() if callable(session) else None, enabled,
                    publications() if callable(publications) else None)
        except Exception:
            return None

    def _pending_reply_badge(self, trigger: str, *, force_scan: bool = False) -> int | None:
        """None means stay on the current page. An explicit retry can run with a zero badge."""
        if (not self.config.auto_reply_enabled or not getattr(self.config, "reply_jobs_enabled", True)
                or self._auto_reply_handler is None or self.config.dry_run):
            self._retained_job_badge = 0
            return None
        try:
            unread = max(0, int(self.boss.read_unread_chat_badge() or 0))
        except Exception:
            unread = None  # A failed observation is not an observed zero.
        due_check = getattr(self, "_auto_reply_due", None)
        if force_scan or (due_check and due_check()):
            return unread or 0
        if unread is None:
            return None
        if not unread:
            self._retained_job_badge = self._unmapped_badge = 0
            self._auto_reply_no_progress_badge = 0
            self._partial_reply_scan = None
            return None
        partial = getattr(self, "_partial_reply_scan", None)
        if partial and (partial[0] != unread or partial[1] != self._reply_badge_scope()):
            self._partial_reply_scan = None
            self._auto_reply_no_progress_badge = 0
            self._auto_reply_no_progress_until = 0.0
            return unread
        retained = getattr(self, "_retained_job_badge", 0)
        if retained:
            if self._retained_job_scope != self._reply_badge_scope():
                return unread
            if unread <= retained:
                # Manual reads lower the baseline. A later increase must wake us
                # even if the total is still below the original count.
                self._retained_job_badge = unread
                self._auto_reply_no_progress_badge = 0
                return None

        now = self._monotonic()
        if unread == getattr(self, "_unmapped_badge", 0) and now < getattr(self, "_unmapped_until", 0.0):
            return None
        if unread <= getattr(self, "_auto_reply_no_progress_badge", 0):
            self._auto_reply_no_progress_badge = unread
            if now < getattr(self, "_auto_reply_no_progress_until", 0.0):
                return None
            if (trigger == "batch_boundary" and getattr(self, "_last_interleave_no_progress", False)
                    and now - getattr(self, "_last_auto_reply_interleave_at", -999.0) < 20.0):
                return None
        return unread

    def _maybe_interleave_auto_reply(
        self,
        summary: LoopSummary,
        *,
        trigger: str,
        force_scan: bool = False,
    ) -> bool:
        """Interleave unread message auto-reply at safe candidate boundaries, then restore Recommend page.

        Returns ``True`` whenever BOSS navigated away from the Recommend page (so callers MUST discard
        any cached Recommend UIA card elements and re-fetch fresh cards on the next iteration).
        """
        if (not self.config.auto_reply_enabled or not getattr(self.config, "reply_jobs_enabled", True)
                or self._auto_reply_handler is None or self.config.dry_run):
            self._retained_job_badge = 0
            return False
        with self._ui_lock:
            self._pre_action_gate_recent()
            unread = self._pending_reply_badge(trigger, force_scan=force_scan)
            if unread is None:
                return False
            visible = self.boss.probe_resume_dialog() if self._has_resume_probe() else self.boss.extract_resume_overlay()
            if visible is not None:
                return False
            scope_before = self._reply_badge_scope()
            trig_label = f"{trigger}:unread_badge={unread}"
            if self._reply_accepts_cancel:
                reply_res = self._auto_reply_handler(
                    trig_label,
                    cancel_check_fn=self._combined_cancel_reason,
                )
            else:
                reply_res = self._auto_reply_handler(trig_label)

            navigated_away = False
            replied_delta = 0
            had_retryable_failure = False
            all_cooled_down = False
            if isinstance(reply_res, dict):
                replied_delta = max(0, int(reply_res.get("replied_count") or 0))
                if replied_delta > 0:
                    summary.replied += replied_delta
                    self._emit_progress(summary, stage="auto_reply_interleaved", detail=f"replied={replied_delta}")
                navigated_away = bool(reply_res.get("navigated_chat"))
                all_cooled_down = bool(reply_res.get("all_unread_cooled_down") or reply_res.get("retained_incomplete"))
                outcomes = reply_res.get("outcomes") or ()
                had_retryable_failure = any(
                    isinstance(o, dict)
                    and not o.get("ok")
                    and str(o.get("reason") or "") in (
                        "foreground_input_deferred",
                        "conversation_switch_timeout",
                        "conversation_row_not_clickable",
                        "conversation_mismatch",
                        "chat_editor_write_failed",
                        "chat_submit_unavailable",
                    )
                    for o in outcomes
                )

            self._pre_action_gate()
            state_after = self.boss.detect_state(ax_timeout_s=0.4)
            if self._infer_active_module(state_after) != "recommend":
                navigated_away = True
            if navigated_away:
                # Chat navigation invalidates the Recommend iframe and resets its job dropdown.
                self._recommend_job_synced = False
                if state_after.get("state") == "workbench_ready":
                    self._ensure_recommend_ready(state_after, force_job_sync=True)

            # Record cooldown / boundary timestamps AFTER returning to Recommend page so the
            # window does not get consumed by navigation itself.
            finished_m = self._monotonic()
            previous = getattr(self, "_retained_job_badge", 0)
            if previous and (scope_before is None or self._retained_job_scope != scope_before):
                previous = 0
            self._unmapped_badge = self._retained_job_badge = 0
            if isinstance(reply_res, dict) and reply_res.get("ok"):
                retained = int(reply_res.get("retained_job_badge") or 0)
                # The new thread may push the last known closed row off screen.
                # Keep N only if confirmed new unread replies explain the entire
                # increase and every visible unread was classified successfully.
                if (not retained and previous and unread > previous
                        and unread == reply_res.get("badge_count")
                        and unread - previous == reply_res.get("covered_unread_replies")):
                    retained = previous
                if 0 < retained <= unread:
                    scope = self._reply_badge_scope()
                    if scope is not None and scope_before == scope:
                        self._retained_job_badge = retained
                        self._retained_job_scope = scope
                        self._emit_log("info", f"已核对未开启回复或不可用岗位，保留未读 {retained}，有新增未读时再检查")
            if (not self._retained_job_badge and unread > 0 and not replied_delta and isinstance(reply_res, dict)
                    and "retained_job_badge" not in reply_res
                    and outcomes and all(isinstance(o, dict) and o.get("reason") in
                        ("job_not_mapped", "job_mapping_required", "ambiguous_job_title")
                        for o in outcomes)):
                self._unmapped_badge = unread
                self._unmapped_until = finished_m + 180.0
            self._last_auto_reply_interleave_at = finished_m
            prev_partial = getattr(self, "_partial_reply_scan", None)
            self._partial_reply_scan = None
            if replied_delta > 0 or (self._retained_job_badge and not (had_retryable_failure or all_cooled_down)):
                self._auto_reply_no_progress_until = 0.0
                self._auto_reply_no_progress_badge = 0
                self._last_interleave_no_progress = False
            elif had_retryable_failure or all_cooled_down:
                cooldown_s = max(
                    1.0,
                    float(getattr(self, "_auto_reply_no_progress_cooldown_s", 75.0) or 75.0),
                )
                stamp = reply_res.get("partial_retained_stamp")
                if (stamp and unread > 0 and not had_retryable_failure and not self._retained_job_badge
                        and unread == reply_res.get("badge_count") and reply_res.get("ok")
                        and scope_before is not None and scope_before == self._reply_badge_scope()):
                    # Confirmed full coverage has no timer. For repeated *partial*
                    # scans keep a bounded backstop, bypassed by badge/scope changes.
                    key = (unread, scope_before, stamp)
                    exponent = min(2, prev_partial[3] + 1) if prev_partial and prev_partial[:3] == key else 0
                    self._partial_reply_scan = (*key, exponent)
                    cooldown_s = min(300.0, cooldown_s * (2 ** exponent))
                    self._emit_log("info", f"未读覆盖不完整，{cooldown_s:g} 秒后可重查，红点或配置变化立即检查")
                self._auto_reply_no_progress_until = finished_m + cooldown_s
                self._auto_reply_no_progress_badge = max(unread, 1)
                self._last_interleave_no_progress = True
            elif unread > 0:
                self._auto_reply_no_progress_badge = unread
                self._last_interleave_no_progress = True
            return navigated_away

    def _run_force_current_resume_entry(
        self,
        summary: LoopSummary,
        seen_candidates: set[str],
        *,
        consecutive_greetings: int,
        rest_after: int,
        rest_seconds: float,
    ) -> int:
        """Start directly from the currently open BOSS resume overlay (or current scroll position) without resetting."""
        with self._ui_lock:
            self._pre_action_gate()
            state_info = self.boss.detect_state(ax_timeout_s=0.35)
            if state_info.get("state") != "workbench_ready":
                return consecutive_greetings

            _, disp_zh = self._current_display_info()
            # Verify live BOSS Recommend selected job matches bound target job (never score Job B with Job A's rules!)
            read_job_fn = getattr(self.boss, "read_current_recommend_job_title", None)
            live_rec_job = read_job_fn().strip() if callable(read_job_fn) else ""
            with self._config_lock:
                expected_boss_job = str(self.boss_job_title or "").strip()
            if live_rec_job and expected_boss_job and be.match_recommend_job_title(live_rec_job, expected_boss_job) < 3:
                self._emit_log(
                    "warning",
                    (
                        f"[{disp_zh}] 强制从当前开始拦截：BOSS 当前推荐选中岗位「{live_rec_job}」"
                        f"与已绑定托管岗位「{expected_boss_job}」不一致，已安全暂停防止串岗打招呼"
                    ),
                )
                self._freeze_run_with_reason("recommend_job_mapping_mismatch")
                raise _LoopHalt("recommend_job_mapping_mismatch", state="paused")

            # Mark synced ONLY when live Recommend job was explicitly confirmed to match expected_boss_job
            self._recommend_job_synced = bool(
                not expected_boss_job
                or (live_rec_job and be.match_recommend_job_title(live_rec_job, expected_boss_job) >= 3)
            )
            open_ov = self._read_if_present()

        if open_ov is not None:
            cur_ov: be.ResumeOverlay | None = open_ov
            processed_overlays: list[be.ResumeOverlay] = []
            step_idx = 0
            while (
                cur_ov is not None
                and not self._run_target_reached(summary)
                and not self._view_limit_reached(summary)
            ):
                should_rest = False
                with self._ui_lock:
                    self._pre_action_gate()
                    step_idx += 1
                    ov_sig = cur_ov.identity_signature() if hasattr(cur_ov, "identity_signature") else ""
                    cid = f"overlay-{ov_sig}" if ov_sig else f"current-resume-{step_idx}-{uuid.uuid4().hex[:8]}"
                    seen_candidates.add(cid)
                    if step_idx == 1:
                        self._emit_log("info", f"[{disp_zh}] 强制从当前开始打招呼：已定位当前打开简历，直接评估推进")
                    opened_at = self._monotonic()
                    card_txt = "\n".join(
                        cur_ov.header_texts
                        or ([cur_ov.candidate_name] if getattr(cur_ov, "candidate_name", "") else [])
                    )
                    outcome = self._evaluate_open_overlay(
                        cur_ov,
                        card=None,
                        candidate_id=cid,
                        summary=summary,
                        opened_at=opened_at,
                        stage_timings=[],
                        card_text=card_txt,
                        close_when_done=False,
                    )
                    self._emit_progress(summary, stage="candidate_processed", detail=outcome)
                    if outcome == "resume_skipped":
                        # Match only the original, previously assessed candidate on the list.
                        processed_overlays.append(cur_ov)
                        break
                    if outcome in ("greeting_dispatch_revoked", "job_resynced"):
                        return consecutive_greetings
                    if self.config.quota_store is not None and outcome in ("job_quota_reached", "quota_day_changed"):
                        self._close_resume_overlay(cur_ov)
                        self._quota_rotate = True
                        return consecutive_greetings
                    if not self._has_resume_probe() and self._refresh_resume_identity(cur_ov) is None:
                        break
                    if summary.candidate_outcomes and not str(summary.candidate_outcomes[-1].get("reason", "")).startswith(
                        ("resume_identity_", "resume_ocr_anchor_unconfirmed")
                    ):
                        processed_overlays.append(cur_ov)

                    if self.config.quota_store is not None and outcome in ("sent", "unknown"):
                        q_store_f, q_acc_f, q_job_f = self._quota_context()
                        q_snap_f = q_store_f.snapshot(q_acc_f, q_job_f)
                        if q_snap_f["day"] != self._quota_day or not q_snap_f["remaining"]:
                            if cur_ov is not None:
                                self._close_resume_overlay(cur_ov)
                            self._quota_rotate = True
                            return consecutive_greetings + int(outcome == "sent")

                    if outcome == "sent":
                        consecutive_greetings += 1
                        if self._run_target_reached(summary):
                            self._close_resume_overlay(cur_ov)
                            summary.state = "completed"
                            summary.stop_reason = "target_reached"
                            return consecutive_greetings
                        if rest_after > 0 and consecutive_greetings >= rest_after and rest_seconds > 0:
                            consecutive_greetings = 0
                            self._close_resume_overlay(cur_ov)
                            self._maybe_interleave_auto_reply(summary, trigger="rest_interval")
                            self._emit_log("info", f"rest_after_greetings count={rest_after} seconds={rest_seconds}")
                            self._emit_progress(summary, stage="resting", detail=f"{rest_seconds}s")
                            should_rest = True

                if should_rest:
                    self._interruptible_sleep(rest_seconds)
                    break

                with self._ui_lock:
                    if self._view_limit_reached(summary):
                        self._close_resume_overlay(cur_ov)
                        summary.state = "completed"
                        summary.stop_reason = "max_views_reached"
                        return consecutive_greetings

                    # Ignore already classified dots before disturbing the current resume.
                    if self._pending_reply_badge("unread_badge") is not None:
                        self._close_resume_overlay(cur_ov)
                        self._maybe_interleave_auto_reply(summary, trigger="unread_badge")
                        break

                    # Step directly to next candidate via overlay 下一位 button when available
                    next_ov = self._advance_overlay_to_next_candidate(cur_ov)
                    if next_ov is not None:
                        cur_ov = next_ov
                        continue
                    self._close_resume_overlay(cur_ov)
                    break

            with self._ui_lock:
                cards_after = self._scan_greeting_cards()
                first_visible = next((idx for idx, card in enumerate(cards_after) if not card.is_offscreen), 0)
                for card in cards_after[:first_visible]:
                    seen_candidates.add(_card_visit_key(card))
                for processed in processed_overlays:
                    matches = [card for card in cards_after if _card_matches_resume(card, processed)]
                    if len(matches) == 1:
                        seen_candidates.add(_card_visit_key(matches[0]))
            return consecutive_greetings

        # No open overlay: start from the currently visible on-screen card at current scroll position (skip offscreen-above)
        with self._ui_lock:
            if self._infer_active_module(state_info) == "recommend":
                cards_now = self._scan_greeting_cards()
                if cards_now:
                    first_visible_idx = next((i for i, c_it in enumerate(cards_now) if not c_it.is_offscreen), 0)
                    if first_visible_idx > 0:
                        for c_skip in cards_now[:first_visible_idx]:
                            seen_candidates.add(_card_visit_key(c_skip))
                        self._emit_log(
                            "info",
                            f"[{disp_zh}] 强制从当前浏览位置开始打招呼：保留当前滚动位置（跳过上方 {first_visible_idx} 张已滚过卡片）",
                        )
                    else:
                        self._emit_log("info", f"[{disp_zh}] 强制从当前推荐列表可见候选人开始打招呼")
        return consecutive_greetings

    # ------------------------------------------------------------------ Main Loop

    def run(self) -> LoopSummary:
        """Execute the greeting loop until target reached, exhausted, paused, stopped, or halted by anomaly."""
        summary = None
        try:
            summary = self._run()
            return summary
        finally:
            if self._platform_reporter is not None:
                try:
                    self._platform_reporter.finish_session(
                        summary.to_dict() if summary is not None else None, now=self._monotonic(),
                    )
                except Exception:
                    self._emit_log("warning", "run_duration_finish_failed")

    def _run(self) -> LoopSummary:
        self._region_proof = None
        self._greet_window = (0., 0., 0)
        last_batch_refresh = 0
        self._slow_list = None
        self._last_list_refresh = -float("inf")
        self._stage_judged_hashes.clear()
        self._opened_resumes.clear()
        store = self.config.quota_store
        self._prior_pending = frozenset(
            r["token"] for r in store.list_pending(self.config.quota_account)
        ) if isinstance(store, GreetingQuotas) else frozenset()
        self._stage_opened_hashes.clear()
        run_id = self._ensure_run_record()
        summary = LoopSummary(
            run_id=run_id,
            position=self.position,
            state="running",
            stop_reason="",
            target=int(self.config.target),
            dry_run=bool(self.config.dry_run),
        )
        seen_candidates: set[str] = set()
        consecutive_greetings = 0
        rest_after = (
            int(self.config.rest_after_greetings_override)
            if self.config.rest_after_greetings_override is not None
            else int(self.job_cfg.get("rest_after_greetings", 5))
        )
        rest_seconds = (
            float(self.config.rest_seconds_override)
            if self.config.rest_seconds_override is not None
            else float(self.job_cfg.get("rest_seconds", 30.0))
        )
        empty_scroll_rounds = 0
        refresh_attempts = 0
        refresh_limit = 3 if self.config.quota_store is not None else 1
        rechecked_empty_rotation = False
        last_scroll = None
        force_entry_pending = str(self.config.start_mode or "normal") == "force_current_resume"

        self._emit_log(
            "info",
            f"loop_started target={self.config.target} dry_run={self.config.dry_run} "
            f"start_mode={self.config.start_mode} auto_reply={self.config.auto_reply_enabled}",
        )
        self._emit_progress(summary, stage="started")
        if self._platform_reporter is not None:
            try:
                self._platform_reporter.start_session(
                    run_id=run_id, position=self.position, now=self._monotonic(),
                    running=not self._pause_event.is_set(),
                )
            except Exception:
                pass

        while True:
            try:
                if self._stop_event.is_set():
                    raise _LoopHalt("manual_stop", state="stopped")
                if self._pause_event.is_set():
                    raise _LoopHalt("manual_pause")
                if getattr(self, "_resume_recovery", None) and not self._skip_current.is_set():
                    try:
                        ready = self._resume_page_ready()
                    except _LoopHalt:
                        raise
                    except Exception:
                        ready = False
                    if not ready:
                        self._interruptible_sleep(5.)
                        continue
                    refresh_attempts, empty_scroll_rounds, last_scroll = 0, 0, None
                if self.before_greeting:
                    self._run_before_greeting(summary)
                if self._skip_current.is_set():
                    self._skip_current.clear()
                    force_entry_pending = False
                    with self._ui_lock:
                        if self.config.quota_store is not None:
                            self._quota_context()
                        self._pre_action_gate()
                        current = self.boss.extract_resume_overlay()
                        if current is not None:
                            self._close_resume_overlay(current)
                    self._fresh_batch_cards_mono = 0.
                    self._recommend_job_synced = False
                    empty_scroll_rounds = 0
                    self._emit_log("info", "已跳过当前步骤，重新读取推荐列表")
                    self._emit_progress(summary, stage="running", detail="force_skip_current")
                    if getattr(self, "_resume_recovery", None):
                        continue
                if self.config.quota_store is not None:
                    selected = self._choose_quota_job()
                    if selected is None:
                        # One delayed check distinguishes a temporary empty batch from
                        # an exhausted rotation. Keep unsent goals in the quota store.
                        if rechecked_empty_rotation:
                            self._emit_log("info", "所有勾选岗位均无新候选人，本轮招呼结束，保留剩余次数")
                            summary.state = "completed"
                            summary.stop_reason = "cards_exhausted"
                            break
                        self._wait_for_recommendations(summary)
                        rechecked_empty_rotation = True
                        empty_scroll_rounds = refresh_attempts = 0
                        last_scroll = None
                        continue
                    seen_candidates = selected
                    if force_entry_pending and self._quota_job_index != 0:
                        force_entry_pending = False
                        with self._ui_lock:
                            self._pre_action_gate()
                            overlay = self.boss.extract_resume_overlay()
                            if overlay is not None:
                                self._close_resume_overlay(overlay)
                if force_entry_pending:
                    self._guard_region()
                    force_entry_pending = False
                    consecutive_greetings = self._run_force_current_resume_entry(
                        summary,
                        seen_candidates,
                        consecutive_greetings=consecutive_greetings,
                        rest_after=rest_after,
                        rest_seconds=rest_seconds,
                    )
                    if summary.state == "completed":
                        break
                    if self._quota_rotate:
                        continue

                if self._run_target_reached(summary):
                    summary.state = "completed"
                    summary.stop_reason = "target_reached"
                    break
                if self._view_limit_reached(summary):
                    summary.state = "completed"
                    summary.stop_reason = "max_views_reached"
                    break

                # Pre-step safety gate before inspecting/scrolling cards
                self._pre_action_gate_recent()

                if self._wait_parked_renderer(summary):
                    continue
                # No candidate is open or awaiting confirmation at this boundary.
                # Wait outside the UI lock and never reuse the old recommendation cards.
                if self.interval_followup:
                    interval_state = self.interval_followup(self._combined_cancel_reason)
                    if interval_state is not None:
                        self._pre_action_gate()
                        if interval_state not in ("completed", "stopped"):
                            raise _LoopHalt("interval_followup_interrupted")
                        self._recommend_job_synced = False
                        self._fresh_batch_cards_mono = 0.
                        self._ensure_recommend_ready(self.boss.detect_state(ax_timeout_s=.4), force_job_sync=True)
                        continue
                # Check unread messages before scanning next batch of recommend cards
                self._maybe_interleave_auto_reply(summary, trigger="batch_boundary")

                need_job_sync_recovery = False
                failed_sync_res: dict[str, Any] | None = None
                failed_sync_target = ""
                failed_sync_pending_switch = False
                window_lost_bg_wait = False

                with self._ui_lock:
                    self._pre_action_gate_recent()
                    state_info = self.boss.detect_state(ax_timeout_s=0.3)
                    boss_state_now = str(state_info.get("state") or "")
                    if boss_state_now != "workbench_ready":
                        if boss_state_now in ("not_running", "tray_hidden") and not self._is_window_lost_check_enabled():
                            self._emit_log(
                                "info",
                                f"BOSS 窗口当前不可见（{boss_state_now}），已按设置跳过窗口丢失暂停并继续后台等待",
                            )
                            cards = []
                            window_lost_bg_wait = True
                        else:
                            reason = f"boss_not_ready:{boss_state_now}"
                            self._freeze_run_with_reason(reason)
                            raise _LoopHalt(reason, state="paused")

                    if not window_lost_bg_wait:
                        # Ensure BOSS is on「推荐」page and synced to the mapped BOSS job before reading cards
                        with self._config_lock:
                            pending_switch = self._pending_job_switch
                            target_boss_job_now = self.boss_job_title
                            needs_job_sync = bool(target_boss_job_now and not self._recommend_job_synced)
                        layers = getattr(self.boss, "bound_layers", None)
                        active_module = self._infer_active_module(state_info)
                        missing_rec_frame = layers is not None and layers.recommend_frame is None
                        if pending_switch or needs_job_sync or active_module != "recommend" or missing_rec_frame:
                            nav_res = self._ensure_recommend_ready(
                                state_info, force_job_sync=pending_switch or needs_job_sync
                            )
                            sw_res = nav_res.get("job_switch") if isinstance(nav_res, dict) else None
                            if isinstance(sw_res, dict) and not sw_res.get("ok"):
                                # NEVER fall through to extract_recommend_cards() on the old job!
                                self._recommend_job_synced = False
                                need_job_sync_recovery = True
                                failed_sync_res = sw_res
                                failed_sync_target = target_boss_job_now
                                failed_sync_pending_switch = pending_switch
                            elif pending_switch:
                                refresh_attempts, last_scroll = 0, None
                                with self._config_lock:
                                    self._pending_job_switch = False
                                if self.config.quota_store is None:
                                    seen_candidates.clear()
                                empty_scroll_rounds = 0

                        if not need_job_sync_recovery:
                            self._guard_region(configure=True)
                            cards = self._scan_greeting_batch(seen_candidates)
                            self._fresh_batch_cards_mono = (-999.0 if isinstance(cards, be.VisibleRecommendCards)
                                                            else self._monotonic())
                            self._fresh_batch_display_stamp = self._current_window_display_stamp()

                if window_lost_bg_wait:
                    self._interruptible_sleep(max(0.8, float(self.config.poll_interval_s) * 3.0))
                    continue

                if need_job_sync_recovery:
                    self._emit_log(
                        "warning",
                        (
                            f"切岗同步失败（目标岗位「{failed_sync_target}」，原因={(failed_sync_res or {}).get('reason')}），"
                            "已阻止在旧岗继续扫描候选人并立即启动多轮切岗恢复"
                        ),
                    )
                    recovered, rec_res = self._recover_recommend_job_sync(
                        failed_sync_target,
                        initial_result=failed_sync_res,
                        lock_held=False,
                    )
                    if recovered:
                        if failed_sync_pending_switch:
                            refresh_attempts, last_scroll = 0, None
                            with self._config_lock:
                                self._pending_job_switch = False
                            if self.config.quota_store is None:
                                seen_candidates.clear()
                            empty_scroll_rounds = 0
                        self._emit_log(
                            "info",
                            (
                                f"切岗多轮恢复成功（目标岗位「{failed_sync_target}」，"
                                f"当前岗位「{rec_res.get('current_job_title') or failed_sync_target}」），开始扫描新岗推荐列表"
                            ),
                        )
                        continue
                    if self._skip_unavailable_job(failed_sync_target, rec_res):
                        empty_scroll_rounds = 0
                        continue
                    fail_reason = str(rec_res.get("reason") or (failed_sync_res or {}).get("reason") or "recommend_job_sync_failed")
                    self._emit_log(
                        "warning",
                        (
                            f"推荐页切岗多轮恢复均失败（目标岗位「{failed_sync_target}」，原因={fail_reason}），"
                            "已安全暂停防止串岗打招呼；请检查 BOSS「推荐」页顶部岗位下拉框是否可正常展开后点击「继续托管」"
                        ),
                    )
                    self._freeze_run_with_reason("recommend_job_mapping_mismatch")
                    raise _LoopHalt("recommend_job_mapping_mismatch", state="paused")

                if not cards and int(self.config.empty_cards_retry_rounds) > 0:
                    retry_wait_s = min(0.6, max(0.05, float(self.config.poll_interval_s) * 2.0))
                    for retry_idx in range(1, int(self.config.empty_cards_retry_rounds) + 1):
                        self._interruptible_sleep(retry_wait_s)
                        with self._ui_lock:
                            self._pre_action_gate()
                            state_info = self.boss.detect_state(ax_timeout_s=0.4)
                            boss_state_retry = str(state_info.get("state") or "")
                            if boss_state_retry != "workbench_ready":
                                if boss_state_retry in ("not_running", "tray_hidden") and not self._is_window_lost_check_enabled():
                                    break
                                reason = f"boss_not_ready:{boss_state_retry}"
                                self._freeze_run_with_reason(reason)
                                raise _LoopHalt(reason, state="paused")
                            layers_retry = getattr(self.boss, "bound_layers", None)
                            mod_retry = self._infer_active_module(state_info)
                            if mod_retry != "recommend" or (layers_retry is not None and layers_retry.recommend_frame is None):
                                retry_nav = self._ensure_recommend_ready(state_info)
                                if not (retry_nav.get("job_switch") or {}).get("ok", True):
                                    self._halt_bad_return("重新加载候选人列表时岗位核验失败")
                            self._guard_region(configure=True)
                            cards = self._scan_greeting_batch(seen_candidates)
                            self._fresh_batch_cards_mono = (-999.0 if isinstance(cards, be.VisibleRecommendCards)
                                                            else self._monotonic())
                            self._fresh_batch_display_stamp = self._current_window_display_stamp()
                            if cards:
                                self._emit_log(
                                    "info",
                                    f"recommend_cards_loaded_after_retry attempt={retry_idx} cards={len(cards)}",
                                )
                                break

                unseen: list[tuple[be.RecommendCard, str]] = []
                pending_hashes = set()
                if self.config.quota_store is not None:
                    store, account, job = self._quota_context()
                    confirmed_ids = (candidate_fingerprint(c) for c in cards
                                     if c.greeted and c.native_geek_id and c.native_account_id
                                     and not c.native_identity_conflict)
                    pending_hashes, confirmed = store.pending_candidates(account, job, confirmed_ids)
                    if confirmed:
                        self._emit_log("info", f"推荐页已核实 {confirmed} 条待确认招呼，已更新岗位名额")
                for card in cards:
                    visit_key = _card_visit_key(card)
                    if pending_hashes and hashlib.sha256(candidate_fingerprint(card).encode()).hexdigest() in pending_hashes:
                        seen_candidates.add(visit_key)
                        continue
                    if not card.already_viewed and visit_key not in seen_candidates:
                        # Receipt reconciliation above is authoritative. A cross-job hit
                        # consumes neither a target nor another view or local judgment.
                        if self._skip_opened_resume(card):
                            seen_candidates.add(visit_key)
                            continue
                        unseen.append((card, visit_key))

                stalled = False
                if last_scroll is not None:
                    previous, route = last_scroll
                    last_scroll = None
                    current = self._scroll_signature(cards)
                    changed = previous[0] != current[0]
                    moved = previous[1] != current[1]
                    stalled = not moved and not changed
                    self._emit_log("info", f"recommend_scroll route={route} before={len(previous[0])} "
                                   f"after={len(current[0])} moved={int(moved)} changed={int(changed)} "
                                   f"unseen={len(unseen)}")
                if not unseen:
                    managed = self.config.quota_store is not None
                    # Preserve finite non-hosted scans. Real hosting will try at
                    # most three independent refreshes before rotating jobs.
                    if not cards and managed and empty_scroll_rounds < 2:
                        empty_scroll_rounds += 1
                        self._interruptible_sleep(.6)
                        continue
                    early_batch = (not refresh_attempts and not empty_scroll_rounds
                                   and len(cards) >= 15 and summary.viewed - last_batch_refresh >= 8)
                    if cards and not early_batch and empty_scroll_rounds < self.config.max_scroll_rounds_without_new_cards:
                        empty_scroll_rounds += 1
                        with self._ui_lock:
                            self._pre_action_gate()
                            signature = self._scroll_signature(cards)
                            route = "item"
                            try:
                                wheel = getattr(self.boss, "scroll_recommend_tail", None)
                                if stalled and callable(wheel) and wheel(cards, self.boss_job_title):
                                    route = "wheel"
                                else:
                                    self.boss.scroll_into_view(cards[-1].element)
                                last_scroll = (signature, route)
                            except be.BossElectronError as exc:
                                self._emit_log("warning", f"recommend_scroll failed={type(exc).__name__}")
                                if not managed:
                                    summary.state = "completed"
                                    summary.stop_reason = "scroll_unavailable"
                                    break
                                empty_scroll_rounds = self.config.max_scroll_rounds_without_new_cards
                        self._interruptible_sleep(min(.4, self.config.poll_interval_s * 2))
                        continue
                    if refresh_attempts < refresh_limit and (cards or managed):
                        refresh_attempts += 1
                        last_batch_refresh = summary.viewed
                        self._emit_log("info", f"recommend_tail_refresh attempt={refresh_attempts}/{refresh_limit} "
                                       f"cards={len(cards)}")
                        if self._refresh_exhausted_recommendations():
                            empty_scroll_rounds = 0
                            continue
                        if early_batch:
                            continue  # Still try to load the tail if the early rotation was blocked.
                        if managed and refresh_attempts < refresh_limit:
                            self._interruptible_sleep(1.2)
                            continue
                    if not cards:
                        with self._ui_lock:
                            self._emit_no_cards_diagnostic(state_info)
                    if self._exhaust_quota_job():
                        empty_scroll_rounds = refresh_attempts = 0
                        continue
                    summary.state = "completed"
                    summary.stop_reason = "cards_exhausted" if cards else "no_recommend_cards"
                    break

                empty_scroll_rounds = 0
                refresh_attempts = 0
                for card, visit_key in unseen:
                    if self._wait_parked_renderer(summary):
                        break  # Discard stale handles without consuming the candidate.
                    if visit_key in seen_candidates:
                        continue
                    if self.config.quota_store is not None:
                        store, account, job = self._quota_context()
                        quota = store.snapshot(account, job)
                        if quota["day"] != self._quota_day or not quota["remaining"]:
                            self._quota_rotate = True
                            break
                    if self._run_target_reached(summary):
                        summary.state = "completed"
                        summary.stop_reason = "target_reached"
                        break
                    if self._view_limit_reached(summary):
                        summary.state = "completed"
                        summary.stop_reason = "max_views_reached"
                        break

                    if self._refresh_slow_list(pending_hashes):
                        # Leave this candidate unconsumed. The following batch will obtain fresh
                        # controls and check job/region, preserving seen identities and user filters.
                        refresh_attempts = 1
                        last_batch_refresh = summary.viewed
                        break
                    with self._ui_lock:
                        self._pre_action_gate_recent()
                        self._guard_region()
                        seen_candidates.add(visit_key)
                        rechecked_empty_rotation = False
                        try:
                            outcome = self._process_single_card(card, candidate_fingerprint(card), summary)
                            if getattr(self, "_pending_close", None) is not None:
                                if not self._recover_stuck_before_retry(card):
                                    self._begin_resume_recovery(card, summary)
                        finally:
                            self._health_stage = ("", 0.)
                    if outcome == "resume_skipped":
                        self._emit_progress(summary, stage="candidate_processed", detail="skipped")
                        break
                    if outcome in ("greeting_dispatch_revoked", "job_resynced"):
                        # Re-enter the loop through its pause/stop checks and fetch fresh cards.
                        break
                    self._emit_progress(summary, stage="candidate_processed", detail=outcome)

                    if outcome == "sent":
                        consecutive_greetings += 1
                        if self._run_target_reached(summary):
                            summary.state = "completed"
                            summary.stop_reason = "target_reached"
                            break
                        if rest_after > 0 and consecutive_greetings >= rest_after and rest_seconds > 0:
                            consecutive_greetings = 0
                            nav_rest = self._maybe_interleave_auto_reply(
                                summary, trigger="rest_interval"
                            )
                            self._emit_log(
                                "info",
                                f"rest_after_greetings count={rest_after} seconds={rest_seconds}",
                            )
                            self._emit_progress(summary, stage="resting", detail=f"{rest_seconds}s")
                            self._interruptible_sleep(rest_seconds)
                            if self.config.quota_store is not None:
                                q_store_r, q_acc_r, q_job_r = self._quota_context()
                                q_snap_r = q_store_r.snapshot(q_acc_r, q_job_r)
                                if q_snap_r["day"] != self._quota_day or not q_snap_r["remaining"]:
                                    self._quota_rotate = True
                                    break
                            if nav_rest:
                                # Recommend DOM was reloaded after visiting Chat: discard stale UIA cards immediately!
                                break
                            continue

                    nav_after_cand = self._maybe_interleave_auto_reply(summary, trigger="after_candidate")
                    if self.config.quota_store is not None:
                        if outcome in ("job_quota_reached", "quota_day_changed"):
                            self._quota_rotate = True
                            break
                        if outcome == "sent":
                            q_store_c, q_acc_c, q_job_c = self._quota_context()
                            q_snap_c = q_store_c.snapshot(q_acc_c, q_job_c)
                            if q_snap_c["day"] != self._quota_day or not q_snap_c["remaining"]:
                                self._quota_rotate = True
                                break
                    if nav_after_cand:
                        # Recommend DOM was reloaded after visiting Chat: break immediately to fetch fresh UIA cards!
                        break

                if summary.state == "completed":
                    break

            except _LoopHalt as halt:
                if halt.reason in ("force_skip_current", "resume_recovery"):
                    # The current visit is already marked seen. Never reuse its UI controls.
                    continue
                summary.state = halt.state
                summary.stop_reason = halt.reason
                summary.active_alert = halt.alert or self.anomaly_monitor.active_alert_dict()
                if halt.state == "paused":
                    if halt.reason.startswith("anomaly:"):
                        summary.pause_reason = halt.reason.split(":", 1)[1]
                    else:
                        summary.pause_reason = halt.reason
                    # Polls read run_control even after the one-shot paused event.
                    # Preserve existing manual/alert pauses and never revive a stopped run.
                    if self.config.wait_on_pause:
                        self._pause_event.set()
                    self._freeze_run_with_reason(summary.pause_reason or halt.reason, only_running=True)
                    if self.config.wait_on_pause:
                        self._emit_progress(
                            summary,
                            stage="paused",
                            detail=summary.pause_reason or halt.reason,
                        )
                        self._emit_log("info", f"loop_paused reason={summary.pause_reason or halt.reason}")
                        if self._wait_while_paused(summary):
                            self._update_duration("resume")
                            summary.state = "running"
                            summary.stop_reason = ""
                            summary.pause_reason = None
                            summary.active_alert = None
                            self._emit_log("info", "loop_resumed")
                            self._emit_progress(summary, stage="resumed", detail="resumed")
                            continue
                break

        self._emit_progress(summary, stage="finished", detail=summary.stop_reason)
        self._emit_log(
            "info",
            f"loop_finished state={summary.state} reason={summary.stop_reason} "
            f"sent={summary.sent} viewed={summary.viewed} skipped={summary.skipped} "
            f"review={summary.review} unknown={summary.unknown}",
        )
        return summary


# ------------------------------------------------------------------ CLI Entrypoint


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BOSS Electron standalone greeting execution loop")
    parser.add_argument("--profile", required=True, type=Path, help="Path to HR job Markdown file")
    parser.add_argument("--target", type=int, default=10, help="Target successful greetings count")
    parser.add_argument("--max-views", type=int, default=0, help="Optional view limit (default: unlimited)")
    parser.add_argument("--min-score", type=int, default=70, help="Minimum rule score")
    parser.add_argument("--db", type=Path, default=None, help="Optional SQLite ledger path")
    parser.add_argument("--run-id", default=None, help="Optional existing ledger run_id")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Evaluate candidates without clicking 打招呼",
    )
    args = parser.parse_args(argv)

    cfg = LoopConfig(
        profile_path=args.profile,
        target=args.target,
        max_views=args.max_views,
        min_score=args.min_score,
        dry_run=args.dry_run,
        db_path=args.db,
        run_id=args.run_id,
    )
    loop = ElectronGreetingLoop(cfg)
    summary = loop.run()
    print(json.dumps(summary.to_dict(), ensure_ascii=False, indent=2))
    return 0 if summary.state in ("completed", "stopped", "paused") else 1


if __name__ == "__main__":
    raise SystemExit(main())
