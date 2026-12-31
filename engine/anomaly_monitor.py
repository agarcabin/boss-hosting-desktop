"""Real-time anomaly and human-verification monitor for BOSS Electron hosting.

Iron rule (strictly zero bypass):
- This module performs ONLY read-only inspection of BOSS window state, nested
  ``<webview>`` / ``Document`` URLs/titles/text nodes, same-PID popup windows,
  and in-memory frame health statistics.
- It NEVER clicks, drags, types, or attempts to bypass any CAPTCHA, slider,
  puzzle, or human-verification challenge.
- Upon detecting ``HUMAN_VERIFICATION_REQUIRED`` or any critical anomaly, it
  atomically freezes the active run in ``ledger`` (writing ``state='paused'``
  and ``pause_reason`` plus incrementing ``generation``) and emits a structured
  ``event.health_alert`` notification with deduplication anti-spam.
"""
from __future__ import annotations

import contextlib
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import json
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Protocol

from adapters import boss_electron as be
import ledger
import llm_client
import run_safety
import uia_metrics


DEFAULT_POLL_INTERVAL_SECONDS = 1.5
MAX_WEBVIEW_TEXT_SAMPLES = 160
MAX_WEBVIEW_NODES_PER_DOC = 240
MAX_TEXT_ITEM_CHARS = 120


class AnomalyCode(str, Enum):
    """Structured anomaly codes monitored in real time during BOSS hosting."""

    HUMAN_VERIFICATION_REQUIRED = "human_verification_required"
    BOSS_APP_ERROR = "boss_app_error"
    LOGIN_EXPIRED = "login_expired"
    MESSAGE_DISCONNECTED = "message_disconnected"
    RATE_LIMITED = "rate_limited"
    WINDOW_LOST = "window_lost"
    WORKBENCH_UNCONFIRMED = "workbench_unconfirmed"
    CAPTURE_BLACK_FRAME = "capture_black_frame"
    SELECTOR_MISMATCH = "selector_mismatch"


_ANOMALY_META: dict[AnomalyCode, dict[str, Any]] = {
    AnomalyCode.HUMAN_VERIFICATION_REQUIRED: {
        "severity": "critical",
        "title": "检测到人机验证，已自动暂停托管",
        "requires_manual_resume": True,
        "play_sound": True,
        "send_toast": True,
    },
    AnomalyCode.LOGIN_EXPIRED: {
        "severity": "critical",
        "title": "BOSS 登录态已失效，已自动暂停托管",
        "requires_manual_resume": True,
        "play_sound": True,
        "send_toast": True,
    },
    AnomalyCode.MESSAGE_DISCONNECTED: {
        "severity": "critical",
        "title": "BOSS 消息连接已断开",
        "requires_manual_resume": True,
        "play_sound": True,
        "send_toast": True,
    },
    AnomalyCode.BOSS_APP_ERROR: {
        "severity": "critical",
        "title": "检测到 BOSS 客户端自身错误弹窗，已自动暂停托管",
        "requires_manual_resume": True,
        "play_sound": True,
        "send_toast": True,
    },
    AnomalyCode.RATE_LIMITED: {
        "severity": "critical",
        "title": "触发 BOSS 频控或上限限制，已自动暂停托管",
        "requires_manual_resume": True,
        "play_sound": True,
        "send_toast": True,
    },
    AnomalyCode.WINDOW_LOST: {
        "severity": "critical",
        "title": "BOSS 客户端窗口已关闭或失联，已自动暂停托管",
        "requires_manual_resume": True,
        "play_sound": True,
        "send_toast": True,
    },
    AnomalyCode.WORKBENCH_UNCONFIRMED: {
        "severity": "warning",
        "title": "暂时无法确认 BOSS 工作台",
        "requires_manual_resume": False,
        "play_sound": False,
        "send_toast": False,
    },
    AnomalyCode.CAPTURE_BLACK_FRAME: {
        "severity": "error",
        "title": "检测到 BOSS 页面画面异常，已自动暂停托管",
        "requires_manual_resume": True,
        "play_sound": False,
        "send_toast": True,
    },
    AnomalyCode.SELECTOR_MISMATCH: {
        "severity": "error",
        "title": "BOSS 页面结构变化导致核心控件失配，已自动暂停托管",
        "requires_manual_resume": True,
        "play_sound": False,
        "send_toast": True,
    },
}

# Explicit human verification / CAPTCHA signals (carefully excludes normal SMS "发送验证码" on #/login)
HUMAN_VERIFICATION_TEXT_RE = re.compile(
    r"人机验证|安全验证|安全校验|滑动验证|滑块验证|拖动滑块|向右滑动|向右拖动|"
    r"完成拼图|拼图验证|图形验证|图形验证码|行为验证|点选验证|点击验证|"
    r"请完成验证|通过验证后继续|异常访问验证|极验|"
    r"\bcaptcha\b|\bgeetest\b|verify[-_ ]?slider|security[-_ ]?check|human[-_ ]?verify|"
    r"\brecaptcha\b|\bturnstile\b",
    re.I,
)
HUMAN_VERIFICATION_URL_RE = re.compile(
    r"/web/user/safe/verify|verify[-_ ]?captcha|security[-_ ]?check|geetest|captcha",
    re.I,
)

LOGIN_EXPIRED_URL_RE = re.compile(
    rf"{be.LOGIN_ROUTE_RE.pattern}|{be.WEB_LOGIN_ROUTE_RE.pattern}", re.I,
)
LOGIN_EXPIRED_TEXT_RE = re.compile(
    r"登录失效|登录已过期|登录状态已失效|请重新登录|账号已下线|"
    r"已在其他设备登录|会话已失效",
    re.I,
)

MESSAGE_DISCONNECTED_RE = re.compile(
    r"^(?:当前)?\s*web\s*socket\s*连接(?:已)?断开[，,。！!\s]*无法收(?:到|取)(?:牛人|新)?消息"
    r"(?:[，,。！!\s]*请刷新重试)?[。！!\s]*(?:刷新)?$", re.I,
)

RATE_LIMITED_TEXT_RE = re.compile(
    r"^(?:您的?|当前)?(?P<signal>(?:今日)?(?:打招呼|沟通)(?:次数)?(?:已达(?:到)?上限|上限已满|已用完)|"
    r"已达今日上限|操作(?:过于)?频繁|发送受限|暂时无法打招呼|限制沟通|风控限制|"
    r"账号(?:存在)?异常)(?=$|[，。！：、 ,.!:]|请|暂)",
    re.I,
)

_NOTICE_CLASSES = frozenset({"ui-message", "ui-toast", "ui-notification", "boss-toast", "el-message", "el-notification"})
_CONTENT_CLASSES = frozenset({"geek-item", "geek-item-wrap", "message-item", "chat-message-list", "item-friend", "item-myself", "recommend-list", "geek-card"})


_CAP_DIALOG_CLASSES = {"boss-dialog", "boss-dialog__body", "boss-dialog__wrapper", "ui-dialog", "dialog-wrap",
                       "dialog", "dialog-box", "dialog-body", "dialog-wrapper", "boss-popup__body",
                       "dialog-container", "dialog-content", "boss-popup", "el-dialog", "modal"}
_CAP_TEXT = re.compile(
    r"(?:今日|今天|每日|当日)?(?:主动)?(?:打招呼|招呼|沟通|开聊)(?:的)?(?:次数|人数|数量|权益|额度|机会|名额|点数|牛人数|牛人人数)?"
    r"(?:已)?(?:达(?:到)?(?:今日|每日)?上限|用完|用尽|耗尽|不足|上限已满)|"
    r"(?:今日|今天)(?:已)?达(?:到)?(?:打招呼|沟通)上限|已达今日上限"
)
_CAP_PAY = re.compile(r"充值|购买|增购|立即开通|升级权益|获取更多(?:沟通|招呼)|加油包")
_CAP_UNSAFE = re.compile(r"频繁|受限|限制沟通|异常|风控|验证|封禁|登录|安全检查|支付密码|确认支付")
_CAP_CLOSE = {"关闭", "取消", "知道了", "我知道了", "暂不购买", "暂不充值", "暂不开通", "以后再说", "下次再说", "×", "✕", "✖"}


