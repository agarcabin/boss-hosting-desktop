"""BOSS Zhipin official Electron client adapter (boss-zhipin.exe).

Strictly implements the Gate 0 and Gate 0.5 verified contracts locked in
``docs/GATE0-ELECTRON-SELECTORS.md`` (BOSS Electron v1.7.5.1078):
- Monitors ``boss-zhipin.exe`` and ``boss-zhipin-daemon.exe`` across four states:
  ``not_running``, ``tray_hidden``, ``login_page``, ``workbench_ready``.
- Single-instance tray wake via ``boss-zhipin.exe`` with 200ms polling up to 5000ms.
- Main window filtering: ``ClassName in ("Chrome_WidgetWin_0", "Chrome_WidgetWin_1")``,
  ``IsWindowVisible == True``, ``width >= 400 and height >= 300``, supporting seamless
  login-window -> pre-allocated workbench-window HWND rebinding.
- Three-layer Document topology matching:
  Layer 0 ``file:///.../app.asar/index.html#/main/webview`` ->
  Layer 1 ``https://www.zhipin.com/web/client/recommend`` (and ``/web/client/index`` etc.) ->
  Layer 2 ``https://www.zhipin.com/web/frame/recommend/`` (or ``/web/frame/c-resume/``).
- UIA3 document discovery traverses BOTH the top-level HWND and all
  ``Chrome_RenderWidgetHostHWND`` child windows, deduplicating by ``RuntimeId`` with
  200ms/2000ms AXTree retry backoff.
- Pure UIA3 ``RawViewWalker`` semantic positioning (zero dependency on empty
  ``CurrentClassName`` under MSAA Proxy): uses verified ``AutomationId`` anchors
  (``headerWrap``, ``recommend-list``, ``menu-geeksearch``) and 2-column grid
  ``ListItem -> direct Group`` candidate card extraction.
- Scroll strategy defaults to ``ScrollItemPattern (10017).ScrollIntoView()``
  (Gate 0.5 verified: Layer 1/2 ``ScrollPattern=0%``, ``ScrollItemPattern=100%``).
- Action dispatch strictly prefers UIA3 ``LegacyIAccessiblePattern (10018)`` with
  ``InvokePattern (10000)`` fallback (zero UIA2 / zero oleacc).
- Screenshot capture defaults to ``PrintWindow(hwnd, dc, PW_RENDERFULLCONTENT=2)``
  with mandatory in-memory blank/flat-frame health assertions (fail-closed to ``review``).
"""
from __future__ import annotations

from collections import deque
import copy
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

# ------------------------------------------------------------------ Locked Gate 0 constants

BOSS_MAIN_EXE = "boss-zhipin.exe"
BOSS_DAEMON_EXE = "boss-zhipin-daemon.exe"
BOSS_PROCESS_NAMES = frozenset({BOSS_MAIN_EXE, BOSS_DAEMON_EXE})
DEFAULT_BOSS_EXE_CANDIDATES = (
    Path(r"C:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe"),
    Path(r"C:\APP\BOSS直聘\boss-zhipin.exe"),
    Path(r"D:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe"),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "boss-zhipin" / "boss-zhipin.exe",
    Path(os.environ.get("ProgramFiles", "")) / "BOSS直聘" / "boss-zhipin" / "boss-zhipin.exe",
    Path(os.environ.get("ProgramFiles(x86)", "")) / "BOSS直聘" / "boss-zhipin" / "boss-zhipin.exe",
)
DEFAULT_BOSS_SEARCH_DIRS = (
    Path(r"C:\APP\BOSS直聘\boss-zhipin"),
    Path(r"C:\APP\BOSS直聘"),
    Path(r"D:\APP\BOSS直聘\boss-zhipin"),
    Path(r"D:\APP\BOSS直聘"),
)

ALLOWED_WINDOW_CLASSES = frozenset({"Chrome_WidgetWin_0", "Chrome_WidgetWin_1"})
RENDER_HOST_CLASS = "Chrome_RenderWidgetHostHWND"
MIN_MAIN_WINDOW_WIDTH = 400
MIN_MAIN_WINDOW_HEIGHT = 300

WAKE_POLL_INTERVAL_SECONDS = 0.2
WAKE_TIMEOUT_SECONDS = 5.0
AXTREE_POLL_INTERVAL_SECONDS = 0.2
AXTREE_TIMEOUT_SECONDS = 2.0

PAT_INVOKE = 10000
PAT_VALUE = 10002
PAT_SCROLL = 10004
PAT_SELECTION_ITEM = 10010
PAT_TEXT = 10014
PAT_SCROLL_ITEM = 10017
PAT_LEGACY = 10018

CT_BUTTON = 50000
CT_EDIT = 50004
CT_HYPERLINK = 50005
CT_IMAGE = 50006
CT_LIST_ITEM = 50007
CT_LIST = 50008
CT_TAB_ITEM = 50019
CT_TEXT = 50020
CT_GROUP = 50026
CT_DOCUMENT = 50030
CT_WINDOW = 50032
CT_PANE = 50033
SCOPE_DESCENDANTS = 4

CONTROL_TYPE_NAMES: dict[int, str] = {
    CT_BUTTON: "Button",
    CT_EDIT: "Edit",
    CT_HYPERLINK: "Hyperlink",
    CT_IMAGE: "Image",
    CT_LIST_ITEM: "ListItem",
    CT_LIST: "List",
    CT_TAB_ITEM: "TabItem",
    CT_TEXT: "Text",
    CT_GROUP: "Group",
    CT_DOCUMENT: "Document",
    CT_WINDOW: "Window",
    CT_PANE: "Pane",
}

PW_RENDERFULLCONTENT = 2
DWMWA_EXTENDED_FRAME_BOUNDS = 9
MONITOR_DEFAULTTONEAREST = 2
MONITORINFOF_PRIMARY = 1
MDT_EFFECTIVE_DPI = 0
BI_RGB = 0
DIB_RGB_COLORS = 0
SW_RESTORE = 9
SW_SHOW = 5
SWP_SHOWWINDOW = 0x0040

# Frame health thresholds locked by Gate 0 / Gate 0.5
MIN_NONZERO_PIXEL_RATIO = 0.01
MIN_LUMA_VARIANCE = 2.0
MIN_UNIQUE_LUMA_BUCKETS = 3  # fail-closed when <= 2

# Gate 0.5 three-layer Document URL classification patterns
LOGIN_ROUTE_RE = re.compile(r"#/login(?:[/?]|$)", re.I)
WORKBENCH_SHELL_RE = re.compile(r"#/main/webview(?:[/?]|$)", re.I)
BOSS_CLIENT_HOST_URL_RE = re.compile(r"^https://www\.zhipin\.com/web/client(?:/|$)", re.I)
BOSS_BUSINESS_URL_RE = re.compile(r"^https://www\.zhipin\.com(?:/|$)", re.I)
BOSS_RECOMMEND_HOST_URL_RE = re.compile(
    r"^https://www\.zhipin\.com/web/(?:client|chat)/recommend(?:[/?#]|$)", re.I
)
BOSS_RECOMMEND_FRAME_URL_RE = re.compile(
    r"^https://www\.zhipin\.com/web/frame/recommend(?:/|[?#]|$)", re.I
)
BOSS_RESUME_URL_RE = re.compile(
    r"^https://www\.zhipin\.com/web/frame/c-resume(?:/|[?#]|$)", re.I
)
BOSS_RECOMMEND_URL_RE = re.compile(
    r"^https://www\.zhipin\.com/web/(?:(?:client|chat)/recommend(?:[/?#]|$)|frame/(?:recommend|c-resume)(?:/|[?#]|$))",
    re.I,
)
BOSS_JOB_LIST_URL_RE = re.compile(
    r"^https://www\.zhipin\.com/web/(?:client|chat|frame)/job/list(?:[/?#]|$)",
    re.I,
)
BOSS_DATA_RECRUIT_URL_RE = re.compile(
    r"^https://www\.zhipin\.com/web/(?:client|chat|frame)/data-recruit(?:[/?#]|$)",
    re.I,
)
_BOSS_SALARY_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*[-~—至]\s*\d+(?:\.\d+)?\s*(?:[Kk万千]|元(?:/月|/天|/小时)?)|面议)"
)
_BOSS_EXPERIENCE_RE = re.compile(
    r"(?:经验不限|在校/应届|\d+-\d+年|\d+年以上|1年以内|学历不限|初中及以下|高中|中专/中技|大专|本科|硕士|博士)"
)
_BOSS_JOB_DROPDOWN_IGNORE = frozenset({
    "全部职位",
    "全部",
    "不限",
    "全部岗位",
    "发布职位",
    "发布新职位",
    "职位管理",
    "招聘中",
    "开放中",
    "已关闭",
    "待开放",
    "审核中",
    "全部状态",
    "全部城市",
    "筛选",
    "重置",
})
BOSS_CHAT_URL_RE = re.compile(
    r"^https://www\.zhipin\.com/web/(?:client|chat)/index(?:[/?#]|$)", re.I
)

CLIENT_MODULE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("recommend", BOSS_RECOMMEND_HOST_URL_RE),
    ("chat", BOSS_CHAT_URL_RE),
    ("jobs", re.compile(r"^https://www\.zhipin\.com/web/client/job/list(?:[/?#]|$)", re.I)),
    ("interaction", re.compile(r"^https://www\.zhipin\.com/web/client/interaction(?:[/?#]|$)", re.I)),
    ("mall", re.compile(r"^https://www\.zhipin\.com/web/client/business/mall(?:[/?#]|$)", re.I)),
    ("data", re.compile(r"^https://www\.zhipin\.com/web/client/data-recruit(?:[/?#]|$)", re.I)),
    ("interview", re.compile(r"^https://www\.zhipin\.com/web/client/report/interview(?:[/?#]|$)", re.I)),
)

GREETING_BUTTON_NAMES: tuple[str, ...] = ("打招呼", "继续沟通", "继续打招呼", "立即沟通")
FORBIDDEN_DESTRUCTIVE_NAMES: frozenset[str] = frozenset(
    {"举报", "不合适", "删除", "拉黑", "屏蔽", "不感兴趣"}
)
CLICKABLE_CARD_OPEN_ACTIONS: frozenset[str] = frozenset(
    {"点击", "click", "略过", "jump", "打开", "open"}
)
RESUME_DIALOG_AUTOMATION_ID_PREFIX = "boss-dynamic-dialog-"
RESUME_CANVAS_AUTOMATION_ID = "resume"
COWORKER_TAB_NAMES: tuple[str, ...] = (
    "同事沟通进度",
    "同事沟通记录",
    "沟通记录",
    "同事沟通",
    "同事联系记录",
)
COWORKER_EMPTY_HINTS: tuple[str, ...] = (
    "暂无同事沟通记录",
    "暂无沟通记录",
    "暂无记录",
    "还没有同事",
)

# Gate 0.5 + Gate 0.6 verified post-login semantic selector registry (zero CurrentClassName dependency)
ELECTRON_SELECTORS: dict[str, Any] = {
    "schema_version": "gate0.6-verified-resume/v3",
    "provider_mode": "msaa_proxy_semantic_raw_view",
    "verified_post_login": True,
    "verified_views": [
        "workbench_shell",
        "left_nav",
        "recommend_list",
        "recommend_header",
        "resume_overlay",
    ],
    "pending_views": ["chat_index", "login_notice_modal"],
    "scroll_strategy": "scroll_item_into_view_first",
    "documents": {
        "login_route": r"#/login(?:[/?]|$)",
        "workbench_shell_route": r"#/main/webview(?:[/?]|$)",
        "client_host_url": r"^https://www\.zhipin\.com/web/client(?:/|$)",
        "recommendation_url": (
            r"^https://www\.zhipin\.com/web/(?:client|chat)/recommend(?:[/?#]|$)"
            r"|^https://www\.zhipin\.com/web/frame/recommend/"
        ),
        "recommend_frame_url": r"^https://www\.zhipin\.com/web/frame/recommend(?:/|[?#]|$)",
        "resume_url": r"^https://www\.zhipin\.com/web/frame/c-resume/",
        "chat_url": r"^https://www\.zhipin\.com/web/(?:client|chat)/index(?:[/?#]|$)",
    },
    "controls": {
        "nav_chat": {
            "layer": "client_host",
            "control_types": ["Hyperlink"],
            "names": ["消息", "沟通"],
            "url_pattern": r"^https://www\.zhipin\.com/web/client/index(?:[/?#]|$)",
            "class_names": [],
        },
        "nav_recommend": {
            "layer": "client_host",
            "control_types": ["Hyperlink"],
            "names": ["推荐", "推荐牛人"],
            "class_names": [],
        },
        "nav_search": {
            "layer": "client_host",
            "ancestor_automation_id": "menu-geeksearch",
            "control_types": ["Hyperlink"],
            "names": ["搜索", "搜索牛人"],
            "class_names": [],
        },
        "nav_jobs": {
            "layer": "client_host",
            "control_types": ["Hyperlink"],
            "names": ["职位", "职位管理"],
            "url_pattern": r"^https://www\.zhipin\.com/web/client/job/list(?:[/?#]|$)",
            "class_names": [],
        },
        "recommend_header": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "automation_ids": ["headerWrap"],
            "control_types": ["Group"],
            "class_names": [],
        },
        "job_selector": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "parent_automation_id": "headerWrap",
            "control_types": ["Group"],
            "min_width": 300,
            "requires_legacy_action": "点击",
            "label_child_type": "Text",
            "class_names": [],
        },
        "filter_button": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "parent_automation_id": "headerWrap",
            "control_types": ["Group"],
            "requires_legacy_action": "点击",
            "descendant_text_names": ["筛选"],
            "class_names": [],
        },
        "recommendation_list_container": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "automation_ids": ["recommend-list"],
            "control_types": ["Group"],
            "child_list_type": "List",
            "class_names": [],
        },
        "recommendation_card": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "container_automation_id": "recommend-list",
            "row_control_type": "ListItem",
            "card_control_type": "Group",
            "grid_columns_aware": True,
            "required_descendant_types": ["Image", "Button"],
            "required_button_names": list(GREETING_BUTTON_NAMES),
            "class_names": [],
        },
        "card_open_target": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "control_types": ["Group", "Hyperlink", "Text"],
            "requires_legacy_actions": sorted(CLICKABLE_CARD_OPEN_ACTIONS),
            "requires_content_types": ["Image", "Text"],
            "forbids_descendant_types": ["Button"],
            "forbids_names": sorted(set(GREETING_BUTTON_NAMES) | set(FORBIDDEN_DESTRUCTIVE_NAMES)),
            "patterns": ["LegacyIAccessiblePattern", "InvokePattern"],
            "class_names": [],
        },
        "card_has_viewed": {
            "strategy": "local_ledger_fingerprint",
            "semantic_hints": ["已查看"],
            "class_names": [],
        },
        "greeting_button": {
            "control_types": ["Button"],
            "names": list(GREETING_BUTTON_NAMES),
            "legacy_default_actions": ["按"],
            "class_names": [],
        },
        # Gate 0.6 verified electronic resume overlay selectors (boss-zhipin.exe v1.7.5.1078)
        "resume_dialog": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "automation_id_prefix": RESUME_DIALOG_AUTOMATION_ID_PREFIX,
            "control_types": ["Group"],
            "resume_frame_url": r"^https://www\.zhipin\.com/web/frame/c-resume(?:/|[?#]|$)",
            "resume_canvas_automation_id": RESUME_CANVAS_AUTOMATION_ID,
            "resume_canvas_control_types": ["Image", "Group"],
            "class_names": [],
        },
        "resume_greeting_button": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "ancestor_automation_id_prefix": RESUME_DIALOG_AUTOMATION_ID_PREFIX,
            "control_types": ["Button"],
            "names": list(GREETING_BUTTON_NAMES),
            "legacy_default_actions": ["按"],
            "patterns": ["LegacyIAccessiblePattern", "InvokePattern", "ScrollItemPattern"],
            "class_names": [],
        },
        "next_candidate_button": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "ancestor_automation_id_prefix": RESUME_DIALOG_AUTOMATION_ID_PREFIX,
            "control_types": ["Group", "Button"],
            "names": ["下一位"],
            "relative_geometry": {
                "min_rel_x": 0.90,
                "min_rel_y": 0.35,
                "max_rel_y": 0.65,
                "min_size": 24,
                "max_size": 96,
            },
            "requires_legacy_action": "点击",
            "patterns": ["LegacyIAccessiblePattern", "InvokePattern", "ScrollItemPattern"],
            "class_names": [],
        },
        "prev_candidate_button": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "ancestor_automation_id_prefix": RESUME_DIALOG_AUTOMATION_ID_PREFIX,
            "control_types": ["Group", "Button"],
            "names": ["上一位"],
            "relative_geometry": {
                "max_rel_x": 0.08,
                "min_rel_y": 0.35,
                "max_rel_y": 0.65,
                "min_size": 24,
                "max_size": 96,
            },
            "requires_legacy_action": "点击",
            "patterns": ["LegacyIAccessiblePattern", "InvokePattern", "ScrollItemPattern"],
            "class_names": [],
        },
        "close_resume_button": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "ancestor_automation_id_prefix": RESUME_DIALOG_AUTOMATION_ID_PREFIX,
            "control_types": ["Group", "Button"],
            "names": ["关闭", "×"],
            "relative_geometry": {
                "min_rel_x": 0.90,
                "max_rel_y": 0.12,
                "min_size": 20,
                "max_size": 80,
            },
            "requires_legacy_action": "点击",
            "patterns": ["LegacyIAccessiblePattern", "InvokePattern", "ScrollItemPattern"],
            "class_names": [],
        },
        "coworker_tab": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "ancestor_automation_id_prefix": RESUME_DIALOG_AUTOMATION_ID_PREFIX,
            "control_types": ["TabItem", "Text", "Button", "ListItem", "Group"],
            "names": list(COWORKER_TAB_NAMES),
            "empty_hints": list(COWORKER_EMPTY_HINTS),
            "sidebar_min_rel_x": 0.60,
            "class_names": [],
        },
        "forbidden_destructive_controls": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "names": sorted(FORBIDDEN_DESTRUCTIVE_NAMES),
            "class_names": [],
        },
        # Pending subviews (chat page, login notice modal)
        "chat_list_container": {
            "control_types": ["List", "Group"],
            "class_names": [],
            "pending_gate05_subview": True,
        },
        "chat_conversation_item": {
            "control_types": ["ListItem", "Group"],
            "class_names": [],
            "pending_gate05_subview": True,
        },
        "chat_message_item": {
            "control_types": ["ListItem", "Group"],
            "class_names": [],
            "pending_gate05_subview": True,
        },
        "chat_editor": {
            "control_types": ["Edit"],
            "class_names": [],
            "pending_gate05_subview": True,
        },
        "chat_send_button": {
            "control_types": ["Button"],
            "names": ["发送", "submit"],
            "class_names": [],
            "pending_gate05_subview": True,
        },
        "login_notice_confirm": {
            "control_types": ["Button"],
            "names": ["确定", "确认", "OK"],
            "class_names": [],
            "pending_gate05_subview": True,
        },
    },
}