def _greeting_cap_dialog(root, walker):
    """Match quota and purchase evidence inside one visible modal, never a page-wide button."""
    texts = []
    buttons = []
    pending = [(root, False)]
    for _ in range(100):
        if not pending:
            break
        node, parent_close = pending.pop()
        if be._element_is_offscreen(node):
            continue
        ct = be._element_control_type(node)
        classes = set(be._element_class_name(node).lower().split())
        if (ct in (be.CT_DOCUMENT, be.CT_EDIT) or classes & _CONTENT_CLASSES
                or classes & {"resume", "resume-content", "resume-detail", "resume-container", "geek-info"}
                or (node is not root and be._element_automation_id(node).startswith(be.RESUME_DIALOG_AUTOMATION_ID_PREFIX))):
            return None
        name = be._element_name(node).strip()
        if name:
            texts.append(name)
        close_icon = classes & {"close", "close-btn", "icon-close", "dialog-close",
                                "boss-dialog__close", "boss-popup__close", "el-dialog__close"}
        is_close = (ct in (be.CT_BUTTON, be.CT_HYPERLINK, be.CT_GROUP, be.CT_TEXT, be.CT_IMAGE)
                    and (name in _CAP_CLOSE or (not name and close_icon))
                    and be._element_prop(node, "CurrentIsEnabled", True))
        if is_close and not parent_close:
            buttons.append(node)
        pending.extend((child, parent_close or is_close)
                       for child in reversed(list(be.iter_raw_children(node, walker))))
    text = re.sub(r"\s+", "", "".join(texts))
    if pending or not (_CAP_TEXT.search(text) and _CAP_PAY.search(text)):
        return None
    if _CAP_UNSAFE.search(text):
        return False
    if len(buttons) > 1:
        # A close icon and "暂不购买" often coexist. Prefer a single named dismiss button.
        named = [b for b in buttons if be._element_control_type(b) == be.CT_BUTTON
                 and be._element_name(b).strip() in _CAP_CLOSE]
        if len(named) == 1:
            return named[0]
    return buttons[0] if len(buttons) == 1 else False


def _utc_iso(ts: datetime | None = None) -> str:
    dt = ts or datetime.now(timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_detail(text: str) -> str:
    cleaned = llm_client.redact_pii(str(text or "").strip())
    return cleaned[:240]


@dataclass
class BossSignalSnapshot:
    """Read-only observation collected during one lightweight monitor tick."""

    boss_state: str = "workbench_ready"
    main_window: dict[str, Any] | None = None
    boss_on_secondary_display: bool = False
    document_urls: list[str] = field(default_factory=list)
    document_titles: list[str] = field(default_factory=list)
    webview_texts: list[str] = field(default_factory=list)
    platform_notice_texts: list[str] = field(default_factory=list)
    popup_windows: list[dict[str, Any]] = field(default_factory=list)
    boss_app_error: dict[str, Any] | None = None
    screenshot_result: dict[str, Any] | None = None
    selector_check_ok: bool | None = None
    selector_mismatch_detail: str = ""
    login_document_urls: list[str] | None = None
    cap_controls: list[Any] = field(default_factory=list, repr=False)
    verification_review_ready: bool | None = None

    def login_route_match(self) -> re.Match[str] | None:
        urls = self.document_urls if self.login_document_urls is None else self.login_document_urls
        return next((match for url in urls if (match := LOGIN_EXPIRED_URL_RE.search(str(url or "")))), None)


@dataclass
class AnomalyAlert:
    """Structured multi-channel alert pushed via Sidecar ``event.health_alert``."""

    code: AnomalyCode
    severity: str
    title: str
    detail: str
    requires_manual_resume: bool
    play_sound: bool
    send_toast: bool
    boss_on_secondary_display: bool
    detected_at: str
    source: str = "monitor"
    matched_signal: str = ""
    run_id: str | None = None
    acknowledged: bool = False
    acknowledged_at: str | None = None
    reminder: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code.value,
            "title": self.title,
            "detail": self.detail,
            "requires_manual_resume": bool(self.requires_manual_resume),
            "play_sound": bool(self.play_sound),
            "send_toast": bool(self.send_toast),
            "boss_on_secondary_display": bool(self.boss_on_secondary_display),
            "detected_at": self.detected_at,
            "source": self.source,
            "matched_signal": self.matched_signal,
            "run_id": self.run_id,
            "acknowledged": bool(self.acknowledged),
            "acknowledged_at": self.acknowledged_at,
            "reminder": bool(self.reminder),
        }


@dataclass
class InspectionResult:
    """Result of one synchronous ``AnomalyMonitor.inspect_once()`` pass."""

    anomaly_detected: bool
    alert: AnomalyAlert | None
    emitted: bool = False
    deduplicated: bool = False
    frozen: bool = False
    screen_clear: bool = False
    cap_close: Any = field(default=None, repr=False)
    review_code: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "anomaly_detected": self.anomaly_detected,
            "alert": self.alert.to_dict() if self.alert else None,
            "emitted": self.emitted,
            "deduplicated": self.deduplicated,
            "frozen": self.frozen,
            "screen_clear": self.screen_clear,
        }


def build_alert(
    code: AnomalyCode,
    detail: str,
    *,
    boss_on_secondary_display: bool = False,
    source: str = "monitor",
    matched_signal: str = "",
    run_id: str | None = None,
    detected_at: str | None = None,
    reminder: bool = False,
) -> AnomalyAlert:
    meta = _ANOMALY_META[code]
    return AnomalyAlert(
        code=code,
        severity=meta["severity"],
        title=meta["title"],
        detail=_safe_detail(detail),
        requires_manual_resume=meta["requires_manual_resume"],
        play_sound=meta["play_sound"],
        send_toast=meta["send_toast"],
        boss_on_secondary_display=bool(boss_on_secondary_display),
        detected_at=detected_at or _utc_iso(),
        source=source,
        matched_signal=_safe_detail(matched_signal),
        run_id=run_id,
        reminder=reminder,
    )


def _build_boss_app_error_alert(
    signature: dict[str, Any], *, secondary: bool, detected_at: str | None,
) -> AnomalyAlert:
    signal = signature.get("matched_signal")
    return build_alert(
        AnomalyCode.BOSS_APP_ERROR,
        "BOSS 客户端错误弹窗阻塞操作。请手动关闭弹窗或重启 BOSS，再点击「已处理，继续托管」。",
        boss_on_secondary_display=secondary,
        source="boss_error_window",
        matched_signal="javascript_error" if signal == "javascript_error" else "native_error_dialog",
        detected_at=detected_at,
    )


def detect_anomaly_from_snapshot(
    snapshot: BossSignalSnapshot,
    *,
    detected_at: str | None = None,
    expect_authenticated: bool = True,
    check_window_lost: bool = True,
) -> AnomalyAlert | None:
    """Pure deterministic classifier mapping a read-only snapshot to the highest-priority anomaly."""
    secondary = bool(snapshot.boss_on_secondary_display)

    # Priority 1: Human verification / CAPTCHA (popup windows, URLs, document titles, webview texts)
    for popup in snapshot.popup_windows:
        if popup.get("is_visible") is False:
            continue
        p_title = str(popup.get("title") or "")
        m = HUMAN_VERIFICATION_TEXT_RE.search(p_title)
        if m:
            return build_alert(
                AnomalyCode.HUMAN_VERIFICATION_REQUIRED,
                f"检测到同进程验证弹窗信号（{m.group(0)}），已暂停一切自动化动作，请人工完成验证后再恢复。",
                boss_on_secondary_display=secondary,
                source="popup_window",
                matched_signal=m.group(0),
                detected_at=detected_at,
            )
        for txt in popup.get("texts") or ():
            m = HUMAN_VERIFICATION_TEXT_RE.search(str(txt or ""))
            if m:
                return build_alert(
                    AnomalyCode.HUMAN_VERIFICATION_REQUIRED,
                    f"检测到验证弹窗内容（{m.group(0)}），已暂停一切自动化动作，请人工完成验证后再恢复。",
                    boss_on_secondary_display=secondary,
                    source="popup_window",
                    matched_signal=m.group(0),
                    detected_at=detected_at,
                )

    for url in snapshot.document_urls:
        m = HUMAN_VERIFICATION_URL_RE.search(str(url or ""))
        if m:
            return build_alert(
                AnomalyCode.HUMAN_VERIFICATION_REQUIRED,
                f"检测到人机验证页面路由（{m.group(0)}），已暂停一切自动化动作，请人工完成验证后再恢复。",
                boss_on_secondary_display=secondary,
                source="webview_url",
                matched_signal=m.group(0),
                detected_at=detected_at,
            )

    for title in snapshot.document_titles:
        m = HUMAN_VERIFICATION_TEXT_RE.search(str(title or ""))
        if m:
            return build_alert(
                AnomalyCode.HUMAN_VERIFICATION_REQUIRED,
                f"检测到页面标题包含人机验证信号（{m.group(0)}），已暂停一切自动化动作。",
                boss_on_secondary_display=secondary,
                source="webview_title",
                matched_signal=m.group(0),
                detected_at=detected_at,
            )

    for txt in snapshot.webview_texts:
        m = HUMAN_VERIFICATION_TEXT_RE.search(str(txt or ""))
        if m:
            return build_alert(
                AnomalyCode.HUMAN_VERIFICATION_REQUIRED,
                f"检测到页面出现人机验证提示（{m.group(0)}），已立即冻结托管，严禁自动绕过。",
                boss_on_secondary_display=secondary,
                source="webview_text",
                matched_signal=m.group(0),
                detected_at=detected_at,
            )

    signature = snapshot.boss_app_error or next(
        (match for popup in snapshot.popup_windows if (match := be.classify_boss_error_window(popup)) is not None),
        None,
    )
    if signature is not None:
        return _build_boss_app_error_alert(signature, secondary=secondary, detected_at=detected_at)

    # The legacy login_page state also covers unreadable/hidden documents.
    # Only a visible login route or explicit logout text proves expiry.
    if expect_authenticated:
        m = snapshot.login_route_match()
        if m:
            return build_alert(
                AnomalyCode.LOGIN_EXPIRED,
                f"检测到登录路由跳转（{m.group(0)}），登录态已失效，请重新登录。",
                boss_on_secondary_display=secondary,
                source="webview_url",
                matched_signal=m.group(0),
                detected_at=detected_at,
            )
    for popup in snapshot.popup_windows:
        if popup.get("is_visible") is False:
            continue
        for candidate_str in [popup.get("title", ""), *(popup.get("texts") or ())]:
            m = LOGIN_EXPIRED_TEXT_RE.search(str(candidate_str or ""))
            if m:
                return build_alert(
                    AnomalyCode.LOGIN_EXPIRED,
                    f"检测到登录失效弹窗提示（{m.group(0)}），已自动暂停托管。",
                    boss_on_secondary_display=secondary,
                    source="popup_window",
                    matched_signal=m.group(0),
                    detected_at=detected_at,
                )
    for txt in snapshot.webview_texts:
        m = LOGIN_EXPIRED_TEXT_RE.search(str(txt or ""))
        if m:
            return build_alert(
                AnomalyCode.LOGIN_EXPIRED,
                f"检测到页面登录失效提示（{m.group(0)}），已自动暂停托管。",
                boss_on_secondary_display=secondary,
                source="webview_text",
                matched_signal=m.group(0),
                detected_at=detected_at,
            )

    if any(MESSAGE_DISCONNECTED_RE.fullmatch(text.strip()) for text in snapshot.platform_notice_texts):
        return build_alert(
            AnomalyCode.MESSAGE_DISCONNECTED,
            "BOSS 提示无法收到牛人消息。请点击 BOSS 顶部的「刷新」，连接恢复后再继续。",
            boss_on_secondary_display=secondary, source="platform_notice",
            matched_signal="websocket_disconnected", detected_at=detected_at,
        )

    # Priority 3: Rate limiting / daily greeting cap / account restriction
    for popup in snapshot.popup_windows:
        if popup.get("is_visible") is False:
            continue
        title = str(popup.get("title") or "")
        texts = (popup.get("texts") or ()) if popup.get("is_rate_notice") else ()
        for candidate_str in [title, *texts]:
            m = RATE_LIMITED_TEXT_RE.search(str(candidate_str or "").strip())
            if m:
                return build_alert(
                    AnomalyCode.RATE_LIMITED,
                    f"检测到 BOSS 频控或上限弹窗（{m['signal']}）。",
                    boss_on_secondary_display=secondary,
                    source="popup_window",
                    matched_signal=m['signal'],
                    detected_at=detected_at,
                )
    for txt in snapshot.platform_notice_texts:
        m = RATE_LIMITED_TEXT_RE.search(str(txt or "").strip())
        if m:
            return build_alert(
                AnomalyCode.RATE_LIMITED,
                f"检测到 BOSS 频控或上限提示（{m['signal']}）。",
                boss_on_secondary_display=secondary,
                source="platform_notice",
                matched_signal=m['signal'],
                detected_at=detected_at,
            )

    # Priority 4: BOSS window closed / hidden / disconnected
    # Respect user setting `boss_window_lost_check_enabled`; CAPTCHA, BOSS app error,
    # login_expired, and rate_limited above remain 100% enforced regardless of this toggle.
    if check_window_lost and expect_authenticated and snapshot.boss_state in ("not_running", "tray_hidden"):
        detail = (
            "未检测到 BOSS 客户端运行，窗口可能已关闭，请打开后继续。"
            if snapshot.boss_state == "not_running"
            else "BOSS 客户端窗口已隐藏或失联，已自动暂停托管，请唤起后继续。"
        )
        return build_alert(
            AnomalyCode.WINDOW_LOST,
            detail,
            boss_on_secondary_display=secondary,
            source="window_state",
            matched_signal=snapshot.boss_state,
            detected_at=detected_at,
        )

    # Priority 5: Black / flat screenshot frame
    if snapshot.screenshot_result is not None and not snapshot.screenshot_result.get("ok", True):
        reason = str(snapshot.screenshot_result.get("reason") or "blank_or_flat_frame")
        return build_alert(
            AnomalyCode.CAPTURE_BLACK_FRAME,
            f"简历画面读取失败（{reason}）。请还原 BOSS 窗口并完整移入一个屏幕，待画面稳定后继续。",
            boss_on_secondary_display=secondary,
            source="screenshot",
            matched_signal=reason,
            detected_at=detected_at,
        )

    # Priority 6: Core selector mismatch (e.g. BOSS client auto-update changed DOM)
    if snapshot.selector_check_ok is False:
        detail = snapshot.selector_mismatch_detail or "核心推荐区控件（headerWrap / recommend-list）失配"
        return build_alert(
            AnomalyCode.SELECTOR_MISMATCH,
            f"检测到 BOSS 核心控件失配：{detail}，已暂停托管防止误操作。",
            boss_on_secondary_display=secondary,
            source="selector",
            matched_signal="selector_mismatch",
            detected_at=detected_at,
        )

    return None


class SignalCollector(Protocol):
    """Read-only collector interface for AnomalyMonitor (easily mocked in tests)."""

    def collect(
        self,
        *,
        check_screenshot: bool = False,
        check_selectors: bool = False,
    ) -> BossSignalSnapshot: ...


def _business_route(url: str) -> bool:
    return any(pattern.match(url) for _, pattern in be.CLIENT_MODULE_PATTERNS) or bool(
        be.BOSS_RECOMMEND_FRAME_URL_RE.match(url) or be.BOSS_JOB_LIST_URL_RE.match(url)
        or be.BOSS_DATA_RECRUIT_URL_RE.match(url)
    )


def _collapsed_verification_document(doc: be.DocumentInfo, walker: Any, read: Any) -> bool:
    """Only a positively collapsed, entirely hidden UIA tree can be historical."""
    if not doc.is_offscreen or not HUMAN_VERIFICATION_URL_RE.search(doc.url or ""):
        return False
    if not be._element_is_offscreen(doc.element):
        return False
    rect = be._element_prop(doc.element, "CurrentBoundingRectangle")
    if isinstance(rect, dict):
        empty = rect.get("width") == 0 and rect.get("height") == 0
    else:
        empty = (getattr(rect, "left", None) is not None and getattr(rect, "top", None) is not None
                 and rect.left == getattr(rect, "right", None) and rect.top == getattr(rect, "bottom", None))
    if not empty:
        return False
    if hasattr(doc.element, "BuildUpdatedCache") and (read is None or read.bind(doc.element) is doc.element):
        # A provider read failure must not look like a tree with zero children.
        return False
    children = be.iter_raw_descendants(doc.element, walker=walker, max_nodes=MAX_WEBVIEW_NODES_PER_DOC + 1)
    return len(children) <= MAX_WEBVIEW_NODES_PER_DOC and all(be._element_is_offscreen(n) for n in children)