class BossElectronError(RuntimeError):
    """Base error for BOSS Electron adapter failures."""


class BlackOrFlatFrameError(BossElectronError):
    """Raised when captured screenshot fails Gate 0 non-black / non-flat assertions."""

    def __init__(self, reason: str, stats: dict[str, Any]):
        super().__init__(reason)
        self.reason = reason
        self.stats = stats
        self.fallback_decision = "review"


@dataclass
class ProcessInfo:
    pid: int
    exe: str
    path: str = ""
    ppid: int = 0


@dataclass
class WindowInfo:
    hwnd: int
    pid: int
    class_name: str
    title: str
    is_visible: bool
    width: int
    height: int
    is_iconic: bool = False
    is_zoomed: bool = False
    is_foreground: bool = False
    exe: str = BOSS_MAIN_EXE
    dpi: int = 96
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    dwm_rect: tuple[int, int, int, int] | None = None
    monitor_work: tuple[int, int, int, int] | None = None
    is_on_primary_monitor: bool = True
    monitor_device: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "hwnd_hex": hex(self.hwnd),
            "pid": self.pid,
            "exe": self.exe,
            "class_name": self.class_name,
            "title": "BOSS直聘" if "BOSS直聘" in (self.title or "") else "<redacted>",
            "is_visible": self.is_visible,
            "is_iconic": self.is_iconic,
            "is_zoomed": self.is_zoomed,
            "is_foreground": self.is_foreground,
            "width": self.width,
            "height": self.height,
            "dpi": self.dpi,
            "scale_percent": round(self.dpi * 100 / 96.0, 1) if self.dpi else 100.0,
            "rect": list(self.rect),
            "dwm_rect": list(self.dwm_rect) if self.dwm_rect else None,
            "monitor_work": list(self.monitor_work) if self.monitor_work else None,
            "is_on_primary_monitor": bool(self.is_on_primary_monitor),
            "monitor_device": self.monitor_device,
        }


@dataclass
class DocumentInfo:
    runtime_id: tuple[int, ...]
    url: str
    source_hwnd: int
    class_name: str = ""
    is_offscreen: bool = False
    provider_description: str = ""
    child_class_populated_ratio: float | None = None
    element: Any = None
    name: str = ""
    automation_id: str = ""

    def sanitized_url(self) -> str:
        raw = self.url or ""
        if not raw:
            return ""
        try:
            parts = urlsplit(raw)
        except Exception:
            return "<unparseable-url>"
        scheme = (parts.scheme or "").lower()
        if scheme == "file":
            segs = [s for s in (parts.path or "").replace("\\", "/").split("/") if s]
            tail = "/".join(segs[-3:])
            frag = "#" + parts.fragment.split("?", 1)[0] if parts.fragment else ""
            return f"file:///<path>/{tail}{frag}"
        frag = "#" + parts.fragment.split("?", 1)[0] if parts.fragment else ""
        return f"{scheme}://{parts.netloc}{parts.path}{frag}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "runtime_id": list(self.runtime_id),
            "url": self.sanitized_url(),
            "source_hwnd": self.source_hwnd,
            "class_name": self.class_name,
            "name": self.name,
            "automation_id": self.automation_id,
            "is_offscreen": self.is_offscreen,
            "provider_description": self.provider_description,
            "child_class_populated_ratio": self.child_class_populated_ratio,
        }


@dataclass
class DocumentLayers:
    """Gate 0.5 three-layer Document topology for BOSS Electron workbench."""

    shell: DocumentInfo | None = None
    client_host: DocumentInfo | None = None
    recommend_frame: DocumentInfo | None = None
    resume_frame: DocumentInfo | None = None
    other_frames: list[DocumentInfo] = field(default_factory=list)
    active_module: str = "unknown"

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer0_shell": self.shell.to_dict() if self.shell else None,
            "layer1_client_host": self.client_host.to_dict() if self.client_host else None,
            "layer2_recommend_frame": self.recommend_frame.to_dict() if self.recommend_frame else None,
            "layer2_resume_frame": self.resume_frame.to_dict() if self.resume_frame else None,
            "other_frames": [d.to_dict() for d in self.other_frames],
            "active_module": self.active_module,
        }


@dataclass
class RecommendCard:
    """Single candidate card parsed via RawViewWalker from a 2-column (or 1-column) ListItem row."""

    row_index: int
    card_index: int
    element: Any
    action_button: Any
    action_name: str
    greeted: bool
    is_offscreen: bool
    bounds: dict[str, int]
    texts: list[str]
    scroll_item_supported: bool = False
    open_target: Any = None

    def to_summary(self) -> dict[str, Any]:
        return {
            "row_index": self.row_index,
            "card_index": self.card_index,
            "action_name": self.action_name,
            "greeted": self.greeted,
            "is_offscreen": self.is_offscreen,
            "bounds": dict(self.bounds),
            "text_count": len(self.texts),
            "scroll_item_supported": self.scroll_item_supported,
            "has_open_target": self.open_target is not None,
        }


@dataclass
class ResumeOverlay:
    """Gate 0.6 electronic resume overlay parsed via RawViewWalker from ``boss-dynamic-dialog-*``."""

    dialog_element: Any
    dialog_automation_id: str
    dialog_bounds: dict[str, int]
    resume_doc_element: Any = None
    resume_doc_url: str = ""
    resume_doc_bounds: dict[str, int] = field(default_factory=dict)
    resume_canvas_element: Any = None
    resume_canvas_bounds: dict[str, int] = field(default_factory=dict)
    greeting_button: Any = None
    greeting_button_name: str = ""
    greeted: bool = False
    close_button: Any = None
    next_button: Any = None
    prev_button: Any = None
    coworker_tab: Any = None
    coworker_tab_name: str = ""
    coworker_texts: list[str] = field(default_factory=list)
    sidebar_texts: list[str] = field(default_factory=list)

    def capture_bounds(self) -> dict[str, int]:
        """Return preferred screen bounds for PrintWindow cropping (AutomationId='resume' first)."""
        for candidate in (self.resume_canvas_bounds, self.resume_doc_bounds):
            if candidate and int(candidate.get("width", 0)) > 0 and int(candidate.get("height", 0)) > 0:
                return dict(candidate)
        return {}

    def to_summary(self) -> dict[str, Any]:
        return {
            "dialog_automation_id": self.dialog_automation_id,
            "dialog_bounds": dict(self.dialog_bounds),
            "resume_doc_url": self.resume_doc_url,
            "resume_doc_bounds": dict(self.resume_doc_bounds),
            "has_resume_canvas": self.resume_canvas_element is not None,
            "resume_canvas_bounds": dict(self.resume_canvas_bounds),
            "greeting_button_name": self.greeting_button_name,
            "greeted": self.greeted,
            "has_close_button": self.close_button is not None,
            "has_next_button": self.next_button is not None,
            "has_prev_button": self.prev_button is not None,
            "has_coworker_tab": self.coworker_tab is not None,
            "coworker_tab_name": self.coworker_tab_name,
            "coworker_text_count": len(self.coworker_texts),
        }


@dataclass
class FrameHealthResult:
    ok: bool
    fallback_decision: str | None
    reason: str
    stats: dict[str, Any]


# ------------------------------------------------------------------ Frame health guard (Gate 0 locked)

def list_display_monitors() -> list[dict[str, Any]]:
    """Enumerate active Windows display monitors via Win32 EnumDisplayMonitors + GetMonitorInfoW.

    Returns a list of dicts with ``{index, is_primary, device, rect, work_rect, width, height,
    work_width, work_height}``. Degrades gracefully to ``[]`` on non-Windows or headless runs.
    """
    if os.name != "nt":
        return []
    try:
        try:
            dpi_user32 = ctypes.WinDLL("user32", use_last_error=True)
            dpi_user32.SetThreadDpiAwarenessContext.argtypes = (wintypes.HANDLE,)
            dpi_user32.SetThreadDpiAwarenessContext.restype = wintypes.HANDLE
            dpi_user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass

        user32 = ctypes.windll.user32

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        cb_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HANDLE,
            wintypes.HDC,
            ctypes.POINTER(RECT),
            wintypes.LPARAM,
        )
        raw_monitors: list[dict[str, Any]] = []

        def _mon_cb(hmon: int, _hdc: int, _lprect: Any, _data: int) -> bool:
            mi = MONITORINFOEXW()
            mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(wintypes.HANDLE(hmon), ctypes.byref(mi)):
                r_left, r_top, r_right, r_bottom = (
                    int(mi.rcMonitor.left),
                    int(mi.rcMonitor.top),
                    int(mi.rcMonitor.right),
                    int(mi.rcMonitor.bottom),
                )
                w_left, w_top, w_right, w_bottom = (
                    int(mi.rcWork.left),
                    int(mi.rcWork.top),
                    int(mi.rcWork.right),
                    int(mi.rcWork.bottom),
                )
                raw_monitors.append(
                    {
                        "is_primary": bool(mi.dwFlags & MONITORINFOF_PRIMARY),
                        "device": str(mi.szDevice or ""),
                        "rect": [r_left, r_top, r_right, r_bottom],
                        "work_rect": [w_left, w_top, w_right, w_bottom],
                        "width": max(0, r_right - r_left),
                        "height": max(0, r_bottom - r_top),
                        "work_width": max(0, w_right - w_left),
                        "work_height": max(0, w_bottom - w_top),
                    }
                )
            return True

        cb = cb_type(_mon_cb)
        user32.EnumDisplayMonitors(None, None, cb, wintypes.LPARAM(0))
        raw_monitors.sort(
            key=lambda m: (not m["is_primary"], m["device"], m["rect"][0], m["rect"][1])
        )
        return [
            {
                "index": idx,
                "is_primary": item["is_primary"],
                "device": item["device"],
                "rect": item["rect"],
                "work_rect": item["work_rect"],
                "width": item["width"],
                "height": item["height"],
                "work_width": item["work_width"],
                "work_height": item["work_height"],
            }
            for idx, item in enumerate(raw_monitors)
        ]
    except Exception:
        return []