class BossElectronSignalCollector:
    """Default lightweight read-only signal collector backed by ``BossElectronAdapter``."""

    def __init__(self, boss_adapter: be.BossElectronAdapter) -> None:
        self.boss = boss_adapter

    @staticmethod
    def _tune_signal_reads(local, read, elapsed):
        # Compare like-for-like recommendation safety scans only. Keep no UI
        # data across samples and periodically remeasure the unsplit baseline.
        now = time.monotonic()
        if read.signal_branch:
            if read.branch_fallbacks or elapsed >= local.signal_baseline:
                local.split_until = 0
                local.retry_split = now + 90
        elif elapsed >= .45 and now >= getattr(local, "retry_split", 0):
            local.signal_baseline = elapsed
            local.split_until = now + 45

    def _sample_element_texts(self, root: Any, walker: Any, *, skip_subtree=None) -> list[str]:
        if not be._is_live_element(root):
            return []
        samples: list[str] = []
        # Stop asking the provider for children once the text sample is full.
        # Notice classification below has an independent traversal and budget.
        skip = (lambda _parent, child: skip_subtree(child)) if skip_subtree else None
        for node in be._walk_raw_descendants(root, walker, MAX_WEBVIEW_NODES_PER_DOC, skip):
            name = be._element_name(node).strip()
            if name and len(name) <= MAX_TEXT_ITEM_CHARS:
                samples.append(name)
                if len(samples) >= MAX_WEBVIEW_TEXT_SAMPLES:
                    break
        return samples

    def _sample_platform_notices(self, root: Any, walker: Any, caps=None) -> list[str]:
        """Use visible alert/toast/dialog containers outside candidate content."""
        pending = deque([(root, False)])
        samples: list[str] = []
        for index in range(MAX_WEBVIEW_NODES_PER_DOC):
            if not pending:
                break
            node, in_notice = pending.popleft()
            if be._element_is_offscreen(node):
                continue
            classes = set(be._element_class_name(node).lower().split())
            aid = be._element_automation_id(node).lower()
            ct = be._element_control_type(node)
            if (classes & _CONTENT_CLASSES or aid in _CONTENT_CLASSES
                    or ct in (be.CT_LIST_ITEM, be.CT_EDIT)):
                continue
            if ct == be.CT_DOCUMENT:
                in_notice = False
            role = str(be._element_prop(node, "CurrentAriaRole", "") or "").lower()
            if caps is not None and (classes & _CAP_DIALOG_CLASSES or role in ("dialog", "alertdialog")):
                close = _greeting_cap_dialog(node, walker)
                if close is not None:
                    caps.append(close)
                    if close is not False:
                        continue
            if aid.startswith(be.RESUME_DIALOG_AUTOMATION_ID_PREFIX):
                continue
            in_notice = in_notice or bool(classes & _NOTICE_CLASSES) or role in ("alert", "alertdialog", "dialog")
            # BOSS also renders the disconnect strip as plain text outside the
            # conversation/list tree, with no ARIA alert role or toast class.
            if in_notice or ct == be.CT_TEXT:
                name = be._element_name(node).strip()
                if name and len(name) <= MAX_TEXT_ITEM_CHARS and (in_notice or MESSAGE_DISCONNECTED_RE.fullmatch(name)):
                    samples.append(name)
            # The FIFO already contains all nodes reachable in this pass.
            if index + 1 + len(pending) < MAX_WEBVIEW_NODES_PER_DOC:
                pending.extend((child, in_notice) for child in be.iter_raw_children(node, walker))
        return samples

    def collect(
        self,
        *,
        check_screenshot: bool = False,
        check_selectors: bool = False,
        verification_review: bool = False,
        startup_timings: dict[str, int] | None = None,
    ) -> BossSignalSnapshot:
        import startup_uia
        reader = startup_uia.current()
        if reader:
            data = reader.read("anomaly", screenshot=check_screenshot, selectors=check_selectors,
                               review=verification_review, compact=startup_timings is not None)
            if startup_timings is not None:
                startup_timings.update(data["timings"])
            return BossSignalSnapshot(**data["snapshot"])
        started = time.monotonic()
        state_info = self.boss.detect_state(ax_timeout_s=0.15)
        detected = time.monotonic()
        if startup_timings is not None:
            startup_timings["detect"] = round((detected - started) * 1000)
        boss_state = str(state_info.get("state") or "not_running")
        if state_info.get("visible_document_state") == "unknown":
            boss_state = "unknown"
        win_dict = state_info.get("window")
        secondary = False
        if isinstance(win_dict, dict) and "is_on_primary_monitor" in win_dict:
            secondary = not bool(win_dict["is_on_primary_monitor"])
        elif hasattr(self.boss, "is_on_secondary_display"):
            try:
                secondary = bool(self.boss.is_on_secondary_display())
            except Exception:
                secondary = False

        doc_urls: list[str] = []
        doc_titles: list[str] = []
        webview_texts: list[str] = []
        platform_notice_texts: list[str] = []
        caps = []
        popup_windows: list[dict[str, Any]] = []
        # A previous binding or another thread's walk cannot certify a clear screen.
        current_documents = state_info.get("documents") or []
        document_ids = {
            (d.get("source_hwnd"), tuple(d.get("runtime_id") or ()))
            for d in current_documents if not d.get("is_offscreen")
        }
        login_document_urls = [
            str(d["url"]) for d in current_documents if d.get("url") and not d.get("is_offscreen")
        ]

        walker = None
        if hasattr(self.boss, "_resolve_walker"):
            walker = self.boss._resolve_walker()

        bound_docs = list(getattr(self.boss, "bound_documents", None) or [])
        bound_win = getattr(self.boss, "bound_window", None)
        hidden_route = any(getattr(d, "is_offscreen", False) and HUMAN_VERIFICATION_URL_RE.search(d.url or "")
                           for d in bound_docs)
        same_frame = bool(
            (verification_review or hidden_route)
            and boss_state == "workbench_ready" and win_dict and bound_win
            and (bound_win.hwnd, bound_win.pid) == (win_dict.get("hwnd"), win_dict.get("pid"))
            and win_dict.get("is_visible") and not win_dict.get("is_iconic")
            and bound_docs and all(isinstance(d, be.DocumentInfo) and d.runtime_id for d in bound_docs)
            and len({tuple(d.runtime_id) for d in bound_docs}) == len(bound_docs)
            and current_documents == [d.to_dict() for d in bound_docs]
        )
        collapsed = set()
        business_page_read = False

        def collapsed_child(node):
            if be._element_control_type(node) != be.CT_DOCUMENT or not be._element_is_offscreen(node):
                return False
            try:
                return tuple(node.GetRuntimeId()) in collapsed
            except Exception:
                return False

        # Text and notice classification must use the same frame. A new observation
        # is built on every inspection, including the pre-resume safety check.
        signal_start = time.monotonic()
        if startup_timings is not None:
            startup_timings["prepare"] = round((signal_start - detected) * 1000)
        # Startup needs a *fresh* read of the entire tree. Cache only fields
        # needed for alerts, except when proof of visibility/geometry is needed.
        compact = startup_timings is not None and not (hidden_route or verification_review)
        snapshot_s = text_s = notice_s = 0.0
        with be.uia_observation(self.boss, signals_only=compact,
                                reuse_current=not (compact or hidden_route or verification_review)) as read:
            backend = getattr(self.boss, "backend", None)
            tune = (read is not None and hasattr(read, "full_snapshot")
                    and not (verification_review or hidden_route)
                    and type(backend) is be.Win32BossBackend
                    and state_info.get("active_module") == "recommend")
            if tune and getattr(backend._tls, "split_until", 0) > signal_start:
                read.signal_branch = backend.snapshot_signal_branch
            if read is not None and len(bound_docs) > 1:
                read.track_documents(bound_docs)
            if same_frame and hidden_route:
                collapsed = {tuple(d.runtime_id) for d in bound_docs if _collapsed_verification_document(d, walker, read)}
            for doc in bound_docs:
                if collapsed and tuple(doc.runtime_id) in collapsed:
                    continue
                if doc.element is not None:
                    root = doc.element
                    if compact and read is not None and hasattr(root, "BuildUpdatedCache"):
                        # Bind once, including the root's own properties. An
                        # embedded document can already belong to the shell copy.
                        t = time.monotonic()
                        root = read.bind(root)
                        snapshot_s += time.monotonic() - t
                    if startup_timings is not None:
                        t = time.monotonic()
                    texts = self._sample_element_texts(
                        root, walker, skip_subtree=collapsed_child if collapsed else None,
                    )
                    webview_texts.extend(texts)
                    if (same_frame and texts and not doc.is_offscreen and _business_route(doc.url or "")
                            and not business_page_read):
                        business_page_read = (
                            be._element_prop(doc.element, "CurrentIsOffscreen") == 0
                            and be._bounds_available(be._element_bounds(doc.element))
                            and any(
                                be._element_prop(node, "CurrentIsOffscreen") == 0
                                and be._element_control_type(node) != be.CT_DOCUMENT
                                and be._element_name(node).strip()
                                for node in be.iter_raw_descendants(
                                    doc.element, walker=walker, max_nodes=MAX_WEBVIEW_NODES_PER_DOC,
                                    skip_subtree=collapsed_child if collapsed else None,
                                )
                            )
                        )
                    if startup_timings is not None:
                        text_s += time.monotonic() - t
                        t = time.monotonic()
                    if (doc.source_hwnd, tuple(doc.runtime_id)) in document_ids and not doc.is_offscreen:
                        platform_notice_texts.extend(self._sample_platform_notices(root, walker, caps))
                    if startup_timings is not None:
                        notice_s += time.monotonic() - t

        if tune:
            elapsed = time.monotonic() - signal_start
            self._tune_signal_reads(backend._tls, read, elapsed)
            uia_metrics.record("signals", branches=read.branch_count, fallbacks=read.branch_fallbacks,
                               elapsed_ms=round(elapsed * 1000))
        # Inspect same-PID visible popup windows (e.g. verification/security modal windows)
        if startup_timings is not None:
            startup_timings.update(snapshot=round(snapshot_s * 1000), text=round(text_s * 1000),
                                   notices=round(notice_s * 1000))
            popup_start = time.monotonic()
        backend = getattr(self.boss, "backend", None)
        windows_checked = False
        main_confirmed = False
        if backend is not None and bound_win is not None and win_dict and bound_win.hwnd == win_dict.get("hwnd"):
            try:
                same_pid_windows = backend.list_top_windows({bound_win.pid})
                windows_checked = any(
                    w.hwnd == bound_win.hwnd and w.pid == bound_win.pid and w.is_visible and not w.is_iconic
                    for w in same_pid_windows
                )
                main_confirmed = windows_checked and bound_win.pid == win_dict.get("pid")
            except Exception:
                same_pid_windows = []
            for w in same_pid_windows:
                if w.hwnd == bound_win.hwnd or not w.is_visible:
                    continue
                if w.width <= 0 or w.height <= 0:
                    continue
                popup_texts: list[str] = []
                try:
                    p_docs = backend.find_documents_for_hwnd(w.hwnd)
                    if not p_docs and w.class_name in be.ALLOWED_WINDOW_CLASSES:
                        windows_checked = False
                    # Popup webviews also expose large trees. Keep their
                    # snapshots separate from the main window and from each other.
                    observation = (be.uia_observation(self.boss, signals_only=True)
                                   if compact else contextlib.nullcontext())
                    with observation as popup_read:
                        if popup_read is not None and len(p_docs) > 1:
                            popup_read.track_documents(p_docs)
                        for pd in p_docs:
                            if pd.url:
                                doc_urls.append(pd.url)
                            if pd.name:
                                popup_texts.append(pd.name)
                            if pd.element is not None:
                                popup_texts.extend(self._sample_element_texts(pd.element, walker))
                                if not pd.is_offscreen:
                                    platform_notice_texts.extend(self._sample_platform_notices(pd.element, walker, caps))
                except Exception:
                    windows_checked = False
                # Native Win32 dialogs (#32770) expose their message via child
                # Static controls, not UIA Documents. Read them read-only so BOSS's
                # own "A JavaScript error occurred in the main process" dialog is
                # classified as an environment anomaly.
                read_texts_fn = getattr(backend, "read_window_texts", None)
                if callable(read_texts_fn) and (
                    w.class_name == be.BOSS_ERROR_DIALOG_CLASS
                    or be.BOSS_APP_ERROR_TITLE_RE.match(str(w.title or "").strip())
                    or be.BOSS_APP_ERROR_TEXT_RE.search(str(w.title or ""))
                ):
                    try:
                        for raw_txt in read_texts_fn(w.hwnd) or []:
                            clean_txt = " ".join(str(raw_txt or "").split()).strip()
                            if clean_txt and clean_txt not in popup_texts:
                                popup_texts.append(clean_txt)
                    except Exception:
                        windows_checked = False
                popup_windows.append(
                    {
                        "hwnd": w.hwnd,
                        "class_name": w.class_name,
                        "title": w.title,
                        "is_visible": w.is_visible,
                        "width": w.width,
                        "height": w.height,
                        "texts": popup_texts,
                        "is_rate_notice": w.class_name == "#32770" or bool(RATE_LIMITED_TEXT_RE.match(w.title.strip())),
                    }
                )

        if startup_timings is not None:
            review_start = time.monotonic()
            startup_timings["popups"] = round((review_start - popup_start) * 1000)
        if state_info.get("visible_document_state") == "workbench_ready" and not main_confirmed:
            # The main handle disappeared or changed during the existing popup scan.
            boss_state = "unknown"
        review_ready = business_page_read and windows_checked
        # Only suppress a stale route in both representations of the *same*
        # collapsed document. All visible URLs, independent text and popups win.
        for d in current_documents:
            if review_ready and tuple(d.get("runtime_id") or ()) in collapsed:
                continue
            if d.get("url"):
                doc_urls.append(str(d["url"]))
            if d.get("name"):
                doc_titles.append(str(d["name"]))
        for doc in bound_docs:
            if collapsed and review_ready and tuple(doc.runtime_id) in collapsed:
                continue
            if doc.url and doc.url not in doc_urls:
                doc_urls.append(doc.url)
            if doc.name and doc.name not in doc_titles:
                doc_titles.append(doc.name)

        app_error = None
        if not win_dict:
            scan_error = getattr(self.boss, "detect_boss_app_error_window", None)
            if callable(scan_error):
                app_error = scan_error()

        screenshot_result: dict[str, Any] | None = None
        if check_screenshot and boss_state == "workbench_ready" and isinstance(win_dict, dict) and win_dict.get("hwnd"):
            screenshot_result = self.boss.capture_window_frame(win_dict["hwnd"])

        selector_check_ok: bool | None = None
        selector_mismatch_detail = ""
        if check_selectors and boss_state == "workbench_ready":
            layers = getattr(self.boss, "bound_layers", None)
            rec_doc = layers.recommend_frame if layers is not None else None
            if rec_doc is not None and rec_doc.element is not None:
                header = self.boss.extract_recommend_header(rec_doc, walker=walker)
                container = be.find_element_by_automation_id(
                    rec_doc.element,
                    "recommend-list",
                    walker=walker,
                    control_types=(be.CT_GROUP,),
                )
                if not header["found"] and not be._is_live_element(container):
                    selector_check_ok = False
                    selector_mismatch_detail = "recommend_frame 缺少 headerWrap 与 recommend-list 锚点"
                else:
                    selector_check_ok = True

        if startup_timings is not None:
            startup_timings["review"] = round((time.monotonic() - review_start) * 1000)
        return BossSignalSnapshot(
            boss_state=boss_state,
            main_window=win_dict,
            boss_on_secondary_display=secondary,
            document_urls=doc_urls,
            document_titles=doc_titles,
            webview_texts=webview_texts,
            platform_notice_texts=platform_notice_texts,
            cap_controls=caps,
            popup_windows=popup_windows,
            boss_app_error=app_error,
            screenshot_result=screenshot_result,
            selector_check_ok=selector_check_ok,
            selector_mismatch_detail=selector_mismatch_detail,
            login_document_urls=login_document_urls,
            verification_review_ready=review_ready,
        )


def freeze_run_in_ledger(
    db_path: Path | str,
    run_id: str,
    alert: AnomalyAlert,
) -> bool:
    """Atomically freeze an active run in SQLite ledger with ``pause_reason`` and generation fence."""
    if not run_id:
        return False
    path = Path(db_path)
    if not path.exists():
        return False
    with contextlib.closing(ledger.connect(path)) as db:
        with run_safety.action_lock(db):
            try:
                ledger.run_row(db, run_id)
            except ValueError:
                return False
            at = ledger.now()
            at_iso = ledger.iso(at)
            db.execute("BEGIN IMMEDIATE")
            try:
                current = ledger.control_state(db, run_id)
                if current == "stopped" or (alert.code == AnomalyCode.RATE_LIMITED and current != "running"):
                    db.rollback()
                    return False
                row = db.execute(
                    "SELECT state, pause_reason, updated_at, paused_at, paused_seconds FROM run_control WHERE run_id=?",
                    (run_id,),
                ).fetchone()
                paused_at = row["paused_at"] if (row and row["state"] == "paused" and row["paused_at"]) else at_iso
                paused_seconds = int((row["paused_seconds"] if row else 0) or 0)
                db.execute(
                    """INSERT INTO run_control
                       (run_id, state, updated_at, pause_reason, paused_at, paused_seconds)
                       VALUES (?, 'paused', ?, ?, ?, ?)
                       ON CONFLICT(run_id) DO UPDATE SET
                           state='paused',
                           updated_at=excluded.updated_at,
                           pause_reason=excluded.pause_reason,
                           paused_at=COALESCE(run_control.paused_at, excluded.paused_at),
                           paused_seconds=excluded.paused_seconds""",
                    (run_id, at_iso, alert.code.value, paused_at, paused_seconds),
                )
                db.execute(
                    "UPDATE runs SET generation=generation+1 WHERE run_id=?",
                    (run_id,),
                )
                db.execute(
                    "INSERT INTO run_audit(run_id, at, event, detail) VALUES (?, ?, 'anomaly_freeze', ?)",
                    (run_id, at_iso, alert.code.value),
                )
                db.execute(
                    "INSERT OR REPLACE INTO settings VALUES (?, ?)",
                    (f"anomaly_active_alert/{run_id}", json.dumps(alert.to_dict(), ensure_ascii=False)),
                )
                db.commit()
                return True
            except Exception:
                db.rollback()
                raise