def compute_luma_stats_from_bgra(
    bgra: bytes,
    width: int,
    height: int,
    *,
    center_roi_fraction: float = 0.6,
) -> dict[str, Any]:
    """Compute in-memory luminance stats on BGRA pixels (zero disk writes)."""
    if width <= 0 or height <= 0 or len(bgra) < width * height * 4:
        return {
            "width": width,
            "height": height,
            "sample_count": 0,
            "mean_luma": 0.0,
            "var_luma": 0.0,
            "nonzero_pixel_ratio": 0.0,
            "unique_luma_buckets": 0,
        }

    # Inspect central ROI to avoid window borders/titlebars hiding a black client canvas
    margin_x = int(width * (1.0 - center_roi_fraction) / 2.0)
    margin_y = int(height * (1.0 - center_roi_fraction) / 2.0)
    x0, x1 = max(0, margin_x), max(1, width - margin_x)
    y0, y1 = max(0, margin_y), max(1, height - margin_y)

    step_x = max(1, (x1 - x0) // 160)
    step_y = max(1, (y1 - y0) // 160)

    count = 0
    nonzero = 0
    total = 0.0
    total_sq = 0.0
    buckets: set[int] = set()
    stride = width * 4

    for y in range(y0, y1, step_y):
        row_off = y * stride
        for x in range(x0, x1, step_x):
            off = row_off + x * 4
            b = bgra[off]
            g = bgra[off + 1]
            r = bgra[off + 2]
            luma = 0.114 * b + 0.587 * g + 0.299 * r
            count += 1
            if luma > 0.5:
                nonzero += 1
            total += luma
            total_sq += luma * luma
            buckets.add(int(luma // 4))

    if count == 0:
        return {
            "width": width,
            "height": height,
            "sample_count": 0,
            "mean_luma": 0.0,
            "var_luma": 0.0,
            "nonzero_pixel_ratio": 0.0,
            "unique_luma_buckets": 0,
        }

    mean = total / count
    var = max(0.0, (total_sq / count) - (mean * mean))
    return {
        "width": width,
        "height": height,
        "sample_count": count,
        "mean_luma": round(mean, 3),
        "var_luma": round(var, 3),
        "nonzero_pixel_ratio": round(nonzero / count, 6),
        "unique_luma_buckets": len(buckets),
    }


def assess_frame_health(stats: dict[str, Any]) -> FrameHealthResult:
    """Enforce Gate 0 anti-black / anti-flat frame assertions (fail-closed -> review)."""
    nonzero_ratio = float(stats.get("nonzero_pixel_ratio") or 0.0)
    var_luma = float(stats.get("var_luma") or 0.0)
    unique_buckets = int(stats.get("unique_luma_buckets") or 0)

    reasons: list[str] = []
    if nonzero_ratio < MIN_NONZERO_PIXEL_RATIO:
        reasons.append(f"nonzero_pixel_ratio={nonzero_ratio:.6f}<{MIN_NONZERO_PIXEL_RATIO}")
    if var_luma < MIN_LUMA_VARIANCE:
        reasons.append(f"var_luma={var_luma:.3f}<{MIN_LUMA_VARIANCE}")
    if unique_buckets <= 2:
        reasons.append(f"unique_luma_buckets={unique_buckets}<=2")

    if reasons:
        return FrameHealthResult(
            ok=False,
            fallback_decision="review",
            reason="blank_or_flat_frame:" + ";".join(reasons),
            stats=stats,
        )
    return FrameHealthResult(ok=True, fallback_decision=None, reason="ok", stats=stats)


def crop_bgra(
    bgra: bytes,
    width: int,
    height: int,
    *,
    x: int,
    y: int,
    crop_width: int,
    crop_height: int,
) -> tuple[bytes, int, int]:
    """Slice a sub-rectangle from top-down 32-bit BGRA pixels purely in memory."""
    if width <= 0 or height <= 0 or len(bgra) < width * height * 4:
        return b"", 0, 0
    x0 = max(0, min(width, int(x)))
    y0 = max(0, min(height, int(y)))
    x1 = max(x0, min(width, x0 + max(0, int(crop_width))))
    y1 = max(y0, min(height, y0 + max(0, int(crop_height))))
    cw = x1 - x0
    ch = y1 - y0
    if cw <= 0 or ch <= 0:
        return b"", 0, 0
    stride = width * 4
    row_bytes = cw * 4
    out = bytearray(cw * ch * 4)
    for row in range(ch):
        src_off = (y0 + row) * stride + x0 * 4
        dst_off = row * row_bytes
        out[dst_off : dst_off + row_bytes] = bgra[src_off : src_off + row_bytes]
    return bytes(out), cw, ch


# ------------------------------------------------------------------ UIA3 Action Dispatch

def assert_safe_action_target(element: Any, *, walker: Any = None) -> None:
    """Hard safety block preventing accidental clicks on destructive BOSS controls."""
    if element is None:
        return
    name = _element_name(element).strip()
    if name in FORBIDDEN_DESTRUCTIVE_NAMES:
        raise BossElectronError(f"forbidden_destructive_control:{name}")
    # Also inspect small direct/descendant text labels inside wrapper Groups (e.g. 举报/不合适 icon Groups)
    if _element_control_type(element) == CT_GROUP:
        try:
            descendants = iter_raw_descendants(element, walker=walker, max_nodes=12)
        except Exception:
            descendants = []
        if len(descendants) <= 8:
            for desc in descendants:
                dname = _element_name(desc).strip()
                if dname in FORBIDDEN_DESTRUCTIVE_NAMES:
                    raise BossElectronError(f"forbidden_destructive_control:{dname}")


def assert_safe_card_open_target(
    element: Any,
    *,
    card_root: Any = None,
    action_button: Any = None,
    walker: Any = None,
    greeting_names: tuple[str, ...] = GREETING_BUTTON_NAMES,
) -> None:
    """Hard safety block ensuring card-open NEVER clicks greeting or destructive buttons."""
    if not _is_live_element(element):
        raise BossElectronError("card_open_target_none")
    if action_button is not None and element is action_button:
        raise BossElectronError("forbidden_card_open_target:action_button")

    allowed_greeting = set(greeting_names)
    ct = _element_control_type(element)
    name = _element_name(element).strip()
    if ct == CT_BUTTON:
        raise BossElectronError(f"forbidden_card_open_target:button:{name or 'unnamed'}")
    if name in allowed_greeting:
        raise BossElectronError(f"forbidden_card_open_target:greeting:{name}")
    assert_safe_action_target(element, walker=walker)

    # Any inner child target (distinct from the outer card shell) must never wrap a Button
    # or greeting/destructive control (blocks the right-side action bar and its wrapper Groups).
    if card_root is None or element is not card_root:
        try:
            descendants = iter_raw_descendants(element, walker=walker, max_nodes=200)
        except Exception:
            descendants = []
        for desc in descendants:
            if action_button is not None and desc is action_button:
                raise BossElectronError("forbidden_card_open_target:contains_action_button")
            dct = _element_control_type(desc)
            dname = _element_name(desc).strip()
            if dct == CT_BUTTON:
                raise BossElectronError(f"forbidden_card_open_target:contains_button:{dname or 'unnamed'}")
            if dname in allowed_greeting:
                raise BossElectronError(f"forbidden_card_open_target:contains_greeting:{dname}")
            if dname in FORBIDDEN_DESTRUCTIVE_NAMES:
                raise BossElectronError(f"forbidden_card_open_target:contains_destructive:{dname}")


def resolve_card_open_target(
    card_or_element: RecommendCard | Any,
    *,
    walker: Any = None,
    greeting_names: tuple[str, ...] = GREETING_BUTTON_NAMES,
) -> Any | None:
    """Resolve the real clickable child node inside a recommend card to open its electronic resume.

    Live BOSS Electron v1.7.5.1078 RawView card structure:
    - Outer card ``Group`` (depth 0): ``LegacyDefaultAction == "点击祖先实体"`` (no direct click handler!)
    - Direct child 0 ``Group`` (depth 1): ``LegacyDefaultAction == "点击"``, contains candidate avatar
      ``Image`` + candidate ``Text`` nodes and ZERO ``Button`` descendants -> real click target!
    - Direct child 1 ``Group`` (depth 1): right action bar containing small icon ``Group``s and
      ``Button("打招呼"/"继续沟通")`` -> strictly forbidden!
    """
    if isinstance(card_or_element, RecommendCard):
        card_root = card_or_element.element
        action_button = card_or_element.action_button
        preset_target = card_or_element.open_target
        if _is_live_element(preset_target) and preset_target is not card_root:
            try:
                assert_safe_card_open_target(
                    preset_target,
                    card_root=card_root,
                    action_button=action_button,
                    walker=walker,
                    greeting_names=greeting_names,
                )
                return preset_target
            except BossElectronError:
                pass
    else:
        card_root = card_or_element
        action_button = None

    if not _is_live_element(card_root):
        return None

    forbidden_names = set(greeting_names) | set(FORBIDDEN_DESTRUCTIVE_NAMES)

    def _is_disallowed(node: Any, descendants: list[Any]) -> bool:
        if action_button is not None and node is action_button:
            return True
        ct = _element_control_type(node)
        name = _element_name(node).strip()
        if ct == CT_BUTTON or name in forbidden_names:
            return True
        for desc in descendants:
            if action_button is not None and desc is action_button:
                return True
            dct = _element_control_type(desc)
            dname = _element_name(desc).strip()
            if dct == CT_BUTTON or dname in forbidden_names:
                return True
        return False

    def _content_stats(node: Any, descendants: list[Any]) -> tuple[bool, int, int]:
        nct = _element_control_type(node)
        nname = _element_name(node).strip()
        has_img = (nct == CT_IMAGE) or any(_element_control_type(d) == CT_IMAGE for d in descendants)
        text_cnt = (1 if (nct in (CT_TEXT, CT_HYPERLINK) and nname) else 0) + sum(
            1 for d in descendants if _element_control_type(d) in (CT_TEXT, CT_HYPERLINK) and _element_name(d).strip()
        )
        b = _element_bounds(node)
        area = max(0, b["width"]) * max(0, b["height"])
        return has_img, text_cnt, area

    def _is_direct_click(node: Any) -> bool:
        action = _element_legacy_default_action(node).strip().lower()
        return action in CLICKABLE_CARD_OPEN_ACTIONS

    # Tier 1: direct child clickable candidate-body container (matches 15/15 live BOSS cards)
    direct_children = iter_raw_children(card_root, walker)
    safe_subtrees: list[Any] = []
    tier1_scored: list[tuple[tuple[int, int, int, int], Any]] = []
    for child in direct_children:
        descs = iter_raw_descendants(child, walker=walker, max_nodes=200)
        if _is_disallowed(child, descs):
            continue
        safe_subtrees.append(child)
        ct = _element_control_type(child)
        if ct not in (CT_GROUP, CT_HYPERLINK, CT_TEXT):
            continue
        has_img, text_cnt, area = _content_stats(child, descs)
        if _is_direct_click(child) and (has_img or text_cnt > 0):
            score = (
                1 if (has_img and text_cnt > 0) else 0,
                1 if has_img else 0,
                text_cnt,
                area,
            )
            tier1_scored.append((score, child))

    if tier1_scored:
        tier1_scored.sort(key=lambda item: item[0], reverse=True)
        return tier1_scored[0][1]

    # Tier 2: deeper clickable content child strictly inside safe non-action-bar subtrees
    tier2_scored: list[tuple[tuple[int, int, int, int, int, int, int], Any]] = []
    q: deque[tuple[Any, int]] = deque((node, 1) for node in safe_subtrees)
    visited = 0
    while q and visited < 200:
        node, depth = q.popleft()
        visited += 1
        for child in iter_raw_children(node, walker):
            descs = iter_raw_descendants(child, walker=walker, max_nodes=120)
            if _is_disallowed(child, descs):
                continue
            q.append((child, depth + 1))
            ct = _element_control_type(child)
            if ct not in (CT_GROUP, CT_HYPERLINK, CT_TEXT):
                continue
            if not _is_direct_click(child):
                continue
            has_img, text_cnt, area = _content_stats(child, descs)
            if has_img or text_cnt > 0:
                score = (
                    1 if (has_img and text_cnt > 0) else 0,
                    1 if text_cnt > 0 else 0,
                    1 if has_img else 0,
                    1 if ct == CT_HYPERLINK else 0,
                    text_cnt,
                    area,
                    -depth,
                )
                tier2_scored.append((score, child))

    if tier2_scored:
        tier2_scored.sort(key=lambda item: item[0], reverse=True)
        return tier2_scored[0][1]

    # Tier 3: flat mock / legacy card fallback where card_root itself is safe and non-Button
    if _element_control_type(card_root) != CT_BUTTON and _element_name(card_root).strip() not in forbidden_names:
        return card_root
    return None


def dispatch_uia3_action(element: Any) -> dict[str, Any]:
    """Dispatch UIA3 action with LegacyIAccessiblePattern (10018) first -> InvokePattern (10000)."""
    if element is None:
        raise BossElectronError("uia3_target_element_none")
    assert_safe_action_target(element)

    legacy_err = None
    try:
        pat = element.GetCurrentPattern(PAT_LEGACY)
        if pat is not None:
            # QueryInterface if real comtypes pointer, or call directly on mock/interface
            if hasattr(pat, "DoDefaultAction"):
                pat.DoDefaultAction()
            else:
                import comtypes.gen.UIAutomationClient as U

                pat.QueryInterface(U.IUIAutomationLegacyIAccessiblePattern).DoDefaultAction()
            return {"ok": True, "pattern": "LegacyIAccessiblePattern", "pattern_id": PAT_LEGACY}
    except Exception as exc:
        legacy_err = str(exc)

    try:
        pat = element.GetCurrentPattern(PAT_INVOKE)
        if pat is not None:
            if hasattr(pat, "Invoke"):
                pat.Invoke()
            else:
                import comtypes.gen.UIAutomationClient as U

                pat.QueryInterface(U.IUIAutomationInvokePattern).Invoke()
            return {
                "ok": True,
                "pattern": "InvokePattern",
                "pattern_id": PAT_INVOKE,
                "legacy_fallback_reason": legacy_err,
            }
    except Exception as exc:
        raise BossElectronError(
            f"uia3_action_dispatch_failed:legacy={legacy_err};invoke={exc}"
        ) from None

    raise BossElectronError(f"uia3_no_supported_action_pattern:legacy={legacy_err}")


def scroll_element_into_view(
    element: Any,
    *,
    fallback_scroller: Any = None,
) -> dict[str, Any]:
    """Scroll an element into view via Gate 0.5 ScrollItemPattern (10017) first.

    Gate 0.5 verified that Layer 1/2 BOSS Electron nodes report 0% ScrollPattern
    support and 100% ScrollItemPattern support. ScrollPattern is retained only
    as an explicit opt-in fallback when ``fallback_scroller`` is supplied.
    """
    if element is None:
        raise BossElectronError("uia3_scroll_target_none")

    scroll_item_err = None
    try:
        pat = element.GetCurrentPattern(PAT_SCROLL_ITEM)
        if pat is not None:
            if hasattr(pat, "ScrollIntoView"):
                pat.ScrollIntoView()
            else:
                import comtypes.gen.UIAutomationClient as U

                pat.QueryInterface(U.IUIAutomationScrollItemPattern).ScrollIntoView()
            return {
                "ok": True,
                "pattern": "ScrollItemPattern",
                "pattern_id": PAT_SCROLL_ITEM,
            }
    except Exception as exc:
        scroll_item_err = str(exc)

    if fallback_scroller is not None:
        try:
            pat = fallback_scroller.GetCurrentPattern(PAT_SCROLL)
            if pat is not None:
                if hasattr(pat, "Scroll"):
                    pat.Scroll(2, 4)  # ScrollAmount_NoAmount, ScrollAmount_LargeIncrement
                else:
                    import comtypes.gen.UIAutomationClient as U

                    pat.QueryInterface(U.IUIAutomationScrollPattern).Scroll(2, 4)
                return {
                    "ok": True,
                    "pattern": "ScrollPattern",
                    "pattern_id": PAT_SCROLL,
                    "scroll_item_fallback_reason": scroll_item_err,
                }
        except Exception as exc:
            raise BossElectronError(
                f"uia3_scroll_failed:scroll_item={scroll_item_err};scroll={exc}"
            ) from None

    raise BossElectronError(f"uia3_scroll_item_unavailable:{scroll_item_err}")


# ------------------------------------------------------------------ Gate 0.5 Three-Layer & RawViewWalker Semantics

def classify_document_layers(docs: list[DocumentInfo]) -> DocumentLayers:
    """Classify discovered UIA3 Documents into Gate 0.5 Layer 0 / Layer 1 / Layer 2."""
    layers = DocumentLayers()
    for doc in docs:
        url = doc.url or ""
        if WORKBENCH_SHELL_RE.search(url) or LOGIN_ROUTE_RE.search(url):
            if layers.shell is None or WORKBENCH_SHELL_RE.search(url):
                layers.shell = doc
            continue
        if BOSS_RESUME_URL_RE.match(url):
            layers.resume_frame = doc
            continue
        if BOSS_RECOMMEND_FRAME_URL_RE.match(url):
            layers.recommend_frame = doc
            continue
        if (
            BOSS_CLIENT_HOST_URL_RE.match(url)
            or BOSS_RECOMMEND_HOST_URL_RE.match(url)
            or BOSS_CHAT_URL_RE.match(url)
        ):
            layers.client_host = doc
            continue
        if BOSS_BUSINESS_URL_RE.match(url):
            layers.other_frames.append(doc)

    # Determine active business module from Layer 1 client_host (or Layer 2 fallback)
    if layers.client_host is not None:
        host_url = layers.client_host.url or ""
        matched = "other"
        for mod_name, pattern in CLIENT_MODULE_PATTERNS:
            if pattern.match(host_url):
                matched = mod_name
                break
        layers.active_module = matched
    elif layers.recommend_frame is not None:
        layers.active_module = "recommend"
    elif layers.shell is not None and LOGIN_ROUTE_RE.search(layers.shell.url or ""):
        layers.active_module = "login"
    return layers


def _is_live_element(element: Any) -> bool:
    """Safe null-check for both Python mocks and comtypes UIA COM pointers."""
    if element is None:
        return False
    try:
        return bool(element)
    except Exception:
        return True


def _element_prop(element: Any, attr: str, default: Any = None) -> Any:
    try:
        val = getattr(element, attr)
        return default if val is None else val
    except Exception:
        return default


def _element_control_type(element: Any) -> int:
    raw = _element_prop(element, "CurrentControlType", 0)
    if isinstance(raw, str):
        for ct_id, ct_name in CONTROL_TYPE_NAMES.items():
            if ct_name.lower() == raw.lower():
                return ct_id
        return 0
    try:
        return int(raw)
    except Exception:
        return 0


def _element_name(element: Any) -> str:
    return str(_element_prop(element, "CurrentName", "") or "")


def _element_automation_id(element: Any) -> str:
    return str(_element_prop(element, "CurrentAutomationId", "") or "")


def _element_is_offscreen(element: Any) -> bool:
    return bool(_element_prop(element, "CurrentIsOffscreen", False))


def _element_bounds(element: Any) -> dict[str, int]:
    rect = _element_prop(element, "CurrentBoundingRectangle", None)
    if rect is None:
        return {"x": 0, "y": 0, "width": 0, "height": 0}
    if isinstance(rect, dict):
        return {
            "x": int(rect.get("x", rect.get("left", 0))),
            "y": int(rect.get("y", rect.get("top", 0))),
            "width": int(rect.get("width", max(0, int(rect.get("right", 0)) - int(rect.get("left", 0))))),
            "height": int(rect.get("height", max(0, int(rect.get("bottom", 0)) - int(rect.get("top", 0))))),
        }
    left = int(getattr(rect, "left", 0))
    top = int(getattr(rect, "top", 0))
    right = int(getattr(rect, "right", left))
    bottom = int(getattr(rect, "bottom", top))
    return {"x": left, "y": top, "width": max(0, right - left), "height": max(0, bottom - top)}


def _element_legacy_default_action(element: Any) -> str:
    try:
        pat = element.GetCurrentPattern(PAT_LEGACY)
        if pat is None:
            return ""
        if hasattr(pat, "CurrentDefaultAction"):
            return str(pat.CurrentDefaultAction or "")
        import comtypes.gen.UIAutomationClient as U

        legacy = pat.QueryInterface(U.IUIAutomationLegacyIAccessiblePattern)
        return str(legacy.CurrentDefaultAction or "")
    except Exception:
        return ""


def _element_value(element: Any) -> str:
    try:
        pat = element.GetCurrentPattern(PAT_VALUE)
        if pat is not None:
            if hasattr(pat, "CurrentValue"):
                return str(pat.CurrentValue or "")
            import comtypes.gen.UIAutomationClient as U

            vp = pat.QueryInterface(U.IUIAutomationValuePattern)
            return str(vp.CurrentValue or "")
    except Exception:
        pass
    try:
        val = element.GetCurrentPropertyValue(30045)
        if isinstance(val, str):
            return val
    except Exception:
        pass
    return ""


def _supports_scroll_item(element: Any) -> bool:
    try:
        pat = element.GetCurrentPattern(PAT_SCROLL_ITEM)
        return pat is not None
    except Exception:
        return False


def iter_raw_children(element: Any, walker: Any = None) -> list[Any]:
    """Iterate direct children via UIA3 RawViewWalker (zero CSS ClassName reliance).

    Handles the comtypes empty-COM-pointer quirk via ``_is_live_element()``.
    When ``walker`` is None (e.g. offline mock trees), falls back to inspecting
    ``element.raw_children`` or ``element.children``.
    """
    if not _is_live_element(element):
        return []
    if walker is not None:
        out: list[Any] = []
        try:
            child = walker.GetFirstChildElement(element)
        except Exception:
            return out
        guard = 0
        while _is_live_element(child) and guard < 2000:
            out.append(child)
            guard += 1
            try:
                child = walker.GetNextSiblingElement(child)
            except Exception:
                break
        return out
    for attr in ("raw_children", "children"):
        kids = getattr(element, attr, None)
        if kids is not None:
            return [c for c in kids if _is_live_element(c)]
    return []


def iter_raw_descendants(root: Any, *, walker: Any = None, max_nodes: int = 4000) -> list[Any]:
    """Breadth-first RawView traversal under ``root`` (excluding ``root`` itself)."""
    if not _is_live_element(root):
        return []
    result: list[Any] = []
    q: deque[Any] = deque(iter_raw_children(root, walker))
    while q and len(result) < max_nodes:
        node = q.popleft()
        result.append(node)
        for child in iter_raw_children(node, walker):
            q.append(child)
    return result


def find_element_by_automation_id(
    root: Any,
    automation_id: str,
    *,
    walker: Any = None,
    control_types: tuple[int, ...] | None = None,
    max_nodes: int = 4000,
) -> Any | None:
    """Locate a node by stable HTML ``id`` exposed via RawView ``CurrentAutomationId``."""
    if not _is_live_element(root) or not automation_id:
        return None
    q: deque[Any] = deque([root])
    visited = 0
    while q and visited < max_nodes:
        node = q.popleft()
        visited += 1
        if _element_automation_id(node) == automation_id:
            if control_types is None or _element_control_type(node) in control_types:
                return node
        for child in iter_raw_children(node, walker):
            q.append(child)
    return None


def find_element_by_automation_id_prefix(
    root: Any,
    prefix: str,
    *,
    walker: Any = None,
    control_types: tuple[int, ...] | None = None,
    max_nodes: int = 4000,
) -> Any | None:
    """Locate a node whose RawView ``CurrentAutomationId`` starts with ``prefix``."""
    if not _is_live_element(root) or not prefix:
        return None
    q: deque[Any] = deque([root])
    visited = 0
    while q and visited < max_nodes:
        node = q.popleft()
        visited += 1
        if _element_automation_id(node).startswith(prefix):
            if control_types is None or _element_control_type(node) in control_types:
                return node
        for child in iter_raw_children(node, walker):
            q.append(child)
    return None


def extract_resume_overlay(
    recommend_doc_element: Any,
    resume_doc_element: Any = None,
    *,
    walker: Any = None,
    resume_doc_url: str = "",
    greeting_names: tuple[str, ...] = GREETING_BUTTON_NAMES,
) -> ResumeOverlay | None:
    """Extract Gate 0.6 electronic resume overlay controls via RawViewWalker.

    Handles both:
    - ``Group(AutomationId="boss-dynamic-dialog-*")`` inside Layer 2 ``recommend_frame``
    - Embedded ``Document`` (``/web/frame/c-resume/``) and ``Image/Group(AutomationId="resume")``
    - Right sidebar CTA ``Button("打招呼" / "继续沟通" / ...)``
    - Unnamed ``RawView`` ``Group`` controls for ``关闭`` (top-right), ``下一位`` (mid-right),
      and ``上一位`` (mid-left), plus named ``Button`` fallback
    - Optional coworker progress/record tab & text nodes in the right sidebar
    """
    dialog = find_element_by_automation_id_prefix(
        recommend_doc_element,
        RESUME_DIALOG_AUTOMATION_ID_PREFIX,
        walker=walker,
        control_types=(CT_GROUP,),
    )
    if not _is_live_element(dialog):
        return None

    dialog_aid = _element_automation_id(dialog)
    dialog_bounds = _element_bounds(dialog)
    dx = dialog_bounds["x"]
    dy = dialog_bounds["y"]
    dw = max(1, dialog_bounds["width"])
    dh = max(1, dialog_bounds["height"])

    allowed_greeting = set(greeting_names)
    coworker_tab_set = set(COWORKER_TAB_NAMES)

    found_resume_doc = resume_doc_element if _is_live_element(resume_doc_element) else None
    found_resume_url = resume_doc_url
    resume_canvas = None
    resume_canvas_group = None
    greeting_btn = None
    greeting_name = ""
    close_btn = None
    next_btn = None
    prev_btn = None
    close_geom_candidate = None
    next_geom_candidate = None
    prev_geom_candidate = None
    coworker_tab = None
    coworker_tab_name = ""
    coworker_texts: list[str] = []
    sidebar_texts: list[str] = []

    def _is_within_dialog(b: dict[str, int]) -> bool:
        return b["width"] > 0 and b["height"] > 0

    for desc in iter_raw_descendants(dialog, walker=walker, max_nodes=600):
        ct = _element_control_type(desc)
        aid = _element_automation_id(desc)
        name = _element_name(desc).strip()
        b = _element_bounds(desc)
        off = _element_is_offscreen(desc)

        if ct == CT_DOCUMENT and found_resume_doc is None:
            val = _element_value(desc)
            if not val or BOSS_RESUME_URL_RE.match(val):
                found_resume_doc = desc
                if val and not found_resume_url:
                    found_resume_url = val

        if aid == RESUME_CANVAS_AUTOMATION_ID:
            if ct == CT_IMAGE and resume_canvas is None:
                resume_canvas = desc
            elif ct == CT_GROUP and resume_canvas_group is None:
                resume_canvas_group = desc

        if ct == CT_BUTTON:
            if name in allowed_greeting and greeting_btn is None:
                greeting_btn = desc
                greeting_name = name
            elif name in ("关闭", "×") and close_btn is None:
                close_btn = desc
            elif name == "下一位" and next_btn is None:
                next_btn = desc
            elif name == "上一位" and prev_btn is None:
                prev_btn = desc

        # Coworker tab / sidebar texts (strictly excluding destructive button labels)
        if name and ct in (CT_TAB_ITEM, CT_TEXT, CT_BUTTON, CT_LIST_ITEM, CT_GROUP):
            if name in coworker_tab_set and coworker_tab is None:
                coworker_tab = desc
                coworker_tab_name = name
            rel_x = (b["x"] - dx) / dw if _is_within_dialog(b) else 0.0
            if rel_x >= 0.58 and not off and ct == CT_TEXT and name not in FORBIDDEN_DESTRUCTIVE_NAMES:
                sidebar_texts.append(name)
                if any(
                    k in name
                    for k in ("同事", "沟通", "向Ta发起沟通", "向 Ta 发起沟通", "暂无", "天前", "小时前", "昨天", "今天")
                ):
                    coworker_texts.append(name)

        # Gate 0.6 unnamed RawView Group relative-geometry detection for close / next / prev
        if ct == CT_GROUP and not off and not name and _is_within_dialog(b):
            action = _element_legacy_default_action(desc)
            if action == "点击":
                rel_x = (b["x"] - dx) / dw
                rel_y = (b["y"] - dy) / dh
                bw, bh = b["width"], b["height"]
                if 20 <= bw <= 80 and 20 <= bh <= 80 and rel_x >= 0.90 and rel_y <= 0.12:
                    if close_geom_candidate is None:
                        close_geom_candidate = desc
                elif 24 <= bw <= 96 and 24 <= bh <= 96 and rel_x >= 0.90 and 0.35 <= rel_y <= 0.65:
                    if next_geom_candidate is None:
                        next_geom_candidate = desc
                elif 24 <= bw <= 96 and 24 <= bh <= 96 and rel_x <= 0.08 and 0.35 <= rel_y <= 0.65:
                    if prev_geom_candidate is None:
                        prev_geom_candidate = desc

    # If resume_doc_element was passed separately and canvas wasn't inside dialog walk, search it directly
    if resume_canvas is None and _is_live_element(found_resume_doc):
        canvas_img = find_element_by_automation_id(
            found_resume_doc,
            RESUME_CANVAS_AUTOMATION_ID,
            walker=walker,
            control_types=(CT_IMAGE,),
            max_nodes=200,
        )
        if _is_live_element(canvas_img):
            resume_canvas = canvas_img
        elif resume_canvas_group is None:
            resume_canvas_group = find_element_by_automation_id(
                found_resume_doc,
                RESUME_CANVAS_AUTOMATION_ID,
                walker=walker,
                control_types=(CT_GROUP,),
                max_nodes=200,
            )

    chosen_canvas = resume_canvas if _is_live_element(resume_canvas) else resume_canvas_group
    doc_bounds = _element_bounds(found_resume_doc) if _is_live_element(found_resume_doc) else {}
    canvas_bounds = _element_bounds(chosen_canvas) if _is_live_element(chosen_canvas) else {}

    return ResumeOverlay(
        dialog_element=dialog,
        dialog_automation_id=dialog_aid,
        dialog_bounds=dialog_bounds,
        resume_doc_element=found_resume_doc,
        resume_doc_url=found_resume_url,
        resume_doc_bounds=doc_bounds,
        resume_canvas_element=chosen_canvas,
        resume_canvas_bounds=canvas_bounds,
        greeting_button=greeting_btn,
        greeting_button_name=greeting_name,
        greeted=bool(greeting_name and greeting_name != "打招呼"),
        close_button=close_btn if close_btn is not None else close_geom_candidate,
        next_button=next_btn if next_btn is not None else next_geom_candidate,
        prev_button=prev_btn if prev_btn is not None else prev_geom_candidate,
        coworker_tab=coworker_tab,
        coworker_tab_name=coworker_tab_name,
        coworker_texts=coworker_texts,
        sidebar_texts=sidebar_texts,
    )


def extract_recommend_cards(
    recommend_doc_element: Any,
    *,
    walker: Any = None,
    greeting_names: tuple[str, ...] = GREETING_BUTTON_NAMES,
) -> list[RecommendCard]:
    """Extract candidate cards from Layer 2 ``recommend-list`` using Gate 0.5 RawView rules.

    Contract locked in Gate 0.5:
    - Anchor on ``Group(AutomationId="recommend-list")`` -> direct child ``List``
    - Iterate each direct child ``ListItem`` (row)
    - Drill into each direct child ``Group`` of ``ListItem`` (handles 2-column grid where
      1 ``ListItem`` contains 2 side-by-side candidate ``Group`` cards)
    - Keep only real candidate cards containing both a descendant ``Image`` and a
      descendant ``Button`` whose ``CurrentName`` is in ``greeting_names`` (automatically
      filters ad/guide rows and empty right-hand grid slots without CSS ClassName).
    """
    container = find_element_by_automation_id(
        recommend_doc_element,
        "recommend-list",
        walker=walker,
        control_types=(CT_GROUP,),
    )
    if not _is_live_element(container):
        return []

    list_node = None
    for child in iter_raw_children(container, walker):
        if _element_control_type(child) == CT_LIST:
            list_node = child
            break
    if not _is_live_element(list_node):
        return []

    allowed_names = set(greeting_names)
    cards: list[RecommendCard] = []
    row_index = 0
    for row in iter_raw_children(list_node, walker):
        if _element_control_type(row) != CT_LIST_ITEM:
            continue
        direct_groups = [c for c in iter_raw_children(row, walker) if _element_control_type(c) == CT_GROUP]
        candidate_groups = direct_groups if direct_groups else [row]
        for card_index, group in enumerate(candidate_groups):
            has_image = False
            action_btn = None
            action_name = ""
            texts: list[str] = []
            for desc in iter_raw_descendants(group, walker=walker, max_nodes=200):
                ct = _element_control_type(desc)
                if ct == CT_IMAGE:
                    has_image = True
                elif ct == CT_BUTTON:
                    name = _element_name(desc).strip()
                    if name in allowed_names and action_btn is None:
                        action_btn = desc
                        action_name = name
                elif ct == CT_TEXT:
                    txt = _element_name(desc).strip()
                    if txt:
                        texts.append(txt)
            if has_image and action_btn is not None:
                open_target = resolve_card_open_target(
                    group,
                    walker=walker,
                    greeting_names=greeting_names,
                )
                cards.append(
                    RecommendCard(
                        row_index=row_index,
                        card_index=card_index,
                        element=group,
                        action_button=action_btn,
                        action_name=action_name,
                        greeted=action_name != "打招呼",
                        is_offscreen=_element_is_offscreen(group) or _element_is_offscreen(row),
                        bounds=_element_bounds(group),
                        texts=texts,
                        scroll_item_supported=_supports_scroll_item(group) or _supports_scroll_item(row),
                        open_target=open_target,
                    )
                )
        row_index += 1
    return cards


def extract_recommend_header(
    recommend_doc_element: Any,
    *,
    walker: Any = None,
) -> dict[str, Any]:
    """Extract sub-tabs, current job selector, and filter button from ``headerWrap``."""
    header = find_element_by_automation_id(
        recommend_doc_element,
        "headerWrap",
        walker=walker,
        control_types=(CT_GROUP,),
    )
    if not _is_live_element(header):
        return {
            "found": False,
            "header_element": None,
            "sub_tabs": [],
            "job_selector": None,
            "current_job_title": "",
            "filter_button": None,
        }

    sub_tabs: list[dict[str, Any]] = []
    job_selector = None
    job_selector_width = 0
    current_job_title = ""
    filter_button = None

    for desc in iter_raw_descendants(header, walker=walker, max_nodes=300):
        ct = _element_control_type(desc)
        if ct == CT_LIST and not sub_tabs:
            for item in iter_raw_children(desc, walker):
                if _element_control_type(item) == CT_LIST_ITEM:
                    label = _element_name(item).strip()
                    if not label:
                        txts = [
                            _element_name(n).strip()
                            for n in iter_raw_descendants(item, walker=walker, max_nodes=20)
                            if _element_control_type(n) == CT_TEXT and _element_name(n).strip()
                        ]
                        label = "".join(txts)
                    sub_tabs.append({"name": label, "element": item})
        elif ct == CT_GROUP:
            b = _element_bounds(desc)
            action = _element_legacy_default_action(desc)
            if action == "点击":
                child_texts = [
                    _element_name(n).strip()
                    for n in iter_raw_descendants(desc, walker=walker, max_nodes=30)
                    if _element_control_type(n) == CT_TEXT and _element_name(n).strip()
                ]
                if "筛选" in child_texts and filter_button is None:
                    filter_button = desc
                if b["width"] > 300 and b["width"] > job_selector_width and child_texts:
                    job_selector = desc
                    job_selector_width = b["width"]
                    current_job_title = max(child_texts, key=len)

    return {
        "found": True,
        "header_element": header,
        "sub_tabs": sub_tabs,
        "job_selector": job_selector,
        "current_job_title": current_job_title,
        "filter_button": filter_button,
    }


def extract_left_nav(
    client_host_doc_element: Any,
    *,
    walker: Any = None,
) -> dict[str, Any]:
    """Locate verified Layer 1 left navigation controls (zero CSS ClassName)."""
    nav: dict[str, Any] = {
        "nav_chat": None,
        "nav_recommend": None,
        "nav_search": None,
        "nav_jobs": None,
    }
    if not _is_live_element(client_host_doc_element):
        return nav

    search_list = find_element_by_automation_id(
        client_host_doc_element,
        "menu-geeksearch",
        walker=walker,
    )
    if _is_live_element(search_list):
        for desc in iter_raw_descendants(search_list, walker=walker, max_nodes=30):
            if _element_control_type(desc) == CT_HYPERLINK:
                nav["nav_search"] = desc
                break

    for desc in iter_raw_descendants(client_host_doc_element, walker=walker, max_nodes=400):
        if _element_control_type(desc) != CT_HYPERLINK:
            continue
        name = _element_name(desc).strip()
        href = _element_value(desc).strip()
        if nav["nav_chat"] is None and (BOSS_CHAT_URL_RE.match(href) or name in ("消息", "沟通")):
            nav["nav_chat"] = desc
        elif nav["nav_recommend"] is None and (
            BOSS_RECOMMEND_HOST_URL_RE.match(href) or name in ("推荐", "推荐牛人")
        ):
            nav["nav_recommend"] = desc
        elif nav["nav_jobs"] is None and (
            "/web/client/job/list" in href.lower() or name in ("职位", "职位管理")
        ):
            nav["nav_jobs"] = desc
        elif nav["nav_search"] is None and name in ("搜索", "搜索牛人"):
            nav["nav_search"] = desc

    return nav


def recover_boss_job_title(
    accessible_name: str,
    trailing_texts: list[str] | None = None,
) -> str:
    """Recover full BOSS job title from duplicated/ellipsized accessibility names."""
    name = str(accessible_name or "").strip()
    if not name:
        return ""
    suffix = "".join(str(t).strip() for t in (trailing_texts or []) if str(t).strip())
    if suffix and name != suffix and name.endswith(suffix):
        trimmed = name[: -len(suffix)].rstrip()
        if trimmed:
            name = trimmed
    if "…" not in name:
        return name.strip()
    before = name.split("…", 1)[0].strip()
    candidates = []
    for start in range(1, len(before)):
        tail = before[start:]
        if before.startswith(tail):
            candidates.append(start)
    if len(candidates) == 1:
        return before[: candidates[0]].strip()
    return before or name.strip()


def _build_published_job_summary(
    *,
    city: str = "",
    salary: str = "",
    company: str = "",
    status_label: str = "",
) -> str:
    parts = [p for p in (city, salary, company, status_label) if p]
    return " · ".join(parts)


def parse_boss_published_job_card(texts: list[str]) -> dict[str, Any] | None:
    """Parse one BOSS Job Management card exposed as ordered UIA3 accessibility texts."""
    values = [str(v).strip() for v in (texts or []) if str(v).strip()]
    if len(values) < 2:
        return None
    title = values[0]
    if not title or title in _BOSS_JOB_DROPDOWN_IGNORE:
        return None

    offset = 1
    is_collective = False
    if offset < len(values) and values[offset] == "集":
        is_collective = True
        offset += 1

    status = "unknown"
    status_label = "在招"
    if any(v in ("开放中", "招聘中") for v in values) or re.search(r"[（(](?:开放中|招聘中)[)）]", title):
        status = "active"
        status_label = "开放中"
    elif any(v in ("已关闭", "已下线") for v in values) or re.search(r"[（(](?:关闭|已关闭)[)）]", title):
        status = "inactive"
        status_label = "已关闭"
    elif any(v in ("审核中", "待开放") for v in values):
        status = "unknown"
        status_label = next(v for v in values if v in ("审核中", "待开放"))

    salary = ""
    experience = ""
    for val in values[offset:]:
        if not salary:
            m_sal = _BOSS_SALARY_RE.search(val)
            if m_sal:
                salary = m_sal.group(0).strip()
        if not experience and _BOSS_EXPERIENCE_RE.search(val):
            experience = val

    # Standard BOSS Job Management order (verified in boss-recruiting native_uia.parse_job_card_texts):
    # [title, ('集'?,) company, city, ..., status]
    meta_tokens = [
        v
        for v in values[offset:]
        if v not in ("开放中", "招聘中", "已关闭", "已下线", "审核中", "待开放", "编辑", "关闭", "刷新", "分享", "置顶", "查看牛人", "沟通", "更多")
        and v != salary
        and v != experience
        and not re.fullmatch(r"\d+", v)
    ]
    company = ""
    city = ""
    if len(meta_tokens) >= 2:
        company = meta_tokens[0]
        city = meta_tokens[1]
    elif len(meta_tokens) == 1:
        token = meta_tokens[0]
        if len(token) <= 6 and not any(k in token for k in ("公司", "科技", "电子", "制造", "集团", "半导体")):
            city = token
        else:
            company = token

    if status == "unknown" and (salary or city or company):
        status = "active"
        status_label = "开放中"

    # Must have at least one real job-card signal to avoid scraping nav/header chrome.
    if not (salary or city or company or status in ("active", "inactive")):
        return None

    clean_title = re.sub(r"\s*[（(](?:关闭|已关闭|开放中|招聘中)[)）]\s*$", "", title).strip() or title
    return {
        "key": f"boss:{clean_title}",
        "title": clean_title,
        "raw_title": title,
        "company": company,
        "city": city,
        "salary": salary,
        "experience": experience,
        "is_collective": is_collective,
        "status": status,
        "status_label": status_label,
        "summary": _build_published_job_summary(
            city=city,
            salary=salary,
            company=company,
            status_label=status_label,
        ),
        "source": "job_management",
    }


def parse_boss_job_dropdown_option(
    text: str,
    trailing_texts: list[str] | None = None,
    *,
    source: str = "recommend_dropdown",
) -> dict[str, Any] | None:
    """Parse a job option from BOSS Recommend/Data-Recruit job selector dropdown."""
    recovered = recover_boss_job_title(text, trailing_texts)
    if not recovered:
        return None
    normalized = " ".join(recovered.split())
    if normalized in _BOSS_JOB_DROPDOWN_IGNORE:
        return None
    if len(normalized) < 2 or len(normalized) > 120:
        return None

    closed = bool(re.search(r"[（(](?:关闭|已关闭)[)）]", normalized))
    status = "inactive" if closed else "active"
    status_label = "已关闭" if closed else "开放中"

    salary = ""
    m_sal = _BOSS_SALARY_RE.search(normalized)
    if m_sal:
        salary = m_sal.group(0).strip()

    without_sal = _BOSS_SALARY_RE.sub("", normalized).strip()
    without_status = re.sub(r"\s*[（(](?:关闭|已关闭|开放中|招聘中)[)）]\s*$", "", without_sal).strip()
    parts = [p for p in re.split(r"[\s·|/]+", without_status) if p]
    city = ""
    title = without_status
    if len(parts) >= 2 and 2 <= len(parts[-1]) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", parts[-1]):
        # Common BOSS dropdown format: "<职位名> <城市> <薪资>" e.g. "数控车床操作工 苏州 7-9K"
        if parts[-1] not in ("工程师", "操作工", "质检员", "主管", "经理", "专员", "助理", "实习生", "普工", "技工"):
            city = parts[-1]
            title = " ".join(parts[:-1]).strip() or without_status

    title = title.strip()
    if not title or title in _BOSS_JOB_DROPDOWN_IGNORE:
        return None

    return {
        "key": f"boss:{title}",
        "title": title,
        "raw_title": normalized,
        "company": "",
        "city": city,
        "salary": salary,
        "experience": "",
        "is_collective": False,
        "status": status,
        "status_label": status_label,
        "summary": _build_published_job_summary(
            city=city,
            salary=salary,
            status_label=status_label,
        ),
        "source": source,
    }


def extract_boss_account_name(
    doc_element: Any,
    *,
    walker: Any = None,
) -> str:
    """Best-effort read of the logged-in BOSS recruiter display name from Layer 1/2 docs."""
    if not _is_live_element(doc_element):
        return ""
    ignored = {"更多", "全部职位", "今日数据", "消息", "沟通", "推荐", "推荐牛人", "搜索", "职位", "职位管理", "招聘数据"}
    for desc in iter_raw_descendants(doc_element, walker=walker, max_nodes=350):
        cls = str(_element_prop(desc, "CurrentClassName", "") or "")
        if "ui-dropmenu-label" in cls.split() and not _element_is_offscreen(desc):
            txts = [
                _element_name(n).strip()
                for n in iter_raw_descendants(desc, walker=walker, max_nodes=12)
                if _element_control_type(n) == CT_TEXT and _element_name(n).strip()
            ]
            if len(txts) == 1 and txts[0] not in ignored:
                return txts[0]
            nm = _element_name(desc).strip()
            if nm and nm not in ignored and len(nm) <= 20:
                return nm
    return ""


def extract_published_jobs_from_document(
    doc_element: Any,
    *,
    walker: Any = None,
    doc_url: str = "",
) -> list[dict[str, Any]]:
    """Extract published BOSS jobs from a Job Management or Recommend/Data-Recruit UIA3 document."""
    if not _is_live_element(doc_element):
        return []

    url_lower = str(doc_url or "").lower()
    is_job_list = bool(BOSS_JOB_LIST_URL_RE.match(url_lower)) or "/job/list" in url_lower
    cards_by_title: dict[str, dict[str, Any]] = {}

    def _record(item: dict[str, Any] | None) -> None:
        if not item or not item.get("title"):
            return
        title = item["title"]
        prev = cards_by_title.get(title)
        if prev is None:
            cards_by_title[title] = item
        else:
            # Prefer active record or richer metadata (salary/city/company)
            prev_score = (2 if prev.get("status") == "active" else 0) + sum(
                1 for f in ("salary", "city", "company") if prev.get(f)
            )
            cur_score = (2 if item.get("status") == "active" else 0) + sum(
                1 for f in ("salary", "city", "company") if item.get(f)
            )
            if cur_score > prev_score:
                cards_by_title[title] = item

    # Pass 1: Job Management cards (works with both ClassName and pure MSAA Proxy semantic trees)
    if is_job_list or not url_lower:
        for desc in iter_raw_descendants(doc_element, walker=walker, max_nodes=1600):
            ct = _element_control_type(desc)
            if ct not in (CT_LIST_ITEM, CT_GROUP):
                continue
            if _element_is_offscreen(desc):
                continue
            cls = str(_element_prop(desc, "CurrentClassName", "") or "")
            is_known_card = "job-item-container" in cls.split()
            child_texts = [
                _element_name(n).strip()
                for n in iter_raw_descendants(desc, walker=walker, max_nodes=35)
                if _element_control_type(n) == CT_TEXT and _element_name(n).strip()
            ]
            if not child_texts:
                continue
            has_job_markers = is_known_card or (
                len(child_texts) >= 3
                and (
                    any(m in child_texts for m in ("开放中", "招聘中", "已关闭", "编辑", "查看牛人"))
                    or any(_BOSS_SALARY_RE.search(t) for t in child_texts)
                )
            )
            if has_job_markers:
                _record(parse_boss_published_job_card(child_texts))

    if cards_by_title:
        return list(cards_by_title.values())

    # Pass 2: Open dropdown options (Recommend page job selector or Data Recruit dropdown)
    for desc in iter_raw_descendants(doc_element, walker=walker, max_nodes=1000):
        ct = _element_control_type(desc)
        if ct != CT_LIST_ITEM or _element_is_offscreen(desc):
            continue
        cls = str(_element_prop(desc, "CurrentClassName", "") or "")
        name = _element_name(desc).strip()
        child_texts = [
            _element_name(n).strip()
            for n in iter_raw_descendants(desc, walker=walker, max_nodes=12)
            if _element_control_type(n) == CT_TEXT and _element_name(n).strip()
        ]
        if "ui-select-item" in cls.split() or (name and (_BOSS_SALARY_RE.search(name) or "全部职位" in name)):
            _record(
                parse_boss_job_dropdown_option(
                    name or " ".join(child_texts),
                    child_texts,
                    source="data_recruit_dropdown" if "/data-recruit" in url_lower else "recommend_dropdown",
                )
            )
        elif child_texts and any(_BOSS_SALARY_RE.search(t) for t in child_texts):
            _record(
                parse_boss_job_dropdown_option(
                    " ".join(child_texts),
                    None,
                    source="recommend_dropdown",
                )
            )

    if cards_by_title:
        return list(cards_by_title.values())

    # Pass 3: Recommend header current active job fallback (non-intrusive read-only)
    header = extract_recommend_header(doc_element, walker=walker)
    cur_title = str(header.get("current_job_title") or "").strip()
    if cur_title:
        _record(parse_boss_job_dropdown_option(cur_title, source="recommend_header"))

    return list(cards_by_title.values())


# ------------------------------------------------------------------ Platform Backend Protocol

class PlatformBackend(Protocol):
    def list_boss_processes(self) -> list[ProcessInfo]: ...
    def list_top_windows(self, pids: set[int]) -> list[WindowInfo]: ...
    def list_render_child_hwnds(self, hwnd: int) -> list[int]: ...
    def find_documents_for_hwnd(self, hwnd: int) -> list[DocumentInfo]: ...
    def launch_exe(self, exe_path: Path) -> None: ...
    def capture_print_window_bgra(self, hwnd: int, flags: int = PW_RENDERFULLCONTENT) -> tuple[bytes, int, int]: ...


class Win32BossBackend:
    """Real read-only Win32 + UIA3 COM backend implementing Gate 0 contracts."""

    def __init__(self) -> None:
        self._tls = threading.local()

    def _enable_dpi(self) -> None:
        if os.name != "nt":
            return
        try:
            ctypes.WinDLL("shcore", use_last_error=True).SetProcessDpiAwareness(2)
        except Exception:
            pass
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass

    @staticmethod
    def _ensure_com_initialized() -> None:
        if os.name != "nt":
            return
        try:
            ole32 = ctypes.WinDLL("ole32", use_last_error=True)
            ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
            ole32.CoInitializeEx.restype = ctypes.c_long
            # COINIT_APARTMENTTHREADED (0x2) matches comtypes' default STA model;
            # S_FALSE (1) or RPC_E_CHANGED_MODE (0x80010106) means COM is already initialized on this thread.
            ole32.CoInitializeEx(None, 0x2)
        except Exception:
            pass

    def _get_uia(self) -> Any:
        uia = getattr(self._tls, "uia", None)
        if uia is not None:
            return uia
        self._ensure_com_initialized()
        import sys
        import state_paths

        vendor = state_paths.engine_root() / "_vendor"
        if vendor.is_dir() and str(vendor) not in sys.path:
            sys.path.insert(0, str(vendor))
        import comtypes.client
        try:
            import comtypes.gen.UIAutomationClient as U
        except ImportError:
            comtypes.client.GetModule("UIAutomationCore.dll")
            import comtypes.gen.UIAutomationClient as U

        uia = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
        self._tls.uia = uia
        return uia

    def list_boss_processes(self) -> list[ProcessInfo]:
        if os.name != "nt":
            return []
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        if not snap or snap == wintypes.HANDLE(-1).value:
            return []
        found: list[ProcessInfo] = []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                exe = entry.szExeFile
                if exe.lower() in BOSS_PROCESS_NAMES:
                    pid = int(entry.th32ProcessID)
                    path = self._query_image(kernel32, pid)
                    found.append(ProcessInfo(pid=pid, exe=exe, path=path, ppid=int(entry.th32ParentProcessID)))
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
        return found

    def _query_image(self, kernel32: Any, pid: int) -> str:
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
            return ""
        finally:
            kernel32.CloseHandle(handle)

    def list_top_windows(self, pids: set[int]) -> list[WindowInfo]:
        if os.name != "nt" or not pids:
            return []
        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        fg = int(user32.GetForegroundWindow() or 0)
        cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        result: list[WindowInfo] = []

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        def _cb(hwnd: int, _lparam: int) -> bool:
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) not in pids:
                return True
            cls_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls_buf, len(cls_buf))
            title_buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, title_buf, len(title_buf))
            wr = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(wr))
            dwm = RECT()
            dwm_ok = dwmapi.DwmGetWindowAttribute(
                hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(dwm), ctypes.sizeof(dwm)
            ) == 0
            work_rect = None
            is_primary = True
            monitor_device = ""
            hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
            if hmon:
                mi = MONITORINFOEXW()
                mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
                if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    work_rect = (int(mi.rcWork.left), int(mi.rcWork.top), int(mi.rcWork.right), int(mi.rcWork.bottom))
                    is_primary = bool(mi.dwFlags & MONITORINFOF_PRIMARY)
                    monitor_device = str(mi.szDevice or "")
            dpi = int(user32.GetDpiForWindow(hwnd) or 96)
            result.append(
                WindowInfo(
                    hwnd=int(hwnd),
                    pid=int(pid.value),
                    class_name=cls_buf.value,
                    title=title_buf.value,
                    is_visible=bool(user32.IsWindowVisible(hwnd)),
                    width=int(wr.right - wr.left),
                    height=int(wr.bottom - wr.top),
                    is_iconic=bool(user32.IsIconic(hwnd)),
                    is_zoomed=bool(user32.IsZoomed(hwnd)),
                    is_foreground=int(hwnd) == fg,
                    dpi=dpi,
                    rect=(int(wr.left), int(wr.top), int(wr.right), int(wr.bottom)),
                    dwm_rect=(int(dwm.left), int(dwm.top), int(dwm.right), int(dwm.bottom)) if dwm_ok else None,
                    monitor_work=work_rect,
                    is_on_primary_monitor=is_primary,
                    monitor_device=monitor_device,
                )
            )
            return True

        cb = cb_type(_cb)
        user32.EnumWindows(cb, 0)
        return result

    @staticmethod
    def _enum_direct_render_children(user32: Any, hwnd: int) -> list[int]:
        cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        handles: list[int] = []

        def _cb(child: int, _lparam: int) -> bool:
            if len(handles) >= 64:
                return False
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(child, buf, len(buf))
            if buf.value == RENDER_HOST_CLASS:
                handles.append(int(child))
            return True

        cb = cb_type(_cb)
        user32.EnumChildWindows(int(hwnd), cb, 0)
        return handles

    def list_render_child_hwnds(self, hwnd: int) -> list[int]:
        if os.name != "nt":
            return []
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        handles = self._enum_direct_render_children(user32, int(hwnd))
        if handles:
            return handles

        # When BOSS Electron is occluded in the background on Windows, Chromium reparents
        # LegacyRenderWidgetHostHWND (Chrome_RenderWidgetHostHWND) under a hidden 0x0 same-PID
        # Chrome_WidgetWin_0/1 parking window. Recover those render HWNDs read-only when visible.
        if not bool(user32.IsWindowVisible(int(hwnd))):
            return []
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        target_pid = int(pid.value)
        if not target_pid:
            return []

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        parking_hwnds: list[int] = []

        def _top_cb(top_hwnd: int, _lparam: int) -> bool:
            if int(top_hwnd) == int(hwnd):
                return True
            top_pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(top_hwnd, ctypes.byref(top_pid))
            if int(top_pid.value) != target_pid:
                return True
            if bool(user32.IsWindowVisible(top_hwnd)):
                return True
            cls_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(top_hwnd, cls_buf, len(cls_buf))
            if cls_buf.value not in ALLOWED_WINDOW_CLASSES:
                return True
            wr = RECT()
            if not user32.GetWindowRect(top_hwnd, ctypes.byref(wr)):
                return True
            if (wr.right - wr.left) == 0 and (wr.bottom - wr.top) == 0:
                parking_hwnds.append(int(top_hwnd))
            return True

        cb = cb_type(_top_cb)
        user32.EnumWindows(cb, 0)
        for p_hwnd in parking_hwnds:
            for ch in self._enum_direct_render_children(user32, p_hwnd):
                if ch not in handles:
                    handles.append(ch)
        return handles

    def find_documents_for_hwnd(self, hwnd: int) -> list[DocumentInfo]:
        if os.name != "nt":
            return []
        uia = self._get_uia()
        try:
            root = uia.ElementFromHandle(int(hwnd))
        except Exception:
            return []
        cond = uia.CreatePropertyCondition(30003, CT_DOCUMENT)
        nodes = []
        try:
            if int(root.CurrentControlType) == CT_DOCUMENT:
                nodes.append(root)
        except Exception:
            pass
        try:
            arr = root.FindAll(SCOPE_DESCENDANTS, cond)
            if arr:
                for i in range(int(arr.Length)):
                    nodes.append(arr.GetElement(i))
        except Exception:
            pass

        docs: list[DocumentInfo] = []
        for node in nodes:
            try:
                rid = tuple(int(v) for v in (node.GetRuntimeId() or ()))
            except Exception:
                continue
            url = ""
            try:
                val = node.GetCurrentPropertyValue(30045)
                if isinstance(val, str):
                    url = val
            except Exception:
                pass
            cls_name = ""
            try:
                cls_name = str(node.CurrentClassName or "")
            except Exception:
                pass
            offscreen = False
            try:
                offscreen = bool(node.CurrentIsOffscreen)
            except Exception:
                pass
            provider = ""
            try:
                provider = str(node.GetCurrentPropertyValue(30107) or "")
            except Exception:
                pass
            doc_name = ""
            try:
                doc_name = str(node.CurrentName or "")
            except Exception:
                pass
            doc_auto_id = ""
            try:
                doc_auto_id = str(node.CurrentAutomationId or "")
            except Exception:
                pass
            docs.append(
                DocumentInfo(
                    runtime_id=rid,
                    url=url,
                    source_hwnd=int(hwnd),
                    class_name=cls_name,
                    is_offscreen=offscreen,
                    provider_description=provider,
                    element=node,
                    name=doc_name,
                    automation_id=doc_auto_id,
                )
            )
        return docs

    def get_raw_view_walker(self) -> Any | None:
        if os.name != "nt":
            return None
        return self._get_uia().RawViewWalker

    def list_display_monitors(self) -> list[dict[str, Any]]:
        return list_display_monitors()

    def move_window_to_monitor(self, hwnd: int, target_monitor: dict[str, Any]) -> dict[str, Any]:
        """Move BOSS window onto the target monitor work area without requiring an active run."""
        if os.name != "nt":
            raise BossElectronError("switch_display_requires_windows")
        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        sw_maximize = 3
        swp_no_zorder = 0x0004
        swp_no_activate = 0x0010
        swp_flags = swp_no_zorder | swp_no_activate | SWP_SHOWWINDOW

        work_rect = target_monitor.get("work_rect") or target_monitor.get("rect")
        if not work_rect or len(work_rect) != 4:
            raise BossElectronError("invalid_target_monitor_rect")
        w_left, w_top, w_right, w_bottom = (int(work_rect[0]), int(work_rect[1]), int(work_rect[2]), int(work_rect[3]))
        work_w = max(MIN_MAIN_WINDOW_WIDTH, w_right - w_left)
        work_h = max(MIN_MAIN_WINDOW_HEIGHT, w_bottom - w_top)

        if user32.IsIconic(int(hwnd)):
            user32.ShowWindow(int(hwnd), SW_RESTORE)
        was_zoomed = bool(user32.IsZoomed(int(hwnd)))
        if was_zoomed:
            # Windows ignores cross-monitor SetWindowPos while a window is maximized.
            user32.ShowWindow(int(hwnd), SW_RESTORE)

        cur_rect = RECT()
        if was_zoomed or not user32.GetWindowRect(int(hwnd), ctypes.byref(cur_rect)):
            new_x, new_y, target_w, target_h = w_left, w_top, work_w, work_h
        else:
            cur_w = max(MIN_MAIN_WINDOW_WIDTH, int(cur_rect.right - cur_rect.left))
            cur_h = max(MIN_MAIN_WINDOW_HEIGHT, int(cur_rect.bottom - cur_rect.top))
            target_w = min(cur_w, work_w)
            target_h = min(cur_h, work_h)
            new_x = w_left + max(0, (work_w - target_w) // 2)
            new_y = w_top + max(0, (work_h - target_h) // 2)

        try:
            moved_ok = bool(
                user32.SetWindowPos(
                    int(hwnd),
                    None,
                    int(new_x),
                    int(new_y),
                    int(target_w),
                    int(target_h),
                    swp_flags,
                )
            )
            # Second pass after crossing DPI boundary if WM_DPICHANGED shifted coordinates.
            after_rect = RECT()
            if moved_ok and user32.GetWindowRect(int(hwnd), ctypes.byref(after_rect)):
                if (
                    after_rect.left < w_left - 32
                    or after_rect.left >= w_right
                    or after_rect.top < w_top - 32
                    or after_rect.top >= w_bottom
                ):
                    user32.SetWindowPos(
                        int(hwnd),
                        None,
                        int(new_x),
                        int(new_y),
                        int(target_w),
                        int(target_h),
                        swp_flags,
                    )
        finally:
            if was_zoomed:
                user32.ShowWindow(int(hwnd), sw_maximize)

        hmon_after = user32.MonitorFromWindow(int(hwnd), MONITOR_DEFAULTTONEAREST)
        on_primary = bool(target_monitor.get("is_primary"))
        actual_device = str(target_monitor.get("device") or "")
        if hmon_after:
            mi = MONITORINFOEXW()
            mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(wintypes.HANDLE(hmon_after), ctypes.byref(mi)):
                on_primary = bool(mi.dwFlags & MONITORINFOF_PRIMARY)
                actual_device = str(mi.szDevice or actual_device)

        display_target = "primary" if on_primary else "secondary"
        return {
            "ok": True,
            "state": "moved",
            "hwnd": int(hwnd),
            "was_zoomed": was_zoomed,
            "display_target": display_target,
            "display": "主屏" if on_primary else "副屏",
            "on_secondary_display": not on_primary,
            "device": actual_device,
        }

    def recall_window_to_primary(self, hwnd: int) -> dict[str, Any]:
        """Move BOSS window onto primary monitor work area, restore if iconic, and bring forward."""
        if os.name != "nt":
            raise BossElectronError("recall_requires_windows")
        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM)
        primary_work: tuple[int, int, int, int] | None = None
        primary_device = ""

        def _mon_cb(hmon: int, _hdc: int, _lprect: Any, _data: int) -> bool:
            nonlocal primary_work, primary_device
            mi = MONITORINFOEXW()
            mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)) and (mi.dwFlags & MONITORINFOF_PRIMARY):
                primary_work = (
                    int(mi.rcWork.left),
                    int(mi.rcWork.top),
                    int(mi.rcWork.right),
                    int(mi.rcWork.bottom),
                )
                primary_device = str(mi.szDevice or "")
                return False
            return True

        cb = cb_type(_mon_cb)
        user32.EnumDisplayMonitors(None, None, cb, 0)

        hmon_cur = user32.MonitorFromWindow(int(hwnd), MONITOR_DEFAULTTONEAREST)
        was_on_secondary = False
        if hmon_cur:
            mi_cur = MONITORINFOEXW()
            mi_cur.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmon_cur, ctypes.byref(mi_cur)):
                was_on_secondary = not bool(mi_cur.dwFlags & MONITORINFOF_PRIMARY)

        if user32.IsIconic(int(hwnd)):
            user32.ShowWindow(int(hwnd), SW_RESTORE)
        else:
            user32.ShowWindow(int(hwnd), SW_SHOW)

        moved = False
        if was_on_secondary and primary_work is not None:
            left, top, right, bottom = primary_work
            user32.SetWindowPos(
                int(hwnd),
                None,
                left,
                top,
                max(MIN_MAIN_WINDOW_WIDTH, right - left),
                max(MIN_MAIN_WINDOW_HEIGHT, bottom - top),
                SWP_SHOWWINDOW,
            )
            moved = True

        user32.BringWindowToTop(int(hwnd))
        fg_ok = bool(user32.SetForegroundWindow(int(hwnd)))
        return {
            "ok": True,
            "hwnd": int(hwnd),
            "was_on_secondary_display": was_on_secondary,
            "moved_to_primary": moved,
            "display": "主屏",
            "device": primary_device,
            "brought_to_foreground": fg_ok,
        }

    def launch_exe(self, exe_path: Path) -> None:
        exe = Path(exe_path)
        if not exe.is_file():
            raise FileNotFoundError(f"boss_exe_not_found:{exe}")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen([str(exe)], cwd=str(exe.parent), creationflags=flags)

    def capture_print_window_bgra(
        self,
        hwnd: int,
        flags: int = PW_RENDERFULLCONTENT,
    ) -> tuple[bytes, int, int]:
        if os.name != "nt":
            raise BossElectronError("print_window_requires_windows")
        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

        wr = RECT()
        if not user32.GetWindowRect(int(hwnd), ctypes.byref(wr)):
            raise BossElectronError("get_window_rect_failed")
        width = int(wr.right - wr.left)
        height = int(wr.bottom - wr.top)
        if width <= 0 or height <= 0:
            raise BossElectronError("window_empty_dimensions")

        wnd_dc = user32.GetDC(int(hwnd))
        if not wnd_dc:
            raise BossElectronError("get_dc_failed")
        mem_dc = gdi32.CreateCompatibleDC(wnd_dc)
        bmp = gdi32.CreateCompatibleBitmap(wnd_dc, width, height)
        old = gdi32.SelectObject(mem_dc, bmp)
        try:
            ok = bool(user32.PrintWindow(int(hwnd), mem_dc, int(flags)))
            if not ok:
                raise BossElectronError("print_window_failed")
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = width
            bmi.bmiHeader.biHeight = -height  # top-down DIB
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            buf = ctypes.create_string_buffer(width * height * 4)
            lines = gdi32.GetDIBits(mem_dc, bmp, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
            if lines == 0:
                raise BossElectronError("get_dibits_failed")
            return buf.raw, width, height
        finally:
            gdi32.SelectObject(mem_dc, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(int(hwnd), wnd_dc)


# ------------------------------------------------------------------ BossElectronAdapter

class BossElectronAdapter:
    """Single-host adapter for BOSS Zhipin official Electron desktop client."""

    def __init__(
        self,
        *,
        backend: PlatformBackend | None = None,
        exe_path: Path | str | None = None,
        selectors: dict[str, Any] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ):
        self.backend: PlatformBackend = backend or Win32BossBackend()
        self._explicit_exe = Path(exe_path) if exe_path else None
        self.selectors: dict[str, Any] = copy.deepcopy(selectors or ELECTRON_SELECTORS)
        self._sleep = sleep_fn
        self._monotonic = monotonic_fn
        self.bound_window: WindowInfo | None = None
        self.bound_state: str = "not_running"
        self.bound_documents: list[DocumentInfo] = []
        self.bound_layers: DocumentLayers = DocumentLayers()

    def register_selectors(self, table: dict[str, Any]) -> None:
        """Replace or merge the pluggable selector table (e.g. after Gate 0.5)."""
        if not isinstance(table, dict) or "controls" not in table:
            raise ValueError("invalid_selector_table")
        self.selectors = copy.deepcopy(table)

    def get_selector(self, name: str) -> dict[str, Any]:
        controls = self.selectors.get("controls") or {}
        if name not in controls:
            raise KeyError(f"unknown_electron_selector:{name}")
        return copy.deepcopy(controls[name])

    def resolve_exe_path(self, processes: list[ProcessInfo] | None = None) -> Path | None:
        if self._explicit_exe and self._explicit_exe.is_file():
            return self._explicit_exe
        env_exe = os.environ.get("BOSS_ZHIPIN_EXE", "").strip()
        if env_exe:
            env_path = Path(env_exe)
            if env_path.is_file():
                return env_path
        procs = processes if processes is not None else self.backend.list_boss_processes()
        for proc in procs:
            if proc.exe.lower() == BOSS_MAIN_EXE and proc.path:
                return Path(proc.path)
        for proc in procs:
            if proc.exe.lower() == BOSS_DAEMON_EXE and proc.path:
                sibling = Path(proc.path).with_name(BOSS_MAIN_EXE)
                if sibling.is_file():
                    return sibling
        for candidate in DEFAULT_BOSS_EXE_CANDIDATES:
            if str(candidate) and candidate.is_file():
                return candidate
        for search_dir in DEFAULT_BOSS_SEARCH_DIRS:
            if not search_dir.is_dir():
                continue
            try:
                for entry in search_dir.iterdir():
                    if entry.is_file() and entry.name.lower() == BOSS_MAIN_EXE:
                        return entry
                    if entry.is_dir():
                        nested = entry / BOSS_MAIN_EXE
                        if nested.is_file():
                            return nested
            except OSError:
                continue
        return self._explicit_exe

    @staticmethod
    def is_eligible_main_window(win: WindowInfo) -> bool:
        """Gate 0 locked filter: Chrome_WidgetWin_0/1 + visible + >=400x300 + boss-zhipin.exe."""
        return (
            win.exe.lower() == BOSS_MAIN_EXE
            and win.class_name in ALLOWED_WINDOW_CLASSES
            and bool(win.is_visible)
            and not bool(win.is_iconic)
            and int(win.width) >= MIN_MAIN_WINDOW_WIDTH
            and int(win.height) >= MIN_MAIN_WINDOW_HEIGHT
        )

    def find_main_windows(self, processes: list[ProcessInfo] | None = None) -> list[WindowInfo]:
        procs = processes if processes is not None else self.backend.list_boss_processes()
        main_pids = {p.pid for p in procs if p.exe.lower() == BOSS_MAIN_EXE}
        if not main_pids:
            return []
        windows = self.backend.list_top_windows(main_pids)
        eligible = [w for w in windows if self.is_eligible_main_window(w)]
        # Prefer larger windows (e.g. workbench over small auxiliary windows) and foreground
        eligible.sort(key=lambda w: (w.is_foreground, w.width * w.height), reverse=True)
        return eligible

    def discover_documents(
        self,
        hwnd: int,
        *,
        timeout_s: float = AXTREE_TIMEOUT_SECONDS,
        poll_interval_s: float = AXTREE_POLL_INTERVAL_SECONDS,
    ) -> list[DocumentInfo]:
        """Traverse top-level HWND + all Chrome_RenderWidgetHostHWND children, deduplicated by RuntimeId."""
        deadline = self._monotonic() + max(0.0, timeout_s)
        while True:
            handles = [int(hwnd)]
            for child in self.backend.list_render_child_hwnds(int(hwnd)):
                if int(child) not in handles:
                    handles.append(int(child))

            dedup: dict[tuple[int, ...], DocumentInfo] = {}
            for handle in handles:
                for doc in self.backend.find_documents_for_hwnd(handle):
                    key = tuple(doc.runtime_id)
                    if key not in dedup:
                        dedup[key] = doc
            if dedup:
                return list(dedup.values())

            remaining = deadline - self._monotonic()
            if remaining <= 0:
                return []
            self._sleep(min(poll_interval_s, remaining))

    @staticmethod
    def classify_documents(docs: list[DocumentInfo]) -> str:
        """Distinguish ``login_page`` vs ``workbench_ready`` from discovered UIA3 documents."""
        urls = [d.url or "" for d in docs]
        if any(WORKBENCH_SHELL_RE.search(u) or BOSS_BUSINESS_URL_RE.match(u) for u in urls):
            # If workbench shell or real zhipin.com page is active, it's workbench_ready
            if not any(LOGIN_ROUTE_RE.search(u) for u in urls):
                return "workbench_ready"
        if any(LOGIN_ROUTE_RE.search(u) for u in urls):
            return "login_page"
        if any(BOSS_BUSINESS_URL_RE.match(u) for u in urls):
            return "workbench_ready"
        # Visible window with shell loaded but unknown route defaults conservatively to login_page
        return "login_page"

    @staticmethod
    def classify_document_layers(docs: list[DocumentInfo]) -> DocumentLayers:
        """Classify discovered documents into Gate 0.5 Layer 0 / Layer 1 / Layer 2."""
        return classify_document_layers(docs)

    def detect_state(self, *, ax_timeout_s: float = AXTREE_TIMEOUT_SECONDS) -> dict[str, Any]:
        """Detect current BOSS Electron four-state and rebind seamlessly across login -> workbench."""
        procs = self.backend.list_boss_processes()
        main_procs = [p for p in procs if p.exe.lower() == BOSS_MAIN_EXE]
        daemon_procs = [p for p in procs if p.exe.lower() == BOSS_DAEMON_EXE]

        if not main_procs and not daemon_procs:
            self.bound_window = None
            self.bound_state = "not_running"
            self.bound_documents = []
            self.bound_layers = DocumentLayers()
            return {
                "state": "not_running",
                "main_process_count": 0,
                "daemon_process_count": 0,
                "window": None,
                "documents": [],
                "document_layers": self.bound_layers.to_dict(),
                "active_module": "unknown",
                "rebound": False,
            }

        eligible = self.find_main_windows(procs)
        if not eligible:
            self.bound_window = None
            self.bound_state = "tray_hidden"
            self.bound_documents = []
            self.bound_layers = DocumentLayers()
            return {
                "state": "tray_hidden",
                "main_process_count": len(main_procs),
                "daemon_process_count": len(daemon_procs),
                "window": None,
                "documents": [],
                "document_layers": self.bound_layers.to_dict(),
                "active_module": "unknown",
                "rebound": False,
            }

        # Check all eligible windows; prefer a workbench_ready window over login_page during transition
        chosen_win: WindowInfo | None = None
        chosen_docs: list[DocumentInfo] = []
        chosen_state = "login_page"
        for win in eligible:
            docs = self.discover_documents(win.hwnd, timeout_s=ax_timeout_s)
            state = self.classify_documents(docs)
            if state == "workbench_ready":
                chosen_win, chosen_docs, chosen_state = win, docs, state
                break
            if chosen_win is None:
                chosen_win, chosen_docs, chosen_state = win, docs, state

        assert chosen_win is not None
        layers = classify_document_layers(chosen_docs)
        previous_hwnd = self.bound_window.hwnd if self.bound_window else None
        rebound = previous_hwnd is not None and previous_hwnd != chosen_win.hwnd
        self.bound_window = chosen_win
        self.bound_state = chosen_state
        self.bound_documents = list(chosen_docs)
        self.bound_layers = layers
        return {
            "state": chosen_state,
            "main_process_count": len(main_procs),
            "daemon_process_count": len(daemon_procs),
            "window": chosen_win.to_dict(),
            "documents": [d.to_dict() for d in chosen_docs],
            "document_layers": layers.to_dict(),
            "active_module": layers.active_module,
            "rebound": rebound,
            "previous_hwnd": previous_hwnd,
        }

    def wake_from_tray(
        self,
        *,
        timeout_s: float = WAKE_TIMEOUT_SECONDS,
        poll_interval_s: float = WAKE_POLL_INTERVAL_SECONDS,
    ) -> dict[str, Any]:
        """Wake BOSS Electron via single-instance launch and poll 200ms up to 5000ms."""
        started = self._monotonic()
        initial = self.detect_state(ax_timeout_s=0.2)
        if initial["state"] in ("login_page", "workbench_ready"):
            return dict(initial, woke=False, elapsed_ms=0.0)

        procs = self.backend.list_boss_processes()
        exe = self.resolve_exe_path(procs)
        if exe is None:
            raise BossElectronError("boss_exe_path_not_found")

        self.backend.launch_exe(exe)
        deadline = started + max(0.0, timeout_s)
        while True:
            eligible = self.find_main_windows()
            if eligible:
                detected = self.detect_state()
                return dict(
                    detected,
                    woke=True,
                    elapsed_ms=round((self._monotonic() - started) * 1000.0, 1),
                )
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                return {
                    "state": "tray_hidden" if self.backend.list_boss_processes() else "not_running",
                    "woke": False,
                    "timed_out": True,
                    "elapsed_ms": round((self._monotonic() - started) * 1000.0, 1),
                    "window": None,
                    "documents": [],
                }
            self._sleep(min(poll_interval_s, remaining))

    def capture_window_frame(
        self,
        hwnd: int | None = None,
        *,
        flags: int = PW_RENDERFULLCONTENT,
    ) -> dict[str, Any]:
        """Capture window via PrintWindow(PW_RENDERFULLCONTENT=2) + Gate 0 anti-black guard."""
        target_hwnd = int(hwnd or (self.bound_window.hwnd if getattr(self, "bound_window", None) else 0))
        if not target_hwnd:
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": "boss_window_not_bound",
                "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
                "flags": int(flags),
                "stats": {},
            }
        try:
            bgra, width, height = self.backend.capture_print_window_bgra(target_hwnd, flags=flags)
        except Exception as exc:
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": f"capture_error:{exc}",
                "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
                "flags": int(flags),
                "stats": {},
            }
        stats = compute_luma_stats_from_bgra(bgra, width, height)
        health = assess_frame_health(stats)
        if not health.ok:
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": health.reason,
                "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
                "flags": int(flags),
                "stats": stats,
                "bgra": None,
            }
        return {
            "ok": True,
            "fallback_decision": None,
            "reason": "ok",
            "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
            "flags": int(flags),
            "stats": stats,
            "width": width,
            "height": height,
            "bgra": bgra,
        }

    def capture_region_frame(
        self,
        bounds: dict[str, int],
        hwnd: int | None = None,
        *,
        flags: int = PW_RENDERFULLCONTENT,
        center_roi_fraction: float = 0.8,
    ) -> dict[str, Any]:
        """Capture window via PrintWindow(PW_RENDERFULLCONTENT=2), crop to screen ``bounds`` in memory, and verify frame health."""
        target_hwnd = int(hwnd or (self.bound_window.hwnd if getattr(self, "bound_window", None) else 0))
        if not target_hwnd:
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": "boss_window_not_bound",
                "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
                "flags": int(flags),
                "stats": {},
                "bgra": None,
            }
        if not bounds or int(bounds.get("width", 0)) <= 0 or int(bounds.get("height", 0)) <= 0:
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": "invalid_crop_bounds",
                "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
                "flags": int(flags),
                "stats": {},
                "bgra": None,
            }
        try:
            bgra, width, height = self.backend.capture_print_window_bgra(target_hwnd, flags=flags)
        except Exception as exc:
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": f"capture_error:{exc}",
                "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
                "flags": int(flags),
                "stats": {},
                "bgra": None,
            }

        win_rect = self.bound_window.rect if getattr(self, "bound_window", None) else (0, 0, width, height)
        wx, wy = int(win_rect[0]), int(win_rect[1])
        rel_x = int(bounds.get("x", bounds.get("left", 0))) - wx
        rel_y = int(bounds.get("y", bounds.get("top", 0))) - wy
        req_w = int(bounds.get("width", 0))
        req_h = int(bounds.get("height", 0))
        cropped, cw, ch = crop_bgra(bgra, width, height, x=rel_x, y=rel_y, crop_width=req_w, crop_height=req_h)
        if cw <= 0 or ch <= 0 or not cropped:
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": "crop_outside_window_bounds",
                "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
                "flags": int(flags),
                "relative_crop": {"x": rel_x, "y": rel_y, "width": cw, "height": ch},
                "stats": {},
                "bgra": None,
            }

        stats = compute_luma_stats_from_bgra(
            cropped, cw, ch, center_roi_fraction=center_roi_fraction
        )
        health = assess_frame_health(stats)
        if not health.ok:
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": health.reason,
                "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
                "flags": int(flags),
                "relative_crop": {"x": max(0, rel_x), "y": max(0, rel_y), "width": cw, "height": ch},
                "stats": stats,
                "bgra": None,
            }
        return {
            "ok": True,
            "fallback_decision": None,
            "reason": "ok",
            "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
            "flags": int(flags),
            "relative_crop": {"x": max(0, rel_x), "y": max(0, rel_y), "width": cw, "height": ch},
            "stats": stats,
            "width": cw,
            "height": ch,
            "bgra": cropped,
        }

    def extract_resume_overlay(
        self,
        recommend_doc: DocumentInfo | Any | None = None,
        resume_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
    ) -> ResumeOverlay | None:
        """Extract Gate 0.6 electronic resume overlay controls via RawViewWalker."""
        rec_target = recommend_doc
        res_target = resume_doc
        layers = getattr(self, "bound_layers", None)
        if rec_target is None and layers is not None and layers.recommend_frame is not None:
            rec_target = layers.recommend_frame
        if res_target is None and layers is not None and layers.resume_frame is not None:
            res_target = layers.resume_frame
        rec_root = rec_target.element if isinstance(rec_target, DocumentInfo) else rec_target
        res_root = res_target.element if isinstance(res_target, DocumentInfo) else res_target
        res_url = res_target.sanitized_url() if isinstance(res_target, DocumentInfo) else ""
        if rec_root is None:
            return None
        sel = (getattr(self, "selectors", None) or ELECTRON_SELECTORS).get("controls", {}).get(
            "resume_greeting_button", {}
        )
        names = tuple(sel.get("names") or GREETING_BUTTON_NAMES)
        return extract_resume_overlay(
            rec_root,
            res_root,
            walker=self._resolve_walker(walker),
            resume_doc_url=res_url,
            greeting_names=names,
        )

    def dispatch_action(self, element: Any) -> dict[str, Any]:
        """Dispatch UIA3 action via LegacyIAccessiblePattern (10018) first -> InvokePattern (10000)."""
        return dispatch_uia3_action(element)

    def resolve_card_open_target(
        self,
        card: RecommendCard | Any,
        *,
        walker: Any = None,
    ) -> Any | None:
        """Resolve the safe clickable child node inside a recommendation card to open electronic resume."""
        sel = (getattr(self, "selectors", None) or ELECTRON_SELECTORS).get("controls", {}).get(
            "recommendation_card", {}
        )
        names = tuple(sel.get("required_button_names") or GREETING_BUTTON_NAMES)
        return resolve_card_open_target(
            card,
            walker=self._resolve_walker(walker),
            greeting_names=names,
        )

    def scroll_into_view(self, element: Any, *, fallback_scroller: Any = None) -> dict[str, Any]:
        """Scroll card/element into view via Gate 0.5 default ScrollItemPattern (10017)."""
        return scroll_element_into_view(element, fallback_scroller=fallback_scroller)

    def _resolve_walker(self, walker: Any = None) -> Any | None:
        if walker is not None:
            return walker
        backend = getattr(self, "backend", None)
        getter = getattr(backend, "get_raw_view_walker", None)
        if callable(getter):
            try:
                return getter()
            except Exception:
                return None
        return None

    def extract_recommend_cards(
        self,
        recommend_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
    ) -> list[RecommendCard]:
        """Extract candidate cards from Layer 2 recommend frame via RawViewWalker."""
        target = recommend_doc
        if target is None:
            layers = getattr(self, "bound_layers", None)
            if layers is not None and layers.recommend_frame is not None:
                target = layers.recommend_frame
        root = target.element if isinstance(target, DocumentInfo) else target
        if root is None:
            return []
        sel = (getattr(self, "selectors", None) or ELECTRON_SELECTORS).get("controls", {}).get("recommendation_card", {})
        names = tuple(sel.get("required_button_names") or GREETING_BUTTON_NAMES)
        return extract_recommend_cards(root, walker=self._resolve_walker(walker), greeting_names=names)

    def extract_recommend_header(
        self,
        recommend_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
    ) -> dict[str, Any]:
        """Extract recommend page header controls (job selector, sub-tabs, filter) via RawViewWalker."""
        target = recommend_doc
        if target is None:
            layers = getattr(self, "bound_layers", None)
            if layers is not None and layers.recommend_frame is not None:
                target = layers.recommend_frame
        root = target.element if isinstance(target, DocumentInfo) else target
        if root is None:
            return {
                "found": False,
                "header_element": None,
                "sub_tabs": [],
                "job_selector": None,
                "current_job_title": "",
                "filter_button": None,
            }
        return extract_recommend_header(root, walker=self._resolve_walker(walker))

    def extract_left_nav(
        self,
        client_host_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
    ) -> dict[str, Any]:
        """Extract Layer 1 left navigation hyperlinks via semantic/AutomationId locators."""
        target = client_host_doc
        if target is None:
            layers = getattr(self, "bound_layers", None)
            if layers is not None and layers.client_host is not None:
                target = layers.client_host
        root = target.element if isinstance(target, DocumentInfo) else target
        if root is None:
            return {"nav_chat": None, "nav_recommend": None, "nav_search": None, "nav_jobs": None}
        return extract_left_nav(root, walker=self._resolve_walker(walker))

    def list_display_monitors(self) -> list[dict[str, Any]]:
        """Enumerate attached display monitors via backend or Win32 helper."""
        backend = getattr(self, "backend", None)
        list_fn = getattr(backend, "list_display_monitors", None)
        if callable(list_fn):
            try:
                return list(list_fn())
            except Exception:
                return []
        return list_display_monitors()

    def is_on_secondary_display(self) -> bool:
        """Return True if the currently bound BOSS window is located on a non-primary monitor."""
        win = getattr(self, "bound_window", None)
        if win is None:
            return False
        return not bool(getattr(win, "is_on_primary_monitor", True))

    def switch_display(
        self,
        *,
        target: str | None = None,
        hwnd: int | None = None,
    ) -> dict[str, Any]:
        """Move BOSS main window between primary and secondary displays (works in idle or running state)."""
        monitors = self.list_display_monitors()
        primary_monitors = [m for m in monitors if bool(m.get("is_primary"))]
        secondary_monitors = [m for m in monitors if not bool(m.get("is_primary"))]
        secondary_available = len(monitors) >= 2 and len(secondary_monitors) > 0

        target_hwnd = int(hwnd or 0)
        if not target_hwnd:
            state = self.detect_state(ax_timeout_s=0.2)
            win = state.get("window")
            if isinstance(win, dict) and win.get("hwnd"):
                target_hwnd = int(win["hwnd"])
            elif getattr(self, "bound_window", None) is not None:
                target_hwnd = int(self.bound_window.hwnd)

        currently_secondary = self.is_on_secondary_display()
        requested = str(target or "").strip().lower()
        if requested in ("primary", "secondary"):
            desired = requested
        else:
            desired = "primary" if currently_secondary else "secondary"

        if not target_hwnd:
            return {
                "ok": False,
                "code": "boss_window_not_found",
                "message": "未检测到可见的 BOSS 客户端窗口，请先点击「唤起 BOSS」",
                "display_target": "secondary" if currently_secondary else "primary",
                "display": "副屏" if currently_secondary else "主屏",
                "on_secondary_display": currently_secondary,
                "monitor_count": len(monitors),
                "secondary_display_available": secondary_available,
            }

        if desired == "secondary" and not secondary_available:
            return {
                "ok": False,
                "code": "no_secondary_display",
                "message": "当前仅检测到 1 块主显示器，无法切换至副屏",
                "display_target": "primary",
                "display": "主屏",
                "on_secondary_display": False,
                "monitor_count": len(monitors),
                "secondary_display_available": False,
            }

        if desired == "secondary":
            target_mon = secondary_monitors[0]
        elif primary_monitors:
            target_mon = primary_monitors[0]
        elif monitors:
            target_mon = monitors[0]
        else:
            return {
                "ok": False,
                "code": "no_display_monitors",
                "message": "未检测到可用显示器，请检查 Windows 显示设置",
                "display_target": "primary",
                "display": "主屏",
                "on_secondary_display": False,
                "monitor_count": 0,
                "secondary_display_available": False,
            }

        backend = getattr(self, "backend", None)
        move_fn = getattr(backend, "move_window_to_monitor", None)
        if callable(move_fn):
            res = dict(move_fn(target_hwnd, target_mon))
        else:
            res = {
                "ok": True,
                "state": "moved",
                "hwnd": target_hwnd,
                "display_target": desired,
                "display": "副屏" if desired == "secondary" else "主屏",
                "on_secondary_display": desired == "secondary",
                "device": str(target_mon.get("device") or ""),
            }

        final_target = str(res.get("display_target") or desired)
        on_sec = final_target == "secondary"
        if res.get("ok") and getattr(self, "bound_window", None) is not None:
            self.bound_window.is_on_primary_monitor = not on_sec
            if target_mon.get("device"):
                self.bound_window.monitor_device = str(target_mon["device"])
            wr = target_mon.get("work_rect")
            if isinstance(wr, (list, tuple)) and len(wr) == 4:
                self.bound_window.monitor_work = (int(wr[0]), int(wr[1]), int(wr[2]), int(wr[3]))

        res["display_target"] = final_target
        res["display"] = "副屏" if on_sec else "主屏"
        res["on_secondary_display"] = on_sec
        res["monitor_count"] = len(monitors)
        res["secondary_display_available"] = secondary_available
        res.setdefault("message", "BOSS 已切换至副屏" if on_sec else "BOSS 已拉回主屏")
        return res

    def recall_to_primary(self, hwnd: int | None = None) -> dict[str, Any]:
        """Bring BOSS window back onto primary display and foreground for manual verification."""
        target_hwnd = int(hwnd or (self.bound_window.hwnd if getattr(self, "bound_window", None) else 0))
        if not target_hwnd:
            state = self.detect_state(ax_timeout_s=0.2)
            win = state.get("window")
            target_hwnd = int(win["hwnd"]) if win and win.get("hwnd") else 0
        if not target_hwnd:
            return {
                "ok": False,
                "reason": "boss_window_not_found",
                "recalled": False,
                "was_on_secondary_display": False,
                "display": "unknown",
                "brought_to_foreground": False,
            }
        backend = getattr(self, "backend", None)
        recall_fn = getattr(backend, "recall_window_to_primary", None)
        if not callable(recall_fn):
            was_secondary = self.is_on_secondary_display()
            if getattr(self, "bound_window", None) is not None:
                self.bound_window.is_on_primary_monitor = True
                self.bound_window.is_foreground = True
            return {
                "ok": True,
                "hwnd": target_hwnd,
                "recalled": True,
                "was_on_secondary_display": was_secondary,
                "moved_to_primary": was_secondary,
                "display": "主屏",
                "brought_to_foreground": True,
            }
        res = dict(recall_fn(target_hwnd))
        res.setdefault("recalled", bool(res.get("ok", True)))
        if res.get("ok") and getattr(self, "bound_window", None) is not None:
            self.bound_window.is_on_primary_monitor = True
            if res.get("brought_to_foreground"):
                self.bound_window.is_foreground = True
        return res

    def fetch_published_jobs(
        self,
        *,
        allow_navigation: bool = True,
        include_closed: bool = False,
        wait_seconds: float = 2.5,
    ) -> dict[str, Any]:
        """Fetch all published jobs from the currently logged-in BOSS Electron account.

        Strategy order (adapted from boss-recruiting native UIA inventory + job management):
        1. Verify BOSS process & login state (fail with actionable hint if not running/tray/login).
        2. Read already-loaded Job Management or Recommend/Data-Recruit documents.
        3. If on Recommend and dropdown hasn't opened yet (with ``allow_navigation=True``),
           open the Recommend job selector dropdown or navigate to left-nav ``职位管理`` to read
           the complete published job list, then restore the original view cleanly.
        """
        state_info = self.detect_state(ax_timeout_s=0.35)
        state_name = str(state_info.get("state") or "not_running")
        if state_name == "not_running":
            return {
                "ok": False,
                "code": "boss_not_running",
                "message": "未检测到运行中的 BOSS 官方客户端，请先点击「唤起 BOSS」启动客户端",
                "action_hint": "wake_boss",
                "source": "none",
                "account_label": "",
                "jobs": [],
                "total_count": 0,
                "active_count": 0,
                "closed_count": 0,
                "fetched_at": time.strftime("%H:%M:%S"),
            }
        if state_name == "tray_hidden":
            return {
                "ok": False,
                "code": "boss_tray_hidden",
                "message": "BOSS 客户端隐藏在系统托盘中，请先点击「唤起 BOSS」显示窗口后重试",
                "action_hint": "wake_boss",
                "source": "none",
                "account_label": "",
                "jobs": [],
                "total_count": 0,
                "active_count": 0,
                "closed_count": 0,
                "fetched_at": time.strftime("%H:%M:%S"),
            }
        if state_name == "login_page":
            return {
                "ok": False,
                "code": "boss_login_required",
                "message": "BOSS 客户端尚未登录，请先扫码登录 BOSS 账号后再点击重新拉取",
                "action_hint": "login_boss",
                "source": "none",
                "account_label": "",
                "jobs": [],
                "total_count": 0,
                "active_count": 0,
                "closed_count": 0,
                "fetched_at": time.strftime("%H:%M:%S"),
            }

        walker = self._resolve_walker()
        win = getattr(self, "bound_window", None)
        backend = getattr(self, "backend", None)
        docs = (
            self.discover_documents(win.hwnd, timeout_s=0.35)
            if (win is not None and backend is not None)
            else []
        )
        account_label = ""
        for doc in docs:
            if doc.element is not None:
                found_acc = extract_boss_account_name(doc.element, walker=walker)
                if found_acc:
                    account_label = found_acc
                    break

        extracted: list[dict[str, Any]] = []
        source_used = "none"

        # 1) Prioritize an already-open Job Management document
        for doc in docs:
            if doc.element is None:
                continue
            if BOSS_JOB_LIST_URL_RE.match(doc.url) or "/job/list" in doc.url.lower():
                found = extract_published_jobs_from_document(doc.element, walker=walker, doc_url=doc.url)
                if found:
                    extracted = found
                    source_used = "job_management"
                    break

        # 2) If not on Job Management and navigation is allowed, visit 职位管理 cleanly and return
        if not extracted and allow_navigation and win is not None and backend is not None:
            layers = self.classify_document_layers(docs)
            left_nav = self.extract_left_nav(layers.client_host, walker=walker) if layers.client_host else {}
            prev_module = state_info.get("active_module") or "recommend"
            nav_jobs = left_nav.get("nav_jobs")
            if _is_live_element(nav_jobs):
                try:
                    self.dispatch_action(nav_jobs)
                    deadline = self._monotonic() + max(0.3, float(wait_seconds))
                    while self._monotonic() < deadline:
                        self._sleep(0.25)
                        nav_docs = self.discover_documents(win.hwnd, timeout_s=0.25)
                        for doc in nav_docs:
                            if doc.element is not None and (
                                BOSS_JOB_LIST_URL_RE.match(doc.url) or "/job/list" in doc.url.lower()
                            ):
                                found = extract_published_jobs_from_document(
                                    doc.element, walker=walker, doc_url=doc.url
                                )
                                if found:
                                    extracted = found
                                    source_used = "job_management"
                                    break
                        if extracted:
                            break
                except Exception:
                    pass
                finally:
                    # Restore previous left-nav tab so operator stays on their working page
                    restore_target = (
                        left_nav.get("nav_recommend")
                        if prev_module == "recommend"
                        else (left_nav.get("nav_chat") if prev_module == "chat" else None)
                    )
                    if _is_live_element(restore_target):
                        try:
                            self.dispatch_action(restore_target)
                        except Exception:
                            pass

        # 3) Fallback: Recommend job selector dropdown or active recommend header
        if not extracted:
            layers = self.classify_document_layers(docs)
            rec_doc = layers.recommend_frame or layers.client_host
            if rec_doc is not None and rec_doc.element is not None:
                found = extract_published_jobs_from_document(
                    rec_doc.element, walker=walker, doc_url=rec_doc.url
                )
                if found:
                    extracted = found
                    source_used = str(found[0].get("source") or "recommend_header")
                elif allow_navigation:
                    hdr = extract_recommend_header(rec_doc.element, walker=walker)
                    selector_el = hdr.get("job_selector")
                    if _is_live_element(selector_el):
                        try:
                            self.dispatch_action(selector_el)
                            self._sleep(0.3)
                            found = extract_published_jobs_from_document(
                                rec_doc.element, walker=walker, doc_url=rec_doc.url
                            )
                            if found:
                                extracted = found
                                source_used = "recommend_dropdown"
                            # Toggle closed cleanly
                            self.dispatch_action(selector_el)
                        except Exception:
                            pass

        active_jobs = [j for j in extracted if j.get("status") != "inactive"]
        closed_jobs = [j for j in extracted if j.get("status") == "inactive"]
        returned_jobs = extracted if include_closed else active_jobs

        return {
            "ok": True,
            "code": "ok" if returned_jobs else "no_published_jobs_found",
            "message": (
                f"已拉取 {len(returned_jobs)} 个 BOSS 已发布岗位"
                if returned_jobs
                else "当前未在 BOSS 工作台读取到已发布岗位，请确认已发布在招职位或进入「职位管理」后点击重试"
            ),
            "action_hint": "" if returned_jobs else "open_boss_jobs",
            "source": source_used,
            "account_label": account_label or "当前BOSS账号",
            "jobs": returned_jobs,
            "total_count": len(returned_jobs),
            "active_count": len(active_jobs),
            "closed_count": len(closed_jobs),
            "fetched_at": time.strftime("%H:%M:%S"),
        }

    def verify_secondary_display_switch(
        self,
        *,
        hwnd: int | None = None,
        settle_seconds: float = 0.12,
    ) -> dict[str, Any]:
        """Perform a real round-trip move of the BOSS window to secondary display and back.

        Only returns ``verified=True`` when:
        1. At least 2 display monitors exist (physical or virtual secondary display).
        2. A visible BOSS window HWND exists and is not minimized.
        3. Moving BOSS to the secondary monitor succeeds AND lands on a non-primary monitor.
        4. Restoring BOSS back to its original primary monitor succeeds cleanly.
        """
        monitors = self.list_display_monitors()
        secondary_monitors = [m for m in monitors if not bool(m.get("is_primary"))]
        if len(monitors) < 2 or not secondary_monitors:
            return {
                "ok": False,
                "verified": False,
                "code": "no_secondary_display",
                "message": "当前仅检测到 1 块主显示器，请先点击「安装/启用虚拟副屏」或连接物理副屏",
                "monitor_count": len(monitors),
                "secondary_display_available": False,
            }

        target_hwnd = int(hwnd or 0)
        if not target_hwnd:
            state_info = self.detect_state(ax_timeout_s=0.2)
            win = state_info.get("window")
            if isinstance(win, dict) and win.get("hwnd"):
                target_hwnd = int(win["hwnd"])
            elif getattr(self, "bound_window", None) is not None:
                target_hwnd = int(self.bound_window.hwnd)

        if not target_hwnd:
            return {
                "ok": False,
                "verified": False,
                "code": "boss_window_not_found",
                "message": "已检测到副屏，但未找到可见的 BOSS 窗口；请先点击「唤起 BOSS」后再验证副屏切换",
                "monitor_count": len(monitors),
                "secondary_display_available": True,
            }

        started_on_secondary = self.is_on_secondary_display()
        to_sec = self.switch_display(target="secondary", hwnd=target_hwnd)
        if not to_sec.get("ok") or not to_sec.get("on_secondary_display"):
            return {
                "ok": False,
                "verified": False,
                "code": str(to_sec.get("code") or "secondary_move_failed"),
                "message": str(
                    to_sec.get("message")
                    or "切副屏验证失败：BOSS 窗口未能成功移动至副屏工作区"
                ),
                "monitor_count": len(monitors),
                "secondary_display_available": True,
                "move_to_secondary": to_sec,
            }

        if settle_seconds > 0:
            time.sleep(float(settle_seconds))

        returned_ok = True
        to_pri: dict[str, Any] | None = None
        if not started_on_secondary:
            to_pri = self.switch_display(target="primary", hwnd=target_hwnd)
            returned_ok = bool(to_pri.get("ok") and not to_pri.get("on_secondary_display"))
            if not returned_ok:
                return {
                    "ok": False,
                    "verified": False,
                    "code": str(to_pri.get("code") or "primary_return_failed"),
                    "message": str(
                        to_pri.get("message")
                        or "副屏移入成功，但切回主屏验证未通过，请检查显示设置"
                    ),
                    "monitor_count": len(monitors),
                    "secondary_display_available": True,
                    "move_to_secondary": to_sec,
                    "move_to_primary": to_pri,
                }

        sec_mon = secondary_monitors[0]
        return {
            "ok": True,
            "verified": True,
            "code": "verified",
            "hwnd": target_hwnd,
            "secondary_device": str(to_sec.get("device") or sec_mon.get("device") or ""),
            "monitor_count": len(monitors),
            "secondary_display_available": True,
            "returned_to_primary": not started_on_secondary and returned_ok,
            "message": "副屏可切换性验证通过（BOSS 窗口已成功移入副屏并无异常切回主屏）",
        }

    def self_check(self, *, include_screenshot: bool = True) -> dict[str, Any]:
        """Read-only pre-flight health check (zero clicks, zero inputs, zero disk writes)."""
        state_info = self.detect_state()
        warnings: list[str] = []
        blocking_issues: list[str] = []
        docs = state_info.get("documents") or []
        layers_dict = state_info.get("document_layers") or DocumentLayers().to_dict()
        active_module = state_info.get("active_module") or "unknown"

        if state_info["state"] == "not_running":
            blocking_issues.append("boss_client_not_running")
        elif state_info["state"] == "tray_hidden":
            warnings.append("boss_client_in_tray_wake_required")
        elif state_info["state"] == "login_page":
            blocking_issues.append("boss_login_required")
        elif state_info["state"] == "workbench_ready":
            if not docs:
                blocking_issues.append("uia3_documents_empty")

        msaa_proxy_detected = any(
            "msaa proxy" in str(d.get("provider_description") or "").lower() for d in docs
        )
        provider_mode = str(self.selectors.get("provider_mode") or "")
        if msaa_proxy_detected and provider_mode != "msaa_proxy_semantic_raw_view":
            warnings.append("uia3_msaa_proxy_active_class_names_may_be_empty")
        if not self.selectors.get("verified_post_login"):
            warnings.append("gate0_5_post_login_selectors_pending_verification")

        pending_views = list(self.selectors.get("pending_views") or [])
        verified_views = list(self.selectors.get("verified_views") or [])
        if pending_views:
            warnings.append("gate0_5_pending_subviews:" + ",".join(pending_views))

        screenshot_result: dict[str, Any] | None = None
        if include_screenshot and state_info.get("window"):
            cap = self.capture_window_frame(state_info["window"]["hwnd"])
            screenshot_result = {
                "ok": cap["ok"],
                "reason": cap["reason"],
                "fallback_decision": cap["fallback_decision"],
                "backend": cap.get("backend"),
                "flags": cap.get("flags"),
                "stats": cap["stats"],
            }
            if not cap["ok"]:
                blocking_issues.append("screenshot_health_check_failed:" + cap["reason"])

        monitors = self.list_display_monitors()
        secondary_monitors = [m for m in monitors if not bool(m.get("is_primary"))]

        return {
            "healthy": len(blocking_issues) == 0 and state_info["state"] == "workbench_ready",
            "state": state_info["state"],
            "main_process_count": state_info["main_process_count"],
            "daemon_process_count": state_info["daemon_process_count"],
            "window": state_info["window"],
            "monitors": monitors,
            "monitor_count": len(monitors),
            "secondary_display_available": len(monitors) >= 2 and len(secondary_monitors) > 0,
            "document_count": len(docs),
            "documents": docs,
            "document_layers": layers_dict,
            "active_module": active_module,
            "msaa_proxy_detected": msaa_proxy_detected,
            "selector_schema": self.selectors.get("schema_version"),
            "selector_provider_mode": provider_mode,
            "scroll_strategy": self.selectors.get("scroll_strategy"),
            "selectors_verified_post_login": bool(self.selectors.get("verified_post_login")),
            "verified_views": verified_views,
            "pending_views": pending_views,
            "screenshot_check": screenshot_result,
            "warnings": warnings,
            "blocking_issues": blocking_issues,
        }