def clear_run_alert_in_ledger(db_path: Path | str, run_id: str) -> None:
    if not run_id:
        return
    path = Path(db_path)
    if not path.exists():
        return
    with contextlib.closing(ledger.connect(path)) as db:
        db.execute("DELETE FROM settings WHERE key=?", (f"anomaly_active_alert/{run_id}",))


class AnomalyMonitor:
    """Background & synchronous real-time anomaly monitor with atomic freeze and anti-spam dedup."""

    def __init__(
        self,
        *,
        boss_adapter: be.BossElectronAdapter | None = None,
        collector: SignalCollector | None = None,
        interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        db_path: Path | str | None = None,
        get_active_run_id: Callable[[], str | None] | None = None,
        is_hosting_active: Callable[[], bool] | None = None,
        is_window_lost_check_enabled: Callable[[], bool] | None = None,
        on_alert: Callable[[dict[str, Any]], None] | None = None,
        on_freeze: Callable[[dict[str, Any], str | None], None] | None = None,
        on_clear: Callable[[dict[str, Any]], None] | None = None,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        if collector is not None:
            self.collector = collector
        elif boss_adapter is not None:
            self.collector = BossElectronSignalCollector(boss_adapter)
        else:
            self.collector = BossElectronSignalCollector(be.BossElectronAdapter())
        self.interval_seconds = max(0.05, float(interval_seconds))
        self.db_path = Path(db_path) if db_path is not None else None
        self._get_active_run_id = get_active_run_id
        self._is_hosting_active = is_hosting_active
        self._is_window_lost_check_enabled = is_window_lost_check_enabled
        self._on_alert = on_alert
        self._on_freeze = on_freeze
        self._on_clear = on_clear
        self._clock = clock_fn or (lambda: datetime.now(timezone.utc))

        self._lock = threading.RLock()
        self._sample_lock = threading.RLock()
        self._last_interactive_sample = -float("inf")
        self._rate_lock = threading.RLock()
        self._rate_epoch = 0
        self._verification_epoch = 0
        self._active_alert: AnomalyAlert | None = None
        self.foreground_check = None
        self._alert_history: list[dict[str, Any]] = []
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_checked_at: str | None = None
        self._seen_workbench = False

    @property
    def active_alert(self) -> AnomalyAlert | None:
        with self._lock:
            return self._active_alert

    def active_alert_dict(self) -> dict[str, Any] | None:
        with self._lock:
            return self._active_alert.to_dict() if self._active_alert is not None else None

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": bool(self._thread and self._thread.is_alive()),
                "interval_seconds": self.interval_seconds,
                "last_checked_at": self._last_checked_at,
                "active_alert": self._active_alert.to_dict() if self._active_alert else None,
                "history_count": len(self._alert_history),
            }

    def _resolve_run_id(self, explicit_run_id: str | None = None) -> str | None:
        if explicit_run_id:
            return str(explicit_run_id)
        if self._get_active_run_id is not None:
            try:
                return self._get_active_run_id()
            except Exception:
                return None
        return None

    def _hosting_is_active(self) -> bool:
        if self._is_hosting_active is None:
            return True
        try:
            return bool(self._is_hosting_active())
        except Exception:
            return False

    def window_lost_check_enabled(self) -> bool:
        fn = getattr(self, "_is_window_lost_check_enabled", None)
        if fn is None:
            return True
        try:
            return bool(fn())
        except Exception:
            return True

    def clear_window_lost_alert(self, *, run_id: str | None = None) -> bool:
        """Immediately clear an active WINDOW_LOST alert (never clears CAPTCHA/login/rate-limit)."""
        now_iso = _utc_iso(self._clock())
        resolved_run_id = self._resolve_run_id(run_id)
        cleared_payload: dict[str, Any] | None = None
        with self._lock:
            if self._active_alert is not None and self._active_alert.code == AnomalyCode.WINDOW_LOST:
                self._active_alert = None
                cleared_payload = {
                    "cleared": True,
                    "cleared_code": AnomalyCode.WINDOW_LOST.value,
                    "code": AnomalyCode.WINDOW_LOST.value,
                    "active_alert": None,
                    "detected_at": now_iso,
                }
        if cleared_payload is None:
            return False
        if resolved_run_id and self.db_path is not None:
            clear_run_alert_in_ledger(self.db_path, resolved_run_id)
        if self._on_clear is not None:
            try:
                self._on_clear(cleared_payload)
            except Exception:
                pass
        return True

    @contextlib.contextmanager
    def hosting_transition(self):
        """Fence rate-limit inspections started before a manual lifecycle transition."""
        with self._rate_lock:
            self._rate_epoch += 1
            yield

    def _apply_detected_alert(self, alert: AnomalyAlert, run_id: str | None) -> InspectionResult:
        alert.run_id = run_id
        # Idle / stopped state must NEVER spam desktop Toast or beep for WINDOW_LOST
        if alert.code == AnomalyCode.WINDOW_LOST and not self._hosting_is_active():
            alert.send_toast = False
            alert.play_sound = False
            alert.severity = "info"
        emitted = False
        deduplicated = False
        frozen = False
        emit_payload: dict[str, Any] | None = None
        freeze_payload: dict[str, Any] | None = None

        if alert.code == AnomalyCode.RATE_LIMITED and run_id and self.db_path is not None:
            frozen = freeze_run_in_ledger(self.db_path, run_id, alert)
            if not frozen:
                with self._lock:
                    existing = self._active_alert
                return InspectionResult(False, existing, screen_clear=False)

        with self._lock:
            existing = self._active_alert
            if alert.code == AnomalyCode.HUMAN_VERIFICATION_REQUIRED:
                self._verification_epoch += 1
            if existing is not None and (
                existing.code == AnomalyCode.HUMAN_VERIFICATION_REQUIRED
                or (alert.code == AnomalyCode.RATE_LIMITED and existing.code == AnomalyCode.LOGIN_EXPIRED)
            ) and alert.code != existing.code:
                return InspectionResult(True, existing, deduplicated=True, frozen=frozen)
            if existing is not None and existing.code == alert.code:
                # Same unresolved anomaly: update secondary-display status silently, do NOT spam alerts
                existing.boss_on_secondary_display = alert.boss_on_secondary_display
                existing.run_id = run_id or existing.run_id
                deduplicated = True
                active_ref = existing
            else:
                self._active_alert = alert
                emit_payload = alert.to_dict()
                self._alert_history.append(emit_payload)
                if len(self._alert_history) > 100:
                    self._alert_history = self._alert_history[-100:]
                emitted = True
                active_ref = alert
            freeze_payload = active_ref.to_dict()

        # Always guarantee active run is frozen atomically (even if run started while anomaly persisted)
        if alert.code != AnomalyCode.RATE_LIMITED and run_id and self.db_path is not None:
            frozen = freeze_run_in_ledger(self.db_path, run_id, active_ref)
        if self._on_freeze is not None and (emitted or frozen):
            self._on_freeze(freeze_payload, run_id)
        if emitted and emit_payload is not None and self._on_alert is not None:
            self._on_alert(emit_payload)

        return InspectionResult(
            anomaly_detected=True,
            alert=active_ref,
            emitted=emitted,
            deduplicated=deduplicated,
            frozen=frozen,
            screen_clear=False,
        )

    def inspect_once(
        self,
        *,
        check_screenshot: bool = False,
        check_selectors: bool = False,
        run_id: str | None = None,
        preflight: bool = False,
        _background: bool = False,
        startup_timings: dict[str, int] | None = None,
    ) -> InspectionResult:
        """Perform one synchronous read-only inspection pass (safe for tests and runner checkpoints)."""
        now_iso = _utc_iso(self._clock())
        with self._lock:
            self._last_checked_at = now_iso
        with self._rate_lock:
            rate_epoch = self._rate_epoch
            active_at_start = self._hosting_is_active()
            resolved_run_id = self._resolve_run_id(run_id)
        latched = self.active_alert if preflight else None
        need_frame = latched is not None and latched.code == AnomalyCode.CAPTURE_BLACK_FRAME
        need_selectors = latched is not None and latched.code == AnomalyCode.SELECTOR_MISMATCH
        need_verification = latched is not None and latched.code == AnomalyCode.HUMAN_VERIFICATION_REQUIRED
        # The watchdog must not queue behind an active inspection. Keep its
        # acquisition atomic with the check; release before any callbacks.
        waiting = time.perf_counter()
        import startup_uia
        reader = startup_uia.current()
        if reader and not _background:
            # A previous watchdog sample may itself be blocked in the provider.
            # Never bypass its lock or treat an unavailable review as a pass.
            if not self._sample_lock.acquire(timeout=2):
                reader.metrics["uia_failed_stage"] = "anomaly_lock"
                reader.metrics["uia_ms"]["anomaly_lock"] = round((time.perf_counter()-waiting)*1000)
                raise startup_uia.Unverified()
        elif not self._sample_lock.acquire(blocking=not _background):
            return InspectionResult(False, None, screen_clear=False)
        acquired = time.perf_counter()
        if startup_timings is not None:
            startup_timings["lock"] = round((acquired - waiting) * 1000)
        sampled = False
        try:
            if (_background and not self.active_alert
                    and time.monotonic() - self._last_interactive_sample < min(1.5, self.interval_seconds)):
                return InspectionResult(False, None, screen_clear=False)
            collector = self.collector
            if (_background and type(collector) is BossElectronSignalCollector
                    and type(collector.boss) is be.BossElectronAdapter):
                collector = BossElectronSignalCollector(collector.boss.monitor_view())
            review = ({"verification_review": True}
                      if need_verification and isinstance(collector, BossElectronSignalCollector) else {})
            if startup_timings is not None and type(collector) is BossElectronSignalCollector:
                review["startup_timings"] = startup_timings
            sampled = True
            snapshot = collector.collect(
                check_screenshot=check_screenshot or need_frame,
                check_selectors=check_selectors or need_selectors,
                **review,
            )
            if not _background:
                self._last_interactive_sample = time.monotonic()
        finally:
            self._sample_lock.release()
            if sampled:
                uia_metrics.record("monitor", lock_ms=round((acquired - waiting) * 1000),
                                   elapsed_ms=round((time.perf_counter() - acquired) * 1000),
                                   background=int(_background))
        with self._lock:
            expect_authenticated = self._seen_workbench or active_at_start or preflight
        check_window_lost = self.window_lost_check_enabled()
        alert = detect_anomaly_from_snapshot(
            snapshot,
            detected_at=now_iso,
            expect_authenticated=expect_authenticated,
            check_window_lost=check_window_lost,
        )
        if alert is None and need_verification:
            # Missing window checks may be disabled. Never interpret a failed
            # observation (or just the Electron shell) as manual verification.
            ready = snapshot.verification_review_ready
            if ready is None:
                ready = bool(snapshot.webview_texts and any(_business_route(u) for u in snapshot.document_urls))
            if not ready or snapshot.boss_state != "workbench_ready":
                return InspectionResult(True, latched, deduplicated=True, screen_clear=False,
                                        review_code="workbench_unconfirmed")
        if need_verification and alert and alert.code != AnomalyCode.HUMAN_VERIFICATION_REQUIRED:
            # Preserve the human-verification latch. The user needs the reason
            # for *this* failed review, not the previous incident's label.
            return InspectionResult(True, latched, deduplicated=True, screen_clear=False,
                                    review_code=alert.code.value)
        if alert is None and ((need_frame and (snapshot.screenshot_result or {}).get("ok") is not True)
                              or (need_selectors and snapshot.selector_check_ok is not True)):
            return InspectionResult(True, latched, deduplicated=True, screen_clear=False)
        if snapshot.cap_controls and alert is None:
            if (len(snapshot.cap_controls) == 1 and snapshot.cap_controls[0] is not False
                    and not preflight and active_at_start and resolved_run_id
                    and snapshot.boss_state == "workbench_ready" and self.active_alert is None):
                # A background inspection is read-only. Only the greeting thread consumes
                # the control from its own synchronous inspection on the same COM thread.
                return InspectionResult(False, None, cap_close=snapshot.cap_controls[0])
            alert = build_alert(AnomalyCode.RATE_LIMITED, "招呼额度已用完，请检查充值弹窗。",
                                boss_on_secondary_display=snapshot.boss_on_secondary_display,
                                source="platform_notice", matched_signal="招呼额度已用完", detected_at=now_iso)
        if snapshot.boss_state == "workbench_ready" and alert is None and snapshot.login_route_match() is None:
            with self._lock:
                self._seen_workbench = True
        if alert is not None and alert.code == AnomalyCode.RATE_LIMITED:
            with self._rate_lock:
                if rate_epoch != self._rate_epoch or resolved_run_id != self._resolve_run_id(run_id):
                    # A preflight blocks conservatively without publishing a stale observation.
                    if preflight:
                        return InspectionResult(True, alert, screen_clear=False)
                    return InspectionResult(False, self.active_alert, screen_clear=False)
                if not (active_at_start and self._hosting_is_active()):
                    return InspectionResult(preflight, alert if preflight else self.active_alert, screen_clear=False)
                existing = self.active_alert
                if existing is not None and existing.code in (
                    AnomalyCode.HUMAN_VERIFICATION_REQUIRED, AnomalyCode.LOGIN_EXPIRED,
                ):
                    return InspectionResult(True, existing, deduplicated=True)
                result = self._apply_detected_alert(alert, resolved_run_id)
                if preflight and not result.anomaly_detected:
                    return InspectionResult(True, alert, screen_clear=False)
                return result
        if alert is not None:
            return self._apply_detected_alert(alert, resolved_run_id)

        if (snapshot.boss_state in ("unknown", "loading")
                or (snapshot.boss_state == "login_page" and not snapshot.login_route_match())):
            # No proof of logout, but also no safe basis for a send or a resume.
            # A passive tick must neither publish a freeze nor clear an old latch.
            code = AnomalyCode.WORKBENCH_UNCONFIRMED
            current = self.active_alert
            if current is not None:
                return InspectionResult(True, current, deduplicated=True, review_code=code.value)
            if _background or not (preflight or active_at_start):
                return InspectionResult(False, None, review_code=code.value)
            pending = build_alert(
                code, "BOSS 窗口或页面正在变化，待工作台可读后再试。",
                boss_on_secondary_display=snapshot.boss_on_secondary_display,
                source="window_state", detected_at=now_iso, run_id=resolved_run_id,
            )
            return InspectionResult(True, pending, review_code=code.value)

        cleared_payload: dict[str, Any] | None = None
        with self._lock:
            # Auto-clear stale WINDOW_LOST immediately once BOSS main window is confirmed
            # visible & non-iconic on a valid display. CAPTCHA / security / other blocking alerts
            # stay latched until explicit check_before_resume() or clear_if_resolved().
            if self._active_alert is not None:
                win_dict = snapshot.main_window if isinstance(snapshot.main_window, dict) else None
                window_is_visible = (
                    snapshot.boss_state in ("workbench_ready", "login_page")
                    and (
                        win_dict is None
                        or (bool(win_dict.get("is_visible", True)) and not bool(win_dict.get("is_iconic", False)))
                    )
                )
                if self._active_alert.code == AnomalyCode.WINDOW_LOST and (window_is_visible or not check_window_lost):
                    cleared_code = self._active_alert.code.value
                    self._active_alert = None
                    cleared_payload = {
                        "cleared": True,
                        "cleared_code": cleared_code,
                        "code": cleared_code,
                        "active_alert": None,
                        "detected_at": now_iso,
                    }
                else:
                    self._active_alert.boss_on_secondary_display = bool(snapshot.boss_on_secondary_display)
            current_ref = self._active_alert

        if cleared_payload is not None:
            if resolved_run_id and self.db_path is not None:
                clear_run_alert_in_ledger(self.db_path, resolved_run_id)
            if self._on_clear is not None:
                try:
                    self._on_clear(cleared_payload)
                except Exception:
                    pass

        return InspectionResult(
            anomaly_detected=False,
            alert=current_ref,
            emitted=False,
            deduplicated=False,
            frozen=False,
            screen_clear=True,
        )

    def report_capture_failure(
        self,
        frame_result: dict[str, Any],
        *,
        boss_on_secondary_display: bool = False,
        run_id: str | None = None,
    ) -> InspectionResult:
        """Directly report a PrintWindow black/flat frame failure into the freeze + alert pipeline."""
        now_iso = _utc_iso(self._clock())
        reason = str(frame_result.get("reason") or "blank_or_flat_frame")
        alert = build_alert(
            AnomalyCode.CAPTURE_BLACK_FRAME,
            "检测到 BOSS 页面画面异常，已自动暂停托管，请检查 BOSS 窗口是否正常显示。",
            boss_on_secondary_display=boss_on_secondary_display,
            source="screenshot",
            matched_signal=reason,
            detected_at=now_iso,
        )
        return self._apply_detected_alert(alert, self._resolve_run_id(run_id))

    def report_selector_mismatch(
        self,
        detail: str,
        *,
        boss_on_secondary_display: bool = False,
        run_id: str | None = None,
    ) -> InspectionResult:
        """Directly report a selector mismatch (e.g. after BOSS client update) into freeze + alert pipeline."""
        now_iso = _utc_iso(self._clock())
        alert = build_alert(
            AnomalyCode.SELECTOR_MISMATCH,
            f"检测到 BOSS 核心控件失配：{detail}，已暂停托管防止误操作。",
            boss_on_secondary_display=boss_on_secondary_display,
            source="selector",
            matched_signal="selector_mismatch",
            detected_at=now_iso,
        )
        return self._apply_detected_alert(alert, self._resolve_run_id(run_id))

    def report_boss_app_error(
        self,
        signature: dict[str, Any],
        *,
        boss_on_secondary_display: bool = False,
        run_id: str | None = None,
    ) -> InspectionResult:
        """Directly latch a BOSS crash/error dialog (e.g. adapter scan during a click) into the alert pipeline."""
        alert = _build_boss_app_error_alert(
            signature, secondary=boss_on_secondary_display, detected_at=_utc_iso(self._clock()),
        )
        return self._apply_detected_alert(alert, self._resolve_run_id(run_id))

    def acknowledge(self, code: str | None = None) -> dict[str, Any]:
        """Acknowledge the current alert (silences urgent UI nag without resuming hosting)."""
        with self._lock:
            if self._active_alert is None:
                return {"ok": True, "acknowledged": False, "active_alert": None}
            if code and self._active_alert.code.value != str(code).strip():
                return {
                    "ok": False,
                    "acknowledged": False,
                    "reason": "alert_code_mismatch",
                    "active_alert": self._active_alert.to_dict(),
                }
            self._active_alert.acknowledged = True
            self._active_alert.acknowledged_at = _utc_iso(self._clock())
            return {
                "ok": True,
                "acknowledged": True,
                "active_alert": self._active_alert.to_dict(),
            }

    def update_boss_display_side(self, on_secondary: bool) -> None:
        """Update ``boss_on_secondary_display`` on the active alert (e.g. after ``system.recall_boss``)."""
        with self._lock:
            if self._active_alert is not None:
                self._active_alert.boss_on_secondary_display = bool(on_secondary)

    def check_before_resume(
        self,
        *,
        run_id: str | None = None,
        check_screenshot: bool = False,
        check_selectors: bool = False,
    ) -> dict[str, Any]:
        """Mandatory resume gate: refuses blind resume if human verification/anomaly is still on screen."""
        resolved_run_id = self._resolve_run_id(run_id)
        with self._lock:
            prev_code = self._active_alert.code.value if self._active_alert is not None else None
            verification_epoch = self._verification_epoch
        res = self.inspect_once(
            check_screenshot=check_screenshot,
            check_selectors=check_selectors,
            run_id=resolved_run_id,
            preflight=True,
        )
        if res.anomaly_detected and res.alert is not None:
            reminder_payload = res.alert.to_dict()
            reminder_payload["reminder"] = True
            reminder_payload["detected_at"] = _utc_iso(self._clock())
            # Prompt the user again when they attempt to resume while verification is still present
            if res.deduplicated and self._on_alert is not None:
                self._on_alert(reminder_payload)
            return {
                "can_resume": False,
                "cleared": False,
                "reason": "anomaly_still_active",
                "alert": reminder_payload,
                **({"review_code": res.review_code} if res.review_code else {}),
            }

        cleared_here: str | None = None
        with self._lock:
            if self._active_alert is not None:
                if verification_epoch != self._verification_epoch:
                    return {"can_resume": False, "cleared": False, "reason": "anomaly_still_active",
                            "alert": self._active_alert.to_dict()}
                cleared_here = self._active_alert.code.value
                self._active_alert = None
        cleared_code = cleared_here or prev_code
        if cleared_here is not None:
            if resolved_run_id and self.db_path is not None:
                clear_run_alert_in_ledger(self.db_path, resolved_run_id)
            if self._on_clear is not None:
                try:
                    self._on_clear(
                        {
                            "cleared": True,
                            "cleared_code": cleared_here,
                            "code": cleared_here,
                            "active_alert": None,
                            "detected_at": _utc_iso(self._clock()),
                        }
                    )
                except Exception:
                    pass
        return {
            "can_resume": True,
            "cleared": cleared_code is not None,
            "cleared_code": cleared_code,
            "reason": "clear",
            "alert": None,
        }

    def clear_if_resolved(
        self,
        *,
        run_id: str | None = None,
        check_screenshot: bool = False,
        check_selectors: bool = False,
        startup_timings: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """Re-check screen (e.g. during self_check) and clear active alert if the anomaly is gone."""
        resolved_run_id = self._resolve_run_id(run_id)
        with self._lock:
            prev_code = self._active_alert.code.value if self._active_alert is not None else None
            verification_epoch = self._verification_epoch
        res = self.inspect_once(
            check_screenshot=check_screenshot,
            check_selectors=check_selectors,
            run_id=resolved_run_id,
            preflight=True,
            **({"startup_timings": startup_timings} if startup_timings is not None else {}),
        )
        if res.anomaly_detected and res.alert is not None:
            return {
                "resolved": False,
                "active_alert": res.alert.to_dict(),
                **({"review_code": res.review_code} if res.review_code else {}),
            }
        cleared_here: str | None = None
        with self._lock:
            if self._active_alert is not None:
                if verification_epoch != self._verification_epoch:
                    return {"resolved": False, "active_alert": self._active_alert.to_dict()}
                cleared_here = self._active_alert.code.value
                self._active_alert = None
        cleared_code = cleared_here or prev_code
        if cleared_here is not None:
            if resolved_run_id and self.db_path is not None:
                clear_run_alert_in_ledger(self.db_path, resolved_run_id)
            if self._on_clear is not None:
                try:
                    self._on_clear(
                        {
                            "cleared": True,
                            "cleared_code": cleared_here,
                            "code": cleared_here,
                            "active_alert": None,
                            "detected_at": _utc_iso(self._clock()),
                        }
                    )
                except Exception:
                    pass
        return {
            "resolved": True,
            "cleared_code": cleared_code,
            "active_alert": None,
        }

    def _poll_unless_busy(self) -> None:
        # Do not wait for a long-running greeting, OCR or network call. Only
        # simultaneous safety scans share a lock; alert and stop handling stays live.
        if isinstance(self.collector, BossElectronSignalCollector):
            with be.uia_observation(self.collector.boss, signals_only=True):
                self.inspect_once(_background=True)
        else:
            self.inspect_once(_background=True)

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                # During read-only job/report navigation the foreground reader
                # checks routes and native errors before acting. Avoid racing
                # its live document bindings with a second full-tree traversal.
                if not (self.foreground_check and self.foreground_check()):
                    self._poll_unless_busy()
            except Exception:
                # Never crash background watchdog thread on transient Win32/UIA glitches
                pass
            self._stop_event.wait(self.interval_seconds)

    def start(self) -> None:
        """Start the lightweight background watchdog thread (idempotent)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._poll_loop,
                name="boss-anomaly-monitor",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout_s: float = 2.0) -> None:
        """Stop the background watchdog thread cleanly (idempotent)."""
        with self.hosting_transition(), self._lock:
            self._stop_event.set()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=timeout_s)
        with self._lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None
