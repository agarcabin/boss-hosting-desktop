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
import contextlib
from contextvars import ContextVar
import copy
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any, Callable, Iterable, Iterator, Protocol
import unicodedata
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

# BOSS's own Electron main-process crash dialog (e.g. ElectronStore EPERM while
# atomically writing localStorage) is a native Win32 message box. It blocks the
# right-hand chat pane, so it must be classified as an environment anomaly
# instead of a conversation-switch timeout. Read-only detection only.
BOSS_ERROR_DIALOG_CLASS = "#32770"
BOSS_APP_ERROR_TEXT_RE = re.compile(
    r"a javascript error occurred(?: in the main process)?|uncaught exception",
    re.I,
)
BOSS_APP_ERROR_TITLE_RE = re.compile(r"^(?:error|错误|异常|程序错误|uncaught exception)$", re.I)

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
CT_CHECKBOX = 50002
CT_EDIT = 50004
CT_HYPERLINK = 50005
CT_IMAGE = 50006
CT_LIST_ITEM = 50007
CT_LIST = 50008
CT_MENU = 50009
CT_MENU_ITEM = 50011
CT_RADIO_BUTTON = 50013
CT_SLIDER = 50015
CT_TAB_ITEM = 50019
CT_TEXT = 50020
CT_CUSTOM = 50025
CT_GROUP = 50026
CT_DOCUMENT = 50030
CT_WINDOW = 50032
CT_PANE = 50033
SCOPE_DESCENDANTS = 4

# UIA collections and their items present separate records or actions.
_CHAT_COLLECTION_TYPES = {
    50003: "ComboBox", CT_LIST_ITEM: "ListItem", CT_LIST: "List",
    50009: "Menu", 50010: "MenuBar", 50011: "MenuItem",
    50018: "Tab", CT_TAB_ITEM: "TabItem", 50021: "ToolBar",
    50023: "Tree", 50024: "TreeItem", 50028: "DataGrid", 50029: "DataItem",
    50034: "Header", 50035: "HeaderItem", 50036: "Table",
}

CONTROL_TYPE_NAMES: dict[int, str] = {
    **_CHAT_COLLECTION_TYPES,
    CT_BUTTON: "Button",
    CT_CHECKBOX: "CheckBox",
    CT_EDIT: "Edit",
    CT_HYPERLINK: "Hyperlink",
    CT_IMAGE: "Image",
    CT_RADIO_BUTTON: "RadioButton",
    CT_SLIDER: "Slider",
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
WEB_LOGIN_ROUTE_RE = re.compile(r"/web/user/(?:login|passport)(?:[/?#]|$)", re.I)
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
    r"^https://www\.zhipin\.com/web/(?:client|chat|frame)/job(?:_v\d+)?/list(?:[/?#]|$)",
    re.I,
)
BOSS_DATA_RECRUIT_URL_RE = re.compile(
    r"^https://www\.zhipin\.com/web/(?:client|chat|frame)/data-recruit(?:[/?#]|$)",
    re.I,
)
_BOSS_SALARY_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*[Kk万千]?\s*[-~—至]\s*\d+(?:\.\d+)?\s*(?:[Kk万千]|元(?:/月|/天|/小时)?)|面议)"
)
_BOSS_EXPERIENCE_RE = re.compile(
    r"(?:经验不限|在校/应届|\d+-\d+年|\d+年以上|1年以内|学历不限|初中及以下|高中|中专/中技|大专|本科|硕士|博士)"
)
_BOSS_JOB_DROPDOWN_IGNORE = frozenset({
    "全部职位",
    "全部",
    "未读",
    "已读",
    "沟通",
    "推荐",
    "搜索",
    "职位",
    "数据",
    "消息",
    "新招呼",
    "不限",
    "全部岗位",
    "全部职位类型",
    "职位类型",
    "发布职位",
    "+ 发布职位",
    "+发布职位",
    "发布新职位",
    "职位管理",
    "招聘中",
    "开放中",
    "已关闭",
    "已下线",
    "待开放",
    "审核中",
    "审核失败",
    "全部状态",
    "全部城市",
    "搜索职位名称",
    "搜索职位",
    "筛选",
    "重置",
    "想要更多优先曝光机会吗？",
    "想要更多优先曝光机会吗",
    "去加曝光",
    "立即曝光",
    "优先曝光",
    "提升曝光",
    "职位曝光",
    "批量管理",
    "批量操作",
    "操作",
    "状态",
    "职位名称",
    "看过我",
    "沟通过",
    "感兴趣",
    "编辑",
    "关闭",
    "刷新",
    "分享",
    "置顶",
    "查看牛人",
    "沟通",
    "更多",
    "数据概览",
    "今日数据",
    "昨日数据",
    "招聘数据",
    "招人数据",
})
_BOSS_JOB_PROMO_SUBSTRINGS = (
    "优先曝光",
    "曝光机会",
    "去加曝光",
    "发布职位",
    "搜索职位",
    "全部职位类型",
    "想要更多",
    "立即开通",
    "去开通",
    "立即升级",
    "提升曝光",
    "批量管理",
)
_BOSS_JOB_ACTION_TOKENS = frozenset({
    "编辑",
    "关闭",
    "刷新",
    "分享",
    "置顶",
    "查看牛人",
    "沟通",
    "更多",
    "去加曝光",
    "立即曝光",
    "重新开放",
    "开放",
    "删除",
    "复制",
    "预览",
})
_BOSS_JOB_BADGE_TOKENS = frozenset({"集", "竞", "急", "新", "荐", "顶"})
_BOSS_JOB_METADATA_TOKENS = frozenset({
    "全职", "兼职", "实习", "经验不限", "学历不限", "初中及以下", "小学及以下",
    "高中", "中专/中技", "大专", "本科", "硕士", "博士",
})
_BOSS_JOB_CARD_METRIC_LABELS: dict[str, str] = {
    "看过我": "viewed_me_count",
    "沟通过": "chatted_count",
    "感兴趣": "interested_count",
}
_BOSS_JOB_STATUS_LABELS: dict[str, tuple[str, str]] = {
    "开放中": ("active", "开放中"),
    "招聘中": ("active", "开放中"),
    "待开放": ("pending", "待开放"),
    "审核中": ("pending", "审核中"),
    "审核未通过": ("rejected", "审核未通过"),
    "审核失败": ("rejected", "审核未通过"),
    "未通过": ("rejected", "审核未通过"),
    "已关闭": ("inactive", "已关闭"),
    "已下线": ("inactive", "已关闭"),
    "已暂停": ("inactive", "已关闭"),
}
_CLOSED_JOB_TITLE_RE = re.compile(
    r"(?:[（(\[【]\s*(?:已?关闭|已下线)\s*[）)\]】]|已关闭|已下线|关闭\s*$)"
)
_NON_OPEN_JOB_TITLE_TAG_RE = re.compile(
    r"[（(\[【]\s*(?:待开放|审核中|审核未通过|审核失败)\s*[）)\]】]"
)
_OPEN_JOB_FILTER_TAB_RE = re.compile(r"^开放中(?:\s*[（(]?\s*\d+\s*[)）]?)?$")
_OTHER_JOB_FILTER_TABS = ("待开放", "已关闭", "审核未通过", "审核失败", "全部状态", "全部")
PERFORMANCE_METRIC_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("viewed_by_me", ("我看过", "我看过的")),
    ("viewed_me", ("看过我", "看过我的")),
    ("greeted_by_me", ("我打招呼", "我发起招呼", "主动打招呼")),
    ("candidate_new_greetings", ("牛人新招呼", "新招呼", "牛人招呼")),
    ("chatted_by_me", ("我沟通", "沟通过", "沟通人数")),
    ("resumes_received", ("收获简历", "收到简历", "获取简历")),
    ("exchanged_contact", ("交换电话微信", "交换微信/电话", "交换电话/微信", "换电话微信")),
    ("interview_accepted", ("接受面试", "约面成功", "接受约面")),
)
_PERFORMANCE_METRIC_KEYS: tuple[str, ...] = tuple(k for k, _ in PERFORMANCE_METRIC_ALIASES)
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

GREETING_BUTTON_NAMES: tuple[str, ...] = ("打招呼", "继续沟通", "继续打招呼", "立即沟通", "已沟通", "已打招呼")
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
    "同事沟通",
    "同事联系记录",
)
_COWORKER_TAB_LABEL_RE = re.compile(
    r"^(?:同事沟通进度|同事沟通记录|同事沟通|同事联系记录)(?:\s*[（(]?\s*\d+\s*[)）]?)?$"
)
_MY_PROGRESS_TAB_LABEL_RE = re.compile(
    r"^我的沟通(?:进度|记录)(?:\s*[（(]?\s*\d+\s*[)）]?)?$"
)
_COWORKER_MORE_RE = re.compile(r"(?:加载|查看|展开)更多(?:同事沟通记录|沟通记录|[（(]\d+[)）])?")


def is_coworker_more_label(text: str) -> bool:
    return bool(_COWORKER_MORE_RE.fullmatch(text.strip()))


_OVERLAY_CLOSE_NAMES: frozenset[str] = frozenset({"关闭", "×", "✕", "✖", "╳", "close", "Close"})
_OVERLAY_NEXT_NAMES: frozenset[str] = frozenset({"下一位", "下一个", "下一份", ">", "›", "》", "next", "Next"})
_OVERLAY_PREV_NAMES: frozenset[str] = frozenset({"上一位", "上一个", "上一份", "<", "‹", "《", "prev", "Prev"})
COWORKER_EMPTY_HINTS: tuple[str, ...] = (
    "暂无同事沟通记录",
    "暂无同事沟通进度",
    "暂无沟通记录",
    "暂无沟通进度",
    "暂无记录",
    "暂无数据",
    "还没有同事",
    "暂无与Ta沟通",
    "没有同事沟通",
    "无同事沟通",
    "未找到同事",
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
        "nav_data": {
            "layer": "client_host",
            "control_types": ["Hyperlink"],
            "names": ["数据", "招人数据", "招聘数据", "数据概览"],
            "url_pattern": r"^https://www\.zhipin\.com/web/client/data-recruit(?:[/?#]|$)",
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


class NativeLoginRequired(BossElectronError):
    """A visible document explicitly points to the BOSS login route."""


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

    # Valid only for the document discovery pass that produced this object.
    account_absent_at_discovery: bool = False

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
    already_viewed: bool = False
    native_geek_id: str = ""
    source_candidate_name: str = ""
    native_account_id: str = ""
    native_identity_conflict: bool = False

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
            "already_viewed": self.already_viewed,
        }


_VOLATILE_OVERLAY_TEXT_RE = re.compile(
    r"^(?:刚刚活跃|近期活跃|最近活跃|今日活跃|本周活跃|本月活跃|半年前活跃|近\d+[天周月]活跃|\d+\s*(?:分钟|小时|天|周|个月|月)前活跃|刚刚在线|当前在线|在线|"
    r"新牛人|已查看|高意向|最近关注|回复快|活跃度.*|牛人分析器|沟通Boss.*|回复率.*|平均回复.*|查看简历|电子简历|附件简历|AI分析.*)$",
    re.I,
)
_DEMOGRAPHIC_AGE_RE = re.compile(r"(?<!\d)([1-6]\d)\s*岁")
_DEMOGRAPHIC_EXP_RE = re.compile(r"(\d{1,2}\s*年(?:以上)?(?:工作)?经验|\d{4}\s*年应届|\d{4}\s*年毕业|应届生|在校生|经验不限)")
_DEMOGRAPHIC_EDU_RE = re.compile(r"(博士|硕士|研究生|本科|大专|中专|中技|高中|职高|技校|初中)")
_BODY_ANCHOR_SPAN_RE = re.compile(r"\d{4}\s*[./年-]\s*\d{1,2}\s*(?:[-~至—]|月\s*[-~至—])\s*(?:\d{4}\s*[./年-]\s*\d{1,2}|至今)")
_BODY_ORG_KEYWORDS = ("公司", "集团", "电子", "制造", "科技", "机械", "实业", "物流", "工厂", "大学", "学院", "学校", "技校", "医院")


def _is_volatile_overlay_text(raw: str) -> bool:
    s = " ".join(str(raw or "").split()).strip()
    if not s:
        return True
    return bool(_VOLATILE_OVERLAY_TEXT_RE.match(s))


def _extract_demographic_slots(texts: list[str] | tuple[str, ...]) -> dict[str, str]:
    slots: dict[str, str] = {}
    for raw in texts or ():
        s = " ".join(str(raw or "").split()).strip()
        if not s or _is_volatile_overlay_text(s):
            continue
        if "age" not in slots:
            m_age = _DEMOGRAPHIC_AGE_RE.search(s)
            if m_age:
                slots["age"] = f"{m_age.group(1)}岁"
        if "exp" not in slots:
            m_exp = _DEMOGRAPHIC_EXP_RE.search(s)
            if m_exp:
                slots["exp"] = re.sub(r"\s+", "", m_exp.group(1))
        if "edu" not in slots:
            m_edu = _DEMOGRAPHIC_EDU_RE.search(s)
            if m_edu:
                slots["edu"] = m_edu.group(1)
    return slots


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
    my_progress_tab: Any = None
    candidate_name: str = ""
    header_texts: list[str] = field(default_factory=list)
    profile_facts: list[str] = field(default_factory=list)
    body_anchors: list[str] = field(default_factory=list)
    resume_anchor_id: str = ""
    native_geek_id: str = ""
    native_account_id: str = ""
    native_identity_conflict: bool = False
    coworker_texts: list[str] = field(default_factory=list)
    sidebar_texts: list[str] = field(default_factory=list)
    coworker_records_raw: list[list[str]] = field(default_factory=list)
    coworker_list_scrollable: bool = False
    coworker_offscreen_records: bool = False
    coworker_more_control: Any = None
    active_status: str = ""
    greeting_button_bounds: dict[str, int] = field(default_factory=dict)

    def capture_bounds(self) -> dict[str, int]:
        """Return preferred screen bounds for PrintWindow cropping (AutomationId='resume' first)."""
        for candidate in (self.resume_canvas_bounds, self.resume_doc_bounds):
            if candidate and int(candidate.get("width", 0)) > 0 and int(candidate.get("height", 0)) > 0:
                return dict(candidate)
        return {}

    def stable_feature_tokens(self) -> tuple[list[str], dict[str, str]]:
        """Extract deterministic, non-volatile identity tokens and demographic slots."""
        all_sources = list(self.profile_facts) + list(self.header_texts) + list(self.body_anchors)
        slots = _extract_demographic_slots(all_sources)
        cname = " ".join(str(self.candidate_name or "").split()).strip()
        stable_list: list[str] = []
        for k in ("age", "edu", "exp"):
            if k in slots:
                stable_list.append(f"{k}:{slots[k]}")
        for src in (self.profile_facts, self.header_texts, self.body_anchors):
            for raw in src:
                s = " ".join(str(raw or "").split()).strip()
                if not s or s == cname or _is_volatile_overlay_text(s):
                    continue
                if s not in stable_list:
                    stable_list.append(s)
        return stable_list, slots

    def is_canvas_only(self) -> bool:
        """Return True when BOSS rendered the electronic resume solely on ``<canvas id='resume'>``."""
        url_ok = bool(
            BOSS_RESUME_URL_RE.match(self.resume_doc_url or "")
            or (
                not self.resume_doc_url
                and str(self.dialog_automation_id or "").startswith(RESUME_DIALOG_AUTOMATION_ID_PREFIX)
            )
        )
        return bool(
            self.resume_canvas_element is not None
            and self.capture_bounds()
            and url_ok
            and not self.native_geek_id
            and not self.candidate_name.strip()
            and not any(not _is_volatile_overlay_text(t) for t in self.header_texts)
            and not self.profile_facts
            and not self.body_anchors
        )

    def is_content_ready(self) -> bool:
        """Return True when the resume overlay's capture surface and core candidate content are rendered."""
        has_surface = bool(
            self.capture_bounds()
            or self.resume_canvas_element is not None
            or self.resume_doc_element is not None
        )
        if not has_surface:
            return False
        # Synthetic minimal fixtures in unit tests may supply string placeholders for dialog_element
        is_live_uia_tree = hasattr(self.dialog_element, "CurrentControlType")
        if not is_live_uia_tree:
            return True
        has_identity = bool(
            self.native_geek_id
            or self.candidate_name.strip()
            or any(not _is_volatile_overlay_text(t) for t in self.header_texts)
            or self.profile_facts
            or self.body_anchors
        )
        if has_identity:
            return True
        return bool(
            self.is_canvas_only()
            and self.resume_anchor_id.strip()
            and (self.greeting_button is not None or self.close_button is not None)
        )

    def identity_signature(self) -> str:
        """Return a deterministic candidate identity signature fusing name, profile facts, body anchors, and URL.

        Excludes volatile activity badges (e.g. ``刚刚活跃``) so async status updates never mutate
        the signature, while distinguishing two different candidates who share the same display name.
        """
        parts: list[str] = []
        if self.native_geek_id:
            parts.append(f"geek:{self.native_geek_id}")
        cname = " ".join(str(self.candidate_name or "").split()).strip()
        if cname:
            parts.append(f"name:{cname}")
        url = self.resume_doc_url.strip()
        if url and not url.rstrip("/").endswith("/c-resume"):
            parts.append(f"url:{url}")
        if self.resume_anchor_id.strip():
            parts.append(f"anchor:{self.resume_anchor_id.strip()}")
        stable_tokens, _ = self.stable_feature_tokens()
        if stable_tokens:
            parts.append("features:" + "|".join(stable_tokens[:12]))
        if not parts:
            return ""
        return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:24]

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
            "coworker_record_group_count": len(self.coworker_records_raw),
        }


def is_same_candidate_overlay(prev_ov: ResumeOverlay | None, cur_ov: ResumeOverlay | None) -> bool:
    """Determine whether ``cur_ov`` still shows the same candidate as ``prev_ov`` (even with async DOM appends)."""
    if prev_ov is None or cur_ov is None:
        return False
    if prev_ov.native_identity_conflict or cur_ov.native_identity_conflict:
        return False
    if prev_ov.native_account_id and prev_ov.native_account_id != cur_ov.native_account_id:
        return False
    if prev_ov.native_geek_id and cur_ov.native_geek_id:
        return prev_ov.native_geek_id == cur_ov.native_geek_id
    prev_sig = prev_ov.identity_signature()
    cur_sig = cur_ov.identity_signature()
    if prev_sig and cur_sig and prev_sig == cur_sig:
        return True

    prev_name = " ".join(str(prev_ov.candidate_name or "").split()).strip()
    cur_name = " ".join(str(cur_ov.candidate_name or "").split()).strip()
    if not prev_name or not cur_name or prev_name != cur_name:
        return False

    prev_url = prev_ov.resume_doc_url.strip()
    cur_url = cur_ov.resume_doc_url.strip()
    if (
        prev_url
        and cur_url
        and not prev_url.rstrip("/").endswith("/c-resume")
        and not cur_url.rstrip("/").endswith("/c-resume")
        and prev_url != cur_url
    ):
        return False

    prev_anc = prev_ov.resume_anchor_id.strip()
    cur_anc = cur_ov.resume_anchor_id.strip()
    if prev_anc and cur_anc and prev_anc != cur_anc:
        return False

    prev_tokens, prev_slots = prev_ov.stable_feature_tokens()
    cur_tokens, cur_slots = cur_ov.stable_feature_tokens()
    # Any conflicting demographic slot (e.g. 28岁 vs 32岁, 大专 vs 本科, 3年经验 vs 5年经验) proves a DIFFERENT candidate!
    for slot_key in ("age", "edu", "exp"):
        if slot_key in prev_slots and slot_key in cur_slots and prev_slots[slot_key] != cur_slots[slot_key]:
            return False

    prev_set = set(prev_tokens)
    cur_set = set(cur_tokens)
    # If all previously rendered stable tokens are still present in cur_set (cur_set only appended late DOM nodes),
    # or cur_set is a strict subset while unmounting, it is STILL the same candidate!
    if prev_set and cur_set:
        return prev_set.issubset(cur_set) or cur_set.issubset(prev_set)
    # If one side hadn't finished rendering any profile tokens yet while sharing the exact same candidate name,
    # treat as not-yet-switched until differentiating facts appear.
    return True


def same_resume_dialog_for_close(expected: ResumeOverlay, current: ResumeOverlay) -> bool:
    if (not expected.dialog_bounds or expected.native_identity_conflict or current.native_identity_conflict
            or expected.dialog_automation_id != current.dialog_automation_id
            or expected.native_account_id != current.native_account_id):
        return False
    if expected.native_geek_id or current.native_geek_id:
        return bool(expected.native_geek_id and expected.native_geek_id == current.native_geek_id)
    has_dom_identity = bool(
        expected.candidate_name.strip()
        or current.candidate_name.strip()
        or expected.profile_facts
        or current.profile_facts
        or expected.body_anchors
        or current.body_anchors
        or any(not _is_volatile_overlay_text(t) for t in expected.header_texts)
        or any(not _is_volatile_overlay_text(t) for t in current.header_texts)
    )
    if has_dom_identity:
        return is_same_candidate_overlay(expected, current)
    # A canvas-only or mounting/unmounting resume can have no DOM name/profile
    # text yet. Match by the exact live dialog instance (or unique dynamic
    # dialog AutomationId when GetRuntimeId is unavailable during unmount).
    if expected.dialog_automation_id.startswith(RESUME_DIALOG_AUTOMATION_ID_PREFIX):
        if expected.dialog_element is current.dialog_element:
            return True
        rid_expected = None
        rid_current = None
        try:
            rid_expected = tuple(expected.dialog_element.GetRuntimeId() or ())
        except Exception:
            rid_expected = None
        try:
            rid_current = tuple(current.dialog_element.GetRuntimeId() or ())
        except Exception:
            rid_current = None
        if rid_expected and rid_current:
            return rid_expected == rid_current
        return True
    if expected.identity_signature() and expected.identity_signature() == current.identity_signature():
        return True
    return False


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
                mon_dpi = 96
                try:
                    shcore = ctypes.WinDLL("shcore", use_last_error=True)
                    dx = ctypes.c_uint(96)
                    dy = ctypes.c_uint(96)
                    if shcore.GetDpiForMonitor(wintypes.HANDLE(hmon), 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                        if int(dx.value) > 0:
                            mon_dpi = int(dx.value)
                except Exception:
                    mon_dpi = 96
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
                        "dpi": mon_dpi,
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
                "dpi": item["dpi"],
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

def _window_command(node: Any) -> bool:
    if _element_control_type(node) in (CT_WINDOW, 50037):  # UIA_TitleBarControlTypeId
        return True
    name = _element_name(node).strip().casefold()
    aid = _element_automation_id(node).strip().casefold()
    return name in {"最小化", "最大化", "还原窗口", "minimize", "maximize", "restore window"} or aid in {
        "minimize", "maximize", "minimizebutton", "maximizebutton", "window-minimize", "window-maximize",
        "min-btn", "max-btn", "btn-min", "btn-max", "captionminimize", "captionmaximize",
    }


def assert_safe_action_target(element: Any, *, walker: Any = None) -> None:
    """Hard safety block preventing accidental clicks on destructive BOSS controls."""
    if element is None:
        return
    if _window_command(element):
        raise BossElectronError("forbidden_window_command")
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
                if _window_command(desc):
                    raise BossElectronError("forbidden_window_command")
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


def _resolve_invoke_action(element: Any) -> Callable[[], Any] | None:
    try:
        pattern = element.GetCurrentPattern(PAT_INVOKE)
        if not pattern:
            return None
        if not hasattr(pattern, "Invoke"):
            from comtypes.gen.UIAutomationClient import IUIAutomationInvokePattern

            pattern = pattern.QueryInterface(IUIAutomationInvokePattern)
        return pattern.Invoke
    except Exception:
        return None


def dispatch_uia3_action(element: Any, *, retry_after_dispatch: bool = True, walker: Any = None) -> dict[str, Any]:
    """Dispatch UIA3 action with LegacyIAccessiblePattern (10018) first -> InvokePattern (10000)."""
    if element is None:
        raise BossElectronError("uia3_target_element_none")
    assert_safe_action_target(element, walker=walker)

    legacy_err = None
    attempted = False
    try:
        pat = element.GetCurrentPattern(PAT_LEGACY)
        if pat is not None:
            # QueryInterface if real comtypes pointer, or call directly on mock/interface
            if not hasattr(pat, "DoDefaultAction"):
                import comtypes.gen.UIAutomationClient as U

                pat = pat.QueryInterface(U.IUIAutomationLegacyIAccessiblePattern)
            attempted = True
            pat.DoDefaultAction()
            return {"ok": True, "pattern": "LegacyIAccessiblePattern", "pattern_id": PAT_LEGACY}
    except Exception as exc:
        if attempted and not retry_after_dispatch:
            raise BossElectronError("uia3_action_dispatch_failed:legacy") from exc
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


def compute_mixed_dpi_physical_point(
    uia_x: int,
    uia_y: int,
    *,
    phys_win_rect: tuple[int, int, int, int],
    uia_win_rect: tuple[int, int, int, int] | None = None,
    monitor_rect: tuple[int, int, int, int] | None = None,
    target_dpi: int = 0,
    primary_dpi: int = 0,
) -> tuple[int, int]:
    """Convert a UIA screen point into physical Per-Monitor-V2 virtual-desktop screen coordinates.

    Handles:
    - Mixed-DPI multi-monitor setups (e.g. 175% Primary 168 DPI + 100% Secondary 96 DPI Parsec VDD)
      where Chromium UIA reports coordinates inflated by ``primary_dpi / target_dpi``;
    - Secondary displays placed to the left or above the primary display (negative X/Y coordinates).
    """
    wl, wt, wr, wb = (
        int(phys_win_rect[0]),
        int(phys_win_rect[1]),
        int(phys_win_rect[2]),
        int(phys_win_rect[3]),
    )
    phys_w = max(1, wr - wl)
    phys_h = max(1, wb - wt)
    ux, uy = int(uia_x), int(uia_y)

    # Strategy 1: Exact linear mapping between UIA root window BoundingRectangle and Win32 GetWindowRect
    if isinstance(uia_win_rect, (list, tuple)) and len(uia_win_rect) == 4:
        uwl, uwt, uwr, uwb = (
            int(uia_win_rect[0]),
            int(uia_win_rect[1]),
            int(uia_win_rect[2]),
            int(uia_win_rect[3]),
        )
        uia_w = uwr - uwl
        uia_h = uwb - uwt
        if uia_w > 32 and uia_h > 32:
            tol_x = max(16, int(uia_w * 0.06))
            tol_y = max(16, int(uia_h * 0.06))
            in_uia_win = (uwl - tol_x <= ux <= uwr + tol_x) and (uwt - tol_y <= uy <= uwb + tol_y)
            if in_uia_win:
                if abs(uia_w - phys_w) <= 6 and abs(uia_h - phys_h) <= 6 and abs(uwl - wl) <= 12 and abs(uwt - wt) <= 12:
                    return (ux, uy)
                px = wl + int(round((ux - uwl) * (phys_w / float(uia_w))))
                py = wt + int(round((uy - uwt) * (phys_h / float(uia_h))))
                return (px, py)

    # Strategy 2: Monitor topology + DPI ratio conversion
    if target_dpi <= 0 or primary_dpi <= 0 or abs(primary_dpi - target_dpi) < 6:
        return (ux, uy)

    dpi_ratio = primary_dpi / float(target_dpi)
    if isinstance(monitor_rect, (list, tuple)) and len(monitor_rect) == 4:
        ml, mt = int(monitor_rect[0]), int(monitor_rect[1])
        if ml < 0 and ux < wl:
            px = int(round(ux / dpi_ratio))
        else:
            px = int(round(ml + (ux - ml) / dpi_ratio))
        if mt < 0 and uy < wt:
            py = int(round(uy / dpi_ratio))
        else:
            py = int(round(mt + (uy - mt) / dpi_ratio))
        return (px, py)

    px = int(round(wl + (ux - wl) / dpi_ratio))
    py = int(round(wt + (uy - wt) / dpi_ratio))
    return (px, py)


def _is_live_element(element: Any) -> bool:
    """Safe null-check for both Python mocks and comtypes UIA COM pointers."""
    if element is None:
        return False
    try:
        return bool(element)
    except Exception:
        return True


# Cache membership only lasts for one parser call. Returned controls remain live
# COM elements for dispatch, and the next observation gets a new provider snapshot.
_UIA_READ_PROPERTIES = {
    "CurrentBoundingRectangle": 30001, "CurrentControlType": 30003, "CurrentName": 30005,
    "CurrentAutomationId": 30011, "CurrentClassName": 30012, "CurrentIsOffscreen": 30022,
    "CurrentAriaRole": 30101,
}


class _RawViewRead:
    def __init__(self, snapshot: Callable[[Any], Any]):
        self.snapshot = snapshot
        self.roots: dict[int, tuple[Any, Any]] = {}
        self.children: dict[int, list[Any] | None] = {}
        self.pending_docs: dict[tuple[int, ...], Any] = {}
        self.properties: dict[tuple[int, str], Any] = {}

    def track_documents(self, documents):
        # The shell may already include the client and its recommendation
        # frame. Only link discovered, unique document IDs within this read.
        for doc in documents:
            rid = tuple(getattr(doc, "runtime_id", ()) or ())
            if rid and doc.element is not None:
                self.pending_docs[rid] = None if rid in self.pending_docs else doc.element

    def bind(self, root: Any) -> Any:
        if id(root) not in self.roots:
            try:
                cached = self.snapshot(root)
            except Exception:
                cached = None
            if _is_live_element(cached):
                self.children[id(cached)] = None
            else:
                cached = root
            self.roots[id(root)] = (root, cached)
        return self.roots[id(root)][1]

    def cached_children(self, node: Any) -> list[Any]:
        children = self.children[id(node)]
        if children is None:
            array = node.GetCachedChildren()
            children = [array.GetElement(i) for i in range(array.Length)] if array else []
            self.children[id(node)] = children
            self.children.update((id(child), None) for child in children)
            if self.pending_docs:
                for child in children:
                    if _element_control_type(child) != CT_DOCUMENT:
                        continue
                    try:
                        rid = tuple(child.GetRuntimeId() or ())
                    except Exception:
                        continue
                    source = self.pending_docs.pop(rid, None)
                    if source is not None:
                        self.roots.setdefault(id(source), (source, child))
        return children


# Only fixed action codes go into the trace. Never retain UI text, titles or resume data.
_resume_close_steps: ContextVar[list[str] | None] = ContextVar("resume_close_steps", default=None)


def _close_step(step: str) -> None:
    steps = _resume_close_steps.get()
    if steps is not None:
        steps.append(step)


def resume_close_mode(boss, hwnd: int) -> str:
    """Re-evaluate at each dispatch, including after detect_state or a monitor change."""
    win = getattr(boss, "bound_window", None)
    if not hwnd or getattr(win, "hwnd", None) != hwnd:
        return "unbound"
    if getattr(win, "is_on_primary_monitor", None) is False:
        return "secondary"
    backend = getattr(boss, "backend", None)
    if callable(getattr(backend, "noactivate_window_scope", None)):
        import focus_guard
        with contextlib.suppress(Exception):
            foreground = focus_guard.foreground_window()
            if foreground and foreground != hwnd:
                return "background"
    return "foreground"


@dataclass
class ResumeCloseTrace:
    steps: list[str] = field(default_factory=list)
    closed: bool = False


@contextlib.contextmanager
def resume_close_diagnostics(boss, source, log):
    """Keep nested attempts and concurrent greeting / reply traces independent."""
    trace = ResumeCloseTrace()
    token = _resume_close_steps.set(trace.steps)
    started = time.perf_counter()
    win = getattr(boss, "bound_window", None)
    hwnd = getattr(win, "hwnd", None)
    initial = (hwnd, getattr(win, "rect", None))
    mode = "unknown"
    try:
        mode = resume_close_mode(boss, hwnd)
        yield trace
    except Exception as exc:
        trace.steps.append("error=" + type(exc).__name__)
        raise
    finally:
        _resume_close_steps.reset(token)
        if log and not trace.closed:
            # Logging must never mask a stop, pause or original exception.
            with contextlib.suppress(Exception):
                win = getattr(boss, "bound_window", None)
                changed = initial != (getattr(win, "hwnd", None), getattr(win, "rect", None))
                elapsed = round((time.perf_counter() - started) * 1000)
                log("warning", f"简历浮层关闭未确认 source={source} mode={mode} "
                    f"window_changed={changed} elapsed_ms={elapsed} steps={','.join(trace.steps)}")


def resume_close_action(boss, hwnd, action, name, *args, **kwargs):
    """Scoped to verified BOSS renderer messages. Never bypass a desktop input guard."""
    mode = resume_close_mode(boss, hwnd)
    if mode == "unbound":
        _close_step(name + ":unbound")
        return False
    if mode in ("secondary", "background"):
        kwargs["ignore_composition"] = True
    try:
        ok = bool(action(hwnd, *args, **kwargs))
    except Exception as exc:
        _close_step(f"{name}:{mode}:{type(exc).__name__}")
        raise
    _close_step(f"{name}:{mode}:" + ("queued" if ok else "failed"))
    return ok


_uia_read_tree: ContextVar[_RawViewRead | None] = ContextVar("uia_read_tree", default=None)


@contextlib.contextmanager
def uia_observation(boss, *, reuse_current=False, signals_only=False):
    """Share document reads for the duration of one synchronous observation."""
    snapshot = getattr(getattr(boss, "backend", None), "snapshot_raw_tree", None)
    if not callable(snapshot):
        yield None
        return
    current = _uia_read_tree.get()
    if reuse_current and current is not None and getattr(current, "full_snapshot", current.snapshot) == snapshot:
        yield current
        return
    read = _RawViewRead(snapshot)
    if signals_only:
        # The full card reader still needs geometry, value and selection.
        backend = boss.backend
        compact = getattr(type(backend), "snapshot_signal_tree", None)
        if callable(compact):
            read.snapshot = backend.snapshot_signal_tree
            read.full_snapshot = snapshot
    token = _uia_read_tree.set(read)
    try:
        yield read
    finally:
        _uia_read_tree.reset(token)


def _element_prop(element: Any, attr: str, default: Any = None) -> Any:
    try:
        tree = _uia_read_tree.get()
        if tree is not None and id(element) in tree.children and attr in _UIA_READ_PROPERTIES:
            # Called by several independent safety readers. References are held by
            # the observation, so object ids cannot be recycled during this read.
            key = (id(element), attr)
            if key not in tree.properties:
                tree.properties[key] = getattr(element, "Cached" + attr[7:])
            val = tree.properties[key]
        else:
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


def _element_class_name(element: Any) -> str:
    return str(_element_prop(element, "CurrentClassName", "") or "")


def _supports_invoke(element: Any) -> bool:
    try:
        return element.GetCurrentPattern(PAT_INVOKE) is not None
    except Exception:
        return False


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


def _bounds_available(box: dict[str, int] | None) -> bool:
    return bool(box and int(box.get("width", 0)) > 0 and int(box.get("height", 0)) > 0)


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
    tree = _uia_read_tree.get()
    if tree is not None and id(element) in tree.children:
        val = element.GetCachedPropertyValue(30045)
        return val if isinstance(val, str) else ""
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


def iter_raw_children(element: Any, walker: Any = None, *, prefer_tail: bool = False) -> list[Any]:
    """Iterate direct children via UIA3 RawViewWalker (zero CSS ClassName reliance).

    Handles the comtypes empty-COM-pointer quirk via ``_is_live_element()``.
    When ``walker`` is None (e.g. offline mock trees), falls back to inspecting
    ``element.raw_children`` or ``element.children``.
    """
    if not _is_live_element(element):
        return []
    tree = _uia_read_tree.get()
    if tree is not None:
        if (id(element) not in tree.children and hasattr(element, "BuildUpdatedCache")
                and _element_control_type(element) == CT_DOCUMENT):
            element = tree.bind(element)
        if id(element) in tree.children:
            return tree.cached_children(element)
    if walker is not None:
        out: list[Any] = []
        last = getattr(walker, "GetLastChildElement", None) if prefer_tail else None
        previous = getattr(walker, "GetPreviousSiblingElement", None) if prefer_tail else None
        backwards = callable(last) and callable(previous)
        try:
            child = last(element) if backwards else walker.GetFirstChildElement(element)
        except Exception:
            return out
        guard = 0
        while _is_live_element(child) and guard < 2000:
            out.append(child)
            guard += 1
            try:
                child = previous(child) if backwards else walker.GetNextSiblingElement(child)
            except Exception:
                break
        if backwards:
            out.reverse()
        return out
    for attr in ("raw_children", "children"):
        kids = getattr(element, attr, None)
        if kids is not None:
            return [c for c in kids if _is_live_element(c)]
    return []


def iter_raw_descendants(
    root: Any, *, walker: Any = None, max_nodes: int = 4000,
    skip_subtree: Callable[[Any], bool] | None = None,
) -> list[Any]:
    """Breadth-first RawView traversal under ``root`` (excluding ``root`` itself)."""
    skip_child = (lambda _parent, child: skip_subtree(child)) if skip_subtree is not None else None
    return list(_walk_raw_descendants(root, walker, max_nodes, skip_child))


def _walk_raw_descendants(
    root: Any, walker: Any, max_nodes: int, skip_child: Callable[[Any, Any], bool] | None,
) -> Iterator[Any]:
    if not _is_live_element(root):
        return
    q = deque((root, child) for child in iter_raw_children(root, walker))
    for _ in range(max_nodes):
        if not q:
            break
        parent, node = q.popleft()
        if skip_child is not None and skip_child(parent, node):
            continue
        yield node
        for child in iter_raw_children(node, walker):
            q.append((node, child))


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
    visible_only: bool = False,
    skip_subtree: Callable[[Any], bool] | None = None,
) -> Any | None:
    """Locate a node whose RawView ``CurrentAutomationId`` starts with ``prefix``."""
    if not _is_live_element(root) or not prefix:
        return None
    q: deque[Any] = deque([root])
    visited = 0
    while q and visited < max_nodes:
        node = q.popleft()
        visited += 1
        if visible_only and _element_is_offscreen(node):
            continue
        if skip_subtree is not None and node is not root and skip_subtree(node):
            continue
        if _element_automation_id(node).startswith(prefix):
            if control_types is None or _element_control_type(node) in control_types:
                return node
        for child in iter_raw_children(node, walker):
            q.append(child)
    return None


def _find_resume_dialog(recommend_doc_element, walker, *, batch_children=None):
    """Locate the visible modal without entering its document or sidebar."""
    # Continue the shallow search instead of starting another walk from
    # the root on every closed / not-yet-open dialog poll. Chromium sometimes
    # marks an outer wrapper offscreen while its modal is already visible.
    if not _is_live_element(recommend_doc_element):
        return None
    dialog = None
    # A fresh per-parent cache avoids a remote walk through every sibling.
    # Never cache the list subtree, and never keep results across observations.
    pending = deque([(recommend_doc_element, 0, None)])
    for _ in range(400):
        if not pending:
            break
        node, depth, props = pending.popleft()
        aid = props[0] if props else _element_automation_id(node)
        if aid in ("recommend-list", "headerWrap"):
            continue
        if (aid.startswith(RESUME_DIALOG_AUTOMATION_ID_PREFIX)
                and _element_control_type(node) == CT_GROUP and not _element_is_offscreen(node)):
            if props and _element_automation_id(node) != aid:
                return _find_resume_dialog(recommend_doc_element, walker)
            dialog = node
            break
        if depth >= 4 and (props[1] if props else _element_is_offscreen(node)):
            continue
        if batch_children is not None:
            try:
                batch = batch_children(node)
                pending.extend((child, depth + 1, info) for child, info in batch)
                continue
            except Exception:
                # A provider may reject a cache request during remount.
                return _find_resume_dialog(recommend_doc_element, walker)
        pending.extend((child, depth + 1, None) for child in iter_raw_children(node, walker, prefer_tail=depth < 4))
    if not _is_live_element(dialog):
        return None

    return dialog


def _resume_anchor(chosen_canvas, found_resume_doc):
    resume_anchor_id = ""
    for anchor_el in (chosen_canvas, found_resume_doc):
        if _is_live_element(anchor_el):
            rid_fn = getattr(anchor_el, "GetRuntimeId", None)
            if callable(rid_fn):
                try:
                    rid = tuple(int(x) for x in (rid_fn() or ()))
                    if rid:
                        resume_anchor_id = "rid:" + ".".join(str(x) for x in rid)
                        break
                except Exception:
                    pass
            el_aid = _element_automation_id(anchor_el).strip()
            if el_aid and el_aid != RESUME_CANVAS_AUTOMATION_ID:
                resume_anchor_id = f"aid:{el_aid}"
                break

    return resume_anchor_id


def extract_resume_overlay(
    recommend_doc_element: Any,
    resume_doc_element: Any = None,
    *,
    walker: Any = None,
    resume_doc_url: str = "",
    greeting_names: tuple[str, ...] = GREETING_BUTTON_NAMES,
    read_dialog=None,
    dialog=None,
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
    if dialog is None:
        dialog = _find_resume_dialog(recommend_doc_element, walker)
    if dialog is None:
        return None

    options = dict(walker=walker, resume_doc_element=resume_doc_element,
                   resume_doc_url=resume_doc_url, greeting_names=greeting_names)
    if read_dialog is not None:
        return read_dialog(_parse_resume_dialog, dialog, **options)
    return _parse_resume_dialog(dialog, **options)


def _parse_resume_dialog(dialog, *, walker, resume_doc_element, resume_doc_url, greeting_names):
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
    greeting_candidates: list[tuple[Any, str, dict[str, int]]] = []
    navigation: dict[str, list[Any]] = {"close": [], "next": [], "prev": []}
    shell_close_buttons = []
    coworker_tab = None
    coworker_tab_name = ""
    coworker_tab_bounds: dict[str, int] = {}
    my_progress_tab = None
    candidate_name = ""
    semantic_names: set[str] = set()
    header_texts: list[str] = []
    active_status = ""
    profile_facts: list[str] = []
    body_anchors: list[str] = []
    coworker_texts: list[str] = []
    sidebar_texts: list[str] = []
    sidebar_entries: list[tuple[dict[str, int], str]] = []
    sidebar_lists: list[tuple[dict[str, int], Any]] = []
    coworker_records_raw: list[list[str]] = []
    coworker_list_scrollable = False
    coworker_offscreen_records = False
    coworker_more_candidates: list[Any] = []

    _header_ignore = frozenset({
        "收藏", "转发", "举报", "不合适", "打招呼", "继续沟通", "继续打招呼", "立即沟通", "已沟通", "已打招呼",
        "关闭", "×", "✕", "下一位", "上一位", "同事沟通进度", "我的沟通进度", "协作进度",
        "查看你和同事的沟通进度记录",
    })

    def _is_within_dialog(b: dict[str, int]) -> bool:
        return b["width"] > 0 and b["height"] > 0

    for desc in iter_raw_descendants(dialog, walker=walker, max_nodes=700):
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

        if not off and ct in (CT_BUTTON, CT_HYPERLINK):
            if ct == CT_BUTTON and name in allowed_greeting:
                greeting_candidates.append((desc, name, b))
            elif name in _OVERLAY_CLOSE_NAMES:
                navigation["close"].append(desc)
            elif name in _OVERLAY_NEXT_NAMES:
                navigation["next"].append(desc)
            elif name in _OVERLAY_PREV_NAMES:
                navigation["prev"].append(desc)
        if not off and set(_element_class_name(desc).split()) & {"lib-standard-resume", "boss-layer__lock-scroll"}:
            shell_close_buttons.extend(
                child for child in iter_raw_children(desc, walker)
                if "close-btn" in _element_class_name(child).split() and not _element_is_offscreen(child)
                and _element_name(child).strip() in ("", *_OVERLAY_CLOSE_NAMES)
            )

        # Track right-sidebar List containers for structured coworker record extraction
        if ct == CT_LIST and not off and _is_within_dialog(b):
            rel_x = (b["x"] - dx) / dw
            if rel_x >= 0.55:
                sidebar_lists.append((b, desc))

        # Coworker tab / sidebar texts / candidate identity header texts
        if name and ct in (CT_TAB_ITEM, CT_TEXT, CT_BUTTON, CT_LIST_ITEM, CT_GROUP):
            if (name in coworker_tab_set or _COWORKER_TAB_LABEL_RE.match(name)) and coworker_tab is None:
                coworker_tab = desc
                coworker_tab_name = name
                coworker_tab_bounds = dict(b)
            elif _MY_PROGRESS_TAB_LABEL_RE.match(name) and my_progress_tab is None:
                my_progress_tab = desc
            rel_x = (b["x"] - dx) / dw if _is_within_dialog(b) else 0.0
            rel_y = (b["y"] - dy) / dh if _is_within_dialog(b) else 0.0
            if not off and rel_x < 0.58 and rel_y <= 0.25 and set(_element_class_name(desc).split()) & {"geek-name", "candidate-name"}:
                semantic_names.add(name)
            if rel_x >= 0.58 and not off and ct == CT_TEXT and name not in FORBIDDEN_DESTRUCTIVE_NAMES:
                sidebar_texts.append(name)
                sidebar_entries.append((b, name))
            elif (
                not off
                and ct == CT_TEXT
                and rel_x < 0.58
                and name not in FORBIDDEN_DESTRUCTIVE_NAMES
                and name not in _header_ignore
            ):
                if rel_y <= 0.25:
                    if not active_status and _VOLATILE_OVERLAY_TEXT_RE.fullmatch(name) and (
                        name.endswith(("活跃", "在线"))
                    ):
                        active_status = name
                    if not candidate_name and (
                        re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", name)
                        or re.fullmatch(r"[\u4e00-\u9fa5A-Za-z]{1,3}[*＊]{1,4}", name)
                        or re.fullmatch(r"[\u4e00-\u9fa5](?:先生|女士|同学|师傅)", name)
                    ):
                        candidate_name = name
                    if not _is_volatile_overlay_text(name):
                        if name not in header_texts and len(header_texts) < 12:
                            header_texts.append(name)
                        if (
                            _DEMOGRAPHIC_AGE_RE.search(name)
                            or _DEMOGRAPHIC_EXP_RE.search(name)
                            or _DEMOGRAPHIC_EDU_RE.search(name)
                        ) and name not in profile_facts and len(profile_facts) < 10:
                            profile_facts.append(name)
                elif rel_y <= 0.90 and not _is_volatile_overlay_text(name):
                    if (
                        _DEMOGRAPHIC_AGE_RE.search(name)
                        or _DEMOGRAPHIC_EXP_RE.search(name)
                        or _DEMOGRAPHIC_EDU_RE.search(name)
                    ) and name not in profile_facts and len(profile_facts) < 10:
                        profile_facts.append(name)
                    elif (
                        _BODY_ANCHOR_SPAN_RE.search(name)
                        or any(kw in name for kw in _BODY_ORG_KEYWORDS)
                        or (4 <= len(name) <= 36 and name != candidate_name)
                    ) and name not in body_anchors and len(body_anchors) < 8:
                        body_anchors.append(name)

    if not navigation["close"] and shell_close_buttons:
        navigation["close"] = shell_close_buttons
    if not navigation["close"]:
        # Real BOSS Electron nests the outer close icon inside 1-3 full-dialog
        # shell Groups (all with empty ClassName in Chromium UIA), as a sibling
        # of the content container. Walk only full-dialog shell Groups (never
        # entering the narrow left resume column or right sidebar action bar)
        # and accept the unnamed top-right square close Group with a single
        # unnamed Image child whether that Image is marked offscreen or visible.
        shell_queue: deque[tuple[Any, int]] = deque([(dialog, 0)])
        visited_shells: set[int] = {id(dialog)}
        seen_close_ids: set[int] = set()
        while shell_queue:
            container, depth = shell_queue.popleft()
            for node in iter_raw_children(container, walker):
                if _element_control_type(node) != CT_GROUP or _element_is_offscreen(node):
                    continue
                box = _element_bounds(node)
                if (
                    depth < 3
                    and (
                        box["width"] >= dw * 0.90
                        or (box["width"] >= dw * 0.70
                            and box["height"] >= dh * 0.98
                            and abs(box["y"] - dy) <= 5
                            and abs(2 * box["x"] + box["width"] - (2 * dx + dw)) <= 10
                            and not _element_name(node).strip())
                    )
                    and box["height"] >= dh * 0.90
                    and id(node) not in visited_shells
                ):
                    visited_shells.add(id(node))
                    shell_queue.append((node, depth + 1))
                    continue
                label = _element_name(node).strip()
                cls_low = _element_class_name(node).lower()
                max_close_w = max(64.0, dw * 0.09)
                max_close_h = max(64.0, dh * 0.10)
                if (
                    not 0 < box["width"] <= max_close_w
                    or not 0 < box["height"] <= max_close_h
                    or abs(box["width"] - box["height"]) > max(12.0, box["height"] * 0.45)
                    or not (dx + dw * 0.85) <= box["x"] <= (dx + dw - box["width"] + max(12, box["width"] // 2))
                    or not (dy - max(12, box["height"] // 2)) <= box["y"] <= (dy + dh * 0.12)
                ):
                    continue
                if id(node) in seen_close_ids:
                    continue
                if label in _OVERLAY_CLOSE_NAMES or "close-btn" in cls_low.split():
                    seen_close_ids.add(id(node))
                    navigation["close"].append(node)
                    continue
                children = iter_raw_children(node, walker)
                has_click_action = (
                    _element_legacy_default_action(node).casefold() in {"点击", "click", "按", "press"}
                    or _supports_invoke(node)
                )
                if (
                    not label
                    and len(children) == 1
                    and _element_control_type(children[0]) == CT_IMAGE
                    and not _element_name(children[0]).strip()
                    and has_click_action
                ):
                    seen_close_ids.add(id(node))
                    navigation["close"].append(node)

    def _is_descendant_of(parent: Any, target: Any, max_depth: int = 4) -> bool:
        if parent is target:
            return False
        q: deque[tuple[Any, int]] = deque([(parent, 0)])
        seen: set[int] = {id(parent)}
        while q:
            cur, d = q.popleft()
            if d >= max_depth:
                continue
            for ch in iter_raw_children(cur, walker):
                if ch is target:
                    return True
                if id(ch) not in seen:
                    seen.add(id(ch))
                    q.append((ch, d + 1))
        return False

    def _all_on_single_nesting_chain(items: list[Any]) -> bool:
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if not (_is_descendant_of(items[i], items[j]) or _is_descendant_of(items[j], items[i])):
                    return False
        return True

    def _pick_close_btn(cands: list[Any]) -> Any | None:
        if not cands:
            return None
        if len(cands) == 1:
            return cands[0]
        explicit = [
            el
            for el in cands
            if (
                _element_name(el).strip() in _OVERLAY_CLOSE_NAMES
                or "close" in _element_class_name(el).lower()
                or "close" in _element_automation_id(el).lower()
            )
        ]
        pool = explicit if explicit else (cands if _all_on_single_nesting_chain(cands) else [])
        if not pool:
            return None
        if len(pool) == 1:
            return pool[0]
        if not _all_on_single_nesting_chain(pool):
            labeled = [el for el in pool if _element_name(el).strip() in _OVERLAY_CLOSE_NAMES]
            if len(labeled) == 1:
                return labeled[0]
            return None

        def _rank(el: Any) -> tuple[int, int, int]:
            nm = _element_name(el).strip()
            b = _element_bounds(el)
            area = max(1, b["width"] * b["height"]) if (b["width"] > 0 and b["height"] > 0) else 10**8
            has_label = 1 if nm in _OVERLAY_CLOSE_NAMES else 0
            has_inv = 1 if (_supports_invoke(el) or _element_legacy_default_action(el)) else 0
            return (has_label, has_inv, -area)

        return max(pool, key=_rank)

    close_btn = _pick_close_btn(navigation["close"])
    next_btn = navigation["next"][0] if len(navigation["next"]) == 1 else None
    prev_btn = navigation["prev"][0] if len(navigation["prev"]) == 1 else None

    if greeting_candidates:
        def _rank_greeting_btn(item: tuple[Any, str, dict[str, int]]) -> tuple[int, int, int, int, int]:
            el, nm, box = item
            act = _element_legacy_default_action(el).strip().casefold()
            not_ancestor = 0 if act in ("点击祖先实体", "click ancestor") else 1
            explicit_act = 1 if act in ("按", "press", "点击", "click") else 0
            has_bounds = 1 if (box["width"] > 0 and box["height"] > 0) else 0
            in_sidebar = 1 if (has_bounds and dw > 1 and (box["x"] - dx) / dw >= 0.45) else 0
            compact = 1 if (not has_bounds or box["width"] <= max(320, int(dw * 0.45))) else 0
            return (not_ancestor, explicit_act, has_bounds, in_sidebar, compact)

        greeting_btn, greeting_name, greeting_bounds = max(greeting_candidates, key=_rank_greeting_btn)

    # Structured coworker record extraction from right-sidebar List -> ListItem groups
    # Preserves pairing between "向Ta发起沟通" text and its sibling timestamp Text node (e.g. "2026-12-10 10:58").
    # Note: Do NOT require y > 0 because secondary monitors above primary have negative virtual-desktop Y coordinates!
    tab_has_bounds = (
        coworker_tab is not None
        and int(coworker_tab_bounds.get("width", 0)) > 0
        and int(coworker_tab_bounds.get("height", 0)) > 0
    )
    tab_top_y = int(coworker_tab_bounds.get("y", 0)) if tab_has_bounds else 0

    for list_bounds, list_elem in sidebar_lists:
        if tab_has_bounds and list_bounds["y"] < tab_top_y - 16:
            continue
        list_nodes = list(iter_raw_descendants(list_elem, walker=walker, max_nodes=121))
        if not any("mate-log-item" in _element_class_name(n).split() for n in list_nodes) and not any(
            re.search(r"向\s*(?:ta|他|她)\s*发起沟通", _element_name(n), re.I) for n in list_nodes
        ):
            continue
        if len(list_nodes) > 120:
            coworker_offscreen_records = True
        # Check ScrollPattern (10004) without failing if unsupported
        try:
            sp = list_elem.GetCurrentPattern(10004)
            if sp is not None and bool(getattr(sp, "CurrentVerticallyScrollable", False)):
                view_size = float(getattr(sp, "CurrentVerticalViewSize", 0.0) or 0.0)
                if view_size <= 0.0 or view_size < 99.0:
                    coworker_list_scrollable = True
        except Exception:
            pass
        for child in list_nodes:
            if (
                tab_has_bounds
                and _element_control_type(child) in (CT_BUTTON, CT_HYPERLINK)
                and not _element_is_offscreen(child)
                and is_coworker_more_label(_element_name(child))
            ):
                coworker_more_candidates.append(child)
                if _element_name(child) not in coworker_texts:
                    coworker_texts.append(_element_name(child))
            if _element_control_type(child) != CT_LIST_ITEM:
                continue
            item_off = _element_is_offscreen(child)
            item_lines: list[str] = []
            own_name = _element_name(child).strip()
            if own_name and own_name not in FORBIDDEN_DESTRUCTIVE_NAMES:
                item_lines.append(own_name)
            for sub in iter_raw_descendants(child, walker=walker, max_nodes=30):
                if _element_control_type(sub) == CT_TEXT:
                    sub_name = _element_name(sub).strip()
                    if not sub_name or sub_name in FORBIDDEN_DESTRUCTIVE_NAMES:
                        continue
                    if _element_is_offscreen(sub) or item_off:
                        if any(m in sub_name for m in ("向Ta发起沟通", "向 Ta 发起沟通", "发起沟通")):
                            coworker_offscreen_records = True
                        continue
                    if sub_name not in item_lines:
                        item_lines.append(sub_name)
            if item_off:
                if any(m in own_name for m in ("向Ta发起沟通", "向 Ta 发起沟通", "发起沟通")):
                    coworker_offscreen_records = True
                continue
            item_cls = _element_class_name(child)
            is_cw_item = ("mate-log-item" in item_cls) or any(
                re.search(
                    r"(?:向\s*(?:Ta|ta|TA|他|她)\s*发起沟通|发起了?沟通|已向\s*(?:Ta|ta|TA|他|她)\s*打招呼|联系了\s*(?:Ta|ta|TA|他|她)|与\s*(?:Ta|ta|TA|他|她)\s*沟通|(?<!未)沟通过)",
                    ln,
                    re.I,
                )
                for ln in item_lines
            )
            if item_lines and is_cw_item:
                coworker_records_raw.append(item_lines)

    # Build coworker_texts: include ALL texts in the coworker panel (including standalone timestamp nodes!)
    _cw_chrome_skip = frozenset({"收藏", "转发", "举报", "不合适", "打招呼", "继续沟通", "继续打招呼", "立即沟通"})
    _cw_kw_hints = (
        "同事",
        "沟通",
        "向Ta发起沟通",
        "向 Ta 发起沟通",
        "暂无",
        "天前",
        "小时前",
        "分钟前",
        "周前",
        "个月前",
        "刚刚",
        "昨天",
        "今天",
        "前天",
    )
    _cw_ts_re = re.compile(
        r"\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}|\d{1,2}[-/.月]\d{1,2}日?|\d{1,2}:\d{2}"
    )

    def _append_cw_text(val: str) -> None:
        if val and val not in coworker_texts:
            coworker_texts.append(val)

    for grp in coworker_records_raw:
        for line in grp:
            _append_cw_text(line)

    for b, name in sidebar_entries:
        if name in _cw_chrome_skip:
            continue
        if tab_has_bounds:
            # Scope strictly to coworker panel at/below the coworker tab header
            if b["y"] >= tab_top_y - 4:
                _append_cw_text(name)
        else:
            if any(k in name for k in _cw_kw_hints) or _cw_ts_re.search(name):
                _append_cw_text(name)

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
    resume_anchor_id = _resume_anchor(chosen_canvas, found_resume_doc)

    geek_ids = _extract_geek_ids((
        dialog_aid, found_resume_url, _element_value(found_resume_doc) if found_resume_doc is not None else "",
    ))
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
        greeting_button_bounds=greeting_bounds if greeting_candidates else {},
        greeted=bool(greeting_name and greeting_name != "打招呼"),
        close_button=close_btn,
        next_button=next_btn,
        prev_button=prev_btn,
        coworker_tab=coworker_tab,
        coworker_tab_name=coworker_tab_name,
        my_progress_tab=my_progress_tab,
        candidate_name=next(iter(semantic_names)) if len(semantic_names) == 1 else candidate_name,
        header_texts=header_texts,
        active_status=active_status,
        profile_facts=profile_facts,
        body_anchors=body_anchors,
        resume_anchor_id=resume_anchor_id,
        native_geek_id=next(iter(geek_ids)) if len(geek_ids) == 1 else "",
        native_identity_conflict=len(geek_ids) > 1,
        coworker_texts=coworker_texts,
        sidebar_texts=sidebar_texts,
        coworker_records_raw=coworker_records_raw,
        coworker_list_scrollable=coworker_list_scrollable,
        coworker_offscreen_records=coworker_offscreen_records,
        coworker_more_control=coworker_more_candidates[0] if len(coworker_more_candidates) == 1 else None,
    )


def _is_promo_card(group, texts):
    # Match the promotion heading, never a candidate's standalone “热搜” tag.
    labels = ("热搜牛人推荐", "热搜牛人相关推荐", "热搜牛人", "广告", "推广广告")
    tokens = ["".join(text.split()) for text in (_element_name(group), *texts) if text]
    return any(t in labels or t.startswith(("热搜牛人推荐", "热搜牛人相关推荐")) for t in tokens) or (
        "热搜牛人推荐" in "".join(tokens[:4])
    )


def extract_recommend_cards(
    recommend_doc_element: Any,
    *,
    walker: Any = None,
    greeting_names: tuple[str, ...] = GREETING_BUTTON_NAMES,
    resolve_actions: bool = True,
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
            candidate_names: set[str] = set()
            already_viewed = "has-viewed" in _element_class_name(group).split()
            descendants = iter_raw_descendants(group, walker=walker, max_nodes=300)
            for desc in descendants:
                ct = _element_control_type(desc)
                if not _element_is_offscreen(desc):
                    classes = set(_element_class_name(desc).split())
                    if classes & {"geek-name", "candidate-name"} and _element_name(desc).strip():
                        candidate_names.add(_element_name(desc).strip())
                    already_viewed |= (
                        ("has-viewed" in classes and bool(classes & {"candidate-card-wrap", "card-inner"}))
                        or (ct == CT_TEXT and _element_name(desc).strip() == "已查看")
                    )
                if ct == CT_IMAGE:
                    has_image = True
                elif ct == CT_BUTTON:
                    name = _element_name(desc).strip()
                    matched_name = ""
                    if name in allowed_names:
                        matched_name = name
                    elif name:
                        for g_name in greeting_names:
                            if name.endswith(g_name) and len(name) <= len(g_name) + 3:
                                matched_name = g_name
                                break
                    if matched_name and action_btn is None:
                        action_btn = desc
                        action_name = matched_name
                elif ct == CT_TEXT:
                    txt = _element_name(desc).strip()
                    if txt:
                        texts.append(txt)
            if _is_promo_card(group, texts) or (row is not group and _is_promo_card(row, ())):
                continue
            if has_image and action_btn is not None:
                card_nodes = descendants[:40]
                geek_ids = _extract_geek_ids(raw for raw, _ in _chat_native_id_sources(group, card_nodes))
                # The greeting loop re-resolves and validates the selected body
                # before dispatch. Avoid live pattern calls on every other card.
                open_target = resolve_card_open_target(
                    group, walker=walker, greeting_names=greeting_names,
                ) if resolve_actions else None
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
                        scroll_item_supported=resolve_actions and (_supports_scroll_item(group) or _supports_scroll_item(row)),
                        open_target=open_target,
                        already_viewed=already_viewed,
                        native_geek_id=next(iter(geek_ids)) if len(geek_ids) == 1 else "",
                        native_identity_conflict=len(geek_ids) > 1,
                        source_candidate_name=next(iter(candidate_names)) if len(candidate_names) == 1 else "",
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
    best_job_selector_rank: tuple[int, int, int, int, int] = (-1, -1, -1, -1, 0)
    current_job_title = ""
    filter_button = None
    filter_button_explicit = False
    filter_badge_count = 0
    filter_label_re = re.compile(r"^筛选(?:[·•\s(（]*(\d+)[)）]?)?$")
    header_noise_exact = frozenset({*_RECOMMEND_SUBTAB_NAMES, "筛选", "去更新", "调整顺序", "全部职位"})

    def _is_header_notice_text(text: str) -> bool:
        return ("请及时更新" in text) or ("过期后将下线" in text)

    def _is_icon_glyph(text: str) -> bool:
        return len(text) == 1 and ord(text) >= 0xE000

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
        elif ct in (CT_GROUP, CT_BUTTON):
            b = _element_bounds(desc)
            action = _element_legacy_default_action(desc).strip().lower()
            own_nm = _element_name(desc).strip()
            explicit_click = action in ("点击", "按", "click", "press", "选择", "select")
            ancestor_click = ("祖先" in action) or ("ancestor" in action)
            if ct == CT_BUTTON or explicit_click or _supports_invoke(desc):
                child_texts = [
                    _element_name(n).strip()
                    for n in iter_raw_descendants(desc, walker=walker, max_nodes=30)
                    if _element_control_type(n) == CT_TEXT and _element_name(n).strip()
                ]
                probe_texts = ([own_nm] if own_nm else []) + child_texts
                if filter_button is None or (explicit_click and not filter_button_explicit):
                    joined_filter = "".join(child_texts).strip()
                    for candidate_lbl in sorted((*probe_texts, joined_filter), key=lambda label: label == "筛选"):
                        fm = filter_label_re.match(candidate_lbl)
                        if fm:
                            filter_button = desc
                            filter_button_explicit = explicit_click
                            if fm.group(1):
                                filter_badge_count = int(fm.group(1))
                            elif len(child_texts) >= 2 and child_texts[0] == "筛选" and child_texts[1].isdigit():
                                filter_badge_count = int(child_texts[1])
                            break
                if ct == CT_GROUP and b["width"] > 180 and (b["height"] == 0 or b["height"] <= 120) and child_texts:
                    meaningful_texts = [
                        t
                        for t in child_texts
                        if not _is_icon_glyph(t)
                        and not t.isdigit()
                        and t not in header_noise_exact
                        and not filter_label_re.match(t)
                        and not _is_header_notice_text(t)
                    ]
                    if not meaningful_texts:
                        continue
                    contains_non_job_controls = any(
                        (t in _RECOMMEND_SUBTAB_NAMES)
                        or bool(filter_label_re.match(t))
                        or (t == "去更新")
                        or _is_header_notice_text(t)
                        for t in child_texts
                    )
                    candidate_title = max(meaningful_texts, key=len)
                    is_clean_box = 1 if (not contains_non_job_controls and len(meaningful_texts) <= 3) else 0
                    has_job_hint = (
                        1
                        if any(("_" in t or "元" in t or "k" in t.lower() or "/" in t or "+" in t) for t in meaningful_texts)
                        else 0
                    )
                    # Prefer clean single-job explicit-click box over outer headerWrap wrappers ("点击祖先实体")
                    rank = (
                        is_clean_box,
                        1 if explicit_click else 0,
                        0 if ancestor_click else 1,
                        has_job_hint,
                        -int(b["width"]),
                    )
                    if rank > best_job_selector_rank:
                        best_job_selector_rank = rank
                        job_selector = desc
                        current_job_title = candidate_title

    return {
        "found": True,
        "header_element": header,
        "sub_tabs": sub_tabs,
        "job_selector": job_selector,
        "current_job_title": current_job_title,
        "filter_button": filter_button,
        "filter_badge_count": filter_badge_count,
    }


_RECOMMEND_SUBTAB_NAMES = frozenset({"推荐", "精选", "精选牛人", "新牛人", "最新"})
_RECOMMEND_EMPTY_HINTS = (
    "暂无推荐牛人",
    "暂无合适牛人",
    "暂无更多推荐",
    "暂无匹配牛人",
    "没有找到符合条件的牛人",
    "去发布职位",
    "先发布职位",
    "加载中",
)


def _normalize_recommend_job_match_text(raw: str) -> tuple[str, str]:
    """Return ``(normalized, compact_no_space)`` forms for robust recommend job title matching."""
    nfkc = unicodedata.normalize("NFKC", str(raw or ""))
    collapsed = " ".join(nfkc.split()).strip()
    collapsed = re.sub(r"(?:\.{2,}|…+)\s*$", "", collapsed).strip()
    low = collapsed.lower()
    compact = re.sub(r"\s+", "", low)
    return low, compact


def match_recommend_job_title(option_label: str, target_job_title: str) -> int:
    """Return a match score (>0 when matched) between a BOSS recommend job label and target title.

    BOSS Electron v1.7.5 formats recommend header/dropdown options as:
    ``<job_title> _ <company> _ <city> <salary>``.
    Supports normalized full-width/half-width punctuation, spacing variance, and trailing ellipsis.
    """
    raw_target = " ".join(str(target_job_title or "").split()).strip()
    raw_option = " ".join(str(option_label or "").split()).strip()
    if not raw_target or not raw_option:
        return 0

    target_prefix_raw = re.split(r"\s+_\s+|\s+_|_\s+", raw_target, maxsplit=1)[0].strip()
    clean_target, _, _ = clean_boss_job_title(target_prefix_raw or raw_target)
    t_norm, t_compact = _normalize_recommend_job_match_text(clean_target or target_prefix_raw or raw_target)
    if not t_norm:
        return 0

    # Split "<job_title> _ <company> _ <city> <salary>" prefix when present
    opt_prefix_raw = re.split(r"\s+_\s+|\s+_|_\s+", raw_option, maxsplit=1)[0].strip()
    clean_opt_prefix, _, _ = clean_boss_job_title(opt_prefix_raw)
    clean_opt_full, _, _ = clean_boss_job_title(raw_option)
    p_norm, p_compact = _normalize_recommend_job_match_text(clean_opt_prefix or opt_prefix_raw)
    f_norm, f_compact = _normalize_recommend_job_match_text(clean_opt_full or raw_option)

    if p_norm == t_norm or (t_compact and p_compact == t_compact):
        return 4
    if f_norm == t_norm or (t_compact and f_compact == t_compact):
        return 3
    if len(t_compact) >= 4 and (
        p_norm.startswith(t_norm)
        or t_norm.startswith(p_norm)
        or (len(p_compact) >= 4 and (p_compact.startswith(t_compact) or t_compact.startswith(p_compact)))
    ):
        return 2
    if len(t_compact) >= 4 and (
        t_norm in f_norm
        or t_compact in f_compact
        or (len(p_compact) >= 4 and (p_norm in t_norm or p_compact in t_compact))
    ):
        return 1
    return 0


def extract_recommend_job_dropdown_options(
    recommend_doc_element: Any,
    *,
    job_selector: Any = None,
    walker: Any = None,
    extra_roots: list[Any] | tuple[Any, ...] | None = None,
    deadline: float | None = None,
) -> list[dict[str, Any]]:
    """Extract clickable job options from an open recommend-page top job dropdown.

    ``deadline`` (``time.monotonic()`` based) bounds the UIA walk so a huge tree can never stall a
    job switch for 30–40 seconds; the partial result found so far is returned.

    Skips the heavy ``recommend-list`` candidate subtree and any nested ``CT_DOCUMENT``
    (e.g. embedded ``c-resume`` drawer) so pre-open page content, warning banners, or
    candidate cards are never mistaken for dropdown options.
    """
    if not _is_live_element(recommend_doc_element):
        return []

    sel_bounds = _element_bounds(job_selector) if _is_live_element(job_selector) else {"x": 0, "y": 0, "width": 0, "height": 0}
    has_sel_bounds = sel_bounds["width"] > 0 and sel_bounds["height"] > 0
    sel_id = id(job_selector) if _is_live_element(job_selector) else 0

    # Identify recommend-list container & its ListItems so candidate rows are never mistaken for job options
    rec_list_container = find_element_by_automation_id(
        recommend_doc_element,
        "recommend-list",
        walker=walker,
        control_types=(CT_GROUP,),
    )
    rec_list_y_exclude: set[tuple[int, int, int, int]] = set()
    rec_list_nodes: set[int] = set()
    if _is_live_element(rec_list_container):
        for n in iter_raw_descendants(rec_list_container, walker=walker, max_nodes=80):
            if _element_control_type(n) == CT_LIST_ITEM:
                rec_list_nodes.add(id(n))
                nb = _element_bounds(n)
                if nb["width"] > 0:
                    rec_list_y_exclude.add((nb["x"], nb["y"], nb["width"], nb["height"]))

    filter_label_re = re.compile(r"^筛选(?:[·•\s(（]*\d+[)）]?)?$")
    ignore_exact_labels = frozenset(
        {
            *_RECOMMEND_SUBTAB_NAMES,
            *GREETING_BUTTON_NAMES,
            "筛选",
            "清空",
            "重置",
            "确定",
            "取消",
            "全部职位",
            "发布职位",
            "去发布职位",
            "不限",
            "去更新",
            "调整顺序",
            "收藏",
            "转发",
            "举报",
            "经历概览",
        }
    )

    def _is_non_job_notice_label(text: str) -> bool:
        return ("请及时更新" in text) or ("过期后将下线" in text) or ("客户关系" in text)

    def _looks_like_job_option_label(text: str) -> bool:
        if any(sep in text for sep in (" _ ", "_", "元/月", "元/小时", "元/天", "K", "k", "/", "+")):
            return True
        return False

    def _bounds_ok_for_dropdown(b: dict[str, int], *, strict_item: bool) -> bool:
        has_bounds = b["width"] > 0 and b["height"] > 0
        if has_bounds and (b["x"], b["y"], b["width"], b["height"]) in rec_list_y_exclude:
            return False
        if not has_sel_bounds or not has_bounds:
            return strict_item
        min_w = max(100 if strict_item else 140, int(sel_bounds["width"] * 0.45))
        max_w = max(sel_bounds["width"] + 260, int(sel_bounds["width"] * 1.4))
        # BOSS right-aligns its popup and can extend it far to the left of a
        # narrow selector. Keep the width/overlap guards for unrelated widgets.
        right_aligned = abs(b["x"] + b["width"] - sel_bounds["x"] - sel_bounds["width"]) <= max(24, sel_bounds["height"])
        if right_aligned:
            max_w = max(max_w, sel_bounds["width"] * 2)
        if b["width"] < min_w or b["width"] > max_w:
            return False
        if b["height"] > (max(120, sel_bounds["height"] * 2) if right_aligned else 120):
            return False
        # Dropdown items sit below the selector's top half
        if b["y"] < sel_bounds["y"] + max(8, sel_bounds["height"] // 2):
            return False
        max_y_offset = 900 if strict_item else 620
        if b["y"] > sel_bounds["y"] + sel_bounds["height"] + max_y_offset:
            return False
        # Must align horizontally with the job selector (reject right-side resume panels & full-width banners)
        if not right_aligned and abs(b["x"] - sel_bounds["x"]) > max(180, int(sel_bounds["width"] * 0.5)):
            return False
        sel_right = sel_bounds["x"] + sel_bounds["width"]
        opt_right = b["x"] + b["width"]
        horiz_overlap = min(sel_right, opt_right) - max(sel_bounds["x"], b["x"])
        min_overlap = min(80, max(30, min(sel_bounds["width"], b["width"]) // 4))
        if horiz_overlap < min_overlap:
            return False
        return True

    def _extract_from_root(root_el: Any, *, source_name: str) -> list[dict[str, Any]]:
        if not _is_live_element(root_el):
            return []
        strict_opts: list[dict[str, Any]] = []
        fallback_opts: list[dict[str, Any]] = []
        seen_strict: set[str] = set()
        seen_fallback: set[str] = set()

        def _skip_heavy_subtrees(node: Any) -> bool:
            aid = _element_automation_id(node)
            if aid == "recommend-list":
                return True
            if node is not root_el and _element_control_type(node) == CT_DOCUMENT:
                # Never descend into nested iframe documents (e.g. c-resume drawer)
                return True
            return False

        for desc in iter_raw_descendants(
            root_el,
            walker=walker,
            max_nodes=1600,
            skip_subtree=_skip_heavy_subtrees,
        ):
            if deadline is not None and time.monotonic() > deadline:
                break
            if id(desc) in rec_list_nodes or (sel_id and id(desc) == sel_id):
                continue
            ct = _element_control_type(desc)
            if ct not in (CT_LIST_ITEM, CT_MENU_ITEM, CT_BUTTON, CT_GROUP):
                continue
            if _element_is_offscreen(desc):
                continue

            is_strict_item = ct in (CT_LIST_ITEM, CT_MENU_ITEM)
            b = _element_bounds(desc)
            if not _bounds_ok_for_dropdown(b, strict_item=is_strict_item):
                continue

            action = _element_legacy_default_action(desc).strip().lower()
            ancestor_click = ("祖先" in action) or ("ancestor" in action)
            if ancestor_click:
                # Chromium sets "点击祖先实体" on non-interactive wrappers & resume list items
                continue
            explicit_click = action in ("点击", "按", "click", "press", "选择", "select")
            if is_strict_item:
                if action and not explicit_click:
                    continue
            else:
                # Non-strict CT_GROUP/CT_BUTTON fallback requires explicit click action (never bare InvokePattern
                # since Electron reports InvokePattern=True on passive page containers/banners).
                if not explicit_click:
                    continue

            has_greeting_btn = False
            txts: list[str] = []
            item_name = " ".join(_element_name(desc).split()).strip()
            if item_name:
                txts.append(item_name)
            for child in iter_raw_descendants(desc, walker=walker, max_nodes=40):
                cct = _element_control_type(child)
                if cct == CT_BUTTON:
                    bname = _element_name(child).strip()
                    if bname in GREETING_BUTTON_NAMES:
                        has_greeting_btn = True
                        break
                elif cct == CT_TEXT:
                    t = " ".join(_element_name(child).split()).strip()
                    if t and t not in txts:
                        txts.append(t)
            if has_greeting_btn or not txts:
                continue

            non_badge = [
                t
                for t in txts
                if len(t) > 1
                and not t.isdigit()
                and t not in ignore_exact_labels
                and not filter_label_re.match(t)
                and not _is_non_job_notice_label(t)
            ]
            if not non_badge:
                continue

            main_label = max(non_badge, key=len)
            if (
                main_label in ignore_exact_labels
                or len(main_label) < 2
                or filter_label_re.match(main_label)
                or _is_non_job_notice_label(main_label)
            ):
                continue
            # Avoid capturing an entire container that concatenated multiple job rows
            if not is_strict_item and (len(txts) > 6 or len(main_label) > 120):
                continue
            if not is_strict_item and not _looks_like_job_option_label(main_label):
                continue

            badges = [t for t in txts if t != main_label]
            is_pending = any(b_txt in ("待", "待开放", "审", "审核中") for b_txt in badges)
            is_closed = is_closed_job_title(main_label) or any(
                b_txt in ("关", "已关闭", "已下线", "停") for b_txt in badges
            )
            entry = {
                "element": desc,
                "label": main_label,
                "badges": badges,
                "is_pending": is_pending,
                "is_closed": is_closed,
                "bounds": b,
                "control_type": ct,
                "source": source_name,
            }
            if is_strict_item:
                if main_label not in seen_strict:
                    seen_strict.add(main_label)
                    strict_opts.append(entry)
            else:
                if main_label not in seen_fallback:
                    seen_fallback.add(main_label)
                    fallback_opts.append(entry)

        return strict_opts if strict_opts else fallback_opts

    options = _extract_from_root(recommend_doc_element, source_name="recommend_frame")
    if not options and extra_roots:
        for idx, extra_el in enumerate(extra_roots):
            if deadline is not None and time.monotonic() > deadline:
                break
            if not _is_live_element(extra_el) or extra_el is recommend_doc_element:
                continue
            extra_opts = _extract_from_root(extra_el, source_name=f"extra_root_{idx}")
            if extra_opts:
                options = extra_opts
                break
    return options


_JOB_DROPDOWN_OPEN_ANCHORS = ("请输入职位名称", "调整顺序")


def detect_recommend_job_dropdown_open(
    roots: list[Any] | tuple[Any, ...],
    *,
    walker: Any = None,
    deadline: float | None = None,
    max_nodes: int = 1500,
) -> dict[str, Any]:
    """Cheap, time-bounded check whether the recommend job dropdown popover is already mounted.

    The popover always carries the 「请输入职位名称」search box and the 「调整顺序」footer.  Seeing either
    on screen means a further click on the selector would *close* it, so callers must not toggle.
    """
    found: dict[str, Any] = {"open": False, "search": None, "order": None}

    def _skip(node: Any) -> bool:
        return _element_automation_id(node) == "recommend-list" or _element_control_type(node) == CT_DOCUMENT

    for root in roots or ():
        if not _is_live_element(root):
            continue
        for node in iter_raw_descendants(
            root,
            walker=walker,
            max_nodes=max_nodes,
            skip_subtree=lambda n, _r=root: n is not _r and _skip(n),
        ):
            if deadline is not None and time.monotonic() > deadline:
                return found
            if _element_is_offscreen(node):
                continue
            texts = (" ".join(_element_name(node).split()).strip(), " ".join(_element_value(node).split()).strip())
            for txt in texts:
                if not txt:
                    continue
                if "请输入职位名称" in txt and found["search"] is None:
                    found["search"] = node
                elif txt == "调整顺序" and found["order"] is None:
                    found["order"] = node
            if found["search"] is not None or found["order"] is not None:
                found["open"] = True
                if found["search"] is not None and found["order"] is not None:
                    return found
        if found["open"]:
            return found
    return found


def extract_open_dropdown_options_by_anchor(
    roots: list[Any] | tuple[Any, ...],
    hint: dict[str, Any],
    *,
    job_selector: Any = None,
    walker: Any = None,
    deadline: float | None = None,
) -> list[dict[str, Any]]:
    """Read job options of an already-open dropdown by geometry between its search box and footer.

    Independent of the selector-relative bounds / ``点击`` default-action filters of
    :func:`extract_recommend_job_dropdown_options`, so an expanded popover can never read as empty.
    """
    search_b = _element_bounds(hint["search"]) if _is_live_element(hint.get("search")) else None
    order_b = _element_bounds(hint["order"]) if _is_live_element(hint.get("order")) else None
    if search_b is not None and (search_b["width"] <= 0 or search_b["height"] <= 0):
        search_b = None
    if order_b is not None and (order_b["width"] <= 0 or order_b["height"] <= 0):
        order_b = None
    if search_b is None and order_b is None:
        return []
    top = (search_b["y"] + search_b["height"]) if search_b else order_b["y"] - 900
    bottom = order_b["y"] if order_b else top + 900
    sel_b = _element_bounds(job_selector) if _is_live_element(job_selector) else None
    if search_b and search_b["width"] >= 180:
        pad = max(32, search_b["height"])
        left, right = search_b["x"] - pad, search_b["x"] + search_b["width"] + pad
    elif sel_b and sel_b["width"] > 0:
        left, right = sel_b["x"] - 60, sel_b["x"] + sel_b["width"] + 60
    else:
        ref = search_b or order_b
        left, right = ref["x"] - 400, ref["x"] + max(ref["width"], 800) + 400

    if order_b:
        left = min(left, order_b["x"] - max(48, 2 * order_b["height"]))
    row_height_limit = max(140, 2 * (search_b or sel_b or {}).get("height", 0))
    ignore = {"调整顺序", "请输入职位名称", "全部职位", "发布职位", "去发布职位", "不限", "筛选", "清空", "确定", "取消"}
    options: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _skip(node: Any) -> bool:
        return _element_automation_id(node) == "recommend-list" or _element_control_type(node) == CT_DOCUMENT

    for root in roots or ():
        if not _is_live_element(root):
            continue
        for node in iter_raw_descendants(
            root,
            walker=walker,
            max_nodes=1500,
            skip_subtree=lambda n, _r=root: n is not _r and _skip(n),
        ):
            if deadline is not None and time.monotonic() > deadline:
                return options
            ct = _element_control_type(node)
            if ct not in (CT_LIST_ITEM, CT_MENU_ITEM, CT_GROUP, CT_TEXT, CT_BUTTON) or _element_is_offscreen(node):
                continue
            b = _element_bounds(node)
            if b["width"] <= 0 or b["height"] <= 0 or b["height"] > row_height_limit:
                continue
            if b["y"] < top - 4 or b["y"] + b["height"] > bottom + 4:
                continue
            if b["x"] < left or b["x"] + b["width"] > right:
                continue
            label = " ".join(_element_name(node).split()).strip()
            if not label and ct != CT_TEXT:
                parts = [
                    " ".join(_element_name(c).split()).strip()
                    for c in iter_raw_descendants(node, walker=walker, max_nodes=12)
                    if _element_control_type(c) == CT_TEXT and _element_name(c).strip()
                ]
                label = max(parts, key=len) if parts else ""
            if not label or label in ignore or len(label) < 4 or len(label) > 160:
                continue
            if not ("_" in label or _BOSS_SALARY_RE.search(label)):
                continue
            if label in seen:
                continue
            seen.add(label)
            options.append(
                {
                    "element": node,
                    "label": label,
                    "badges": [],
                    "is_pending": False,
                    "is_closed": is_closed_job_title(label),
                    "bounds": b,
                    "control_type": ct,
                    "source": "anchor_geometry",
                }
            )
    return options


def extract_left_nav(
    client_host_doc_element: Any,
    *,
    walker: Any = None,
) -> dict[str, Any]:
    """Locate verified Layer 1 left navigation controls (zero CSS ClassName).

    Handles both expanded sidebar (text labels present) and narrow/icon-only sidebar
    (e.g. BOSS docked at 1895px @ 175% DPI where ``nav_recommend`` has empty ``Name``
    and empty ``Value``/href, sitting directly between ``nav_chat`` and ``menu-geeksearch``).
    """
    nav: dict[str, Any] = {
        "nav_chat": None,
        "nav_recommend": None,
        "nav_search": None,
        "nav_jobs": None,
        "nav_data": None,
    }
    if not _is_live_element(client_host_doc_element):
        return nav

    search_list = find_element_by_automation_id(
        client_host_doc_element,
        "menu-geeksearch",
        walker=walker,
    )
    search_bounds: dict[str, int] | None = None
    if _is_live_element(search_list):
        search_bounds = _element_bounds(search_list)
        for desc in iter_raw_descendants(search_list, walker=walker, max_nodes=30):
            if _element_control_type(desc) == CT_HYPERLINK:
                nav["nav_search"] = desc
                sb = _element_bounds(desc)
                if sb["width"] > 0:
                    search_bounds = sb
                break

    all_links: list[dict[str, Any]] = []
    for idx, desc in enumerate(iter_raw_descendants(client_host_doc_element, walker=walker, max_nodes=400)):
        if _element_control_type(desc) != CT_HYPERLINK:
            continue
        name = _element_name(desc).strip()
        href = _element_value(desc).strip()
        b = _element_bounds(desc)
        all_links.append({"idx": idx, "el": desc, "name": name, "href": href, "bounds": b})
        if nav["nav_chat"] is None and (
            BOSS_CHAT_URL_RE.match(href) or bool(re.match(r"^(?:消息|沟通)(?:\s*\d+\+?)?$", name))
        ):
            nav["nav_chat"] = desc
        elif nav["nav_recommend"] is None and (
            BOSS_RECOMMEND_HOST_URL_RE.match(href) or name in ("推荐", "推荐牛人")
        ):
            nav["nav_recommend"] = desc
        elif nav["nav_jobs"] is None and (
            "/web/client/job/list" in href.lower() or name in ("职位", "职位管理")
        ):
            nav["nav_jobs"] = desc
        elif nav["nav_data"] is None and (
            "/data-recruit" in href.lower() or name in ("数据", "招人数据", "招聘数据")
        ):
            nav["nav_data"] = desc
        elif nav["nav_search"] is None and name in ("搜索", "搜索牛人"):
            nav["nav_search"] = desc

    # Structural fallback for collapsed icon-only left sidebar where ``推荐`` has empty Name and empty href
    if nav["nav_recommend"] is None and all_links:
        other_known_hrefs = (
            "/web/client/index",
            "/web/chat/index",
            "/web/client/job/list",
            "/web/client/interaction",
            "/web/client/business/mall",
            "/web/client/data-recruit",
            "/web/client/report/interview",
        )
        known_anchors = [
            _element_bounds(el)
            for el in (nav["nav_chat"], nav["nav_search"], nav["nav_jobs"], nav["nav_data"])
            if _is_live_element(el)
        ]
        valid_anchor_xs = [ab["x"] for ab in known_anchors if ab["width"] > 0]
        nav_col_x = min(valid_anchor_xs) if valid_anchor_xs else None

        chat_bounds = _element_bounds(nav["nav_chat"]) if _is_live_element(nav["nav_chat"]) else None
        jobs_bounds = _element_bounds(nav["nav_jobs"]) if _is_live_element(nav["nav_jobs"]) else None
        if search_bounds is None and _is_live_element(nav["nav_search"]):
            sb = _element_bounds(nav["nav_search"])
            if sb["width"] > 0:
                search_bounds = sb

        # Build left-column link list (filter by x column when bounds are present)
        col_links = []
        for item in all_links:
            b = item["bounds"]
            if nav_col_x is not None and b["width"] > 0:
                if abs(b["x"] - nav_col_x) > 40 or b["width"] > 360:
                    continue
            col_links.append(item)

        def _is_unassigned_recommend_candidate(item: dict[str, Any]) -> bool:
            el = item["el"]
            if el is nav["nav_chat"] or el is nav["nav_search"] or el is nav["nav_jobs"] or el is nav["nav_data"]:
                return False
            href_l = item["href"].lower()
            if any(k in href_l for k in other_known_hrefs):
                return False
            # Also avoid matching nav_search by identical bounds when comtypes returns distinct wrapper objects
            if search_bounds and search_bounds["width"] > 0 and item["bounds"]["width"] > 0:
                if abs(item["bounds"]["y"] - search_bounds["y"]) <= 4 and abs(item["bounds"]["x"] - search_bounds["x"]) <= 4:
                    return False
            if chat_bounds and chat_bounds["width"] > 0 and item["bounds"]["width"] > 0:
                if abs(item["bounds"]["y"] - chat_bounds["y"]) <= 4 and abs(item["bounds"]["x"] - chat_bounds["x"]) <= 4:
                    return False
            return True

        # Strategy 1: Geometrically strictly between nav_chat and nav_search (or nav_jobs)
        if chat_bounds and chat_bounds["width"] > 0:
            upper_y = chat_bounds["y"]
            lower_y = None
            if search_bounds and search_bounds["width"] > 0 and search_bounds["y"] > upper_y:
                lower_y = search_bounds["y"]
            elif jobs_bounds and jobs_bounds["width"] > 0 and jobs_bounds["y"] > upper_y:
                lower_y = jobs_bounds["y"]

            geo_candidates = [
                item
                for item in col_links
                if _is_unassigned_recommend_candidate(item)
                and item["bounds"]["width"] > 0
                and item["bounds"]["y"] > upper_y + 4
                and (lower_y is None or item["bounds"]["y"] < lower_y - 4)
            ]
            if geo_candidates:
                geo_candidates.sort(key=lambda it: it["bounds"]["y"])
                nav["nav_recommend"] = geo_candidates[0]["el"]

        # Strategy 2: DOM-order fallback between nav_chat and nav_search (handles zero-bound unit test mocks)
        if nav["nav_recommend"] is None:
            chat_pos = next((i for i, it in enumerate(col_links) if it["el"] is nav["nav_chat"]), None)
            search_pos = next((i for i, it in enumerate(col_links) if it["el"] is nav["nav_search"]), None)
            jobs_pos = next((i for i, it in enumerate(col_links) if it["el"] is nav["nav_jobs"]), None)
            if chat_pos is not None:
                end_pos = search_pos if (search_pos is not None and search_pos > chat_pos) else (
                    jobs_pos if (jobs_pos is not None and jobs_pos > chat_pos) else min(len(col_links), chat_pos + 2)
                )
                for it in col_links[chat_pos + 1 : end_pos]:
                    if _is_unassigned_recommend_candidate(it):
                        nav["nav_recommend"] = it["el"]
                        break

    return nav


def yesterday_china_iso(now_dt: datetime | None = None) -> str:
    """Return yesterday's ISO date (YYYY-MM-DD) in China Standard Time (UTC+8)."""
    tz_cn = timezone(timedelta(hours=8))
    ref = now_dt.astimezone(tz_cn) if now_dt is not None else datetime.now(tz_cn)
    return (ref.date() - timedelta(days=1)).isoformat()


def format_boss_backcheck_date_label(stat_date: str) -> str:
    """Return BOSS Data page backcheck date label (e.g. ``回查2026-12-10``)."""
    clean = str(stat_date or "").strip() or yesterday_china_iso()
    return f"回查{clean}"


def is_boss_job_promo_or_chrome(text: str) -> bool:
    """Return True when ``text`` is BOSS UI chrome, promo banner, action button, or non-title noise."""
    s = " ".join(str(text or "").split()).strip()
    if not s or len(s) < 2:
        return True
    if s in _BOSS_JOB_DROPDOWN_IGNORE or s in _BOSS_JOB_ACTION_TOKENS or s in _BOSS_JOB_BADGE_TOKENS:
        return True
    if s.startswith(("+", "＋")) or s.endswith(("?", "？")):
        return True
    if any(sub in s for sub in _BOSS_JOB_PROMO_SUBSTRINGS):
        return True
    if re.fullmatch(r"[\d,.\-+%]+(?:人|次|万)?", s):
        return True
    if re.fullmatch(r"\d{4}[-/]\d{2}[-/]\d{2}", s):
        return True
    if _BOSS_SALARY_RE.fullmatch(s):
        return True
    if _BOSS_EXPERIENCE_RE.fullmatch(s):
        return True
    return False


def is_closed_job_title(raw_title: str) -> bool:
    """Return True when a BOSS job title carries any closed marker.

    Matches ``(关闭)``, ``（关闭）``, ``[关闭]``, ``【关闭】``, ``已关闭``, ``已下线``,
    or titles ending with ``关闭`` (e.g. ``望春操作普工+8K+不挑人(关闭)``).
    """
    s = " ".join(str(raw_title or "").split()).strip()
    if not s:
        return False
    return bool(_CLOSED_JOB_TITLE_RE.search(s))


def is_open_boss_job(job: dict[str, Any] | None) -> bool:
    """Return True strictly for open (``开放中``) BOSS jobs, rejecting closed/pending/rejected items."""
    if not isinstance(job, dict):
        return False
    title = str(job.get("title") or "").strip()
    raw_title = str(job.get("raw_title") or "").strip()
    if not title:
        return False
    if is_closed_job_title(raw_title) or is_closed_job_title(title):
        return False
    status = str(job.get("status") or "").strip().lower()
    status_label = str(job.get("status_label") or "").strip()
    if status != "active":
        return False
    if status_label in ("待开放", "已关闭", "已下线", "审核未通过", "审核失败", "审核中", "已暂停"):
        return False
    return True


def clean_boss_job_title(raw_title: str) -> tuple[str, bool, bool]:
    """Normalize a BOSS published job title and strip trailing ``集``/``竞``/status markers."""
    s = " ".join(str(raw_title or "").split()).strip()
    is_collective = False
    is_competitive = False
    if not s:
        return "", False, False

    s = re.sub(
        r"\s*[（(\[【]\s*(?:关闭|已关闭|已下线|开放中|招聘中|待开放|审核中|审核未通过|审核失败)\s*[)）\]】]\s*$",
        "",
        s,
    ).strip()

    # Strip trailing badge markers such as "标题 集", "标题 竞", "标题 集 竞", "标题(集)", "标题...集", "标题/7-8K竞".
    badge_tail_re = re.compile(
        r"(?:\s+[集竞]|\s*[（(\[【]\s*[集竞]\s*[）)\]】]|(?<=[….\dKk/\-+)])[集竞])+$"
    )
    while True:
        m = badge_tail_re.search(s)
        if not m:
            break
        tail = m.group(0)
        if "集" in tail:
            is_collective = True
        if "竞" in tail:
            is_competitive = True
        s = s[: m.start()].strip()

    return s, is_collective, is_competitive


def _parse_boss_metric_int(raw: str) -> int | None:
    """Parse an integer KPI count from BOSS UI text (rejecting percentages, dates, and salary ranges)."""
    s = str(raw or "").strip()
    if not s:
        return None
    if s in ("-", "--", "—", "暂无"):
        return 0
    if any(ch in s for ch in ("%", "较", "年", "月", "日", "/", "~", "—", "至")):
        return None
    if re.search(r"\d\s*-\s*\d", s) or _BOSS_SALARY_RE.search(s):
        return None
    m_wan = re.fullmatch(r"(\d+(?:\.\d+)?)\s*万(?:人|次)?", s)
    if m_wan:
        return int(round(float(m_wan.group(1)) * 10000))
    m_int = re.fullmatch(r"(\d{1,3}(?:,\d{3})*|\d+)(?:\s*[人次])?", s)
    if m_int:
        return int(m_int.group(1).replace(",", ""))
    return None


def _extract_job_card_metrics(values: list[str]) -> tuple[dict[str, int], bool, set[int], bool]:
    """Extract ``看过我`` / ``沟通过`` / ``感兴趣`` integer metrics and consumed token indices."""
    metrics: dict[str, int] = {
        "viewed_me_count": 0,
        "chatted_count": 0,
        "interested_count": 0,
    }
    consumed: set[int] = set()
    found_any = False
    observed: set[str] = set()

    for idx, tok in enumerate(values):
        # Pattern A: inline token like "看过我 41", "41 看过我", "沟通过：13", "感兴趣:0"
        inline_matched = False
        for label, field_name in _BOSS_JOB_CARD_METRIC_LABELS.items():
            if label in tok and tok != label:
                rest = tok.replace(label, " ").replace(":", " ").replace("：", " ").strip()
                parsed = _parse_boss_metric_int(rest)
                if parsed is not None:
                    metrics[field_name] = parsed
                    if rest not in ("-", "--", "—", "暂无"):
                        observed.add(field_name)
                    consumed.add(idx)
                    found_any = True
                    inline_matched = True
                    break
        if inline_matched:
            continue

        # Pattern B: exact label token paired with immediately preceding or following numeric token
        field_name = _BOSS_JOB_CARD_METRIC_LABELS.get(tok)
        if not field_name:
            continue
        consumed.add(idx)
        found_any = True
        prev_val = (
            _parse_boss_metric_int(values[idx - 1])
            if idx > 0 and (idx - 1) not in consumed
            else None
        )
        next_val = (
            _parse_boss_metric_int(values[idx + 1])
            if idx + 1 < len(values) and (idx + 1) not in consumed
            else None
        )
        # BOSS job-list cards render count ABOVE label ("41", "看过我"), so prefer preceding number
        # unless next number exists and prev does not.
        if prev_val is not None:
            metrics[field_name] = prev_val
            if values[idx - 1] not in ("-", "--", "—", "暂无"):
                observed.add(field_name)
            consumed.add(idx - 1)
        elif next_val is not None:
            metrics[field_name] = next_val
            if values[idx + 1] not in ("-", "--", "—", "暂无"):
                observed.add(field_name)
            consumed.add(idx + 1)

    return metrics, found_any, consumed, len(observed) == len(metrics)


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


def _plausible_card_title(value: str) -> bool:
    title = clean_boss_job_title(value)[0]
    return bool(title and not is_boss_job_promo_or_chrome(title)
                and title not in _BOSS_JOB_METADATA_TOKENS
                and title not in _BOSS_JOB_STATUS_LABELS
                and not re.search(r"(?:有限责任公司|有限公司|股份公司)$", title)
                and not re.search(r"^(?:看过我|沟通过|感兴趣)\s*[\d,]*$", title)
                and not (re.search(r"[·｜|•]", title) and _BOSS_SALARY_RE.search(title)))


def parse_boss_published_job_card(
    texts: list[str],
    *,
    title_candidates: list[str] | None = None,
) -> dict[str, Any] | None:
    """Parse one BOSS Job Management card exposed as ordered UIA3 accessibility texts.

    Strictly rejects promo banners (e.g. ``想要更多优先曝光机会吗？`` / ``+ 发布职位``),
    multi-card outer containers, and standalone subtitle-only groups so company names are
    never mistaken for job titles. Extracts Row-1 job title (stripping ``集``/``竞`` badges),
    Row-2 subtitle metadata (company/city/experience/salary), status (``开放中``/``待开放``/``已关闭``),
    and real-time counts (``看过我`` / ``沟通过`` / ``感兴趣``).
    """
    values = [" ".join(str(v).split()).strip() for v in (texts or []) if str(v).strip()]
    if len(values) < 2:
        return None

    # Reject outer page wrappers containing promo banners or multiple job cards concatenated.
    if any(
        any(sub in v for sub in ("优先曝光", "曝光机会", "发布职位", "搜索职位名称", "全部职位类型"))
        for v in values
    ):
        return None
    status_hits = sum(1 for v in values if v in _BOSS_JOB_STATUS_LABELS)
    viewed_hits = sum(1 for v in values if v == "看过我" or v.startswith("看过我"))
    if status_hits >= 2 or viewed_hits >= 2:
        return None

    metrics, metrics_available, metric_indices, metrics_complete = _extract_job_card_metrics(values)

    status = "unknown"
    status_label = "在招"
    status_indices: set[int] = set()
    for idx, v in enumerate(values):
        if v in _BOSS_JOB_STATUS_LABELS:
            status_indices.add(idx)
            if status == "unknown":
                status, status_label = _BOSS_JOB_STATUS_LABELS[v]

    has_card_action = any(v in _BOSS_JOB_ACTION_TOKENS for v in values)

    # Identify Row-1 title candidate: prefer explicit Hyperlink / top-row title candidate if valid.
    raw_title = ""
    title_idx: int | None = None
    if title_candidates:
        for cand in title_candidates:
            cand_norm = " ".join(str(cand).split()).strip()
            cand_clean, _, _ = clean_boss_job_title(cand_norm)
            if _plausible_card_title(cand_clean):
                raw_title = cand_norm
                for idx, v in enumerate(values):
                    if idx not in metric_indices and idx not in status_indices and (v == cand_norm or v == cand_clean):
                        title_idx = idx
                        break
                break

    if not raw_title:
        for idx, v in enumerate(values):
            if idx in metric_indices or idx in status_indices:
                continue
            if v in _BOSS_JOB_ACTION_TOKENS or v in _BOSS_JOB_BADGE_TOKENS or v in _BOSS_JOB_METADATA_TOKENS:
                continue
            # Never walk past an identifiable subtitle and promote its city to a title.
            if re.search(r"(?:有限责任公司|有限公司|股份公司)$", v) or _BOSS_SALARY_RE.fullmatch(v):
                return None
            cand_clean, _, _ = clean_boss_job_title(v)
            if _plausible_card_title(cand_clean):
                raw_title = v
                title_idx = idx
                break

    if not raw_title:
        return None

    clean_title, is_collective, is_competitive = clean_boss_job_title(raw_title)
    if not clean_title or is_boss_job_promo_or_chrome(clean_title):
        return None

    if is_closed_job_title(raw_title):
        status, status_label = "inactive", "已关闭"
    elif status == "unknown":
        if re.search(r"[（(\[【]\s*(?:开放中|招聘中)\s*[)）\]】]", raw_title):
            status, status_label = "active", "开放中"
        elif re.search(r"[（(\[【]\s*(?:审核未通过|审核失败)\s*[)）\]】]", raw_title):
            status, status_label = "rejected", "审核未通过"
        elif re.search(r"[（(\[【]\s*(?:待开放|审核中)\s*[)）\]】]", raw_title):
            status, status_label = "pending", "待开放"

    # Must have a genuine card-level signal (status, metrics, or card action button) so an inner
    # subtitle Group (e.g. ["示例企业", "宁波", "经验不限", "7-8K"]) is NEVER mistaken for a card.
    if status == "unknown" and not metrics_available and not has_card_action:
        return None

    # Consume standalone '集' / '竞' badge nodes and split compound subtitle tokens (e.g. "企业 · 宁波 · 7-8K").
    subtitle_tokens: list[str] = []
    for idx, v in enumerate(values):
        if idx == title_idx or idx in metric_indices or idx in status_indices:
            continue
        if v == "集":
            is_collective = True
            continue
        if v == "竞":
            is_competitive = True
            continue
        if v in _BOSS_JOB_BADGE_TOKENS or v in _BOSS_JOB_ACTION_TOKENS:
            continue
        if v == raw_title or v == clean_title:
            continue
        if re.fullmatch(r"\d+", v):
            continue
        # Expand separator-joined subtitle lines such as "示例企业 · 宁波 · 经验不限 · 学历不限 · 7-8K"
        parts = [p.strip() for p in re.split(r"[·|｜•]", v) if p.strip()]
        subtitle_tokens.extend(parts)

    salary = ""
    experience = ""
    meta_tokens: list[str] = []
    for val in subtitle_tokens:
        if val in _BOSS_JOB_STATUS_LABELS or val in _BOSS_JOB_ACTION_TOKENS or val in _BOSS_JOB_BADGE_TOKENS:
            continue
        m_sal = _BOSS_SALARY_RE.search(val)
        if m_sal and _BOSS_SALARY_RE.fullmatch(val):
            if not salary:
                salary = m_sal.group(0).strip()
            continue
        if m_sal and not salary:
            salary = m_sal.group(0).strip()
        if _BOSS_EXPERIENCE_RE.fullmatch(val) or _BOSS_EXPERIENCE_RE.search(val):
            if not experience:
                experience = val
            continue
        if not re.fullmatch(r"\d+", val):
            meta_tokens.append(val)

    meta_tokens = [t for t in meta_tokens if t not in _BOSS_JOB_METADATA_TOKENS]
    if not metrics_available and any(tok in _BOSS_JOB_DROPDOWN_IGNORE for tok in meta_tokens[:2]):
        return None
    # Also recover salary from title (e.g. "短期工+年底结清/7-8K") if subtitle didn't include it.
    if not salary:
        m_title_sal = _BOSS_SALARY_RE.search(clean_title)
        if m_title_sal:
            salary = m_title_sal.group(0).strip()

    company = ""
    city = ""
    if len(meta_tokens) >= 2:
        company = meta_tokens[0]
        city = meta_tokens[1]
    elif len(meta_tokens) == 1:
        token = meta_tokens[0]
        if len(token) <= 6 and not any(k in token for k in ("公司", "科技", "电子", "制造", "集团", "半导体", "工厂", "实业")):
            city = token
        else:
            company = token

    if status == "unknown" and (salary or city or company or metrics_available):
        status = "active"
        status_label = "开放中"

    return {
        "key": f"boss:{clean_title}",
        "title": clean_title,
        "raw_title": raw_title,
        "company": company,
        "city": city,
        "salary": salary,
        "experience": experience,
        "is_collective": is_collective,
        "is_competitive": is_competitive,
        "status": status,
        "status_label": status_label,
        "viewed_me_count": int(metrics["viewed_me_count"]),
        "chatted_count": int(metrics["chatted_count"]),
        "interested_count": int(metrics["interested_count"]),
        "metrics_available": bool(metrics_available),
        "metrics_complete": metrics_complete,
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
    include_closed: bool = False,
) -> dict[str, Any] | None:
    """Parse a job option from BOSS Data-Recruit「全部职位」or Recommend job selector dropdown.

    Immediately skips titles matching :func:`is_closed_job_title` (or non-open status tags)
    unless ``include_closed=True``.
    """
    recovered = recover_boss_job_title(text, trailing_texts)
    if not recovered:
        return None
    normalized = " ".join(recovered.split()).strip()
    if not normalized or len(normalized) < 2 or len(normalized) > 140:
        return None
    if is_boss_job_promo_or_chrome(normalized):
        return None

    closed = is_closed_job_title(normalized)
    non_open_match = _NON_OPEN_JOB_TITLE_TAG_RE.search(normalized)
    if (closed or non_open_match) and not include_closed:
        return None
    if closed:
        status, status_label = "inactive", "已关闭"
    elif non_open_match:
        tag = non_open_match.group(0)
        if "未通过" in tag or "失败" in tag:
            status, status_label = "rejected", "审核未通过"
        elif "审核中" in tag:
            status, status_label = "pending", "审核中"
        else:
            status, status_label = "pending", "待开放"
    else:
        status, status_label = "active", "开放中"

    salary = ""
    m_sal = _BOSS_SALARY_RE.search(normalized)
    if m_sal:
        salary = m_sal.group(0).strip()

    city = ""
    if source == "data_recruit_dropdown":
        # Data page「全部职位」dropdown shows the exact published title directly (may include "/7-8K")
        title, is_collective, is_competitive = clean_boss_job_title(normalized)
    else:
        # Recommend dropdown commonly appends space-separated "<city> <salary>" (e.g. "SMT质检员 无锡 6-8K")
        without_status = re.sub(
            r"\s*[（(\[【]\s*(?:关闭|已关闭|已下线|开放中|招聘中|待开放|审核中|审核未通过|审核失败)\s*[)）\]】]\s*$",
            "",
            normalized,
        ).strip()
        without_sal = re.sub(
            r"\s+(?:" + _BOSS_SALARY_RE.pattern + r")\s*$",
            "",
            without_status,
        ).strip()
        parts = [p for p in re.split(r"[\s·|]+", without_sal) if p]
        title_raw = without_sal
        if len(parts) >= 2 and 2 <= len(parts[-1]) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", parts[-1]):
            if parts[-1] not in ("工程师", "操作工", "质检员", "主管", "经理", "专员", "助理", "实习生", "普工", "技工"):
                city = parts[-1]
                title_raw = " ".join(parts[:-1]).strip() or without_sal
        title, is_collective, is_competitive = clean_boss_job_title(title_raw)

    if not title or is_boss_job_promo_or_chrome(title):
        return None

    return {
        "key": f"boss:{title}",
        "title": title,
        "raw_title": normalized,
        "company": "",
        "city": city,
        "salary": salary,
        "experience": "",
        "is_collective": is_collective,
        "is_competitive": is_competitive,
        "status": status,
        "status_label": status_label,
        "viewed_me_count": 0,
        "chatted_count": 0,
        "interested_count": 0,
        "metrics_available": False,
        "summary": _build_published_job_summary(
            city=city,
            salary=salary,
            status_label=status_label,
        ),
        "source": source,
    }


def _titles_match_for_merge(a: str, b: str) -> bool:
    """Return True when two BOSS job titles refer to the same job (handling ellipsis truncation)."""
    sa = " ".join(str(a or "").split()).strip()
    sb = " ".join(str(b or "").split()).strip()
    if not sa or not sb:
        return False
    if sa == sb:
        return True
    pa = re.sub(r"(?:\.{2,}|…)+$", "", sa).strip()
    pb = re.sub(r"(?:\.{2,}|…)+$", "", sb).strip()
    if not pa or not pb:
        return False
    if pa == pb:
        return True
    shorter, longer = (pa, pb) if len(pa) <= len(pb) else (pb, pa)
    if len(shorter) >= 6 and longer.startswith(shorter) and (
        sa.endswith(("...", "…")) or sb.endswith(("...", "…"))
    ):
        return True
    return False


_JOB_ID_RE = re.compile(r"(?:encrypt[_-]?job[_-]?id|job[_-]?id)[=:_-]([a-zA-Z0-9_-]+)", re.I)
_JOB_DETAIL_PATH_RE = re.compile(r"/job_detail/([a-zA-Z0-9_-]+)(?:\.html|[/?#]|$)")


def _published_job_id(root: Any, walker: Any) -> str:
    ids: set[str] = set()
    nodes = [root, *iter_raw_descendants(root, walker=walker, max_nodes=80)]
    for node in nodes:
        aid = _JOB_ID_RE.fullmatch(_element_automation_id(node))
        value = _element_value(node) if _element_control_type(node) == CT_HYPERLINK else ""
        url = _JOB_DETAIL_PATH_RE.search(value) or re.search(r"[?&]" + _JOB_ID_RE.pattern, value, re.I)
        for match in (aid, url):
            if match:
                ids.add(match.group(1))
    return next(iter(ids)) if len(ids) == 1 else ""


_JOB_IDENTITY_FIELDS = ("city", "salary", "experience")


def _set_published_job_identity(job: dict[str, Any], job_id: str) -> dict[str, Any]:
    if job_id:
        job["boss_job_id"] = job_id
        job["key"] = f"boss-id:{job_id}"
    elif any(job.get(field) for field in ("company", *_JOB_IDENTITY_FIELDS)):
        fingerprint = json.dumps([job.get(field) or "" for field in ("company", *_JOB_IDENTITY_FIELDS)], ensure_ascii=False)
        job["key"] = f"boss:{job['title']}:{hashlib.sha256(fingerprint.encode()).hexdigest()[:12]}"
    else:
        job["key"] = f"boss:{job['title']}"
    return job


def _verified_title_completions(cards, options):
    verified = []
    for card in cards:
        job_id = card.get("boss_job_id")
        if not job_id or not card["title"].endswith(("…", "...")):
            continue
        matches = [o for o in options if o.get("boss_job_id") == job_id]
        if len(matches) == 1 and _titles_match_for_merge(card["title"], matches[0]["title"]):
            verified.append(matches[0])
    return verified


def merge_boss_published_jobs(
    primary_jobs: list[dict[str, Any]],
    secondary_jobs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge and deduplicate BOSS job-management cards with Data-page「全部职位」dropdown jobs.

    Preserves rich card metadata (``viewed_me_count``, ``chatted_count``, ``interested_count``,
    ``company``, ``city``, ``salary``, ``status``) while upgrading ellipsized titles when a fuller
    title is found, and appends any active jobs only seen in the secondary source.
    """
    merged: list[dict[str, Any]] = []
    for is_secondary, cand in [(False, j) for j in primary_jobs] + [(True, j) for j in secondary_jobs]:
        if not cand or not cand.get("title"):
            continue
        cand_id = str(cand.get("boss_job_id") or "")
        matching_ids = [j for j in merged if cand_id and j.get("boss_job_id") == cand_id]
        title_matches = [
            j for j in merged
            if (not cand_id or not j.get("boss_job_id"))
            and _titles_match_for_merge(j["title"], cand["title"])
        ]
        compatible = [
            j for j in title_matches
            if all(
                not j.get(f) or not cand.get(f) or j[f] == cand[f]
                for f in _JOB_IDENTITY_FIELDS
            )
            and (
                is_secondary
                or all((j.get(f) or "") == (cand.get(f) or "") for f in _JOB_IDENTITY_FIELDS)
            )
        ]
        if is_secondary and not cand_id and title_matches and len(compatible) != 1:
            # A title-only data option cannot tell apart same-name cards or override card metadata.
            continue
        matches = matching_ids or compatible
        # A missing or shortened company label is not a new publication. Keep
        # genuinely distinct same-name rows separate when there is no stable ID.
        if not matching_ids and not is_secondary:
            company = str(cand.get("company") or "").strip()
            if company and not company.endswith(("…", "...")):
                matches = [row for row in matches if not row.get("company")
                           or row["company"] == company or row["company"].endswith(("…", "..."))]
        if len(matches) != 1:
            merged.append(_set_published_job_identity(dict(cand), cand_id))
            continue

        existing = matches[0]
        # Prefer the longer, non-ellipsized title while preserving card metrics & metadata
        ex_t = str(existing.get("title") or "")
        ca_t = str(cand.get("title") or "")
        ex_trunc = ex_t.endswith(("...", "…"))
        ca_trunc = ca_t.endswith(("...", "…"))
        if ex_trunc and not ca_trunc and _titles_match_for_merge(ex_t, ca_t):
            existing["title"] = ca_t
            existing["raw_title"] = ca_t
        aliases = set(existing.get("title_aliases") or ()) | set(cand.get("title_aliases") or ())
        aliases.update((ex_t, ca_t))
        aliases.discard(existing["title"])
        if aliases:
            existing["title_aliases"] = sorted(aliases)
        for field_name in ("company", "city", "salary", "experience"):
            if not existing.get(field_name) and cand.get(field_name):
                existing[field_name] = cand[field_name]
        if ((not existing.get("metrics_available") and cand.get("metrics_available"))
                or (not existing.get("metrics_complete") and cand.get("metrics_complete"))):
            existing["viewed_me_count"] = int(cand.get("viewed_me_count") or 0)
            existing["chatted_count"] = int(cand.get("chatted_count") or 0)
            existing["interested_count"] = int(cand.get("interested_count") or 0)
            existing["metrics_available"] = True
            existing["metrics_complete"] = bool(cand.get("metrics_complete"))
        if existing.get("status") == "unknown" and cand.get("status") in ("active", "pending", "inactive"):
            existing["status"] = cand["status"]
            existing["status_label"] = cand.get("status_label") or existing.get("status_label") or "开放中"
        existing["summary"] = _build_published_job_summary(
            city=str(existing.get("city") or ""),
            salary=str(existing.get("salary") or ""),
            company=str(existing.get("company") or ""),
            status_label=str(existing.get("status_label") or ""),
        )
        _set_published_job_identity(existing, str(existing.get("boss_job_id") or cand_id))

    # Sort「开放中」strictly ahead of「待开放」and「已关闭」, keeping relative order within each bucket
    rank = {"active": 0, "pending": 1, "unknown": 2, "inactive": 3}
    merged.sort(key=lambda j: rank.get(str(j.get("status") or "unknown"), 2))
    return merged


def _collect_card_ordered_tokens(
    root: Any,
    *,
    walker: Any = None,
    max_nodes: int = 80,
) -> tuple[list[str], list[str]]:
    """Collect ordered visible text/link tokens (DFS) and title-link candidates from a job card.

    Captures BOTH ``CT_TEXT`` and ``CT_HYPERLINK`` so Row-1 titles rendered as links are never
    dropped (which previously caused Row-2 company subtitles to become ``values[0]``).
    """
    tokens: list[str] = []
    explicit: list[str] = []
    rows: list[tuple[int, int, str]] = []
    visited = 0
    hidden_title = False
    subtitle_indices: set[int] = set()

    def collect(node: Any, subtitle: bool = False) -> None:
        nonlocal visited, hidden_title
        if visited >= max_nodes or not _is_live_element(node):
            return
        visited += 1
        classes = set(_element_class_name(node).lower().split())
        subtitle = subtitle or bool(classes & {
            "job-subtitle", "job-sub-title", "company-name", "company-info", "job-company", "job-company-name",
        })
        title_field = not subtitle and bool(classes & {"job-title", "job-name", "job-item-title", "position-name"})
        if _element_is_offscreen(node):
            hidden_title |= title_field
            return
        ct = _element_control_type(node)
        name = " ".join(_element_name(node).split())
        start = len(tokens)
        if ct == CT_TEXT and name:
            tokens.append(name)
        else:
            for child in iter_raw_children(node, walker):
                collect(child, subtitle)
        if subtitle:
            if len(tokens) == start and name:
                tokens.append(name)
            subtitle_indices.update(range(start, len(tokens)))
            return
        # Some UIA links wrap both the title and a nested company field.
        if any(idx >= start for idx in subtitle_indices):
            return
        if ct == CT_HYPERLINK or title_field or (ct == CT_TEXT and name.endswith(("…", "..."))):
            # A link often contains a number, highlighted search text and a suffix.
            # Only combine fragments belonging to that exact field.
            parts = [v for v in tokens[start:] if v not in _BOSS_JOB_BADGE_TOKENS]
            joined = "".join(parts)
            label = joined or name
            if name and (not joined or name.replace(" ", "") == joined.replace(" ", "")
                         or name.startswith(joined.rstrip("….")) and joined.endswith(("…", "..."))):
                label = name
            if label.endswith(("…", "...")):
                for attr in ("CurrentHelpText", "CurrentFullDescription"):
                    full = str(_element_prop(node, attr, "") or "").strip()
                    if full.startswith(label.rstrip("….")) and _plausible_card_title(full):
                        label = full
                        break
            if label and _plausible_card_title(label):
                tokens[start:] = [label] + [v for v in tokens[start:] if v in _BOSS_JOB_BADGE_TOKENS]
                if title_field:
                    explicit.append(label)
            elif not parts and name:
                tokens.append(name)
        elif ct != CT_TEXT:
            return
        if len(tokens) > start and _plausible_card_title(tokens[start]):
            rect = _element_bounds(node) or {}
            if rect.get("width", 0) > 0 and rect.get("height", 0) > 0:
                rows.append((rect["y"], rect["x"], tokens[start]))

    for child in iter_raw_children(root, walker):
        collect(child)
    # On a partially visible card the first remaining text can be its company.
    # Never promote a subtitle when the actual title scrolled out of view.
    if not explicit and (hidden_title or (subtitle_indices and not any(
        _plausible_card_title(t) for t in tokens[:min(subtitle_indices)]
    ))):
        return [], []
    # A company hyperlink on the second line must not outrank a plain-text title.
    # A parent link may have replaced its child tokens with a complete accessible name.
    visible = [r for r in rows if r[2] in tokens]
    if explicit:
        candidates = list(dict.fromkeys(t for t in explicit if t in tokens))
        if len(candidates) > 1:
            return [], []
    elif visible and all(t in {r[2] for r in visible} for i, t in enumerate(tokens)
                         if i not in subtitle_indices and _plausible_card_title(t)) and not any(
        re.search(r"(?:有限责任公司|有限公司|股份公司)$", t) for t in tokens
    ):
        candidates = [min(visible)[2]]
    else:
        candidates = []
    return tokens, candidates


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


def _visible_account_controls(docs: list[Any], walker: Any, finder=None):
    for doc in docs:
        if doc.is_offscreen:
            continue
        # A renderer can nest a business document beneath the shell or client host.
        # Each trusted document is supplied separately by the caller.
        nodes = finder(doc.element, walker) if finder and hasattr(doc.element, "FindAllBuildCache") else None
        if nodes is None:
            nodes = iter_raw_descendants(
                doc.element, walker=walker, max_nodes=350,
                skip_subtree=lambda child: _element_control_type(child) == CT_DOCUMENT,
            )
        for node in nodes:
            # Only account controls need a separate live visibility read.
            if "ui-dropmenu-label" not in _element_class_name(node).split() or _element_is_offscreen(node):
                continue
            yield doc, node


def _explicit_account_id(node: Any) -> str:
    match = re.fullmatch(
        r"(?:encrypt[_-]?boss[_-]?id|boss[_-]?account[_-]?id)[=:_-]([A-Za-z0-9_-]{1,180})",
        _element_automation_id(node), re.I,
    )
    return match[1] if match else ""


def _extract_boss_account_id(docs: list[Any], walker: Any, finder=None) -> str:
    """Only accept an explicitly labelled native ID on the signed-in account control."""
    ids = {value for _, node in _visible_account_controls(docs, walker, finder) if (value := _explicit_account_id(node))}
    return next(iter(ids)) if len(ids) == 1 else ""


def _process_birth(pid: int) -> int:
    """Windows process creation timestamp prevents session reuse after PID recycling."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return 0
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return 0
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def _daily_workbench_scope(window, docs, surface):
    # Never use an account label, window title or PID alone. A new renderer,
    # sign-in document or app process invalidates the fallback across restarts.
    visible = [d for d in docs if not d.is_offscreen]
    shells = [d for d in visible if d.url.startswith("file:") and WORKBENCH_SHELL_RE.search(d.url)]
    hosts = [d for d in visible if BOSS_CLIENT_HOST_URL_RE.match(d.url) or BOSS_CHAT_URL_RE.match(d.url)
             or BOSS_RECOMMEND_HOST_URL_RE.match(d.url)]
    if len(shells) != 1 or len(hosts) != 1 or not window.pid or not window.hwnd:
        return ""
    if any(not d.runtime_id for d in (shells[0], hosts[0])):
        return ""
    born = _process_birth(window.pid)
    if not born:
        return ""
    parts = (window.pid, born, window.hwnd, shells[0].runtime_id, hosts[0].runtime_id, surface)
    return "workbench:" + hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _performance_account(adapter, docs, walker):
    """Observe id and display name from the same signed-in controls in one pass."""
    finder = getattr(adapter.backend, "find_account_controls", None)
    ids, labels = set(), []
    visible = [doc for doc in docs if not getattr(doc, "account_absent_at_discovery", False)]
    for _, node in _visible_account_controls(visible, walker, finder):
        value = _explicit_account_id(node)
        if value:
            ids.add(value)
        texts = [_element_name(n).strip() for n in iter_raw_descendants(node, walker=walker, max_nodes=12)
                 if _element_control_type(n) == CT_TEXT and _element_name(n).strip()]
        name = texts[0] if len(texts) == 1 else _element_name(node).strip()
        if name and len(name) <= 20 and name not in {"更多", "全部职位", "消息", "沟通", "推荐", "职位", "职位管理"}:
            labels.append(name)
    return next(iter(ids)) if len(ids) == 1 else "", labels[0] if labels else ""


def _is_job_card_candidate(
    node: Any,
    *,
    walker: Any = None,
) -> tuple[bool, list[str], list[str]]:
    """Return ``(matches, tokens, title_candidates)`` if ``node`` looks like a single job card."""
    ct = _element_control_type(node)
    cls = str(_element_prop(node, "CurrentClassName", "") or "")
    is_known_card = "job-item-container" in cls.split()
    if (not is_known_card and ct not in (CT_LIST_ITEM, CT_GROUP)) or _element_is_offscreen(node):
        return False, [], []
    tokens, title_cands = _collect_card_ordered_tokens(node, walker=walker, max_nodes=80)
    if len(tokens) < 2:
        return False, [], []
    # Reject outer containers containing promo banners or multiple job cards
    if any(
        any(sub in t for sub in ("优先曝光", "曝光机会", "发布职位", "搜索职位名称", "全部职位类型"))
        for t in tokens
    ):
        return False, [], []
    if sum(1 for t in tokens if t in _BOSS_JOB_STATUS_LABELS) >= 2:
        return False, [], []
    if sum(1 for t in tokens if t == "看过我" or t.startswith("看过我")) >= 2:
        return False, [], []

    has_status = any(t in _BOSS_JOB_STATUS_LABELS for t in tokens)
    has_metrics = any(
        any(lbl in t for lbl in _BOSS_JOB_CARD_METRIC_LABELS)
        for t in tokens
    )
    has_action = any(t in _BOSS_JOB_ACTION_TOKENS for t in tokens)
    if is_known_card or has_status or has_metrics or has_action:
        return True, tokens, title_cands
    return False, [], []


def extract_published_jobs_from_document(
    doc_element: Any,
    *,
    walker: Any = None,
    doc_url: str = "",
    card_sink: list[tuple[Any, bool]] | None = None,
) -> list[dict[str, Any]]:
    """Extract published BOSS jobs from a Job Management or Data-Recruit/Recommend UIA3 document.

    ``card_sink`` (optional) receives ``(card_node, is_offscreen)`` for every Job Management card
    container in document order, so a pager can scroll a specific card into view.
    """
    if not _is_live_element(doc_element):
        return []

    url_lower = str(doc_url or "").lower()
    # Current BOSS builds render Job Management in an inner frame URL such as
    # ``/web/frame/job_v2/list``.  It is the authoritative job-management surface too,
    # even though it does not contain the older ``/job/list`` path.
    is_job_list = (
        bool(BOSS_JOB_LIST_URL_RE.match(url_lower))
        or "/job/list" in url_lower
        or "/frame/job" in url_lower
    )
    is_data_page = bool(BOSS_DATA_RECRUIT_URL_RE.match(url_lower)) or "/data-recruit" in url_lower
    jobs: list[dict[str, Any]] = []

    # Pass 1: Job Management cards — walk innermost matching card containers (never outer wrappers
    # or inner subtitle-only Groups).
    if is_job_list or not url_lower:
        # Real BOSS Job Management pages mark every genuine row with this class.  Detect that
        # marker once so unrelated list items, banners, and selector remnants cannot use the
        # permissive synthetic-tree fallback below when a real card list is present.
        has_known_card_container = any(
            "job-item-container" in _element_class_name(desc).split()
            for desc in iter_raw_descendants(doc_element, walker=walker, max_nodes=6000)
        )

        def _walk_job_cards(node: Any, budget: list[int]) -> bool:
            """Return True if ``node`` or any descendant yielded a parsed job card."""
            if budget[0] <= 0 or not _is_live_element(node):
                return False
            if _element_is_offscreen(node):
                if card_sink is not None and "job-item-container" in _element_class_name(node).split():
                    card_sink.append((node, True))
                return False
            # During page transitions BOSS can leave the top job selector mounted in the same
            # RawView as the Job Management list.  Its list items contain status-like text and
            # can be mistaken for real cards.  Never descend into selector/menu containers.
            node_classes = set(_element_class_name(node).split())
            if node_classes.intersection(
                {
                    "ui-select-dropdown",
                    "ui-select-item",
                    "ui-dropdown-list",
                    "job-selector-dropdown",
                    "job-dropdown",
                }
            ):
                return False
            budget[0] -= 1
            if "job-item-container" in _element_class_name(node).split():
                matched, tokens, title_cands = _is_job_card_candidate(node, walker=walker)
                parsed = parse_boss_published_job_card(tokens, title_candidates=title_cands) if matched else None
                if parsed is not None:
                    jobs.append(_set_published_job_identity(parsed, _published_job_id(node, walker)))
                    if card_sink is not None:
                        card_sink.append((node, False))
                    return True
            children = iter_raw_children(node, walker)
            child_found = False
            for child in children:
                if _walk_job_cards(child, budget):
                    child_found = True
            if child_found:
                return True
            # Synthetic fixtures and older accessibility trees may omit the class.  Keep the
            # fallback only when the document has no marked rows at all.  On a real marked page,
            # parsing this branch would admit unrelated list entries as phantom jobs.
            if not has_known_card_container:
                matched, tokens, title_cands = _is_job_card_candidate(node, walker=walker)
                if matched:
                    parsed = parse_boss_published_job_card(tokens, title_candidates=title_cands)
                    if parsed is not None:
                        jobs.append(_set_published_job_identity(parsed, _published_job_id(node, walker)))
                        if card_sink is not None:
                            card_sink.append((node, False))
                        return True
            return False

        _walk_job_cards(doc_element, [6000])

    if jobs or is_job_list:
        return merge_boss_published_jobs(jobs, [])

    # Pass 2: Open dropdown options (Data-Recruit「全部职位」or Recommend job selector)
    dropdown_source = "data_recruit_dropdown" if is_data_page else "recommend_dropdown"
    for desc in iter_raw_descendants(doc_element, walker=walker, max_nodes=1200):
        ct = _element_control_type(desc)
        if ct != CT_LIST_ITEM or _element_is_offscreen(desc):
            continue
        cls = str(_element_prop(desc, "CurrentClassName", "") or "")
        name = _element_name(desc).strip()
        child_texts = [
            _element_name(n).strip()
            for n in iter_raw_descendants(desc, walker=walker, max_nodes=12)
            if _element_control_type(n) in (CT_TEXT, CT_HYPERLINK) and _element_name(n).strip()
        ]
        cand_text = name or " ".join(child_texts)
        if not cand_text:
            continue
        if (
            "ui-select-item" in cls.split()
            or is_data_page
            or _BOSS_SALARY_RE.search(cand_text)
        ):
            parsed = parse_boss_job_dropdown_option(
                cand_text, child_texts if name else None, source=dropdown_source,
            )
            if parsed:
                jobs.append(_set_published_job_identity(parsed, _published_job_id(desc, walker)))

    if jobs:
        return merge_boss_published_jobs(jobs, [])

    # Pass 3: Recommend header current active job fallback (non-intrusive read-only)
    if not is_data_page:
        header = extract_recommend_header(doc_element, walker=walker)
        cur_title = str(header.get("current_job_title") or "").strip()
        if cur_title:
            parsed = parse_boss_job_dropdown_option(cur_title, source="recommend_header")
            if parsed:
                jobs.append(parsed)

    return merge_boss_published_jobs(jobs, [])


def _parse_performance_count(raw: str) -> int | None:
    return None if raw in ("-", "--", "—", "暂无") else _parse_boss_metric_int(raw)


def parse_boss_performance_metrics(tokens: list[str]) -> dict[str, Any]:
    """Parse the 8 BOSS Data-Recruit「数据概览」KPI metrics from ordered UIA3 text tokens.

    Supports label-before-value (``["我看过", "128", ...]``), value-before-label
    (``["128", "我看过", ...]``), inline (``"我看过 128"`` / ``"交换电话微信：4"``), and
    gracefully ignores comparison percentages (``较前日 +12%``) or decorative hints.
    """
    values = [str(v).strip() for v in tokens if str(v).strip()]
    aliases = {alias: key for key, names in PERFORMANCE_METRIC_ALIASES for alias in names}
    ordered_aliases = sorted(aliases, key=len, reverse=True)

    first_label = next((i for i, value in enumerate(values) if value in aliases), 0)
    offset = -1 if first_label and _parse_performance_count(values[first_label - 1]) is not None else 1
    metrics: dict[str, int] = {}
    raw_metrics: dict[str, str] = {}
    seen: set[str] = set()
    duplicate: set[str] = set()
    for i, value in enumerate(values):
        key = aliases.get(value)
        if key:
            neighbor = i + offset
            raw = values[neighbor] if 0 <= neighbor < len(values) else ""
        else:
            alias = next((a for a in ordered_aliases if value.startswith(a)), "")
            if not alias:
                continue
            raw = value[len(alias):].lstrip(" :：")
            if _parse_performance_count(raw) is None:
                continue
            key = aliases[alias]
        parsed = _parse_performance_count(raw)
        if key in seen:
            duplicate.add(key)
        elif parsed is not None:
            metrics[key] = parsed
            raw_metrics[key] = raw
        seen.add(key)
    for key in duplicate:
        metrics.pop(key, None)
        raw_metrics.pop(key, None)
    return {
        "found_count": len(metrics),
        "metrics": metrics,
        "raw_metrics": raw_metrics,
        "matched_keys": sorted(metrics),
        "metric_status": {
            key: "observed" if key in metrics else "unreadable" if key in seen else "missing"
            for key in _PERFORMANCE_METRIC_KEYS
        },
    }


_OVERVIEW_DATE_RE = re.compile(r"(?:回查\s*)?(\d{4}-\d{2}-\d{2})(?:\s*数据)?")
_OVERVIEW_RELATIVE_DATES = ("今日", "今日数据", "昨日", "昨日数据", "昨天", "近7天", "近30天")

MONTHLY_METRIC_COLUMNS = {
    "我看过": "viewed_by_me",
    "看过我": "viewed_me",
    "我沟通": "chatted_by_me",
    "我打招呼": "greeted_by_me",
    "牛人新招呼": "candidate_new_greetings",
    "获取简历": "resumes_received",
    "交换电话": "exchanged_phone",
    "交换微信": "exchanged_wechat",
}
_MONTHLY_OPTIONAL_COLUMNS = {"交换电话微信": "exchanged_contact", "接受面试": "interview_accepted"}
_MONTHLY_MONTH = re.compile(r"(\d{4})(?:[-./]|年)(0?[1-9]|1[0-2])月?")
_MONTHLY_DAY = re.compile(r"(\d{1,2})[.\-/](\d{1,2})")


def parse_monthly_performance_rows(
    headers: list[str], rows: list[list[str]], *, month: str, today: str,
) -> list[dict[str, Any]]:
    """Parse complete rows in the verified month using the table's column labels."""
    trimmed_headers = list(headers or [])
    while trimmed_headers and not str(trimmed_headers[-1] or "").strip():
        trimmed_headers.pop()
    trimmed_headers = ["获取简历" if h in ("收获简历", "收到简历") else h for h in trimmed_headers]
    columns = [MONTHLY_METRIC_COLUMNS.get(label, _MONTHLY_OPTIONAL_COLUMNS.get(label)) for label in trimmed_headers]
    if (not trimmed_headers or trimmed_headers[0] not in ("日期", "时间", "统计日期")
            or any(columns.count(key) != 1 for key in MONTHLY_METRIC_COLUMNS.values())):
        return []
    result = []
    for cells in rows:
        trimmed_cells = list(cells)
        while len(trimmed_cells) > len(columns) and not str(trimmed_cells[-1] or "").strip():
            trimmed_cells.pop()
        if len(trimmed_cells) != len(columns) or not (match := _MONTHLY_DAY.fullmatch(trimmed_cells[0])):
            continue
        if int(match[1]) != int(month[5:7]):
            continue
        try:
            day = datetime(int(month[:4]), int(match[1]), int(match[2])).date().isoformat()
        except ValueError:
            continue
        if day >= today:
            continue
        metrics = {}
        for key, cell in zip(columns, trimmed_cells):
            if key and re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", cell):
                value = int(cell.replace(",", ""))
                if value <= 2147483647:
                    metrics[key] = value
        if all(key in metrics for key in MONTHLY_METRIC_COLUMNS.values()):
            result.append({"stat_date": day, **metrics})
    return result


def _monthly_visible_table(doc: Any, walker: Any) -> tuple[Any, list[str], list[list[str]]]:
    nodes = [doc, *iter_raw_descendants(doc, walker=walker, max_nodes=2200)]

    def _row_labels(row_node: Any) -> list[str]:
        cells = iter_raw_children(row_node, walker)
        if len(cells) < 9:
            return []
        labels = []
        for cell in cells:
            label = _element_name(cell).strip()
            if not label:
                label = " ".join(
                    _element_name(child).strip()
                    for child in iter_raw_descendants(cell, walker=walker, max_nodes=12)
                    if _element_control_type(child) == CT_TEXT and _element_name(child).strip()
                )
            labels.append("".join(label.split()))
        return labels

    table_nodes = [
        node for node in nodes
        if _is_live_element(node) and not _element_is_offscreen(node)
        and (
            _element_control_type(node) in (50028, 50036)
            or bool(set(_element_class_name(node).split()).intersection({"table", "ui-table", "detail-table"}))
        )
    ]
    for idx, table in enumerate(table_nodes):
        headers: list[str] = []
        rows: list[list[str]] = []
        descendants = iter_raw_descendants(table, walker=walker, max_nodes=1800)
        for node in descendants:
            # The live table can expose all its dated rows, even below the viewport.
            labels = _row_labels(node)
            if not labels:
                continue
            if all(label in labels or (label == "获取简历" and any(v in labels for v in ("收获简历", "收到简历")))
                   for label in MONTHLY_METRIC_COLUMNS):
                headers = labels
            elif _MONTHLY_DAY.fullmatch(labels[0]):
                rows.append(labels)
        if not headers:
            continue
        while headers and not headers[-1]:
            headers.pop()
        if rows:
            return table, headers, rows
        # BOSS split-header tables render thead in Table[0] and tbody in the adjacent sibling Table[1],
        # with rows below the fold marked IsOffscreen=True even though their cells are live in UIA.
        for body_table in table_nodes[idx + 1:]:
            body_rows: list[list[str]] = []
            # Fast path: real BOSS tbody rows are direct children of Table[1]; avoid walking every cell/text node.
            direct_rows = iter_raw_children(body_table, walker)
            for row_node in direct_rows:
                labels = _row_labels(row_node)
                if labels and _MONTHLY_DAY.fullmatch(labels[0]):
                    body_rows.append(labels)
            if not body_rows:
                for row_node in iter_raw_descendants(body_table, walker=walker, max_nodes=400):
                    labels = _row_labels(row_node)
                    if labels and _MONTHLY_DAY.fullmatch(labels[0]):
                        body_rows.append(labels)
            if body_rows:
                return body_table, headers, body_rows
        return table, headers, rows
    return None, [], []


def _vertical_scroll_pattern(node: Any) -> Any:
    try:
        pattern = node.GetCurrentPattern(PAT_SCROLL)
        if not hasattr(pattern, "SetScrollPercent"):
            import comtypes.gen.UIAutomationClient as U
            pattern = pattern.QueryInterface(U.IUIAutomationScrollPattern)
        return pattern if pattern.CurrentVerticallyScrollable else None
    except Exception:
        return None


def _performance_scroller(root, content, walker):
    for node in (content, root):
        pattern = _vertical_scroll_pattern(node)
        if pattern is not None:
            return pattern
    candidates = []
    for node in iter_raw_descendants(root, walker=walker, max_nodes=500):
        if not _element_is_offscreen(node) and _element_control_type(node) in (CT_GROUP, CT_LIST):
            pattern = _vertical_scroll_pattern(node)
            if pattern is not None:
                candidates.append(pattern)
    return candidates[0] if len(candidates) == 1 else None


def _merge_monthly_rows(pages: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    conflicting_dates: set[str] = set()
    for page in pages:
        for row in page:
            day = row["stat_date"]
            if rows.setdefault(day, row) != row:
                conflicting_dates.add(day)
    return [rows[day] for day in sorted(rows.keys() - conflicting_dates)]


def _monthly_zero_tail(rows, yesterday):
    # Only a verified, complete last closed day can rule out a job.
    if not rows or rows[-1]["stat_date"] != yesterday:
        return False
    tail = rows[-1]
    return (all(tail.get(key) == 0 for key in MONTHLY_METRIC_COLUMNS.values())
            and not any(tail.get(key) for key in _MONTHLY_OPTIONAL_COLUMNS.values()))


def _collect_monthly_pages(first, today, *, job, scroller, scroll_read, restore):
    """Use the live tree first, then probe the bottom and fill gaps by subdivision."""
    count = int(today[-2:]) - 1
    if not count:
        return []
    yesterday = f"{today[:8]}{count:02d}"
    pages = [first]
    rows = _merge_monthly_rows(pages)

    def done():
        return len(rows) == count or (job and _monthly_zero_tail(rows, yesterday))

    if done() or (pattern := scroller()) is None:
        return rows
    try:
        # Visit endpoints first, then halves, quarters, etc. up to the old scan density.
        positions = [100, 0] + [100 * i / n for n in (2, 4, 8, 16, 32) for i in range(1, n, 2)]
        for percent in positions:
            page = scroll_read(pattern, percent)
            if page is None:
                return []
            pages.append(page)
            rows = _merge_monthly_rows(pages)
            if done():
                break
        return rows
    finally:
        restore(pattern)


def _monthly_job_match(job: dict[str, Any], option: dict[str, Any]) -> bool:
    job_id, option_id = job.get("boss_job_id"), option.get("boss_job_id")
    if job_id and option_id:
        return job_id == option_id
    return job.get("title") == option.get("title")


def _monthly_table_identity(page):
    try:
        return tuple(page[1].GetRuntimeId() or ()) if page is not None else ()
    except Exception:
        return ()


def _changed_monthly_page(page, previous, old_table):
    identity = _monthly_table_identity(page)
    if page is not None and (bool(identity and old_table and identity != old_table) or any(
        row["stat_date"] in previous and previous[row["stat_date"]] != row for row in page[2]
    )):
        return page
    return None


def _overview_filters(doc: Any, walker: Any) -> tuple[Any, Any]:
    """Locate both header controls in one walk, excluding descendants of option lists."""
    bounds = _element_bounds(doc)
    if not bounds["width"] or not bounds["height"]:
        return None, None
    date_matches: list[Any] = []
    scope_matches: list[Any] = []
    explicit_scope_matches: list[Any] = []
    stack = list(iter_raw_children(doc, walker))
    for _ in range(1800):
        if not stack:
            break
        node = stack.pop()
        ct = _element_control_type(node)
        classes = set(_element_class_name(node).split())
        # List, list item, menu and menu item nodes are never collapsed filter controls.
        if (_element_is_offscreen(node) or ct in (CT_LIST, CT_LIST_ITEM, 50009, 50011)
                or classes.intersection({"ui-select-item", "ui-select-dropdown"})):
            continue
        rect = _element_bounds(node)
        x = rect["x"] + rect["width"] / 2 - bounds["x"]
        y = rect["y"] + rect["height"] / 2 - bounds["y"]
        filter_role = ct in (CT_BUTTON, 50003) or (ct == CT_GROUP and "ui-select" in classes)
        # The Electron RawView can omit CSS classes and expose the selector as
        # an unnamed Group with a text label and a separate dropdown arrow.
        header_band = (rect["width"] > 0 and rect["height"] > 0
                       and 0 <= x < bounds["width"] and 0 <= y <= bounds["height"] / 3)
        compact_group = (
            header_band and ct == CT_GROUP and not _element_name(node).strip()
            and 0 < rect["height"] <= bounds["height"] / 10
            and len(children := iter_raw_children(node, walker)) == 2
            and sum(_element_control_type(child) == CT_TEXT for child in children) == 1
        )
        label = _overview_filter_label(node, walker) if filter_role or compact_group else ""
        is_date = (label in _OVERVIEW_RELATIVE_DATES or bool(_OVERVIEW_DATE_RE.fullmatch(label))
                   or bool(_MONTHLY_MONTH.fullmatch(label)))
        compact_scope = compact_group and x >= bounds["width"] / 2 and y <= bounds["height"] / 8
        if header_band and label and (filter_role or (compact_group and is_date) or compact_scope):
            if is_date:
                date_matches.append(node)
                continue
            if x >= bounds["width"] / 2 or label == "全部职位" or "ui-select" in classes:
                scope_matches.append(node)
                if label == "全部职位" or "ui-select" in classes or compact_scope:
                    explicit_scope_matches.append(node)
                continue
        stack.extend(iter_raw_children(node, walker))
    scope_matches = explicit_scope_matches or scope_matches
    return (
        date_matches[0] if len(date_matches) == 1 else None,
        scope_matches[0] if len(scope_matches) == 1 else None,
    )


def _overview_filter(doc: Any, walker: Any, *, date_filter: bool) -> Any | None:
    return _overview_filters(doc, walker)[0 if date_filter else 1]


def _overview_filter_label(node: Any, walker: Any) -> str:
    label = _element_name(node).strip()
    if label:
        return label
    labels = [
        _element_name(child).strip() for child in iter_raw_children(node, walker)
        if _element_control_type(child) == CT_TEXT and not _element_is_offscreen(child)
        and _element_name(child).strip()
    ]
    return labels[0] if len(labels) == 1 else ""


def _overview_selected_date(node: Any, yesterday: str, walker: Any = None) -> str:
    label = _overview_filter_label(node, walker)
    if label in ("昨日", "昨日数据", "昨天"):
        return yesterday
    if label in ("今日", "今日数据"):
        return (datetime.fromisoformat(yesterday) + timedelta(days=1)).date().isoformat()
    match = _OVERVIEW_DATE_RE.fullmatch(label)
    return match[1] if match else ""


def _overview_metric_card_value(label: Any, walker: Any, metric_labels: set[str]) -> str | None:
    """Use the value between a card's label and its comparison row on screen."""
    parent_element = getattr(walker, "GetParentElement", None)
    if parent_element is None:
        return None
    label_bounds = _element_bounds(label)
    if label_bounds["height"] <= 0:
        return None
    parent = label
    for _ in range(3):
        try:
            parent = parent_element(parent)
        except Exception:
            return None
        if not _is_live_element(parent):
            return None
        texts = [
            (text, _element_bounds(node))
            for node in iter_raw_descendants(parent, walker=walker, max_nodes=25)
            if _element_control_type(node) == CT_TEXT and not _element_is_offscreen(node)
            and (text := _element_name(node).strip())
        ]
        if sum(text in metric_labels for text, _ in texts) != 1:
            return None
        comparison = [
            rect["y"] for text, rect in texts
            if text.startswith(("较昨日", "较前日", "较上一日")) and rect["height"] > 0
        ]
        if len(comparison) == 1:
            values = [
                text for text, rect in texts
                if rect["height"] > 0 and label_bounds["y"] < rect["y"] < comparison[0]
                and abs(rect["x"] - label_bounds["x"]) <= label_bounds["height"]
                and _parse_performance_count(text) is not None
            ]
            return values[0] if len(values) == 1 else ""
    return None


def extract_performance_metrics_from_document(doc_element: Any, *, walker: Any = None) -> dict[str, Any]:
    """Read metrics in the overview section and retain any date exposed by its heading."""
    tokens: list[str] = []
    metric_labels = {label for _, labels in PERFORMANCE_METRIC_ALIASES for label in labels}
    card_values: dict[str, list[str | None]] = {}
    headings: list[str] = []
    closed = False
    busy = False
    pending = deque(iter_raw_children(doc_element, walker))
    for _ in range(1800):
        if not pending:
            break
        desc = pending.popleft()
        ct = _element_control_type(desc)
        if _element_is_offscreen(desc) or ct in (CT_LIST_ITEM, 50009, 50011):
            continue
        pending.extendleft(reversed(iter_raw_children(desc, walker)))
        txt = " ".join(_element_name(desc).split())
        if ct == CT_TEXT and re.fullmatch(r"数据概览(?:[ （(：:]+\d{4}-\d{2}-\d{2}[）)]?)?", txt):
            headings.append(txt)
            continue
        if not headings or closed:
            continue
        if txt in ("数据趋势", "职位数据", "职位分析", "数据明细"):
            closed = True
            continue
        if ct == 50012 or txt in ("加载中", "加载中…", "加载中...", "正在加载"):
            busy = True
        if ct == CT_TEXT and txt:
            tokens.append(txt)
            if txt in metric_labels:
                value = _overview_metric_card_value(desc, walker, metric_labels)
                card_values.setdefault(txt, []).append(value)
    visible = parse_boss_performance_metrics(tokens if len(headings) == 1 else [])
    if len(headings) == 1:
        for key, labels in PERFORMANCE_METRIC_ALIASES:
            values = [value for label in labels for value in card_values.get(label, ())]
            if not any(value is not None for value in values):
                continue
            raw = values[0] if len(values) == 1 else ""
            count = _parse_performance_count(raw or "")
            if count is None:
                visible["metrics"].pop(key, None)
                visible["raw_metrics"].pop(key, None)
                visible["metric_status"][key] = "unreadable"
            else:
                visible["metrics"][key] = count
                visible["raw_metrics"][key] = raw
                visible["metric_status"][key] = "observed"
        visible["found_count"] = len(visible["metrics"])
        visible["matched_keys"] = sorted(visible["metrics"])
    parsed = parse_boss_performance_metrics([]) if busy else visible
    parsed["busy"] = busy
    parsed["metrics_cleared_while_loading"] = busy and len(headings) == 1 and not visible["found_count"]
    match = re.search(r"\d{4}-\d{2}-\d{2}", headings[0]) if len(headings) == 1 else None
    parsed["content_date"] = match.group() if match else ""
    return parsed


def _find_clickable_node_matching(
    doc_element: Any,
    predicate: Callable[[str, Any], bool],
    *,
    walker: Any = None,
    control_types: tuple[int, ...] = (CT_GROUP, CT_BUTTON, CT_LIST_ITEM, CT_HYPERLINK, CT_TEXT),
    max_nodes: int = 1200,
) -> Any | None:
    """Locate the first visible clickable (or matching) UIA3 node matching ``predicate(text, node)``."""
    if not _is_live_element(doc_element):
        return None
    fallback: Any = None
    for desc in iter_raw_descendants(doc_element, walker=walker, max_nodes=max_nodes):
        if _element_is_offscreen(desc):
            continue
        ct = _element_control_type(desc)
        if ct not in control_types:
            continue
        name = " ".join(_element_name(desc).split()).strip()
        if not name and ct in (CT_GROUP, CT_LIST_ITEM, CT_BUTTON):
            child_txts = [
                _element_name(n).strip()
                for n in iter_raw_descendants(desc, walker=walker, max_nodes=10)
                if _element_control_type(n) == CT_TEXT and _element_name(n).strip()
            ]
            name = " ".join(child_txts).strip()
        if not name or not predicate(name, desc):
            continue
        action = _element_legacy_default_action(desc).strip().lower()
        if action in CLICKABLE_CARD_OPEN_ACTIONS or ct in (CT_BUTTON, CT_LIST_ITEM, CT_HYPERLINK):
            return desc
        if fallback is None:
            fallback = desc
    return fallback


def _extract_data_recruit_dropdown_elements(
    doc_element: Any,
    *,
    walker: Any = None,
    include_closed: bool = False,
) -> list[tuple[dict[str, Any], Any]]:
    """Return ``[(parsed_job, option_element), ...]`` from an open BOSS Data-Recruit「全部职位」menu.

    Strictly skips titles matching :func:`is_closed_job_title` unless ``include_closed=True`` so
    closed jobs are never mapped or clicked during yesterday performance collection.
    """
    if not _is_live_element(doc_element):
        return []
    out: list[tuple[dict[str, Any], Any]] = []
    seen: set[str] = set()
    for desc in iter_raw_descendants(doc_element, walker=walker, max_nodes=1200):
        if _element_is_offscreen(desc) or _element_control_type(desc) != CT_LIST_ITEM:
            continue
        name = _element_name(desc).strip()
        child_texts = [
            _element_name(n).strip()
            for n in iter_raw_descendants(desc, walker=walker, max_nodes=12)
            if _element_control_type(n) in (CT_TEXT, CT_HYPERLINK) and _element_name(n).strip()
        ]
        cand = name or " ".join(child_texts)
        if not cand or cand in ("全部职位", "全部", *_OVERVIEW_RELATIVE_DATES) or _OVERVIEW_DATE_RE.fullmatch(cand):
            continue
        if not include_closed and is_closed_job_title(cand):
            continue
        # Unnamed Electron options can contain separate title, badge, city and
        # salary text nodes. Joining them invents a second title for the same job.
        if (not name and len(child_texts) >= 4
                and all(label in ("集", "竞") for label in child_texts[1:-2])
                and re.fullmatch(r"[\u4e00-\u9fff]{2,8}", child_texts[-2])
                and (any(c.isdigit() for c in child_texts[-1]) or child_texts[-1] == "面议")
                and not is_closed_job_title(cand) and not _NON_OPEN_JOB_TITLE_TAG_RE.search(cand)):
            cand = " ".join(child_texts[:-2])
        parsed = parse_boss_job_dropdown_option(
            cand,
            child_texts if name else None,
            source="data_recruit_dropdown",
            include_closed=include_closed,
        )
        if not parsed:
            continue
        if not include_closed and not is_open_boss_job(parsed):
            continue
        _set_published_job_identity(parsed, _published_job_id(desc, walker))
        if parsed["key"] not in seen:
            seen.add(parsed["key"])
            out.append((parsed, desc))
    return out


# ------------------------------------------------------------------ Platform Backend Protocol

class PlatformBackend(Protocol):
    def list_boss_processes(self) -> list[ProcessInfo]: ...
    def list_top_windows(self, pids: set[int]) -> list[WindowInfo]: ...
    def list_render_child_hwnds(self, hwnd: int) -> list[int]: ...
    def find_documents_for_hwnd(self, hwnd: int) -> list[DocumentInfo]: ...
    def read_window_texts(self, hwnd: int) -> list[str]: ...
    def wake_window(self, hwnd: int) -> bool: ...
    def click_screen_point(self, hwnd: int, x: int, y: int) -> bool: ...
    def launch_exe(self, exe_path: Path) -> None: ...
    def capture_print_window_bgra(self, hwnd: int, flags: int = PW_RENDERFULLCONTENT) -> tuple[bytes, int, int]: ...


class Win32BossBackend:
    """Win32 window operations and UIA3 access for BOSS."""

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

    def list_boss_processes(self, *, strict=False) -> list[ProcessInfo]:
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

        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        if not snap or snap == wintypes.HANDLE(-1).value:
            if strict:
                raise ctypes.WinError(ctypes.get_last_error())
            return []
        found: list[ProcessInfo] = []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(wintypes.HANDLE(snap), ctypes.byref(entry))
            if strict and not ok:
                raise ctypes.WinError(ctypes.get_last_error())
            while ok:
                exe = entry.szExeFile
                if exe.lower() in BOSS_PROCESS_NAMES:
                    pid = int(entry.th32ProcessID)
                    path = self._query_image(kernel32, pid)
                    found.append(ProcessInfo(pid=pid, exe=exe, path=path, ppid=int(entry.th32ParentProcessID)))
                ok = kernel32.Process32NextW(wintypes.HANDLE(snap), ctypes.byref(entry))
            if strict and ctypes.get_last_error() != 18:
                raise ctypes.WinError(ctypes.get_last_error())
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
            if kernel32.QueryFullProcessImageNameW(wintypes.HANDLE(handle), 0, buf, ctypes.byref(size)):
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

    def read_window_texts(self, hwnd: int) -> list[str]:
        """Read-only title + child control text of a top-level window (e.g. native error dialog).

        Use bounded WM_GETTEXT for controls in the other process.
        """
        if os.name != "nt" or not int(hwnd or 0):
            return []
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.SendMessageTimeoutW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
            wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
        )
        user32.SendMessageTimeoutW.restype = wintypes.LPARAM
        texts: list[str] = []
        title_buf = ctypes.create_unicode_buffer(1024)
        if user32.GetWindowTextW(int(hwnd), title_buf, len(title_buf)):
            title = " ".join(title_buf.value.split()).strip()
            if title:
                texts.append(title)
        cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        remaining = 16

        def _cb(child: int, _lparam: int) -> bool:
            nonlocal remaining
            if remaining <= 0:
                return False
            remaining -= 1
            buf = ctypes.create_unicode_buffer(512)
            copied = ctypes.c_size_t()
            if user32.SendMessageTimeoutW(child, 0x000D, len(buf), ctypes.addressof(buf), 0x0002, 40, ctypes.byref(copied)):
                clean = " ".join(buf.value.split()).strip()
                if clean and clean not in texts:
                    texts.append(clean)
            return True

        try:
            user32.EnumChildWindows(int(hwnd), cb_type(_cb), 0)
        except Exception:
            pass
        return texts

    def click_screen_point(
        self, hwnd: int, x: int, y: int, *, verify_target: Callable[[], bool] | None = None,
    ) -> bool:
        """Deliver a click to the visible render child of an already active BOSS."""
        if os.name != "nt":
            return False
        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.WindowFromPoint.argtypes = (wintypes.POINT,)
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        user32.IsWindowEnabled.argtypes = (wintypes.HWND,)

        if not user32.IsWindowEnabled(hwnd):
            return False
        if not self._foreground_input_ready(
            hwnd, user32, allow_navigation_focus=True, prepare_foreground=True,
        ):
            raise BossElectronError("foreground_input_deferred")
        point = wintypes.POINT(x, y)
        hit = user32.WindowFromPoint(point)
        if (not hit or hit not in self.list_render_child_hwnds(hwnd)
                or not self._safe_render_click(user32, hwnd, hit, x, y)):
            return False
        user32.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
        if not user32.ScreenToClient(hit, ctypes.byref(point)):
            return False
        if not (0 <= point.x <= 32767 and 0 <= point.y <= 32767):
            return False
        if verify_target is not None and not verify_target():
            return False
        if user32.WindowFromPoint(wintypes.POINT(x, y)) != hit or not self._foreground_input_ready(
            hwnd, user32, allow_navigation_focus=True, prepare_foreground=False,
        ):
            raise BossElectronError("foreground_input_deferred")
        import focus_guard

        user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        lparam = (point.y << 16) | point.x
        with focus_guard.self_input_scope():
            if not user32.PostMessageW(hit, 0x0201, 1, lparam):
                return False
            # Once down was queued, inspect selection and never repeat an ambiguous click.
            user32.PostMessageW(hit, 0x0202, 0, lparam)
        return True

    def click_element_point(self, hwnd: int, element: Any, point: tuple[int, int] | None = None) -> bool:
        """Require the physical hit to resolve to the same UIA subtree before posting input."""
        if os.name != "nt" or not _is_live_element(element) or _element_is_offscreen(element):
            return False
        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if not self._foreground_input_ready(
            hwnd, user32, allow_navigation_focus=True, prepare_foreground=True,
        ):
            raise BossElectronError("foreground_input_deferred")
        bounds = _element_bounds(element)
        if bounds["width"] <= 0 or bounds["height"] <= 0:
            return False
        uia_x, uia_y = point or (bounds["x"] + bounds["width"] // 2, bounds["y"] + bounds["height"] // 2)
        if not (bounds["x"] <= uia_x < bounds["x"] + bounds["width"]
                and bounds["y"] <= uia_y < bounds["y"] + bounds["height"]):
            return False
        phys_x, phys_y = self.map_uia_point_to_physical_screen(hwnd, uia_x, uia_y)
        user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
        dpi = user32.GetDpiForWindow(hwnd)
        window_rect = self.get_window_rect(hwnd)

        def verify_target() -> bool:
            try:
                if (not dpi or user32.GetDpiForWindow(hwnd) != dpi or not window_rect
                        or self.get_window_rect(hwnd) != window_rect
                        or _element_is_offscreen(element) or _element_bounds(element) != bounds):
                    return False
                uia = self._get_uia()
                import comtypes.gen.UIAutomationClient as U

                walker = uia.RawViewWalker
                assert_safe_action_target(element, walker=walker)
                hit = uia.ElementFromPoint(U.tagPOINT(uia_x, uia_y))
                for _ in range(24):
                    if not hit:
                        return False
                    if uia.CompareElements(hit, element):
                        return True
                    if (_element_control_type(hit) == CT_BUTTON
                            or _element_name(hit).strip() in (*GREETING_BUTTON_NAMES, *FORBIDDEN_DESTRUCTIVE_NAMES)):
                        return False
                    hit = walker.GetParentElement(hit)
            except Exception:
                return False
            return False

        return self.click_screen_point(hwnd, phys_x, phys_y, verify_target=verify_target)

    def map_uia_point_to_physical_screen(self, hwnd: int, uia_x: int, uia_y: int) -> tuple[int, int]:
        """Map a UIA BoundingRectangle coordinate to physical Per-Monitor-V2 screen space for ``hwnd``."""
        if os.name != "nt" or not int(hwnd or 0):
            return (int(uia_x), int(uia_y))
        phys_rect = self.get_window_rect(int(hwnd))
        if phys_rect is None:
            return (int(uia_x), int(uia_y))
        uia_win_rect: tuple[int, int, int, int] | None = None
        try:
            uia = self._get_uia()
            root_el = uia.ElementFromHandle(wintypes.HWND(int(hwnd)))
            if _is_live_element(root_el):
                rb = _element_bounds(root_el)
                if rb["width"] > 32 and rb["height"] > 32:
                    uia_win_rect = (rb["x"], rb["y"], rb["x"] + rb["width"], rb["y"] + rb["height"])
        except Exception:
            uia_win_rect = None

        monitor_rect: tuple[int, int, int, int] | None = None
        target_dpi = 0
        primary_dpi = 0
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            if hasattr(user32, "GetDpiForWindow"):
                user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
                user32.GetDpiForWindow.restype = ctypes.c_uint
                target_dpi = int(user32.GetDpiForWindow(wintypes.HWND(int(hwnd))) or 0)

            class RECT(ctypes.Structure):
                _fields_ = [
                    ("left", wintypes.LONG),
                    ("top", wintypes.LONG),
                    ("right", wintypes.LONG),
                    ("bottom", wintypes.LONG),
                ]

            class MONITORINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", RECT),
                    ("rcWork", RECT),
                    ("dwFlags", wintypes.DWORD),
                ]

            hmon = user32.MonitorFromWindow(wintypes.HWND(int(hwnd)), 2)
            if hmon:
                mi = MONITORINFO()
                mi.cbSize = ctypes.sizeof(MONITORINFO)
                if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    monitor_rect = (
                        int(mi.rcMonitor.left),
                        int(mi.rcMonitor.top),
                        int(mi.rcMonitor.right),
                        int(mi.rcMonitor.bottom),
                    )
                shcore = ctypes.WinDLL("shcore", use_last_error=True)
                dx, dy = ctypes.c_uint(0), ctypes.c_uint(0)
                if shcore.GetDpiForMonitor(wintypes.HANDLE(hmon), 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                    if int(dx.value) > 0:
                        target_dpi = int(dx.value)
            pt_zero = wintypes.POINT(0, 0)
            hmon_p = user32.MonitorFromPoint(pt_zero, 1)
            if hmon_p:
                shcore = ctypes.WinDLL("shcore", use_last_error=True)
                pdx, pdy = ctypes.c_uint(0), ctypes.c_uint(0)
                if shcore.GetDpiForMonitor(wintypes.HANDLE(hmon_p), 0, ctypes.byref(pdx), ctypes.byref(pdy)) == 0:
                    if int(pdx.value) > 0:
                        primary_dpi = int(pdx.value)
            if primary_dpi <= 0 and hasattr(user32, "GetDpiForSystem"):
                user32.GetDpiForSystem.argtypes = ()
                user32.GetDpiForSystem.restype = ctypes.c_uint
                primary_dpi = int(user32.GetDpiForSystem() or 0)
        except Exception:
            pass

        return compute_mixed_dpi_physical_point(
            uia_x,
            uia_y,
            phys_win_rect=phys_rect,
            uia_win_rect=uia_win_rect,
            monitor_rect=monitor_rect,
            target_dpi=target_dpi,
            primary_dpi=primary_dpi,
        )

    def _safe_render_click(self, user, hwnd, child, x, y):
        # Coordinates are physical screen pixels. Never fall back to the outer
        # Electron window when a renderer is parked or has moved between displays.
        if not child or child == hwnd or user.GetAncestor(child, 2) != hwnd or not user.IsWindowVisible(child):
            return False
        outer = self.get_window_rect(hwnd)
        inner = self.get_window_rect(child)
        if not all(r and r[0] <= x < r[2] and r[1] <= y < r[3] for r in (outer, inner)):
            return False
        dpi = getattr(user, "GetDpiForWindow", lambda _: 96)(hwnd) or 96
        return not (x >= outer[2] - 180 * dpi / 96 and y < outer[1] + 48 * dpi / 96)

    def _select_render_target_hwnd(
        self,
        user32: Any,
        hwnd: int,
        *,
        phys_point: tuple[int, int] | None = None,
    ) -> int:
        """Select the best render HWND for background mouse/char delivery (handles >=2 renderers & parked HWNDs)."""
        all_renderers = self.list_render_child_hwnds(hwnd)
        direct_renderers = [child for child in all_renderers if user32.GetAncestor(child, 2) == hwnd]
        if len(direct_renderers) == 1:
            return int(direct_renderers[0])
        if len(direct_renderers) > 1:
            best_child = int(direct_renderers[0])
            best_score = (-1, -1)
            for child in direct_renderers:
                crect = self.get_window_rect(int(child))
                vis = 1 if bool(user32.IsWindowVisible(int(child))) else 0
                if crect is not None:
                    cw = max(0, crect[2] - crect[0])
                    ch = max(0, crect[3] - crect[1])
                    contains = (
                        1
                        if (
                            phys_point is not None
                            and crect[0] <= phys_point[0] < crect[2]
                            and crect[1] <= phys_point[1] < crect[3]
                        )
                        else 0
                    )
                    score = (contains * 2 + vis, cw * ch)
                else:
                    score = (vis, 0)
                if score > best_score:
                    best_score = score
                    best_child = int(child)
            return best_child
        # Parked under Chromium's hidden 0x0 background window -> post to top-level Chrome_WidgetWin hwnd
        return int(hwnd)

    def drag_age_handle(self, hwnd, label, start, end_x):
        """Drag within the verified age row without moving the system pointer."""
        if os.name != "nt" or not hwnd or _element_is_offscreen(label):
            return False
        import focus_guard
        if focus_guard.composition_visible() or _element_name(label).strip() != "年龄":
            return False
        self._enable_dpi()
        user = ctypes.WinDLL("user32", use_last_error=True)
        user.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user.GetAncestor.restype = wintypes.HWND
        user.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
        user.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        if user.IsIconic(hwnd) or not user.IsWindowEnabled(hwnd) or not user.IsWindowVisible(hwnd):
            return False
        origin = _element_bounds(label)
        renderer = None
        points = []
        for x in (start[0], end_x):
            xy = self.map_uia_point_to_physical_screen(hwnd, x, start[1])
            child = self._select_render_target_hwnd(user, hwnd, phys_point=xy)
            if not child or child == hwnd or not user.IsWindowVisible(child) or (points and child != renderer):
                return False
            renderer = child
            rect = self.get_window_rect(child)
            if not rect or not (rect[0] <= xy[0] < rect[2] and rect[1] <= xy[1] < rect[3]):
                return False
            pt = wintypes.POINT(*xy)
            if not user.ScreenToClient(child, ctypes.byref(pt)) or not (0 <= pt.x <= 32767 and 0 <= pt.y <= 32767):
                return False
            points.append(pt)
        if _element_bounds(label) != origin or _element_is_offscreen(label):
            return False
        left, right = points
        point = (left.y << 16) | left.x
        with focus_guard.self_input_scope():
            if not user.PostMessageW(renderer, 0x0201, 1, point):
                return False
            try:
                for step in range(1, 7):
                    point = (left.y << 16) | round(left.x + (right.x - left.x) * step / 6)
                    if not user.PostMessageW(renderer, 0x0200, 1, point):
                        return False
                    time.sleep(0.012)
            finally:
                user.PostMessageW(renderer, 0x0202, 0, point)
        return True

    def click_render_point_for_element(
        self,
        hwnd: int,
        element: Any,
        point: tuple[int, int] | None = None,
        *,
        ignore_composition: bool = False,
        require_renderer: bool = False,
    ) -> bool:
        """Non-focus-stealing fallback click on a verified safe element inside BOSS's render child.

        Used only for non-destructive left-navigation entries, chat conversation/submit controls,
        and the verified resume close button when Chromium UIA throws COM -2147220992
        (UIA_E_ELEMENTNOTENABLED) or BOSS is in the background behind another window.
        """
        if os.name != "nt" or not int(hwnd or 0) or not _is_live_element(element) or _element_is_offscreen(element):
            return False
        import focus_guard

        if not ignore_composition and focus_guard.composition_visible():
            _close_step("click:ime")
            return False
        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        user32.IsWindowEnabled.argtypes = (wintypes.HWND,)
        user32.IsIconic.argtypes = (wintypes.HWND,)
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        if (
            not user32.IsWindowVisible(hwnd)
            or not user32.IsWindowEnabled(hwnd)
            or user32.IsIconic(hwnd)
        ):
            return False
        bounds = _element_bounds(element)
        if bounds["width"] <= 0 or bounds["height"] <= 0:
            return False
        uia_x, uia_y = point or (bounds["x"] + bounds["width"] // 2, bounds["y"] + bounds["height"] // 2)
        if not (
            bounds["x"] <= uia_x < bounds["x"] + bounds["width"]
            and bounds["y"] <= uia_y < bounds["y"] + bounds["height"]
        ):
            return False
        try:
            uia = self._get_uia()
            walker = uia.RawViewWalker
            assert_safe_action_target(element, walker=walker)
        except Exception:
            return False
        phys_x, phys_y = self.map_uia_point_to_physical_screen(int(hwnd), uia_x, uia_y)
        render_hwnd = self._select_render_target_hwnd(user32, int(hwnd), phys_point=(phys_x, phys_y))
        if not self._safe_render_click(user32, int(hwnd), render_hwnd, phys_x, phys_y):
            return False
        if _element_bounds(element) != bounds or _element_is_offscreen(element) or _window_command(element):
            return False
        pt = wintypes.POINT(int(phys_x), int(phys_y))
        user32.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
        if not user32.ScreenToClient(render_hwnd, ctypes.byref(pt)):
            return False
        if not (0 <= pt.x <= 32767 and 0 <= pt.y <= 32767):
            return False
        user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        lparam = (int(pt.y) << 16) | (int(pt.x) & 0xFFFF)
        with focus_guard.self_input_scope():
            if not user32.PostMessageW(render_hwnd, 0x0201, 1, lparam):
                return False
            user32.PostMessageW(render_hwnd, 0x0202, 0, lparam)
        return True

    def click_render_point(
        self,
        hwnd: int,
        uia_x: int,
        uia_y: int,
        *,
        ignore_composition: bool = False,
    ) -> bool:
        """Non-focus-stealing render click at a verified UIA coordinate (used for safe modal backdrop dismiss)."""
        if os.name != "nt" or not int(hwnd or 0):
            return False
        import focus_guard

        if not ignore_composition and focus_guard.composition_visible():
            _close_step("click:ime")
            return False
        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        user32.IsWindowEnabled.argtypes = (wintypes.HWND,)
        user32.IsIconic.argtypes = (wintypes.HWND,)
        if (
            not user32.IsWindowVisible(hwnd)
            or not user32.IsWindowEnabled(hwnd)
            or user32.IsIconic(hwnd)
        ):
            return False
        phys_x, phys_y = self.map_uia_point_to_physical_screen(int(hwnd), int(uia_x), int(uia_y))
        render_hwnd = self._select_render_target_hwnd(user32, int(hwnd), phys_point=(phys_x, phys_y))
        if not self._safe_render_click(user32, int(hwnd), render_hwnd, phys_x, phys_y):
            return False
        pt = wintypes.POINT(int(phys_x), int(phys_y))
        user32.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
        if not user32.ScreenToClient(render_hwnd, ctypes.byref(pt)):
            return False
        if not (0 <= pt.x <= 32767 and 0 <= pt.y <= 32767):
            return False
        user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        lparam = (int(pt.y) << 16) | (int(pt.x) & 0xFFFF)
        with focus_guard.self_input_scope():
            if not user32.PostMessageW(render_hwnd, 0x0201, 1, lparam):
                return False
            user32.PostMessageW(render_hwnd, 0x0202, 0, lparam)
        return True

    @contextlib.contextmanager
    def noactivate_window_scope(self, hwnd: int, *, user32: Any = None):
        """Temporarily apply WS_EX_NOACTIVATE to BOSS top-level HWND and all render child HWNDs."""
        target = int(hwnd or 0)
        if os.name != "nt" or not target:
            yield
            return
        api = user32 or ctypes.WinDLL("user32", use_last_error=True)
        if not hasattr(api, "GetWindowLongW") or not hasattr(api, "SetWindowLongW"):
            yield
            return
        gwl_exstyle = -20
        ws_ex_noactivate = 0x08000000
        handles: list[int] = [target]
        with contextlib.suppress(Exception):
            for child in self.list_render_child_hwnds(target):
                ch = int(child or 0)
                if ch and ch not in handles:
                    handles.append(ch)
        saved: list[tuple[int, int]] = []
        for h in handles:
            with contextlib.suppress(Exception):
                if hasattr(api, "IsWindow") and not api.IsWindow(h):
                    continue
                old_ex = int(api.GetWindowLongW(h, gwl_exstyle) or 0)
                if (old_ex & ws_ex_noactivate) == 0:
                    api.SetWindowLongW(h, gwl_exstyle, old_ex | ws_ex_noactivate)
                    saved.append((h, old_ex))
        try:
            yield
        finally:
            for h, old_ex in reversed(saved):
                with contextlib.suppress(Exception):
                    # The background worker may have changed other bits mid-click.
                    current = int(api.GetWindowLongW(h, gwl_exstyle) or 0)
                    api.SetWindowLongW(h, gwl_exstyle, current & ~ws_ex_noactivate)

    def click_chat_point_direct(
        self, hwnd: int, element: Any, point: tuple[int, int] | None = None,
    ) -> bool:
        """Click a verified BOSS chat row/control directly without foreground or quiet-input deferral."""
        if os.name != "nt" or not int(hwnd or 0) or not _is_live_element(element) or _element_is_offscreen(element):
            return False
        import focus_guard

        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsIconic.argtypes = (wintypes.HWND,)
        if user32.IsIconic(hwnd):
            if focus_guard.foreground_window() == int(hwnd):
                self.wake_window(hwnd)
            elif hasattr(user32, "ShowWindow"):
                user32.ShowWindow(int(hwnd), 4)  # SW_SHOWNOACTIVATE
            time.sleep(0.05)
        with self.noactivate_window_scope(int(hwnd), user32=user32):
            return self.click_render_point_for_element(hwnd, element, point, ignore_composition=True)

    def scroll_render_point_wheel(
        self,
        hwnd: int,
        uia_x: int,
        uia_y: int,
        *,
        delta: int = -120,
        notches: int = 5,
        notch_pause_s: float = 0.02,
    ) -> dict[str, Any]:
        """Post background WM_MOUSEWHEEL events to BOSS's Chromium render child at a verified UIA point.

        Does not move the physical cursor or steal foreground focus. Uses screen coordinates
        in ``WM_MOUSEWHEEL`` ``lParam`` per Win32 specification, preceded by a client-space
        ``WM_MOUSEMOVE`` so Chromium routes the wheel event strictly to the container under
        ``(uia_x, uia_y)`` (e.g. the left chat conversation list, never the right transcript).
        """
        if os.name != "nt" or not int(hwnd or 0):
            return {"ok": False, "posted": 0, "reason": "non_windows_or_invalid_hwnd"}
        import focus_guard

        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        user32.IsWindowEnabled.argtypes = (wintypes.HWND,)
        user32.IsIconic.argtypes = (wintypes.HWND,)
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        if (
            not user32.IsWindowVisible(hwnd)
            or not user32.IsWindowEnabled(hwnd)
            or user32.IsIconic(hwnd)
        ):
            return {"ok": False, "posted": 0, "reason": "window_not_ready"}

        phys_x, phys_y = self.map_uia_point_to_physical_screen(int(hwnd), int(uia_x), int(uia_y))
        render_hwnd = self._select_render_target_hwnd(user32, int(hwnd), phys_point=(phys_x, phys_y))
        user32.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
        user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        client_pt = wintypes.POINT(int(phys_x), int(phys_y))
        has_client = bool(user32.ScreenToClient(render_hwnd, ctypes.byref(client_pt)))
        wheel_lparam = ((int(phys_y) & 0xFFFF) << 16) | (int(phys_x) & 0xFFFF)
        wheel_wparam = (int(delta) & 0xFFFF) << 16
        count = max(1, min(20, int(notches or 1)))
        posted = 0
        with focus_guard.self_input_scope():
            if has_client and 0 <= client_pt.x <= 32767 and 0 <= client_pt.y <= 32767:
                move_lparam = ((int(client_pt.y) & 0xFFFF) << 16) | (int(client_pt.x) & 0xFFFF)
                user32.PostMessageW(render_hwnd, 0x0200, 0, move_lparam)
            for idx in range(count):
                if user32.PostMessageW(render_hwnd, 0x020A, wheel_wparam, wheel_lparam):
                    posted += 1
                if notch_pause_s > 0 and idx + 1 < count:
                    time.sleep(float(notch_pause_s))
        return {
            "ok": posted > 0,
            "posted": posted,
            "render_hwnd": int(render_hwnd),
            "phys_point": [int(phys_x), int(phys_y)],
        }

    def write_chat_editor_direct(
        self,
        hwnd: int,
        editor: Any,
        text: str,
        *,
        activate_window: bool = False,
        target_override: int | None = None,
    ) -> bool:
        """Write Unicode text into a verified BOSS chat editor.

        When ``activate_window=False`` (default), uses pure Win32 zero-focus message delivery
        (temporary ``WS_EX_NOACTIVATE`` guard + posted ``WM_ACTIVATE(WA_ACTIVE)``/``WM_SETFOCUS`` +
        client click + ``WM_CHAR`` UTF-16LE with ``\\n`` sent as ``0x0A``) — zero ``SetForegroundWindow``,
        zero ``AttachThreadInput``, zero UIA ``SetFocus()``, zero ``SendInput``, and zero clipboard.
        """
        if os.name != "nt" or not int(hwnd or 0) or not _is_live_element(editor) or _element_is_offscreen(editor):
            return False
        import focus_guard

        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsIconic.argtypes = (wintypes.HWND,)
        user32.IsWindowEnabled.argtypes = (wintypes.HWND,)
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetForegroundWindow.restype = wintypes.HWND
        if not user32.IsWindowEnabled(hwnd):
            return False
        fg_before = int(user32.GetForegroundWindow() or 0)
        if user32.IsIconic(hwnd):
            if activate_window:
                self.wake_window(hwnd)
            else:
                user32.ShowWindow(int(hwnd), 4)  # SW_SHOWNOACTIVATE
            time.sleep(0.05)
        elif activate_window:
            if focus_guard.composition_visible():
                return False
            focus_guard.restore_foreground(hwnd, timeout_seconds=0.25)
            time.sleep(0.04)

        try:
            uia = self._get_uia()
            walker = getattr(uia, "RawViewWalker", None)
            assert_safe_action_target(editor, walker=walker)
        except Exception:
            return False

        bounds = _element_bounds(editor)
        phys_editor_pt: tuple[int, int] | None = None
        if bounds["width"] > 0 and bounds["height"] > 0:
            uia_cx = bounds["x"] + bounds["width"] // 2
            uia_cy = bounds["y"] + bounds["height"] // 2
            phys_editor_pt = self.map_uia_point_to_physical_screen(int(hwnd), uia_cx, uia_cy)

        all_renderers = self.list_render_child_hwnds(hwnd)
        direct_renderers = [child for child in all_renderers if user32.GetAncestor(child, 2) == hwnd]
        if not direct_renderers and activate_window and not focus_guard.composition_visible():
            focus_guard.restore_foreground(hwnd, timeout_seconds=0.25)
            time.sleep(0.05)
        render_hwnd = (
            int(target_override)
            if target_override
            else int(self._select_render_target_hwnd(user32, int(hwnd), phys_point=phys_editor_pt))
        )

        user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))

        normalized_text = text.replace("\r\n", "\n").replace("\r", "\n")
        units = normalized_text.encode("utf-16-le")

        # Primary zero-focus route: dual-layer WS_EX_NOACTIVATE (top + render HWNDs) +
        # LegacyIAccessiblePattern.SetValue (10018) -> ValuePattern.SetValue (10002).
        # Live SetWinEventHook + DoubaoIME (OimeDirectUIWindow) verification proved this writes
        # single-line and multi-line Chinese drafts into cold BOSS contenteditable editors and
        # lights up the Send button (teal_ratio=0.925) with 0 EVENT_SYSTEM_FOREGROUND,
        # 0 EVENT_OBJECT_FOCUS preemption, and 0 IME candidate window drops.
        if not activate_window and target_override is None and hasattr(editor, "GetCurrentPattern"):
            with self.noactivate_window_scope(int(hwnd), user32=user32):
                for pattern_id, route_name in (
                    (PAT_LEGACY, "uia_legacy_set_value_noactivate"),
                    (PAT_VALUE, "uia_value_set_value_noactivate"),
                ):
                    try:
                        pattern = editor.GetCurrentPattern(pattern_id)
                        if not pattern:
                            continue
                        if not hasattr(pattern, "SetValue"):
                            import comtypes.gen.UIAutomationClient as U

                            iface = (
                                U.IUIAutomationLegacyIAccessiblePattern
                                if pattern_id == PAT_LEGACY
                                else U.IUIAutomationValuePattern
                            )
                            pattern = pattern.QueryInterface(iface)
                        if pattern_id == PAT_VALUE and getattr(pattern, "CurrentIsReadOnly", False):
                            continue
                        setter = getattr(pattern, "SetValue", None)
                        if not callable(setter):
                            continue
                        with focus_guard.self_input_scope():
                            setter(normalized_text)
                        time.sleep(0.06)
                        fg_after_uia = int(user32.GetForegroundWindow() or 0)
                        self._last_chat_write_diag = {
                            "route": route_name,
                            "pattern_id": pattern_id,
                            "ok": True,
                            "hwnd": int(hwnd),
                            "render_hwnd": int(render_hwnd),
                            "fg_before": fg_before,
                            "fg_after": fg_after_uia,
                            "fg_preserved": (fg_before == fg_after_uia),
                            "char_units": len(units) // 2,
                        }
                        return True
                    except Exception:
                        continue

        ok = True
        scope_ctx = (
            contextlib.nullcontext()
            if activate_window
            else self.noactivate_window_scope(int(hwnd), user32=user32)
        )
        with scope_ctx:
            if activate_window:
                set_focus = getattr(editor, "SetFocus", None)
                if callable(set_focus):
                    with focus_guard.self_input_scope():
                        with contextlib.suppress(Exception):
                            set_focus()
                if phys_editor_pt is not None and self._safe_render_click(user32, int(hwnd), render_hwnd, *phys_editor_pt):
                    pt = wintypes.POINT(int(phys_editor_pt[0]), int(phys_editor_pt[1]))
                    if user32.ScreenToClient(render_hwnd, ctypes.byref(pt)) and 0 <= pt.x <= 32767 and 0 <= pt.y <= 32767:
                        lparam = (int(pt.y) << 16) | (int(pt.x) & 0xFFFF)
                        with focus_guard.self_input_scope():
                            user32.PostMessageW(render_hwnd, 0x0201, 1, lparam)
                            user32.PostMessageW(render_hwnd, 0x0202, 0, lparam)
                time.sleep(0.03)
            else:
                # Never post WM_ACTIVATE(WA_ACTIVE) to top-level HWND or WM_LBUTTONDOWN to an
                # inactive Chromium render child (both trigger DesktopWindowTreeHostWin::Activate ->
                # EVENT_SYSTEM_FOREGROUND and kill active main-screen TSF/DoubaoIME composition).
                with focus_guard.self_input_scope():
                    user32.PostMessageW(render_hwnd, 0x0007, 0, 0)  # WM_SETFOCUS to render child only
                if fg_before == int(hwnd) and phys_editor_pt is not None:
                    pt = wintypes.POINT(int(phys_editor_pt[0]), int(phys_editor_pt[1]))
                    if user32.ScreenToClient(render_hwnd, ctypes.byref(pt)) and 0 <= pt.x <= 32767 and 0 <= pt.y <= 32767:
                        lparam = (int(pt.y) << 16) | (int(pt.x) & 0xFFFF)
                        with focus_guard.self_input_scope():
                            user32.PostMessageW(render_hwnd, 0x0200, 0, lparam)
                            user32.PostMessageW(render_hwnd, 0x0201, 1, lparam)
                            user32.PostMessageW(render_hwnd, 0x0202, 0, lparam)
                time.sleep(0.03)

            with focus_guard.self_input_scope():
                for offset in range(0, len(units), 2):
                    value = int.from_bytes(units[offset:offset + 2], "little")
                    if not user32.PostMessageW(render_hwnd, 0x0102, value, 1):
                        ok = False
                        break
            if ok and not activate_window:
                time.sleep(0.06)

        fg_after = int(user32.GetForegroundWindow() or 0)
        self._last_chat_write_diag = {
            "route": "win32_foreground_fallback" if activate_window else "win32_zero_focus_wm_char",
            "ok": ok,
            "hwnd": int(hwnd),
            "render_hwnd": int(render_hwnd),
            "fg_before": fg_before,
            "fg_after": fg_after,
            "fg_preserved": (fg_before == fg_after) if not activate_window else True,
            "char_units": len(units) // 2,
        }
        return ok

    def write_chat_editor_zero_focus_alternate(self, hwnd: int, editor: Any, text: str) -> bool:
        """Retry zero-focus chat write against alternate direct render child or top-level HWND."""
        if os.name != "nt" or not int(hwnd or 0):
            return False
        prev_target = int((getattr(self, "_last_chat_write_diag", None) or {}).get("render_hwnd") or 0)
        candidates: list[int] = []
        for child in self.list_render_child_hwnds(int(hwnd)):
            if int(child) and int(child) != prev_target and int(child) not in candidates:
                candidates.append(int(child))
        if int(hwnd) != prev_target and int(hwnd) not in candidates:
            candidates.append(int(hwnd))
        for alt_target in candidates:
            if self.write_chat_editor_direct(
                int(hwnd), editor, text, activate_window=False, target_override=alt_target
            ):
                return True
        return False

    @staticmethod
    def _element_is_or_within(uia: Any, candidate: Any, target: Any, *, max_depth: int = 6) -> bool:
        if candidate is None or target is None:
            return False
        try:
            if uia.CompareElements(candidate, target):
                return True
        except Exception:
            return False
        walker = getattr(uia, "RawViewWalker", None)
        if walker is None:
            return False
        node = candidate
        for _ in range(max_depth):
            try:
                parent = walker.GetParentElement(node)
            except Exception:
                return False
            if not parent:
                return False
            try:
                if uia.CompareElements(parent, target):
                    return True
            except Exception:
                return False
            node = parent
        return False

    def _focus_chat_editor(self, hwnd: int, user32: Any, uia: Any, editor: Any) -> bool:
        """Focus a verified BOSS chat editor without touching any send/destructive control."""
        import focus_guard

        if not _is_live_element(editor) or _element_is_offscreen(editor):
            return False
        walker = getattr(uia, "RawViewWalker", None)
        try:
            assert_safe_action_target(editor, walker=walker)
        except Exception:
            return False
        set_focus = getattr(editor, "SetFocus", None)
        if callable(set_focus):
            with focus_guard.self_input_scope():
                with contextlib.suppress(Exception):
                    set_focus()
            time.sleep(0.05)
            try:
                focused = uia.GetFocusedElement()
                if focused and getattr(focused, "CurrentHasKeyboardFocus", False) and self._element_is_or_within(
                    uia, focused, editor
                ):
                    return True
            except Exception:
                pass
        # Chromium contenteditable Group sometimes ignores UIA SetFocus; click verified editor center.
        bounds = _element_bounds(editor)
        if bounds["width"] <= 0 or bounds["height"] <= 0:
            return False
        x = bounds["x"] + bounds["width"] // 2
        y = bounds["y"] + bounds["height"] // 2
        renderers = [child for child in self.list_render_child_hwnds(hwnd) if user32.GetAncestor(child, 2) == hwnd]
        if len(renderers) != 1:
            return False
        hit = user32.WindowFromPoint(wintypes.POINT(x, y)) if hasattr(user32, "WindowFromPoint") else renderers[0]
        if hit != renderers[0]:
            return False
        try:
            import comtypes.gen.UIAutomationClient as U

            uia_hit = uia.ElementFromPoint(U.tagPOINT(x, y))
            if not self._element_is_or_within(uia, uia_hit, editor, max_depth=8):
                return False
            if _element_control_type(uia_hit) == CT_BUTTON:
                return False
        except Exception:
            return False
        pt = wintypes.POINT(int(x), int(y))
        user32.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
        if not user32.ScreenToClient(renderers[0], ctypes.byref(pt)):
            return False
        if not (0 <= pt.x <= 32767 and 0 <= pt.y <= 32767):
            return False
        user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        lparam = (int(pt.y) << 16) | (int(pt.x) & 0xFFFF)
        with focus_guard.self_input_scope():
            if not user32.PostMessageW(renderers[0], 0x0201, 1, lparam):
                return False
            user32.PostMessageW(renderers[0], 0x0202, 0, lparam)
        time.sleep(0.06)
        try:
            focused = uia.GetFocusedElement()
            return bool(
                focused
                and getattr(focused, "CurrentHasKeyboardFocus", False)
                and self._element_is_or_within(uia, focused, editor)
            )
        except Exception:
            return False

    def _foreground_input_ready(
        self,
        hwnd: int,
        user32,
        *,
        editor: Any = None,
        allow_navigation_focus: bool = False,
        prepare_foreground: bool = False,
    ) -> bool:
        import focus_guard

        try:
            if prepare_foreground and not focus_guard.ensure_foreground_for_input(hwnd, user32):
                return False
            if not focus_guard.foreground_input_ready(
                hwnd,
                user32,
                focused_editor=editor is not None,
                allow_caret=allow_navigation_focus,
            ):
                return False
            uia = self._get_uia()
            focused = uia.GetFocusedElement()
            if editor is not None:
                if (
                    focused
                    and getattr(focused, "CurrentHasKeyboardFocus", False)
                    and self._element_is_or_within(uia, focused, editor)
                ):
                    return True
                if not prepare_foreground:
                    return False
                if not self._focus_chat_editor(hwnd, user32, uia, editor):
                    return False
                if not focus_guard.foreground_input_ready(hwnd, user32, focused_editor=True):
                    return False
                focused = uia.GetFocusedElement()
                return bool(
                    focused
                    and getattr(focused, "CurrentHasKeyboardFocus", False)
                    and self._element_is_or_within(uia, focused, editor)
                )
            if not focused or not getattr(focused, "CurrentHasKeyboardFocus", False):
                return False
            if allow_navigation_focus:
                # Verified safe coordinate clicks (e.g. selecting a chat row) do not type keys;
                # idle Chromium/Electron pages commonly leave focus on Document/Group/Pane.
                return int(focused.CurrentControlType) in (
                    CT_BUTTON,
                    CT_HYPERLINK,
                    CT_LIST_ITEM,
                    CT_TAB_ITEM,
                    CT_DOCUMENT,
                    CT_GROUP,
                    CT_PANE,
                    CT_LIST,
                    CT_TEXT,
                    CT_WINDOW,
                )
            # Groups and documents can host Chromium contenteditable and IME.
            return int(focused.CurrentControlType) in (CT_BUTTON, CT_HYPERLINK, CT_LIST_ITEM, CT_TAB_ITEM)
        except Exception:
            return False

    def prepare_chat_editor_focus(self, hwnd: int, editor: Any) -> bool:
        """Non-destructively verify BOSS foreground and focus readiness on ``editor`` without writing."""
        if os.name != "nt" or not int(hwnd or 0) or not _is_live_element(editor):
            return False
        import focus_guard

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        renderers = [child for child in self.list_render_child_hwnds(hwnd) if user32.GetAncestor(child, 2) == hwnd]
        if not renderers:
            if focus_guard.ensure_foreground_for_input(hwnd, user32):
                time.sleep(0.06)
                renderers = [
                    child for child in self.list_render_child_hwnds(hwnd) if user32.GetAncestor(child, 2) == hwnd
                ]
        if len(renderers) != 1:
            return False
        return self._foreground_input_ready(hwnd, user32, editor=editor, prepare_foreground=True)

    def write_focused_chat_editor(self, hwnd: int, editor: Any, text: str) -> bool:
        """Queue Unicode only to a unique live renderer and the verified focused editor."""
        if os.name != "nt":
            return False
        import focus_guard

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        renderers = [child for child in self.list_render_child_hwnds(hwnd) if user32.GetAncestor(child, 2) == hwnd]
        if not renderers and focus_guard.ensure_foreground_for_input(hwnd, user32):
            time.sleep(0.06)
            renderers = [child for child in self.list_render_child_hwnds(hwnd) if user32.GetAncestor(child, 2) == hwnd]
        if len(renderers) != 1 or not self._foreground_input_ready(
            hwnd, user32, editor=editor, prepare_foreground=True,
        ):
            raise BossElectronError("foreground_input_deferred")
        user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        units = text.encode("utf-16-le")
        for offset in range(0, len(units), 2):
            if not self._foreground_input_ready(hwnd, user32, editor=editor, prepare_foreground=False):
                return False
            value = int.from_bytes(units[offset:offset + 2], "little")
            with focus_guard.self_input_scope():
                if not user32.PostMessageW(renderers[0], 0x0102, value, 1):
                    return False
        return True

    def wake_window(self, hwnd: int) -> bool:
        """Restore/show and foreground an existing top-level BOSS window without moving it."""
        if os.name != "nt" or not int(hwnd or 0):
            return False
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        target = int(hwnd)
        user32.IsIconic.argtypes = (wintypes.HWND,)
        user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.BringWindowToTop.argtypes = (wintypes.HWND,)
        user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
        if user32.IsIconic(target):
            user32.ShowWindow(target, SW_RESTORE)
        else:
            user32.ShowWindow(target, SW_SHOW)
        user32.BringWindowToTop(target)
        return bool(user32.SetForegroundWindow(target))

    @staticmethod
    def visible_zoom_state(hwnd: int) -> bool | None:
        if os.name != "nt" or not hwnd:
            return None
        api = ctypes.WinDLL("user32", use_last_error=True)
        target = wintypes.HWND(hwnd)
        if not api.IsWindowVisible(target) or api.IsIconic(target):
            return None
        return bool(api.IsZoomed(target))

    def maximize_window(self, hwnd: int) -> bool:
        """Maximize a top-level BOSS window on its current monitor (SW_RESTORE first if iconic)."""
        if os.name != "nt" or not int(hwnd or 0):
            return False
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        target = int(hwnd)
        user32.IsWindow.argtypes = (wintypes.HWND,)
        user32.IsIconic.argtypes = (wintypes.HWND,)
        user32.IsZoomed.argtypes = (wintypes.HWND,)
        user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
        if not user32.IsWindow(target):
            return False
        if user32.IsIconic(target):
            user32.ShowWindow(target, SW_RESTORE)
        if not user32.IsZoomed(target):
            user32.ShowWindow(target, 3)  # SW_MAXIMIZE
        return True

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

    def restore_background(self, win):
        """Only restore a positively identified minimized BOSS window, never its tray."""
        if os.name != "nt" or not win.is_visible or not win.is_iconic:
            return False
        api = ctypes.WinDLL("user32", use_last_error=True)
        pid = wintypes.DWORD()
        h = wintypes.HWND(win.hwnd)
        api.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if (pid.value != win.pid or not api.IsWindowVisible(h) or not api.IsIconic(h)
                or not api.IsWindowEnabled(h) or api.IsHungAppWindow(h)):
            return False
        foreground = api.GetForegroundWindow()
        if not foreground or foreground == win.hwnd:
            return False
        with self.noactivate_window_scope(win.hwnd):
            api.ShowWindow(h, 4)  # SW_SHOWNOACTIVATE
            if not api.SetWindowPos(h, wintypes.HWND(1), 0, 0, 0, 0, 0x13):
                return False
            # Electron can request activation asynchronously during the restore animation.
            # Keep WS_EX_NOACTIVATE through that interval, before touching accessibility.
            time.sleep(.65)
        return bool(api.GetForegroundWindow() != win.hwnd and api.IsWindowVisible(h) and not api.IsIconic(h))

    def move_behind_to_secondary(self, win, monitor):
        """Use only non-activating placement. Never force focus or maximize the foreground."""
        if os.name != "nt" or not monitor or monitor.get("is_primary", True):
            return False
        left, top, right, bottom = monitor["work_rect"]
        if right-left < MIN_MAIN_WINDOW_WIDTH or bottom-top < MIN_MAIN_WINDOW_HEIGHT:
            return False
        api = ctypes.WinDLL("user32", use_last_error=True)
        h = wintypes.HWND(win.hwnd)
        pid = wintypes.DWORD()
        api.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if (pid.value != win.pid or not api.IsWindowVisible(h) or api.IsIconic(h)
                or not api.IsWindowEnabled(h) or api.IsHungAppWindow(h) or api.GetForegroundWindow() == win.hwnd):
            return False
        with self.noactivate_window_scope(win.hwnd):
            if not api.SetWindowPos(h, None, left, top, right-left, bottom-top, 0x214):
                return False
        return True


    def renderer_parked(self, hwnd: int) -> bool:
        """A fully occluded Chromium window can retain a stale accessible tree."""
        if os.name != "nt" or not hwnd:
            return False
        api = ctypes.WinDLL("user32", use_last_error=True)
        api.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        api.GetAncestor.restype = wintypes.HWND
        if api.IsIconic(hwnd) or not api.IsWindowVisible(hwnd):
            return False  # Minimize / window loss has its own pause protocol.
        children = self.list_render_child_hwnds(hwnd)
        return bool(children) and all(
            not api.IsWindowVisible(child) and api.GetAncestor(child, 2) != hwnd for child in children
        )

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
        # Query account controls and documents in one provider traversal. A positive
        # hit still needs the existing ownership, visibility and ambiguity checks.
        absent = False
        try:
            request = uia.CreateCacheRequest()
            request.TreeFilter = uia.RawViewCondition
            for prop in (30003, 30005, 30011, 30012, 30022, 30045, 30107):
                request.AddProperty(prop)
            account = uia.CreatePropertyConditionEx(30012, "ui-dropmenu-label", 2)
            arr = root.FindAllBuildCache(SCOPE_DESCENDANTS, uia.CreateOrCondition(cond, account), request)
            hits = [arr.GetElement(i) for i in range(arr.Length)]
            documents = [node for node in hits if node.CachedControlType == CT_DOCUMENT]
            absent = bool(documents) and len(documents) == len(hits)
            nodes.extend(documents)
        except Exception:
            try:
                arr = root.FindAll(SCOPE_DESCENDANTS, cond)
                if arr:
                    nodes.extend(arr.GetElement(i) for i in range(int(arr.Length)))
            except Exception:
                pass

        docs: list[DocumentInfo] = []
        for node in nodes:
            try:
                rid = tuple(int(v) for v in (node.GetRuntimeId() or ()))
            except Exception:
                continue
            def prop(pid, attr=None, default=""):
                # FindAllBuildCache already returned these properties. The HWND
                # root and compatibility path can be uncached.
                try:
                    return getattr(node, "Cached"+attr) if attr else node.GetCachedPropertyValue(pid)
                except Exception:
                    try:
                        return getattr(node, "Current"+attr) if attr else node.GetCurrentPropertyValue(pid)
                    except Exception:
                        return default

            val = prop(30045)
            url = val if isinstance(val, str) else ""
            cls_name = str(prop(30012, "ClassName") or "")
            offscreen = bool(prop(30022, "IsOffscreen", False))
            provider = str(prop(30107) or "")
            doc_name = str(prop(30005, "Name") or "")
            doc_auto_id = str(prop(30011, "AutomationId") or "")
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
                    account_absent_at_discovery=absent,
                )
            )
        return docs

    def get_raw_view_walker(self) -> Any | None:
        if os.name != "nt":
            return None
        return self._get_uia().RawViewWalker

    def snapshot_signal_tree(self, root: Any) -> Any:
        # No bounds/value/selection requests for every row on an infinite list.
        # Keep raw view and the entire tree, including embedded verification frames.
        uia = self._get_uia()
        request = uia.CreateCacheRequest()
        request.TreeScope = 7
        request.TreeFilter = uia.RawViewCondition
        for attr, prop in _UIA_READ_PROPERTIES.items():
            if attr != "CurrentBoundingRectangle":
                request.AddProperty(prop)
        return root.BuildUpdatedCache(request)

    def snapshot_raw_tree(self, root: Any) -> Any:
        uia = self._get_uia()
        request = uia.CreateCacheRequest()
        request.TreeScope = 7  # Element | Children | Descendants
        request.TreeFilter = uia.RawViewCondition
        for prop in (*_UIA_READ_PROPERTIES.values(), 30045, 30079):
            request.AddProperty(prop)
        return root.BuildUpdatedCache(request)

    def dialog_child_reader(self):
        uia = self._get_uia()
        request = uia.CreateCacheRequest()
        request.TreeScope = 3  # element and immediate children only, full live references
        request.TreeFilter = uia.RawViewCondition
        request.AddProperty(30011)
        request.AddProperty(30022)

        def children(parent):
            items = parent.BuildUpdatedCache(request).GetCachedChildren()
            if not items:
                return []
            result = []
            for index in range(items.Length):
                child = items.GetElement(index)
                result.append((child, (child.CachedAutomationId or "", child.CachedIsOffscreen)))
            return result
        return children

    def control_snapshot(self, live):
        """One fresh cross-process read for the four pre-dispatch checks."""
        request = self._get_uia().CreateCacheRequest()
        request.TreeScope = 1
        for prop in (30003, 30011, 30005, 30022):
            request.AddProperty(prop)
        return live.BuildUpdatedCache(request)

    def live_peer(self, node, walker):
        """Obtain a fresh RawView element, never dispatch on a BuildUpdatedCache result."""
        previous = walker.GetPreviousSiblingElement(node)
        if _is_live_element(previous):
            live = walker.GetNextSiblingElement(previous)
        else:
            live = walker.GetFirstChildElement(walker.GetParentElement(node))
        if not _is_live_element(live) or not self._get_uia().CompareElements(node, live):
            raise BossElectronError("resume_control_changed")
        return live

    @staticmethod
    def _scoped_account_matches(uia, root, condition):
        # In this filtered view a nested Document is a leaf for this search.
        # Its controls belong to another frame, even if they look like an
        # account selector. Still visit nested labels to detect conflicting IDs.
        document = uia.CreatePropertyCondition(30003, CT_DOCUMENT)
        view = uia.CreateTreeWalker(uia.CreateOrCondition(document, condition))
        pending = [root]
        matches = []
        visited = 0
        while pending:
            node = view.GetFirstChildElement(pending.pop())
            while _is_live_element(node):
                visited += 1
                if visited > 128:
                    raise BossElectronError("account_tree_unstable")
                if node.CurrentControlType != CT_DOCUMENT:
                    matches.append(node)
                    pending.append(node)
                node = view.GetNextSiblingElement(node)
        return matches

    def find_dialog_greeting_buttons(self, dialog):
        """Query the live modal in one provider call, without reading resume text."""
        uia = self._get_uia()
        condition = uia.CreatePropertyCondition(30003, CT_BUTTON)
        request = uia.CreateCacheRequest()
        request.TreeFilter = uia.RawViewCondition
        request.AddProperty(30005)  # Name
        request.AddProperty(30022)  # IsOffscreen
        result = dialog.FindAllBuildCache(SCOPE_DESCENDANTS, condition, request)
        buttons = []
        for index in range(result.Length):
            node = result.GetElement(index)
            if not node.CachedIsOffscreen and node.CachedName.strip() in GREETING_BUTTON_NAMES:
                buttons.append(node)
        return buttons

    def find_account_controls(self, root: Any, walker: Any) -> list[Any] | None:
        """Filter in the provider and check ownership at the first Document ancestor."""
        try:
            uia = self._get_uia()
            condition = uia.CreatePropertyConditionEx(30012, "ui-dropmenu-label", 2)  # MatchSubstring
            try:
                if root.CurrentControlType != CT_DOCUMENT:
                    raise BossElectronError("account_root_not_document")
                candidates = self._scoped_account_matches(uia, root, condition)
            except Exception:
                # Unsupported walker / document transition: discard partial hits.
                request = uia.CreateCacheRequest()
                request.TreeFilter = uia.RawViewCondition
                matches = root.FindAllBuildCache(SCOPE_DESCENDANTS, condition, request)
                candidates = [matches.GetElement(i) for i in range(matches.Length)]
            owned = []
            for node in candidates:
                if _element_control_type(node) == CT_DOCUMENT:
                    continue
                parent = walker.GetParentElement(node)
                while _is_live_element(parent) and _element_control_type(parent) != CT_DOCUMENT:
                    parent = walker.GetParentElement(parent)
                if _is_live_element(parent) and uia.CompareElements(parent, root):
                    owned.append(node)
            return owned
        except Exception:
            return None

    def list_display_monitors(self) -> list[dict[str, Any]]:
        return list_display_monitors()

    def sync_chromium_window_frame(self, hwnd: int) -> dict[str, Any]:
        """Realign Electron/Chromium child D3D & RenderWidget surfaces to client (0,0) and force clean redraw.

        Fixes the 8-15px DIP (20-36px physical @ 175% DPI) right/bottom pure black border caused when
        frameless Electron ``WM_NCCALCSIZE`` transitions shift ``WS_CHILD`` origins negative while
        Chromium ``gpu::ChildWindowWin::Resize`` passes ``SWP_NOMOVE`` on ``Intermediate D3D Window``.
        """
        if os.name != "nt" or not int(hwnd or 0):
            return {"ok": False, "reason": "non_windows_or_invalid_hwnd"}
        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        target = int(hwnd)
        if not all(
            hasattr(user32, fn_name)
            for fn_name in ("GetClientRect", "ClientToScreen", "EnumChildWindows", "SetWindowPos")
        ):
            return {"ok": False, "reason": "win32_apis_unavailable"}
        if (hasattr(user32, "IsWindow") and not user32.IsWindow(target)) or (
            hasattr(user32, "IsIconic") and user32.IsIconic(target)
        ):
            return {"ok": False, "reason": "window_missing_or_iconic"}

        swp_nomove = 0x0002
        swp_nosize = 0x0001
        swp_nozorder = 0x0004
        swp_noactivate = 0x0010
        swp_framechanged = 0x0020
        swp_noownerzorder = 0x0200

        user32.SetWindowPos(
            target,
            None,
            0,
            0,
            0,
            0,
            swp_nomove | swp_nosize | swp_nozorder | swp_noactivate | swp_framechanged,
        )

        client_rc = RECT()
        origin_pt = POINT(0, 0)
        if not user32.GetClientRect(target, ctypes.byref(client_rc)) or not user32.ClientToScreen(
            target, ctypes.byref(origin_pt)
        ):
            return {"ok": False, "reason": "client_rect_unavailable"}
        client_w = max(1, int(client_rc.right - client_rc.left))
        client_h = max(1, int(client_rc.bottom - client_rc.top))

        realigned: list[dict[str, Any]] = []
        d3d_size_lagged = False
        user32.GetParent.argtypes = (wintypes.HWND,)
        user32.GetParent.restype = wintypes.HWND
        enum_cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _inspect_child(child_hwnd: int, _lparam: int) -> bool:
            nonlocal d3d_size_lagged
            ch = int(child_hwnd or 0)
            if not ch or int(user32.GetParent(ch) or 0) != target:
                return True
            cls_buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(ch, cls_buf, 128)
            cls_name = cls_buf.value
            rc = RECT()
            if not user32.GetWindowRect(ch, ctypes.byref(rc)):
                return True
            rel_x = int(rc.left) - int(origin_pt.x)
            rel_y = int(rc.top) - int(origin_pt.y)
            cw = max(0, int(rc.right - rc.left))
            ch_h = max(0, int(rc.bottom - rc.top))

            if cls_name in ("Intermediate D3D Window", "Chrome_RenderWidgetHostHWND") and user32.IsWindowVisible(ch):
                is_rwh = cls_name == "Chrome_RenderWidgetHostHWND"
                if is_rwh and (cw < client_w - 64 or ch_h < client_h - 64):
                    return True
                if cls_name == "Intermediate D3D Window" and (abs(cw - client_w) > 2 or abs(ch_h - client_h) > 2):
                    d3d_size_lagged = True
                if rel_x != 0 or rel_y != 0 or cw < client_w or ch_h < client_h:
                    new_w = max(cw, client_w) if is_rwh else client_w
                    new_h = max(ch_h, client_h) if is_rwh else client_h
                    user32.SetWindowPos(
                        ch,
                        None,
                        0,
                        0,
                        int(new_w),
                        int(new_h),
                        swp_nozorder | swp_noactivate | swp_noownerzorder | swp_framechanged,
                    )
                    realigned.append(
                        {"hwnd": ch, "class": cls_name, "from": [rel_x, rel_y, cw, ch_h], "to": [0, 0, new_w, new_h]}
                    )
            elif cls_name == "OimeTsfNotifyWindow" and (rel_x < 0 or rel_y < 0):
                user32.SetWindowPos(
                    ch,
                    None,
                    0,
                    0,
                    0,
                    0,
                    swp_nosize | swp_nozorder | swp_noactivate | swp_noownerzorder,
                )
            return True

        cb = enum_cb_type(_inspect_child)
        user32.EnumChildWindows(target, cb, 0)

        nudged = False
        if d3d_size_lagged and not user32.IsZoomed(target):
            outer_rc = RECT()
            if user32.GetWindowRect(target, ctypes.byref(outer_rc)):
                ow = max(MIN_MAIN_WINDOW_WIDTH, int(outer_rc.right - outer_rc.left))
                oh = max(MIN_MAIN_WINDOW_HEIGHT, int(outer_rc.bottom - outer_rc.top))
                nudge_flags = swp_nomove | swp_nozorder | swp_noactivate | swp_framechanged
                user32.SetWindowPos(target, None, 0, 0, ow + 1, oh, nudge_flags)
                user32.SetWindowPos(target, None, 0, 0, ow, oh, nudge_flags)
                nudged = True
                user32.EnumChildWindows(target, cb, 0)

        rdw_flags = 0x0001 | 0x0004 | 0x0400 | 0x0080 | 0x0100  # INVALIDATE|ERASE|FRAME|ALLCHILDREN|UPDATENOW
        if hasattr(user32, "RedrawWindow"):
            user32.RedrawWindow(target, None, None, rdw_flags)

        return {
            "ok": True,
            "client_size": [client_w, client_h],
            "realigned_children": realigned,
            "nudged_swapchain": nudged,
        }

    def move_window_to_monitor(
        self,
        hwnd: int,
        target_monitor: dict[str, Any],
        *,
        activate_on_primary: bool = False,
    ) -> dict[str, Any]:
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

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [
                ("length", wintypes.UINT),
                ("flags", wintypes.UINT),
                ("showCmd", wintypes.UINT),
                ("ptMinPosition", POINT),
                ("ptMaxPosition", POINT),
                ("rcNormalPosition", RECT),
            ]

        sw_show_normal = 1
        sw_maximize = 3
        swp_no_zorder = 0x0004
        swp_no_activate = 0x0010
        swp_frame_changed = 0x0020
        swp_flags = swp_no_zorder | swp_no_activate | swp_frame_changed | SWP_SHOWWINDOW

        work_rect = target_monitor.get("work_rect") or target_monitor.get("rect")
        if not work_rect or len(work_rect) != 4:
            raise BossElectronError("invalid_target_monitor_rect")
        w_left, w_top, w_right, w_bottom = (int(work_rect[0]), int(work_rect[1]), int(work_rect[2]), int(work_rect[3]))
        work_w = max(MIN_MAIN_WINDOW_WIDTH, w_right - w_left)
        work_h = max(MIN_MAIN_WINDOW_HEIGHT, w_bottom - w_top)
        target_is_primary = bool(target_monitor.get("is_primary"))
        target_device = str(target_monitor.get("device") or "")

        def _query_monitor_state() -> tuple[bool, str]:
            hmon = user32.MonitorFromWindow(int(hwnd), MONITOR_DEFAULTTONEAREST)
            cur_pri = target_is_primary
            cur_dev = target_device
            if hmon:
                mi_q = MONITORINFOEXW()
                mi_q.cbSize = ctypes.sizeof(MONITORINFOEXW)
                if user32.GetMonitorInfoW(wintypes.HANDLE(hmon), ctypes.byref(mi_q)):
                    cur_pri = bool(mi_q.dwFlags & MONITORINFOF_PRIMARY)
                    cur_dev = str(mi_q.szDevice or cur_dev)
            return cur_pri, cur_dev

        def _wait_unzoomed(timeout_s: float = 0.5) -> None:
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                if not user32.IsZoomed(int(hwnd)) and not user32.IsIconic(int(hwnd)):
                    return
                time.sleep(0.025)

        # Physical display: leave display modes, scaling and Chromium child surfaces alone.
        # Move via a maximized placement instead of restoring to a smaller window first.
        if not target_is_primary and target_device:
            import virtual_display
            if not virtual_display.is_virtual_device(target_device):
                was_zoomed = bool(user32.IsZoomed(int(hwnd)))
                wp = WINDOWPLACEMENT()
                wp.length = ctypes.sizeof(WINDOWPLACEMENT)
                wp.showCmd = sw_maximize
                wp.rcNormalPosition = RECT(w_left, w_top, w_right, w_bottom)
                user32.SetWindowPlacement(int(hwnd), ctypes.byref(wp))
                user32.ShowWindow(int(hwnd), sw_maximize)
                for attempt in range(12):
                    time.sleep(0.05)
                    on_primary, actual_device = _query_monitor_state()
                    if actual_device == target_device and not on_primary and user32.IsZoomed(int(hwnd)):
                        return {"ok": True, "state": "moved", "hwnd": int(hwnd), "was_zoomed": was_zoomed,
                                "display_target": "secondary", "display": "副屏", "on_secondary_display": True,
                                "device": actual_device, "target_device": target_device, "frame_sync": {},
                                "rect": [w_left, w_top, w_right, w_bottom]}
                    if attempt == 4:
                        user32.SetWindowPos(int(hwnd), None, w_left, w_top, w_right - w_left,
                                            w_bottom - w_top, swp_flags)
                        user32.ShowWindow(int(hwnd), sw_maximize)
                return {"ok": False, "code": "monitor_move_unconfirmed", "device": actual_device,
                        "target_device": target_device, "message": "未能确认 BOSS 已在真实副屏最大化"}

        if user32.IsIconic(int(hwnd)):
            user32.ShowWindow(int(hwnd), SW_RESTORE)
            _wait_unzoomed(0.4)
        was_zoomed = bool(user32.IsZoomed(int(hwnd)))
        if was_zoomed:
            # Cross-process ShowWindow(SW_RESTORE) on Electron windows is asynchronous;
            # wait briefly until WS_MAXIMIZE clears so SetWindowPos actually crosses monitors
            # instead of snapping back to primary's rcNormalPosition.
            user32.ShowWindow(int(hwnd), SW_RESTORE)
            _wait_unzoomed(0.5)

        cur_rect = RECT()
        if was_zoomed or not user32.GetWindowRect(int(hwnd), ctypes.byref(cur_rect)):
            # Anchor directly at (w_left, w_top) without positive margin offsets so frameless Electron
            # WM_NCCALCSIZE normal->maximized transitions never shift WS_CHILD origins negative.
            new_x = w_left
            new_y = w_top
            target_w = work_w
            target_h = work_h
        else:
            cur_w = max(MIN_MAIN_WINDOW_WIDTH, int(cur_rect.right - cur_rect.left))
            cur_h = max(MIN_MAIN_WINDOW_HEIGHT, int(cur_rect.bottom - cur_rect.top))
            target_w = min(cur_w, work_w)
            target_h = min(cur_h, work_h)
            new_x = w_left + max(0, (work_w - target_w) // 2)
            new_y = w_top + max(0, (work_h - target_h) // 2)

        def _apply_placement_fallback() -> None:
            if not hasattr(user32, "SetWindowPlacement"):
                return
            wp = WINDOWPLACEMENT()
            wp.length = ctypes.sizeof(WINDOWPLACEMENT)
            wp.flags = 0
            wp.showCmd = sw_maximize if was_zoomed else sw_show_normal
            wp.rcNormalPosition = RECT(int(new_x), int(new_y), int(new_x + target_w), int(new_y + target_h))
            with contextlib.suppress(Exception):
                user32.SetWindowPlacement(int(hwnd), ctypes.byref(wp))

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

        on_primary, actual_device = _query_monitor_state()
        if on_primary != target_is_primary:
            # Retry via SetWindowPlacement (atomically updates rcNormalPosition + showCmd on target monitor)
            _apply_placement_fallback()
            if not was_zoomed:
                user32.SetWindowPos(
                    int(hwnd),
                    None,
                    int(new_x),
                    int(new_y),
                    int(target_w),
                    int(target_h),
                    swp_flags,
                )
            time.sleep(0.06)
            on_primary, actual_device = _query_monitor_state()

        if was_zoomed:
            time.sleep(0.04)
        frame_sync = self.sync_chromium_window_frame(int(hwnd))

        fg_ok = False
        if on_primary == target_is_primary and target_is_primary and activate_on_primary:
            import focus_guard

            fg_ok = bool(focus_guard.restore_foreground(int(hwnd), timeout_seconds=0.35))

        final_rect_struct = RECT()
        final_rect: list[int] | None = None
        if user32.GetWindowRect(int(hwnd), ctypes.byref(final_rect_struct)):
            final_rect = [
                int(final_rect_struct.left),
                int(final_rect_struct.top),
                int(final_rect_struct.right),
                int(final_rect_struct.bottom),
            ]

        landed_ok = (on_primary == target_is_primary)
        display_target = "primary" if on_primary else "secondary"
        out: dict[str, Any] = {
            "ok": landed_ok,
            "state": "moved" if landed_ok else "move_unconfirmed",
            "hwnd": int(hwnd),
            "was_zoomed": was_zoomed,
            "display_target": display_target,
            "display": "主屏" if on_primary else "副屏",
            "on_secondary_display": not on_primary,
            "device": actual_device,
            "target_device": target_device,
            "frame_sync": frame_sync,
        }
        if target_is_primary and activate_on_primary:
            out["brought_to_foreground"] = fg_ok
        if not landed_ok:
            out["code"] = "monitor_move_unconfirmed"
            out["message"] = (
                "未能将 BOSS 窗口移至副屏，请确认系统显示模式为「扩展」后重试"
                if not target_is_primary
                else "未能将 BOSS 窗口拉回主屏，请手动切换或重试"
            )
        if final_rect is not None:
            out["rect"] = final_rect
        return out

    def get_window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        """Query live virtual-desktop window bounds (supporting negative/offset secondary monitors)."""
        if os.name != "nt" or not int(hwnd or 0):
            return None
        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        wr = RECT()
        if not user32.GetWindowRect(int(hwnd), ctypes.byref(wr)):
            return None
        return (int(wr.left), int(wr.top), int(wr.right), int(wr.bottom))

    def send_escape_key_message(self, hwnd: int) -> bool:
        """Dismiss via one active render child after the desktop input check."""
        if os.name != "nt" or not int(hwnd or 0):
            return False
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        WM_KEYDOWN = 0x0100
        WM_KEYUP = 0x0101
        VK_ESCAPE = 0x1B
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        targets = [child for child in self.list_render_child_hwnds(hwnd) if user32.GetAncestor(child, 2) == hwnd]
        if len(targets) != 1 or not self._foreground_input_ready(hwnd, user32):
            return False
        user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        queued = user32.PostMessageW(targets[0], WM_KEYDOWN, VK_ESCAPE, 0x00010001)
        if queued:
            user32.PostMessageW(targets[0], WM_KEYUP, VK_ESCAPE, 0xC0010001)
        return bool(queued)

    def send_escape_key_to_renderer(
        self, hwnd: int, *, all_renderers: bool = False, ignore_composition: bool = False,
    ) -> bool:
        """Post VK_ESCAPE to BOSS's render child / top-level Aura window without stealing focus (guarded against IME)."""
        if os.name != "nt" or not int(hwnd or 0):
            return False
        import focus_guard

        if not ignore_composition and focus_guard.composition_visible():
            _close_step("esc:ime")
            return False
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        user32.IsWindowEnabled.argtypes = (wintypes.HWND,)
        user32.IsIconic.argtypes = (wintypes.HWND,)
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetForegroundWindow.argtypes = ()
        user32.GetForegroundWindow.restype = wintypes.HWND
        if (
            not user32.IsWindowVisible(hwnd)
            or not user32.IsWindowEnabled(hwnd)
            or user32.IsIconic(hwnd)
        ):
            return False
        all_found_renderers = self.list_render_child_hwnds(hwnd)
        direct_renderers = [child for child in all_found_renderers if user32.GetAncestor(child, 2) == hwnd]
        is_foreground = int(user32.GetForegroundWindow() or 0) == int(hwnd)

        # Build ordered background VK_ESCAPE targets:
        # - Primary active renderer child (and all direct renderers when all_renderers=True for OOP iframes)
        # - Top-level Chrome_WidgetWin hwnd when BOSS is unfocused/secondary, all_renderers=True, or renderers parked
        dispatch_targets: list[int] = []
        if direct_renderers:
            primary_render = int(self._select_render_target_hwnd(user32, int(hwnd)))
            dispatch_targets.append(primary_render)
            if all_renderers:
                for child in direct_renderers:
                    ch_i = int(child)
                    if ch_i not in dispatch_targets:
                        dispatch_targets.append(ch_i)
        if all_renderers or not direct_renderers or not is_foreground:
            if int(hwnd) not in dispatch_targets:
                dispatch_targets.append(int(hwnd))
        if not dispatch_targets:
            return False

        user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        any_queued = False
        with focus_guard.self_input_scope():
            for target_h in dispatch_targets:
                queued = bool(user32.PostMessageW(target_h, 0x0100, 0x1B, 0x00010001))
                if queued:
                    user32.PostMessageW(target_h, 0x0101, 0x1B, 0xC0010001)
                    any_queued = True
        return any_queued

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

        was_zoomed = bool(user32.IsZoomed(int(hwnd)))
        cur_rect = RECT()
        has_cur_rect = bool(user32.GetWindowRect(int(hwnd), ctypes.byref(cur_rect)))
        is_offscreen_from_primary = False
        if primary_work is not None and has_cur_rect:
            pl, pt, pr, pb = primary_work
            cw = max(1, int(cur_rect.right - cur_rect.left))
            ch = max(1, int(cur_rect.bottom - cur_rect.top))
            inter_w = max(0, min(int(cur_rect.right), pr) - max(int(cur_rect.left), pl))
            inter_h = max(0, min(int(cur_rect.bottom), pb) - max(int(cur_rect.top), pt))
            is_offscreen_from_primary = inter_w < min(200, max(100, cw // 3)) or inter_h < min(150, max(80, ch // 3))

        moved = False
        if (was_on_secondary or is_offscreen_from_primary) and primary_work is not None:
            left, top, right, bottom = primary_work
            work_w = max(MIN_MAIN_WINDOW_WIDTH, right - left)
            work_h = max(MIN_MAIN_WINDOW_HEIGHT, bottom - top)
            if was_zoomed:
                user32.ShowWindow(int(hwnd), SW_RESTORE)
                deadline_u = time.monotonic() + 0.5
                while time.monotonic() < deadline_u and user32.IsZoomed(int(hwnd)):
                    time.sleep(0.025)
                target_w, target_h, new_x, new_y = work_w, work_h, left, top
            elif has_cur_rect:
                cur_w = max(MIN_MAIN_WINDOW_WIDTH, int(cur_rect.right - cur_rect.left))
                cur_h = max(MIN_MAIN_WINDOW_HEIGHT, int(cur_rect.bottom - cur_rect.top))
                target_w = min(cur_w, work_w)
                target_h = min(cur_h, work_h)
                new_x = left + max(0, (work_w - target_w) // 2)
                new_y = top + max(0, (work_h - target_h) // 2)
            else:
                target_w, target_h, new_x, new_y = work_w, work_h, left, top
            user32.SetWindowPos(
                int(hwnd),
                None,
                int(new_x),
                int(new_y),
                int(target_w),
                int(target_h),
                SWP_SHOWWINDOW | 0x0020,  # SWP_FRAMECHANGED
            )
            if was_zoomed:
                user32.ShowWindow(int(hwnd), 3)  # SW_MAXIMIZE
                time.sleep(0.04)
            moved = True

        frame_sync = self.sync_chromium_window_frame(int(hwnd))
        import focus_guard

        fg_ok = bool(focus_guard.restore_foreground(int(hwnd), timeout_seconds=0.35))
        if not fg_ok:
            user32.BringWindowToTop(int(hwnd))
            fg_ok = bool(user32.SetForegroundWindow(int(hwnd)))
        return {
            "ok": True,
            "hwnd": int(hwnd),
            "was_on_secondary_display": was_on_secondary,
            "was_offscreen": is_offscreen_from_primary,
            "moved_to_primary": moved,
            "display": "主屏",
            "device": primary_device,
            "brought_to_foreground": fg_ok,
            "frame_sync": frame_sync,
        }

    def launch_exe(self, exe_path: Path) -> None:
        exe = Path(exe_path)
        if not exe.is_file():
            raise FileNotFoundError(f"boss_exe_not_found:{exe}")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        smart = getattr(self, "smart_background_enabled", None)
        from boss_startup import RENDER_ARGS
        args = RENDER_ARGS if callable(smart) and smart() else ()
        subprocess.Popen([str(exe), *args], cwd=str(exe.parent), creationflags=flags)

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
        self._operation_lock = threading.Lock()
        self._operation_label_key = os.urandom(32)
        self._operation_tracking = False
        self._operation_surface = None
        self._operation_generation = 0
        self.on_operation_session_change = None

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
        if isinstance(self.backend, Win32BossBackend):
            from boss_install import discover
            return discover()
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

    @staticmethod
    def is_window_offscreen(win: WindowInfo, monitors: list[dict[str, Any]]) -> bool:
        """Return True if a visible non-iconic window sits outside all active monitors (e.g. closed VDD)."""
        if not monitors or not win.is_visible or win.is_iconic:
            return False
        r = win.dwm_rect or win.rect
        if not r or len(r) != 4:
            return False
        w_left, w_top, w_right, w_bottom = int(r[0]), int(r[1]), int(r[2]), int(r[3])
        if (w_right - w_left) <= 0 or (w_bottom - w_top) <= 0:
            return False
        min_w = min(120, max(40, (w_right - w_left) // 4))
        min_h = min(90, max(40, (w_bottom - w_top) // 4))
        for mon in monitors:
            mr = mon.get("work_rect") or mon.get("rect")
            if not mr or len(mr) != 4:
                continue
            inter_w = max(0, min(w_right, int(mr[2])) - max(w_left, int(mr[0])))
            inter_h = max(0, min(w_bottom, int(mr[3])) - max(w_top, int(mr[1])))
            if inter_w >= min_w and inter_h >= min_h:
                return False
        return True

    @staticmethod
    def _main_window_rank(win: WindowInfo, monitors: list[dict[str, Any]] | None = None) -> tuple[int, int, int, int, int]:
        title = (win.title or "").strip()
        has_boss_title = 1 if "BOSS直聘" in title else 0
        has_any_title = 1 if title else 0
        on_valid_mon = 0 if (monitors and BossElectronAdapter.is_window_offscreen(win, monitors)) else 1
        return (
            has_boss_title,
            has_any_title,
            on_valid_mon,
            1 if win.is_foreground else 0,
            int(win.width) * int(win.height),
        )

    def find_main_windows(self, processes: list[ProcessInfo] | None = None) -> list[WindowInfo]:
        procs = processes if processes is not None else self.backend.list_boss_processes()
        main_pids = {p.pid for p in procs if p.exe.lower() == BOSS_MAIN_EXE}
        if not main_pids:
            return []
        windows = self.backend.list_top_windows(main_pids)
        eligible = [w for w in windows if self.is_eligible_main_window(w)]
        monitors = self.list_display_monitors()
        # Prefer genuine BOSS main workbench windows over Chromium auxiliary/helper windows.
        eligible.sort(key=lambda w: self._main_window_rank(w, monitors), reverse=True)
        return eligible

    def find_recoverable_boss_windows(self, processes: list[ProcessInfo] | None = None) -> list[WindowInfo]:
        """Enumerate live BOSS top-level windows including iconic/minimized ones for recall."""
        procs = processes if processes is not None else self.backend.list_boss_processes()
        main_pids = {p.pid for p in procs if p.exe.lower() == BOSS_MAIN_EXE}
        if not main_pids:
            return []
        windows = self.backend.list_top_windows(main_pids)
        candidates: list[WindowInfo] = []
        for w in windows:
            if w.exe.lower() != BOSS_MAIN_EXE or w.class_name not in ALLOWED_WINDOW_CLASSES:
                continue
            if self.is_eligible_main_window(w):
                candidates.append(w)
            elif w.is_visible and w.is_iconic:
                candidates.append(w)
            elif not w.is_visible and "BOSS直聘" in (w.title or "") and int(w.width) >= MIN_MAIN_WINDOW_WIDTH and int(w.height) >= MIN_MAIN_WINDOW_HEIGHT:
                candidates.append(w)
        monitors = self.list_display_monitors()
        candidates.sort(
            key=lambda w: (
                1 if (w.is_visible and not w.is_iconic) else 0,
                *self._main_window_rank(w, monitors),
            ),
            reverse=True,
        )
        return candidates

    def detect_boss_app_error_window(self) -> dict[str, Any] | None:
        """Read only BOSS-owned visible popups and return a fixed error signature."""
        list_processes = getattr(self.backend, "list_boss_processes", None)
        if not callable(list_processes):
            return None
        try:
            pids = {p.pid for p in list_processes() if p.exe.lower() in BOSS_PROCESS_NAMES}
            windows = self.backend.list_top_windows(pids)
        except Exception:
            return None
        bound_hwnd = self.bound_window.hwnd if self.bound_window is not None else None
        read_texts = getattr(self.backend, "read_window_texts", None)
        for window in windows:
            if window.hwnd == bound_hwnd or not window.is_visible or window.width <= 0 or window.height <= 0:
                continue
            title = str(window.title or "").strip()
            snapshot = {"class_name": window.class_name, "title": title}
            signature = classify_boss_error_window(snapshot)
            if signature is not None:
                return signature
            if callable(read_texts) and (
                window.class_name == BOSS_ERROR_DIALOG_CLASS or BOSS_APP_ERROR_TITLE_RE.fullmatch(title)
            ):
                with contextlib.suppress(Exception):
                    snapshot["texts"] = read_texts(window.hwnd)
                    signature = classify_boss_error_window(snapshot)
                    if signature is not None:
                        return signature
        return None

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
    def _visible_document_state(docs: list[DocumentInfo]) -> str:
        urls = [d.url or "" for d in docs if not d.is_offscreen]
        if any(LOGIN_ROUTE_RE.search(url) or WEB_LOGIN_ROUTE_RE.search(url) for url in urls):
            return "login_page"
        if any(
            WORKBENCH_SHELL_RE.search(url)
            or BOSS_CLIENT_HOST_URL_RE.match(url)
            or BOSS_RECOMMEND_URL_RE.match(url)
            or BOSS_CHAT_URL_RE.match(url)
            or BOSS_JOB_LIST_URL_RE.match(url)
            or BOSS_DATA_RECRUIT_URL_RE.match(url)
            for url in urls
        ):
            return "workbench_ready"
        return "unknown"

    @staticmethod
    def classify_documents(docs: list[DocumentInfo]) -> str:
        # Workbench actions still treat an unrecognized route as signed out.
        state = BossElectronAdapter._visible_document_state(docs)
        return "login_page" if state == "unknown" else state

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
            self.invalidate_operation_session()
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
        restore = getattr(self, "restore_minimized_for_hosting", None)
        previous = self.bound_window
        if not eligible and previous and callable(restore):
            minimized = [w for w in self.find_recoverable_boss_windows(procs)
                         if w.is_visible and w.is_iconic and w.hwnd == previous.hwnd and w.pid == previous.pid]
            if len(minimized) == 1 and restore(minimized[0]):
                self.invalidate_operation_session()
                eligible = self.find_main_windows(procs)
        if not eligible:
            self.invalidate_operation_session()
            recoverable = self.find_recoverable_boss_windows(procs)
            if any(w.is_iconic for w in recoverable):
                window_unavailable_reason = "minimized"
            elif any(not w.is_visible for w in recoverable):
                window_unavailable_reason = "hidden"
            else:
                window_unavailable_reason = "main_window_missing"
            self.bound_window = None
            self.bound_state = "tray_hidden"
            self.bound_documents = []
            self.bound_layers = DocumentLayers()
            return {
                "state": "tray_hidden",
                "window_unavailable_reason": window_unavailable_reason,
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
        # Auto-recover BOSS window if stranded off-screen (e.g. left on a disconnected virtual display)
        monitors = self.list_display_monitors()
        if self.is_window_offscreen(chosen_win, monitors):
            backend = getattr(self, "backend", None)
            recall_fn = getattr(backend, "recall_window_to_primary", None)
            move_fn = getattr(backend, "move_window_to_monitor", None)
            primary_mon = next((m for m in monitors if bool(m.get("is_primary"))), monitors[0] if monitors else None)
            recovered = False
            try:
                if callable(recall_fn):
                    rec = dict(recall_fn(chosen_win.hwnd))
                    recovered = bool(rec.get("ok"))
                elif callable(move_fn) and primary_mon is not None:
                    rec = dict(move_fn(chosen_win.hwnd, primary_mon))
                    recovered = bool(rec.get("ok"))
            except Exception:
                recovered = False
            if recovered:
                refreshed = self.find_main_windows(procs)
                match = next((w for w in refreshed if w.hwnd == chosen_win.hwnd), None)
                if match is not None:
                    chosen_win = match
                elif primary_mon is not None:
                    wr = primary_mon.get("work_rect") or primary_mon.get("rect")
                    chosen_win.is_on_primary_monitor = True
                    if isinstance(wr, (list, tuple)) and len(wr) == 4:
                        chosen_win.monitor_work = (int(wr[0]), int(wr[1]), int(wr[2]), int(wr[3]))
                        chosen_win.rect = chosen_win.monitor_work

        layers = classify_document_layers(chosen_docs)
        if self._operation_tracking:
            self._observe_operation_surface(chosen_win if len(eligible) == 1 else None, chosen_docs)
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
        """Wake BOSS Electron via single-instance launch and poll 200ms up to 5000ms.

        If a ``boss-zhipin.exe`` main process already exists, restore/wake its
        window instead of launching again. The real incident (beta.12) had a
        second main process start at 01:10 while nine BOSS processes were alive,
        which re-triggered the ElectronStore write failure and its error dialog.
        """
        started = self._monotonic()
        initial = self.detect_state(ax_timeout_s=0.2)
        if initial["state"] in ("login_page", "workbench_ready"):
            return dict(initial, woke=False, elapsed_ms=0.0, launched=False, reused_existing=True)

        procs = self.backend.list_boss_processes()
        main_procs = [p for p in procs if p.exe.lower() == BOSS_MAIN_EXE]
        reused_existing = bool(main_procs)
        woke_existing = False
        if reused_existing:
            recoverable = self.find_recoverable_boss_windows(procs)
            if recoverable:
                with contextlib.suppress(Exception):
                    woke_existing = self.backend.wake_window(recoverable[0].hwnd)
        else:
            exe = self.resolve_exe_path(procs)
            if exe is None:
                raise BossElectronError("boss_exe_path_not_found")
            self.backend.launch_exe(exe)

        deadline = started + max(0.0, timeout_s)
        while True:
            eligible = self.find_main_windows()
            ready_titled = [w for w in eligible if (w.title or "").strip()]
            remaining = deadline - self._monotonic()
            chosen_list = ready_titled or (eligible if remaining <= 0 else [])
            if chosen_list:
                chosen = chosen_list[0]
                maximized = False
                if (not reused_existing or woke_existing) and not bool(chosen.is_zoomed):
                    max_fn = getattr(self.backend, "maximize_window", None)
                    if callable(max_fn):
                        with contextlib.suppress(Exception):
                            maximized = bool(max_fn(chosen.hwnd))
                detected = self.detect_state()
                return dict(
                    detected,
                    woke=True,
                    elapsed_ms=round((self._monotonic() - started) * 1000.0, 1),
                    launched=not reused_existing,
                    reused_existing=reused_existing,
                    maximized=maximized,
                    existing_main_process_count=len(main_procs),
                    woke_existing_window=woke_existing,
                )
            if remaining <= 0:
                return {
                    "state": "tray_hidden" if self.backend.list_boss_processes() else "not_running",
                    "woke": False,
                    "timed_out": True,
                    "elapsed_ms": round((self._monotonic() - started) * 1000.0, 1),
                    "window": None,
                    "documents": [],
                    "launched": not reused_existing,
                    "reused_existing": reused_existing,
                    "existing_main_process_count": len(main_procs),
                    "woke_existing_window": woke_existing,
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

    def _resolve_crop_dpi_context(
        self,
        target_hwnd: int,
        win_rect: tuple[int, int, int, int],
    ) -> dict[str, Any]:
        """Resolve real window/monitor DPI and primary monitor DPI without blind ratio guessing."""
        window_dpi = 0
        monitor_dpi = 0
        primary_dpi = 0
        monitor_rect: tuple[int, int, int, int] | None = None

        # 1) Explicit backend hooks (deterministic for offline multi-DPI unit tests & custom backends)
        get_win_dpi_fn = getattr(self.backend, "get_window_dpi", None)
        if callable(get_win_dpi_fn):
            with contextlib.suppress(Exception):
                window_dpi = max(0, int(get_win_dpi_fn(target_hwnd) or 0))

        get_mon_dpi_fn = getattr(self.backend, "get_monitor_dpi_for_window", None)
        if callable(get_mon_dpi_fn):
            with contextlib.suppress(Exception):
                monitor_dpi = max(0, int(get_mon_dpi_fn(target_hwnd) or 0))

        get_pri_dpi_fn = getattr(self.backend, "get_primary_dpi", None)
        if callable(get_pri_dpi_fn):
            with contextlib.suppress(Exception):
                primary_dpi = max(0, int(get_pri_dpi_fn() or 0))

        # 2) Monitor topology lookup (match window center to monitor rect)
        cx = (int(win_rect[0]) + int(win_rect[2])) // 2
        cy = (int(win_rect[1]) + int(win_rect[3])) // 2
        monitors: list[dict[str, Any]] = []
        with contextlib.suppress(Exception):
            monitors = list(self.list_display_monitors() or [])
        for mon in monitors:
            if not isinstance(mon, dict):
                continue
            m_dpi = int(mon.get("dpi") or 0)
            if bool(mon.get("is_primary")) and primary_dpi <= 0 and m_dpi > 0:
                primary_dpi = m_dpi
            r = mon.get("rect")
            if isinstance(r, (list, tuple)) and len(r) == 4:
                ml, mt, mr, mb = int(r[0]), int(r[1]), int(r[2]), int(r[3])
                if ml <= cx < mr and mt <= cy < mb:
                    monitor_rect = (ml, mt, mr, mb)
                    if monitor_dpi <= 0 and m_dpi > 0:
                        monitor_dpi = m_dpi

        # 3) Bound WindowInfo fallback
        bw = getattr(self, "bound_window", None)
        if window_dpi <= 0 and bw is not None and int(getattr(bw, "hwnd", 0) or 0) == target_hwnd:
            bw_dpi = int(getattr(bw, "dpi", 0) or 0)
            if bw_dpi > 0:
                window_dpi = bw_dpi

        # 4) Live Win32 API query ONLY when using default live Win32 backend (never pollute synthetic test mocks!)
        is_live_win32 = os.name == "nt" and type(self.backend).__name__ == "Win32UiaBackend"
        if is_live_win32:
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                if window_dpi <= 0 and hasattr(user32, "GetDpiForWindow"):
                    user32.GetDpiForWindow.argtypes = [wintypes.HWND]
                    user32.GetDpiForWindow.restype = ctypes.c_uint
                    wd = int(user32.GetDpiForWindow(wintypes.HWND(target_hwnd)) or 0)
                    if wd > 0:
                        window_dpi = wd
                if (monitor_dpi <= 0 or primary_dpi <= 0):
                    shcore = ctypes.WinDLL("shcore", use_last_error=True)
                    if monitor_dpi <= 0:
                        hmon = user32.MonitorFromWindow(wintypes.HWND(target_hwnd), 2)
                        if hmon:
                            dx, dy = ctypes.c_uint(0), ctypes.c_uint(0)
                            if shcore.GetDpiForMonitor(wintypes.HANDLE(hmon), 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                                if int(dx.value) > 0:
                                    monitor_dpi = int(dx.value)
                    if primary_dpi <= 0:
                        pt = wintypes.POINT(0, 0)
                        hmon_p = user32.MonitorFromPoint(pt, 1)
                        if hmon_p:
                            pdx, pdy = ctypes.c_uint(0), ctypes.c_uint(0)
                            if shcore.GetDpiForMonitor(wintypes.HANDLE(hmon_p), 0, ctypes.byref(pdx), ctypes.byref(pdy)) == 0:
                                if int(pdx.value) > 0:
                                    primary_dpi = int(pdx.value)
                if primary_dpi <= 0 and hasattr(user32, "GetDpiForSystem"):
                    user32.GetDpiForSystem.argtypes = []
                    user32.GetDpiForSystem.restype = ctypes.c_uint
                    sd = int(user32.GetDpiForSystem() or 0)
                    if sd > 0:
                        primary_dpi = sd
            except Exception:
                pass

        return {
            "window_dpi": window_dpi,
            "monitor_dpi": monitor_dpi,
            "primary_dpi": primary_dpi,
            "monitor_rect": monitor_rect,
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

        win_rect: tuple[int, int, int, int] | None = None
        get_rect_fn = getattr(self.backend, "get_window_rect", None)
        if callable(get_rect_fn):
            try:
                live_r = get_rect_fn(target_hwnd)
                if (
                    isinstance(live_r, (tuple, list))
                    and len(live_r) == 4
                    and (int(live_r[2]) - int(live_r[0])) > 0
                    and (int(live_r[3]) - int(live_r[1])) > 0
                ):
                    win_rect = (int(live_r[0]), int(live_r[1]), int(live_r[2]), int(live_r[3]))
                    if getattr(self, "bound_window", None) is not None and int(self.bound_window.hwnd) == target_hwnd:
                        self.bound_window.rect = win_rect
                        self.bound_window.width = win_rect[2] - win_rect[0]
                        self.bound_window.height = win_rect[3] - win_rect[1]
            except Exception:
                win_rect = None
        if win_rect is None:
            win_rect = self.bound_window.rect if getattr(self, "bound_window", None) else (0, 0, width, height)

        wx, wy = int(win_rect[0]), int(win_rect[1])
        win_w = max(1, int(win_rect[2]) - wx)
        win_h = max(1, int(win_rect[3]) - wy)
        bx = int(bounds.get("x", bounds.get("left", 0)))
        by = int(bounds.get("y", bounds.get("top", 0)))
        rel_x = bx - wx
        rel_y = by - wy
        req_w = int(bounds.get("width", 0))
        req_h = int(bounds.get("height", 0))

        # Deterministic mixed-DPI cross-monitor crop conversion (NEVER blind-guess 1.25/1.5/1.75 ratios!):
        # 1) If PrintWindow bitmap dimensions differ from live GetWindowRect dimensions while bounds fit win_rect,
        #    scale proportionally by the exact bitmap-to-window ratio.
        win_tol_x = max(8, int(win_w * 0.04))
        win_tol_y = max(8, int(win_h * 0.04))
        fits_win_rect = (
            -win_tol_x <= rel_x < win_w
            and -win_tol_y <= rel_y < win_h
            and (rel_x + req_w) <= (win_w + win_tol_x)
            and (rel_y + req_h) <= (win_h + win_tol_y)
        )
        if width > 0 and height > 0 and (abs(width - win_w) > 4 or abs(height - win_h) > 4) and fits_win_rect:
            sx = width / float(win_w)
            sy = height / float(win_h)
            rel_x = int(round(rel_x * sx))
            rel_y = int(round(rel_y * sy))
            req_w = max(1, int(round(req_w * sx)))
            req_h = max(1, int(round(req_h * sy)))
        else:
            bmp_tol_x = max(8, int(width * 0.04)) if width > 0 else 8
            bmp_tol_y = max(8, int(height * 0.04)) if height > 0 else 8
            overflows_bitmap = width > 0 and height > 0 and (
                rel_x < -bmp_tol_x
                or rel_y < -bmp_tol_y
                or rel_x >= width
                or rel_y >= height
                or (rel_x + req_w) > (width + bmp_tol_x)
                or (rel_y + req_h) > (height + bmp_tol_y)
            )
            if overflows_bitmap:
                dpi_ctx = self._resolve_crop_dpi_context(target_hwnd, (wx, wy, wx + win_w, wy + win_h))
                target_dpi = int(dpi_ctx.get("monitor_dpi") or dpi_ctx.get("window_dpi") or 0)
                primary_dpi = int(dpi_ctx.get("primary_dpi") or 0)
                if target_dpi <= 0 or primary_dpi <= 0 or abs(primary_dpi - target_dpi) < 6:
                    return {
                        "ok": False,
                        "fallback_decision": "review",
                        "reason": "ambiguous_dpi_crop_bounds",
                        "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
                        "flags": int(flags),
                        "relative_crop": {"x": rel_x, "y": rel_y, "width": req_w, "height": req_h},
                        "dpi_context": dpi_ctx,
                        "stats": {},
                        "bgra": None,
                    }
                dpi_ratio = primary_dpi / float(target_dpi)
                mon_rect = dpi_ctx.get("monitor_rect")
                if (
                    isinstance(mon_rect, tuple)
                    and len(mon_rect) == 4
                    and bx >= mon_rect[0]
                    and by >= mon_rect[1]
                ):
                    phys_bx = mon_rect[0] + (bx - mon_rect[0]) / dpi_ratio
                    phys_by = mon_rect[1] + (by - mon_rect[1]) / dpi_ratio
                    rel_x = int(round(phys_bx - wx))
                    rel_y = int(round(phys_by - wy))
                else:
                    rel_x = int(round(rel_x / dpi_ratio))
                    rel_y = int(round(rel_y / dpi_ratio))
                req_w = max(1, int(round(req_w / dpi_ratio)))
                req_h = max(1, int(round(req_h * dpi_ratio if False else req_h / dpi_ratio)))

        # Final strict physical bounds verification: reject rather than feeding a mis-clamped sliver to OCR!
        final_tol_x = max(8, int(width * 0.04)) if width > 0 else 8
        final_tol_y = max(8, int(height * 0.04)) if height > 0 else 8
        if (
            width <= 0
            or height <= 0
            or rel_x < -final_tol_x
            or rel_y < -final_tol_y
            or rel_x >= width
            or rel_y >= height
            or (rel_x + req_w) > (width + final_tol_x)
            or (rel_y + req_h) > (height + final_tol_y)
        ):
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": "crop_outside_window_bounds",
                "backend": "PrintWindow(PW_RENDERFULLCONTENT=2)",
                "flags": int(flags),
                "relative_crop": {"x": rel_x, "y": rel_y, "width": req_w, "height": req_h},
                "stats": {},
                "bgra": None,
            }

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

    def _set_operation_surface(self, surface) -> int | None:
        with self._operation_lock:
            changed = surface != self._operation_surface
            if changed:
                self._operation_surface = surface
                self._operation_generation += 1
            generation = self._operation_generation if surface is not None else None
        if changed and self.on_operation_session_change:
            self.on_operation_session_change()
        return generation

    def invalidate_operation_session(self) -> None:
        self._set_operation_surface(None)

    def _operation_label_digest(self, control: Any, walker: Any) -> bytes | None:
        names = [_element_name(control).strip()]
        names.extend(
            _element_name(child).strip()
            for child in iter_raw_descendants(
                control, walker=walker, max_nodes=12,
                skip_subtree=lambda child: _element_control_type(child) == CT_DOCUMENT,
            )
            if _element_control_type(child) == CT_TEXT and not _element_is_offscreen(child)
        )
        visible_text = tuple(dict.fromkeys(name for name in names if name))
        if not visible_text:
            return None
        return hmac.digest(self._operation_label_key, json.dumps(visible_text).encode("ascii"), "sha256")

    def _observe_operation_surface(self, window, docs) -> int | None:
        surface = None
        if window is not None and self._visible_document_state(docs) == "workbench_ready":
            # Pin the live account control and its enclosing authenticated document.
            # With no native ID, compare a process-local digest only for continuity.
            trusted = [
                doc for doc in docs if not doc.is_offscreen and (
                    (doc.url.startswith("file:") and WORKBENCH_SHELL_RE.search(doc.url))
                    or BOSS_CLIENT_HOST_URL_RE.match(doc.url) or BOSS_RECOMMEND_HOST_URL_RE.match(doc.url)
                    or BOSS_CHAT_URL_RE.match(doc.url)
                )
            ]
            try:
                controls = set()
                walker = self._resolve_walker()
                finder = getattr(self.backend, "find_account_controls", None)
                trusted = [d for d in trusted if not getattr(d, "account_absent_at_discovery", False)]
                for doc, node in _visible_account_controls(trusted, walker, finder):
                    runtime_id = tuple(node.GetRuntimeId() or ())
                    if not doc.runtime_id or not runtime_id:
                        return self._set_operation_surface(None)
                    native_id = _explicit_account_id(node)
                    label_digest = None if native_id else self._operation_label_digest(node, walker)
                    controls.add((doc.runtime_id, runtime_id, native_id, label_digest))
                if len(controls) == 1:
                    surface = (window.pid, window.hwnd, controls.pop())
                elif len(controls) == 0:
                    # Live BOSS Electron does not expose a UIA account control; pin continuity
                    # to the permanent Electron shell document (never per-tab client_host, which
                    # changes runtime_id when navigating between 推荐 / 职位 / 数据).
                    layers = self.classify_document_layers(docs)
                    shell_rid = getattr(layers.shell, "runtime_id", None) if layers.shell is not None else None
                    surface = (window.pid, window.hwnd, ("workbench", shell_rid or "window"))
            except Exception:
                pass
        return self._set_operation_surface(surface)

    def read_operation_session(self) -> int | None:
        self._operation_tracking = True
        try:
            windows = self.find_main_windows(self.backend.list_boss_processes())
            if len(windows) == 1:
                docs = self.discover_documents(windows[0].hwnd, timeout_s=0.1)
                return self._observe_operation_surface(windows[0], docs)
        except Exception:
            pass
        self.invalidate_operation_session()
        return None

    def read_current_native_account_id(self, *, daily_check: bool = False) -> str:
        """Read the current account without changing the adapter's window binding."""
        windows = self.find_main_windows(self.backend.list_boss_processes())
        if len(windows) != 1:
            self.invalidate_operation_session()
            return ""
        docs = self.discover_documents(windows[0].hwnd, timeout_s=0.1)
        state = self._visible_document_state(docs)
        if state == "login_page":
            self.invalidate_operation_session()
            raise NativeLoginRequired()
        if state != "workbench_ready":
            return ""
        layers = self.classify_document_layers(docs)
        account_docs = [doc for doc in (layers.client_host, layers.shell) if doc is not None]
        finder = getattr(self.backend, "find_account_controls", None)
        if not daily_check:
            return _extract_boss_account_id(account_docs, self._resolve_walker(), finder) if account_docs else ""
        # Only the daily self-check may use workbench continuity. Business records,
        # uploads and quotas still require their own account checks.
        walker = self._resolve_walker()
        controls = list(_visible_account_controls(account_docs, walker, finder))
        ids = {value for _, node in controls if (value := _explicit_account_id(node))}
        if ids:
            return next(iter(ids)) if len(ids) == 1 else ""
        if len(controls) > 1:
            return ""
        surface = []
        if controls:
            node = controls[0][1]
            rid = tuple(node.GetRuntimeId() or ())
            if not rid:
                return ""
            surface = [rid, _element_name(node).strip(), *(
                _element_name(n).strip() for n in iter_raw_descendants(node, walker=walker, max_nodes=12)
                if _element_control_type(n) == CT_TEXT and not _element_is_offscreen(n)
            )]
        return _daily_workbench_scope(windows[0], docs, surface)

    def read_bound_native_account_id(self) -> str:
        """Resolve the signed-in account control in the already bound BOSS workbench."""
        layers = getattr(self, "bound_layers", None)
        if layers is None:
            return ""
        docs = [doc for doc in (layers.client_host, layers.shell) if doc is not None]
        finder = getattr(getattr(self, "backend", None), "find_account_controls", None)
        return _extract_boss_account_id(docs, self._resolve_walker(), finder) if docs else ""

    def _read_uia(self, reader, root, *args, walker=None, **kwargs):
        """Batch provider property and child reads without caching across UI actions."""
        walker = self._resolve_walker(walker)
        with uia_observation(self) as read:
            if read is not None and hasattr(root, "BuildUpdatedCache"):
                root = read.bind(root)
            return reader(root, *args, walker=walker, **kwargs)

    def _read_live_dialog(self, reader, dialog, *, walker, for_send=False, **kwargs):
        """Batch the dialog fields, then reacquire only the controls used outside this read."""
        peer = getattr(self.backend, "live_peer", None)
        if callable(peer) and walker is not None and hasattr(dialog, "BuildUpdatedCache"):
            try:
                with uia_observation(self) as read:
                    cached = read.bind(dialog) if read is not None else dialog
                    if cached is not dialog:
                        overlay = reader(cached, walker=walker, **kwargs)
                        overlay.dialog_element = dialog
                        for field_name in (
                            "resume_doc_element", "resume_canvas_element", "greeting_button",
                            "close_button", "next_button", "prev_button", "coworker_tab",
                            "my_progress_tab", "coworker_more_control",
                        ):
                            if for_send and field_name in ("prev_button", "coworker_tab", "my_progress_tab", "coworker_more_control"):
                                # The send path must not issue COM calls to unrelated tabs or
                                # expose their stale handles. Keep identity, CTA, close and next live.
                                setattr(overlay, field_name, None)
                                continue
                            node = getattr(overlay, field_name)
                            if node is None or id(node) not in read.children:
                                continue
                            live = peer(node, walker)
                            current, prefix = live, "Current"
                            if callable(getattr(type(self.backend), "control_snapshot", None)):
                                current, prefix = self.backend.control_snapshot(live), "Cached"
                            for attr in ("ControlType", "AutomationId", "Name", "IsOffscreen"):
                                if getattr(current, prefix + attr) != getattr(node, "Cached" + attr):
                                    raise BossElectronError("resume_control_changed")
                            setattr(overlay, field_name, live)
                        if _element_automation_id(dialog) == overlay.dialog_automation_id and not _element_is_offscreen(dialog):
                            return overlay
            except Exception:
                # Provider invalidation, changed siblings or unsupported cache.
                # Discard the entire observation before the ordinary live pass.
                pass
        return reader(dialog, walker=walker, **kwargs)

    def probe_resume_dialog(self):
        target = getattr(getattr(self, "bound_layers", None), "recommend_frame", None)
        root = target.element if isinstance(target, DocumentInfo) else target
        backend = getattr(self, "backend", None)
        batch = None
        if callable(getattr(type(backend), "dialog_child_reader", None)) and hasattr(root, "BuildUpdatedCache"):
            with contextlib.suppress(Exception):
                batch = backend.dialog_child_reader()
        return _find_resume_dialog(root, self._resolve_walker(), batch_children=batch)

    def resume_surface_bounds(self, overlay: ResumeOverlay) -> dict[str, int] | None:
        """Read only the pinned live document/canvas. Never reuse cached geometry."""
        canvas, doc = overlay.resume_canvas_element, overlay.resume_doc_element
        surface = canvas if _bounds_available(overlay.resume_canvas_bounds) else doc
        if (overlay.native_identity_conflict or not overlay.resume_anchor_id
                or _element_prop(surface, "CurrentIsOffscreen", True)
                or _resume_anchor(canvas, doc) != overlay.resume_anchor_id):
            return None
        bounds = _element_bounds(surface)
        return self._resume_physical_bounds(bounds) if _bounds_available(bounds) else None

    def _resume_physical_bounds(self, bounds):
        """Chromium may scale the embedded document origin, but not its extent."""
        win = self.bound_window
        layers = self.bound_layers
        if (not win or win.is_on_primary_monitor or not layers.client_host
                or not layers.shell or not layers.recommend_frame):
            return bounds
        shell = _element_bounds(layers.shell.element)
        client = _element_bounds(layers.client_host.element)
        frame = _element_bounds(layers.recommend_frame.element)
        left, top, right, bottom = win.rect
        if not all(_bounds_available(box) for box in (shell, client, frame)):
            return bounds
        # Only translate a full-width client under a verified, unshifted shell.
        # No change to click coordinates or to the original capture dimensions.
        dx = left - client["x"]
        dy = bottom - (client["y"] + client["height"])
        if abs(dx) <= 6 and abs(dy) <= 6:
            return bounds
        if (abs(shell["x"] - left) > 5 or abs(shell["y"] - top) > 5
                or abs(shell["width"] - (right-left)) > 5 or abs(shell["height"] - (bottom-top)) > 5
                or abs(client["width"] - (right-left)) > 5
                or abs(frame["x"] + frame["width"] - client["x"] - client["width"]) > 5
                or abs(frame["y"] - client["y"]) > 5 or abs(frame["height"] - client["height"]) > 5):
            return bounds
        ctx = self._resolve_crop_dpi_context(win.hwnd, win.rect)
        dpi, primary = ctx.get("monitor_dpi"), ctx.get("primary_dpi")
        if not dpi or not primary or dpi == primary or dpi != win.dpi:
            return bounds
        if (abs(left * (1 - dpi / primary) - dx) > 6 or abs(top * (1 - dpi / primary) - dy) > 6):
            return bounds
        if (bounds["x"] < frame["x"] - 4 or bounds["y"] < frame["y"] - 4
                or bounds["x"] + bounds["width"] > frame["x"] + frame["width"] + 4
                or bounds["y"] + bounds["height"] > frame["y"] + frame["height"] + 4
                or self.backend.get_window_rect(win.hwnd) != win.rect):
            return None
        return dict(bounds, x=bounds["x"]+dx, y=bounds["y"]+dy)

    def probe_greeting_receipt(self, overlay: ResumeOverlay, *, dialog=None) -> str:
        """A re-render can replace the button while its old UIA peer still says 打招呼."""
        if dialog is None:
            dialog = self.probe_resume_dialog()
        if dialog is None:
            return ""
        buttons = self.backend.find_dialog_greeting_buttons(dialog)
        if len(buttons) != 1:
            return ""
        button = buttons[0]
        name = button.CurrentName.strip()
        if name not in GREETING_BUTTON_NAMES:
            return ""
        if name == "打招呼":
            return name
        # A similarly named control elsewhere in the dialog is not a receipt.
        before, after = overlay.greeting_button_bounds, _element_bounds(button)
        if not _bounds_available(before) or not _bounds_available(after):
            return ""
        for axis, dimension in (("x", "width"), ("y", "height")):
            center = before[axis] + before[dimension] / 2
            if not after[axis] <= center < after[axis] + after[dimension]:
                return ""
        if not self.resume_control_current(dialog, overlay, button):
            return ""
        # Reject a transition in progress. The caller can re-read, never re-click.
        return name if button.CurrentName.strip() == name else ""

    def resume_control_current(self, dialog, overlay: ResumeOverlay, control) -> bool:
        """Use a pinned live control only while its modal and resume are still current."""
        if (dialog is None or control is None or _element_prop(control, "CurrentIsOffscreen", True)
                or _element_automation_id(dialog) != overlay.dialog_automation_id):
            return False
        try:
            rid = tuple(dialog.GetRuntimeId())
            if not rid or rid != tuple(overlay.dialog_element.GetRuntimeId()):
                return False
            name = control.CurrentName.strip()
        except Exception:
            return False
        if control is overlay.close_button and name and name not in _OVERLAY_CLOSE_NAMES:
            return False
        if overlay.native_account_id != self.read_bound_native_account_id():
            return False
        if overlay.native_geek_id:
            ids = _extract_geek_ids((overlay.dialog_automation_id, _element_value(overlay.resume_doc_element)))
            if ids != {overlay.native_geek_id}:
                return False
        return self.resume_surface_bounds(overlay) is not None

    def extract_resume_overlay(
        self,
        recommend_doc: DocumentInfo | Any | None = None,
        resume_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
        identity_only: bool = False,
        for_send: bool = False,
        dialog: Any = None,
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
        account = self.read_bound_native_account_id()
        if for_send and dialog is None and recommend_doc is None:
            dialog = self.probe_resume_dialog()
            if dialog is None:
                return None

        def read_for_send(reader, root, **options):
            return self._read_live_dialog(reader, root, for_send=True, **options)

        # Each observation gets its own snapshot. Chromium can reject actions
        # on cached elements, so dispatchable reads must return live controls.
        overlay = extract_resume_overlay(
            rec_root,
            res_root,
            walker=self._resolve_walker(walker),
            resume_doc_url=res_url,
            greeting_names=names,
            dialog=dialog,
            read_dialog=self._read_uia if identity_only else read_for_send if for_send else self._read_live_dialog,
        )
        if overlay is not None:
            if self.read_bound_native_account_id() != account:
                return None
            overlay.native_account_id = account
        return overlay

    def _find_chat_overlay_close_button(self, container: Any, *, walker: Any) -> Any | None:
        """Locate explicit or unnamed top-right square close button inside a chat online resume dialog/drawer."""
        if not _is_live_element(container):
            return None
        close_cls_tokens = frozenset({
            "close-btn",
            "boss-popup__close",
            "boss-dialog__close",
            "dialog-close",
            "resume-close",
            "icon-close",
            "close-icon",
        })
        dlg_b = _element_bounds(container)
        has_dlg_b = _bounds_available(dlg_b)
        dx, dy = int(dlg_b.get("x", 0)), int(dlg_b.get("y", 0))
        dw, dh = max(1, int(dlg_b.get("width", 0))), max(1, int(dlg_b.get("height", 0)))
        explicit_cands: list[Any] = []
        geom_cands: list[Any] = []
        for desc in iter_raw_descendants(container, walker=walker, max_nodes=450):
            if _element_is_offscreen(desc):
                continue
            ct = _element_control_type(desc)
            nm = _element_name(desc).strip()
            cls_low = _element_class_name(desc).lower()
            cls_tokens = set(cls_low.split())
            aid_low = _element_automation_id(desc).lower()
            if ct in (CT_BUTTON, CT_GROUP, CT_HYPERLINK, CT_IMAGE):
                if (
                    nm in _OVERLAY_CLOSE_NAMES
                    or bool(cls_tokens & close_cls_tokens)
                    or "close" in aid_low
                ):
                    explicit_cands.append(desc)
                    continue
                if has_dlg_b and ct in (CT_GROUP, CT_BUTTON) and not nm:
                    b = _element_bounds(desc)
                    max_cw = max(64.0, dw * 0.10)
                    max_ch = max(64.0, dh * 0.12)
                    if (
                        0 < b["width"] <= max_cw
                        and 0 < b["height"] <= max_ch
                        and abs(b["width"] - b["height"]) <= max(14.0, b["height"] * 0.5)
                        and (dx + dw * 0.84) <= b["x"] <= (dx + dw - b["width"] + max(16, b["width"] // 2))
                        and (dy - max(16, b["height"] // 2)) <= b["y"] <= (dy + dh * 0.16)
                    ):
                        children = iter_raw_children(desc, walker)
                        has_click_action = (
                            ct == CT_BUTTON
                            or _element_legacy_default_action(desc).casefold() in {"点击", "click", "按", "press"}
                            or _supports_invoke(desc)
                        )
                        if has_click_action or (
                            len(children) == 1
                            and _element_control_type(children[0]) == CT_IMAGE
                            and not _element_name(children[0]).strip()
                        ):
                            geom_cands.append(desc)
        if explicit_cands:
            def _rank_explicit(el: Any) -> tuple[int, int, int]:
                nm = _element_name(el).strip()
                b = _element_bounds(el)
                area = max(1, b["width"] * b["height"]) if _bounds_available(b) else 10**8
                return (
                    1 if nm in _OVERLAY_CLOSE_NAMES else 0,
                    1 if (_supports_invoke(el) or _element_legacy_default_action(el)) else 0,
                    -area,
                )
            return max(explicit_cands, key=_rank_explicit)
        if geom_cands:
            return min(
                geom_cands,
                key=lambda el: (
                    _element_bounds(el)["y"],
                    -_element_bounds(el)["x"],
                ),
            )
        return None

    def extract_chat_resume_overlay(
        self,
        *,
        walker: Any = None,
        refresh_state: bool = True,
    ) -> ResumeOverlay | None:
        """Extract an opened electronic/online resume overlay or drawer on the BOSS Chat page."""
        if refresh_state:
            with contextlib.suppress(Exception):
                self.detect_state(ax_timeout_s=0.25)
        w = self._resolve_walker(walker)
        layers = getattr(self, "bound_layers", None)
        chat_doc = self._find_chat_document()
        chat_root = chat_doc.element if isinstance(chat_doc, DocumentInfo) else chat_doc
        res_target = layers.resume_frame if (layers is not None and layers.resume_frame is not None) else None
        res_root = res_target.element if isinstance(res_target, DocumentInfo) else res_target
        res_url = res_target.sanitized_url() if isinstance(res_target, DocumentInfo) else ""
        if chat_root is not None:
            overlay = extract_resume_overlay(
                chat_root,
                res_root,
                walker=w,
                resume_doc_url=res_url,
            )
            if overlay is not None:
                if overlay.close_button is None and _is_live_element(overlay.dialog_element):
                    overlay.close_button = self._find_chat_overlay_close_button(overlay.dialog_element, walker=w)
                overlay.resume_anchor_id = "chat-online-resume"
                overlay.native_account_id = self.read_bound_native_account_id()
                return overlay

        # Fallback for drawer/popup wrappers on Chat page that host /web/frame/c-resume/ or <canvas id="resume">
        # without a boss-dynamic-dialog-* automation_id prefix.
        drawer_classes = frozenset({
            "resume-dialog",
            "online-resume",
            "online-resume-dialog",
            "lib-standard-resume",
            "boss-popup__wrapper",
            "boss-dialog__wrapper",
            "resume-detail-dialog",
        })
        close_classes = frozenset({
            "close-btn",
            "boss-popup__close",
            "boss-dialog__close",
            "dialog-close",
            "resume-close",
            "icon-close",
            "close-icon",
        })
        dialog_el = None
        canvas_el = None
        found_res_doc = res_root if (_is_live_element(res_root) and not _element_is_offscreen(res_root)) else None
        close_btn = None
        cand_name = ""
        header_texts: list[str] = []
        if _is_live_element(chat_root):
            for desc in iter_raw_descendants(chat_root, walker=w, max_nodes=900):
                if _element_is_offscreen(desc):
                    continue
                ct = _element_control_type(desc)
                aid = _element_automation_id(desc)
                cls_tokens = set(_element_class_name(desc).split())
                nm = _element_name(desc).strip()
                if dialog_el is None and ct == CT_GROUP and (cls_tokens & drawer_classes):
                    dialog_el = desc
                if aid == RESUME_CANVAS_AUTOMATION_ID and ct in (CT_IMAGE, CT_GROUP) and canvas_el is None:
                    canvas_el = desc
                if ct == CT_DOCUMENT and found_res_doc is None:
                    val = _element_value(desc)
                    if not val or BOSS_RESUME_URL_RE.match(val):
                        found_res_doc = desc
                        if val and not res_url:
                            res_url = val
                if dialog_el is not None and close_btn is None:
                    if (ct in (CT_BUTTON, CT_GROUP, CT_HYPERLINK, CT_IMAGE)) and (
                        nm in _OVERLAY_CLOSE_NAMES or bool(cls_tokens & close_classes)
                    ):
                        close_btn = desc
        if canvas_el is None and _is_live_element(found_res_doc):
            for desc in iter_raw_descendants(found_res_doc, walker=w, max_nodes=300):
                if _element_automation_id(desc) == RESUME_CANVAS_AUTOMATION_ID and not _element_is_offscreen(desc):
                    canvas_el = desc
                    break
        if canvas_el is None and found_res_doc is None:
            return None
        eff_dialog = dialog_el or found_res_doc or canvas_el
        if close_btn is None and _is_live_element(eff_dialog):
            close_btn = self._find_chat_overlay_close_button(eff_dialog, walker=w)
        dlg_b = _element_bounds(eff_dialog)
        doc_b = _element_bounds(found_res_doc) if _is_live_element(found_res_doc) else {}
        can_b = _element_bounds(canvas_el) if _is_live_element(canvas_el) else {}
        if not (_bounds_available(can_b) or _bounds_available(doc_b) or _bounds_available(dlg_b)):
            return None
        return ResumeOverlay(
            dialog_element=eff_dialog,
            dialog_automation_id=_element_automation_id(eff_dialog) or "chat-online-resume",
            dialog_bounds=dlg_b,
            resume_doc_element=found_res_doc,
            resume_doc_url=res_url,
            resume_doc_bounds=doc_b,
            resume_canvas_element=canvas_el,
            resume_canvas_bounds=can_b,
            close_button=close_btn,
            candidate_name=cand_name,
            header_texts=header_texts,
            resume_anchor_id="chat-online-resume",
            native_account_id=self.read_bound_native_account_id(),
        )

    def open_chat_online_resume(
        self,
        *,
        expected_candidate_name: str = "",
        timeout_s: float = 6.0,
        poll_interval_s: float = 0.2,
    ) -> dict[str, Any]:
        """Locate and click the candidate's online/electronic resume entry in BOSS Chat header/top bar."""
        existing = self.extract_chat_resume_overlay()
        if existing is not None:
            return {"ok": True, "overlay": existing, "route": "already_open"}

        w = self._resolve_walker()
        chat_doc = self._find_chat_document()
        chat_root = chat_doc.element if isinstance(chat_doc, DocumentInfo) else chat_doc
        if not _is_live_element(chat_root):
            return {"ok": False, "reason": "chat_document_missing"}

        doc_b = _element_bounds(chat_root)
        dx, dy = doc_b["x"], doc_b["y"]
        dw, dh = max(1, doc_b["width"]), max(1, doc_b["height"])
        has_doc_b = doc_b["width"] > 0 and doc_b["height"] > 0
        clean_expected = " ".join(str(expected_candidate_name or "").split()).strip()
        online_label_re = re.compile(r"^(?:查看)?(?:在线简历|电子简历|完整简历|个人简历)$|^查看简历$")

        explicit_targets: list[tuple[int, Any, str]] = []
        name_targets: list[tuple[int, Any, str]] = []
        transcript_skip_classes = frozenset({"chat-message-list", "message-item", "item-friend", "item-myself", "user-list"})

        queue: deque[tuple[Any, int]] = deque([(chat_root, 0)])
        visited = 0
        while queue and visited < 1200:
            node, depth = queue.popleft()
            visited += 1
            cls_tokens = set(_element_class_name(node).split())
            if cls_tokens & transcript_skip_classes:
                continue
            if not _element_is_offscreen(node):
                ct = _element_control_type(node)
                nm = " ".join(_element_name(node).split()).strip()
                b = _element_bounds(node)
                has_b = b["width"] > 0 and b["height"] > 0
                rel_x = ((b["x"] - dx) / dw) if (has_doc_b and has_b) else 0.5
                rel_y = ((b["y"] - dy) / dh) if (has_doc_b and has_b) else 0.15
                if rel_x >= 0.28 and rel_y <= 0.36:
                    if nm and online_label_re.match(nm) and ct in (CT_BUTTON, CT_HYPERLINK, CT_TEXT, CT_GROUP):
                        prio = 0 if "在线简历" in nm or "电子简历" in nm else 1
                        target_el = node
                        if ct == CT_TEXT:
                            with contextlib.suppress(Exception):
                                parent = w.GetParentElement(node)
                                if _is_live_element(parent) and _element_control_type(parent) in (CT_BUTTON, CT_HYPERLINK, CT_GROUP):
                                    target_el = parent
                        explicit_targets.append((prio, target_el, nm))
                    elif (
                        rel_y <= 0.22
                        and (
                            (cls_tokens & _CHAT_TITLE_NAME_CLASSES)
                            or (clean_expected and nm == clean_expected and ct in (CT_BUTTON, CT_HYPERLINK, CT_TEXT, CT_GROUP))
                        )
                    ):
                        target_el = node
                        if ct == CT_TEXT:
                            with contextlib.suppress(Exception):
                                parent = w.GetParentElement(node)
                                if _is_live_element(parent) and _element_control_type(parent) in (CT_BUTTON, CT_HYPERLINK, CT_GROUP):
                                    target_el = parent
                        name_targets.append((2, target_el, nm or "header_name"))
            if depth < 14:
                for ch in iter_raw_children(node, w):
                    queue.append((ch, depth + 1))

        explicit_targets.sort(key=lambda it: it[0])
        candidates = [*explicit_targets[:3], *name_targets[:2]]
        if not candidates:
            return {"ok": False, "reason": "online_resume_entry_not_found"}

        total_deadline = time.monotonic() + max(0.8, float(timeout_s))
        last_route = ""
        for idx, (_prio, target_el, label) in enumerate(candidates):
            if time.monotonic() >= total_deadline:
                break
            clicked = False
            route = ""
            with self._noactivate_scope():
                try:
                    leg = target_el.GetCurrentPattern(PAT_LEGACY)
                    if leg is not None:
                        if not hasattr(leg, "DoDefaultAction"):
                            import comtypes.gen.UIAutomationClient as U
                            leg = leg.QueryInterface(U.IUIAutomationLegacyIAccessiblePattern)
                        leg.DoDefaultAction()
                        clicked = True
                        route = f"uia_legacy:{label}"
                except Exception:
                    clicked = False
                if not clicked:
                    try:
                        inv = target_el.GetCurrentPattern(PAT_INVOKE)
                        if inv is not None:
                            if not hasattr(inv, "Invoke"):
                                import comtypes.gen.UIAutomationClient as U
                                inv = inv.QueryInterface(U.IUIAutomationInvokePattern)
                            inv.Invoke()
                            clicked = True
                            route = f"uia_invoke:{label}"
                    except Exception:
                        clicked = False
                if not clicked:
                    win = getattr(self, "bound_window", None)
                    click_render = getattr(getattr(self, "backend", None), "click_render_point_for_element", None)
                    if win is not None and callable(click_render):
                        with contextlib.suppress(Exception):
                            if click_render(win.hwnd, target_el):
                                clicked = True
                                route = f"render_click:{label}"
            if not clicked:
                continue
            last_route = route
            per_attempt_budget = (
                min(total_deadline, time.monotonic() + 2.2)
                if idx + 1 < len(candidates)
                else total_deadline
            )
            while time.monotonic() < per_attempt_budget:
                self._sleep(max(0.05, float(poll_interval_s)))
                ov = self.extract_chat_resume_overlay(walker=w)
                if ov is not None and (ov.is_content_ready() or _bounds_available(ov.capture_bounds())):
                    return {"ok": True, "overlay": ov, "route": route}
        ov_final = self.extract_chat_resume_overlay(walker=w)
        if ov_final is not None:
            return {"ok": True, "overlay": ov_final, "route": last_route or "late_overlay"}
        return {
            "ok": False,
            "reason": "online_resume_open_timeout",
            "route": last_route,
            "dispatched": bool(last_route),
        }

    @staticmethod
    def _dark_mask_point(frame, bounds, dialog, *, allow_left=False):
        """Prefer the right mask. A left mask must be strictly outside the live dialog."""
        if not frame.get("ok") or not _bounds_available(dialog):
            return None
        buf = frame.get("bgra")
        w, h = frame["width"], frame["height"]
        if w < 400 or h < 200 or not buf or len(buf) < 4*w*h:
            return None
        l, t, width, height = (bounds[k] for k in ("x", "y", "width", "height"))
        # Sample across the centre, avoiding the header, footer, and navigation rails.
        def region(x, y, bright):
            hits = 0
            for dy in range(-20, 21, 5):
                for dx in range(-12, 13, 4):
                    i = 4*((y+dy)*w+x+dx)
                    b, g, r = buf[i:i+3]
                    if bright:
                        hits += min(b, g, r) > 210
                    else:
                        hits += 40 <= min(b, g, r) and max(b, g, r) <= 165 and max(b,g,r)-min(b,g,r) <= 32
            return hits >= (36 if bright else 53)

        left = max(l, dialog["x"])
        right = min(l+width, dialog["x"]+dialog["width"])
        if right-left < width*.22:
            return None
        for fy in (.50, .43, .58):
            y = int(h*fy)
            sy = t+int(height*fy)
            if not dialog["y"]+26 <= sy <= dialog["y"]+dialog["height"]-26:
                continue
            # A full-window wrapper can include the mask. Use the visible paper edge
            # instead of treating the wrapper's right edge as a close button.
            if sum(region(int(w*f), y, True) for f in (.38,.48,.58,.66)) < 2:
                continue
            for fx in (.86,.89,.82,.77):
                x = int(w*fx)
                sx = l+int(width*fx)
                if sx < min(right+16, l+width*.84):
                    continue
                if region(x,y,False) and region(x-16,y,False) and region(x+16,y,False):
                    return sx, sy
        if not allow_left:
            return None
        # The sidebar or clipping on another monitor can cover the right band.
        # Keep away from the navigation rail and require a bright inside edge.
        for fx in (.22, .19, .16):
            x = int(w*fx)
            sx = l+int(width*fx)
            if sx+max(36, int(width*.04)) >= left:
                continue
            for fy in (.50, .43, .58):
                y, sy = int(h*fy), t+int(height*fy)
                if not dialog["y"]+26 <= sy <= dialog["y"]+dialog["height"]-26:
                    continue
                edge = int((left-l)*w/width)+32
                if (edge < w-16 and region(edge,y,True) and region(int(w*.5),y,True)
                        and all(region(x+dx,y,False) for dx in (-16,0,16))):
                    return sx, sy
        return None

    @staticmethod
    def _same_backdrop_resume(expected, current):
        if (not expected or not current or expected.native_identity_conflict
                or current.native_identity_conflict or expected.native_account_id != current.native_account_id
                or expected.dialog_automation_id != current.dialog_automation_id
                or expected.dialog_bounds != current.dialog_bounds
                or expected.resume_anchor_id != current.resume_anchor_id):
            return False
        if expected.native_geek_id or current.native_geek_id:
            return bool(expected.native_geek_id and expected.native_geek_id == current.native_geek_id)
        if (expected.candidate_name != current.candidate_name
                or (expected.resume_doc_url and current.resume_doc_url
                    and expected.resume_doc_url != current.resume_doc_url)):
            return False
        if expected.dialog_element is not None and expected.dialog_element is current.dialog_element:
            return True
        try:
            rid = tuple(expected.dialog_element.GetRuntimeId())
            if rid and rid == tuple(current.dialog_element.GetRuntimeId()):
                return True
        except Exception:
            pass
        return same_resume_dialog_for_close(expected, current)

    def dismiss_resume_backdrop(self, overlay, *, chat, cancel_check_fn=None):
        """At most two separate, revalidated background clicks. Never double-click through a modal."""
        win = self.bound_window
        click = getattr(self.backend, "click_render_point", None)
        if not win or not callable(click) or not overlay or not overlay.dialog_bounds:
            return False
        initial = (win.hwnd, tuple(win.rect))
        module = "chat" if chat else "recommend"

        def read():
            if chat:
                return self.extract_chat_resume_overlay(refresh_state=False)
            return self.extract_resume_overlay()

        def valid():
            return (self.bound_window is not None
                    and (self.bound_window.hwnd, tuple(self.bound_window.rect)) == initial
                    and not (cancel_check_fn and cancel_check_fn()))

        for attempt in range(2):
            if not valid():
                return False
            state = self.detect_state(ax_timeout_s=.25)
            if (not valid() or _detect_state_chat_abort_reason(state)
                    or state.get("active_module") != module or self.detect_boss_app_error_window()
                    or self.has_resume_rejection_prompt()):
                return False
            cur = read()
            if cur is None:
                return bool(attempt and not getattr(self.bound_layers, "resume_frame", None))
            if not self._same_backdrop_resume(overlay, cur):
                return False
            l, t, r, b = initial[1]
            bounds = dict(x=l, y=t, width=r-l, height=b-t)
            frame = self.capture_region_frame(bounds, hwnd=win.hwnd)
            point = self._dark_mask_point(frame, bounds, cur.dialog_bounds, allow_left=not chat)
            if not point or not valid():
                _close_step("mask:unsafe_or_missing")
                return False
            # The first click may close asynchronously while PrintWindow is running.
            if not chat:
                state = self.detect_state(ax_timeout_s=.25)
                if (_detect_state_chat_abort_reason(state) or state.get("active_module") != module
                        or self.detect_boss_app_error_window() or self.has_resume_rejection_prompt()):
                    return False
            if not valid() or not self._same_backdrop_resume(cur, read()) or not valid():
                return False
            with self._noactivate_scope():
                if not resume_close_action(self, win.hwnd, click, "mask", *point):
                    return False
            self._sleep(.22)
            if not valid():
                return False
            current = self.extract_chat_resume_overlay() if chat else self.extract_resume_overlay()
            if current is None:
                return True
            if not self._same_backdrop_resume(overlay, current):
                return False
        return False

    def _send_chat_overlay_escape(self) -> bool:
        """Send background VK_ESCAPE to all direct renderers and top-level BOSS window without stealing focus."""
        win = getattr(self, "bound_window", None)
        if win is None or not getattr(win, "hwnd", 0):
            return False
        backend = getattr(self, "backend", None)
        if backend is None:
            return False
        sent = False
        bg_esc = getattr(backend, "send_escape_key_to_renderer", None)
        if callable(bg_esc):
            with contextlib.suppress(Exception):
                sent = resume_close_action(self, win.hwnd, bg_esc, "chat_esc", all_renderers=True)
        esc_msg = getattr(backend, "send_escape_key_message", None)
        if not sent and callable(esc_msg) and resume_close_mode(self, win.hwnd) == "foreground":
            with contextlib.suppress(Exception):
                sent = bool(esc_msg(win.hwnd))
        return sent

    def _try_click_chat_overlay_close_button(self, overlay: ResumeOverlay | None) -> bool:
        """Attempt UIA dispatch then background mixed-DPI render click on the overlay's close button."""
        if overlay is None:
            return False
        btn = getattr(overlay, "close_button", None)
        if btn is None or not _is_live_element(btn):
            return False
        try:
            res = self.dispatch_action(btn)
            if isinstance(res, dict) and res.get("ok"):
                return True
        except Exception:
            pass
        win = getattr(self, "bound_window", None)
        click_render = getattr(getattr(self, "backend", None), "click_render_point_for_element", None)
        if win is not None and callable(click_render):
            with contextlib.suppress(Exception):
                with self._noactivate_scope():
                    if resume_close_action(self, win.hwnd, click_render, "chat_x", btn):
                        return True
        return False

    def close_chat_online_resume(
        self,
        overlay: ResumeOverlay | None = None,
        *,
        timeout_s: float = 3.5,
        poll_interval_s: float = 0.15,
        cancel_check_fn=None,
    ) -> bool:
        """Escalating, verified multi-strategy close for an opened chat online resume overlay/drawer.

        Strategies (verified after every step):
          1. Explicit / top-right geometric close button (UIA dispatch -> mixed-DPI background render click)
          2. Background VK_ESCAPE to all renderers (incl. OOP resume iframe) + top-level Chrome_WidgetWin
          3. Verify the dark backdrop before each of at most two clicks (first choice without X).
        Never silently claims success while the overlay is still present.
        """
        initial_hwnd = getattr(self.bound_window, "hwnd", None)
        cur = self.extract_chat_resume_overlay()
        if cur is None and overlay is None:
            return True
        if cur is None:
            # Passed overlay is already closed upon live re-verification
            return True

        deadline = time.monotonic() + max(0.4, float(timeout_s))
        wait_step = max(0.05, float(poll_interval_s))

        def _verify_closed() -> ResumeOverlay | None:
            self._sleep(min(wait_step, max(0.02, deadline - time.monotonic())))
            return self.extract_chat_resume_overlay()

        expected = overlay or cur
        def safe():
            return (initial_hwnd and getattr(self.bound_window, "hwnd", None) == initial_hwnd
                    and self._same_backdrop_resume(expected, cur)
                    and not (cancel_check_fn and cancel_check_fn()))

        if not safe():
            _close_step("chat:window_identity_or_cancel")
            return False
        _close_step("chat:x_present" if cur.close_button is not None else "chat:x_missing")
        if cur.close_button is not None and self._try_click_chat_overlay_close_button(cur):
            cur = _verify_closed()
            if cur is None:
                return True
        # Preserve the existing background Escape, including for drawers without a close control.
        if safe() and time.monotonic() < deadline and self._send_chat_overlay_escape():
            cur = _verify_closed()
            if cur is None:
                return True
        if not safe():
            _close_step("chat:window_identity_or_cancel")
            return False
        closed = self.dismiss_resume_backdrop(cur, chat=True, cancel_check_fn=cancel_check_fn)
        if not closed:
            _close_step("mask:unconfirmed")
        return closed

    def read_resume_accessibility(
        self, overlay: ResumeOverlay, *, accept_text: Callable[[str], bool] | None = None,
    ) -> list[tuple[str, str, bool]]:
        """Read only the scoped resume document, never sidebar controls."""
        root = overlay.resume_doc_element
        if not _is_live_element(root) or not BOSS_RESUME_URL_RE.match(overlay.resume_doc_url):
            return []
        samples = []
        try:
            pattern = root.GetCurrentPattern(PAT_TEXT)
            if not hasattr(pattern, "DocumentRange"):
                import comtypes.gen.UIAutomationClient as U
                pattern = pattern.QueryInterface(U.IUIAutomationTextPattern)
            limit = 50001
            text = str(pattern.DocumentRange.GetText(limit) or "")
            if text.strip():
                samples.append(("uia_text", text[:limit - 1], len(text) < limit))
        except Exception:
            pass
        if samples and samples[0][2] and accept_text and accept_text(samples[0][1]):
            return samples
        with uia_observation(self):
            return self._read_resume_text_nodes(root, samples)

    def _read_resume_text_nodes(self, root, samples):
        nodes = iter_raw_descendants(root, walker=self._resolve_walker(), max_nodes=1200)
        names, legacy = [], []
        for node in nodes:
            if _element_control_type(node) != CT_TEXT:
                continue
            name = _element_name(node).strip()
            if name:
                names.append(name)
                legacy.append(name)
                continue
            try:
                pattern = node.GetCurrentPattern(PAT_LEGACY)
                if not hasattr(pattern, "CurrentName"):
                    import comtypes.gen.UIAutomationClient as U
                    pattern = pattern.QueryInterface(U.IUIAutomationLegacyIAccessiblePattern)
                name = str(pattern.CurrentName or pattern.CurrentValue or "").strip()
                if name:
                    legacy.append(name)
            except Exception:
                continue
        if names:
            samples.append(("uia_name", "\n".join(names), False))
        if legacy != names:
            samples.append(("uia_name+msaa" if names else "msaa", "\n".join(legacy), False))
        return samples

    def resume_scroll_pattern(self, overlay: ResumeOverlay) -> Any:
        root = overlay.resume_doc_element
        if not _is_live_element(root) or not BOSS_RESUME_URL_RE.match(overlay.resume_doc_url):
            return None
        nodes = iter_raw_descendants(root, walker=self._resolve_walker(), max_nodes=500)
        containers = [node for node in nodes if "resume-detail-wrap" in _element_class_name(node).split()]
        patterns = []
        for node in containers or [root]:
            try:
                pattern = node.GetCurrentPattern(PAT_SCROLL)
                if not hasattr(pattern, "SetScrollPercent"):
                    import comtypes.gen.UIAutomationClient as U
                    pattern = pattern.QueryInterface(U.IUIAutomationScrollPattern)
                if pattern.CurrentVerticallyScrollable:
                    patterns.append(pattern)
            except Exception:
                continue
        return patterns[0] if len(patterns) == 1 else None

    @contextlib.contextmanager
    def _noactivate_scope(self):
        """Guard UIA/Win32 dispatches against Chromium window activation when BOSS is in the background."""
        win = getattr(self, "bound_window", None)
        hwnd = int(getattr(win, "hwnd", 0) or 0) if win is not None else 0
        scope_fn = getattr(getattr(self, "backend", None), "noactivate_window_scope", None)
        if hwnd and callable(scope_fn):
            with scope_fn(hwnd):
                yield
            return
        yield

    def dispatch_action(self, element: Any) -> dict[str, Any]:
        """Dispatch UIA3 action via LegacyIAccessiblePattern (10018) first -> InvokePattern (10000)."""
        import focus_guard

        with self._noactivate_scope(), focus_guard.self_input_scope():
            return dispatch_uia3_action(element, walker=self._resolve_walker(None))

    def dispatch_action_once(self, element: Any) -> dict[str, Any]:
        import focus_guard

        with self._noactivate_scope(), focus_guard.self_input_scope():
            return dispatch_uia3_action(element, retry_after_dispatch=False, walker=self._resolve_walker(None))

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
        walker = self._resolve_walker(walker)
        if (isinstance(card, RecommendCard) and card.open_target is None
                and hasattr(card.element, "BuildUpdatedCache") and walker is not None
                and callable(getattr(self.backend, "live_peer", None))):
            try:
                with uia_observation(self) as read:
                    root = read.bind(card.element) if read else card.element
                    if root is not card.element:
                        body = resolve_card_open_target(root, walker=walker, greeting_names=names)
                        if body is not None and body is not root:
                            target = self.backend.live_peer(body, walker)
                            # The caller also checks the current subtree immediately before dispatch.
                            if (_element_control_type(target) == _element_control_type(body)
                                    and _element_name(target) == _element_name(body)
                                    and not _element_is_offscreen(target)):
                                return target
            except Exception:
                pass
        return resolve_card_open_target(card, walker=walker, greeting_names=names)

    def click_resume_open_target_background(self, card: RecommendCard, target: Any) -> bool:
        """Non-focus-stealing render click on the verified isolated card body (never a Button)."""
        walker = self._resolve_walker()
        assert_safe_card_open_target(target, card_root=card.element, action_button=card.action_button, walker=walker)
        if target is card.element or any(
            _element_control_type(child) == CT_BUTTON
            for child in iter_raw_descendants(target, walker=walker, max_nodes=200)
        ):
            return False
        click_render = getattr(self.backend, "click_render_point_for_element", None)
        window = self.bound_window
        return bool(
            window is not None
            and callable(click_render)
            and not self.has_resume_rejection_prompt()
            and click_render(window.hwnd, target)
        )

    def click_resume_open_target(self, card: RecommendCard, target: Any) -> bool:
        walker = self._resolve_walker()
        assert_safe_card_open_target(target, card_root=card.element, action_button=card.action_button, walker=walker)
        # The whole card can contain a greeting button. Only its isolated body is a physical target.
        if target is card.element or any(
            _element_control_type(child) == CT_BUTTON
            for child in iter_raw_descendants(target, walker=walker, max_nodes=200)
        ):
            return False
        click = getattr(self.backend, "click_element_point", None)
        window = self.bound_window
        if window is None or self.has_resume_rejection_prompt():
            return False
        if callable(click):
            try:
                if click(window.hwnd, target):
                    return True
            except BossElectronError as exc:
                if str(exc) != "foreground_input_deferred":
                    raise
        click_render = getattr(self.backend, "click_render_point_for_element", None)
        if callable(click_render):
            return bool(click_render(window.hwnd, target))
        return False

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
        use_cache: bool = True,
        resolve_actions: bool = True,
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
        account = self.read_bound_native_account_id()
        options = dict(greeting_names=names, resolve_actions=resolve_actions)
        if use_cache:
            cards = self._read_uia(extract_recommend_cards, root, walker=walker, **options)
        else:
            cards = extract_recommend_cards(root, walker=self._resolve_walker(walker), **options)
        if cards and self.read_bound_native_account_id() != account:
            return []
        for card in cards:
            card.native_account_id = account
        return cards

    def extract_recommend_header(
        self,
        recommend_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
        use_cache: bool = True,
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
        if not use_cache:
            return extract_recommend_header(root, walker=self._resolve_walker(walker))
        return self._read_uia(extract_recommend_header, root, walker=walker)

    def extract_left_nav(
        self,
        client_host_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
    ) -> dict[str, Any]:
        """Extract Layer 1 left navigation hyperlinks via live RawViewWalker."""
        target = client_host_doc
        if target is None:
            layers = getattr(self, "bound_layers", None)
            if layers is not None and layers.client_host is not None:
                target = layers.client_host
        root = target.element if isinstance(target, DocumentInfo) else target
        if root is None:
            return {
                "nav_chat": None,
                "nav_recommend": None,
                "nav_search": None,
                "nav_jobs": None,
                "nav_data": None,
            }
        # Left nav is small and always clicked; returning live elements directly
        # avoids Chromium cached-tree COM -2147220992 on DoDefaultAction/Invoke.
        return extract_left_nav(root, walker=self._resolve_walker(walker))

    def _dispatch_left_nav_click(
        self,
        nav_key: str,
        *,
        initial_element: Any = None,
        walker: Any = None,
    ) -> dict[str, Any]:
        """Click a left-nav entry with live re-locate and coordinate fallback on UIA COM errors."""
        resolved_walker = self._resolve_walker(walker)
        target = initial_element
        last_exc: Exception | None = None

        if _is_live_element(target):
            try:
                return self.dispatch_action(target)
            except BossElectronError as exc:
                if not str(exc).startswith(("uia3_action_dispatch_failed", "uia3_no_supported_action_pattern")):
                    raise
                last_exc = exc

        # Re-detect fresh client_host and re-locate nav item via live RawViewWalker
        with contextlib.suppress(Exception):
            self.detect_state(ax_timeout_s=0.35)
        layers = getattr(self, "bound_layers", None)
        fresh_nav = self.extract_left_nav(layers.client_host if layers else None, walker=resolved_walker)
        fresh_target = fresh_nav.get(nav_key)
        if _is_live_element(fresh_target):
            target = fresh_target
            try:
                return self.dispatch_action(fresh_target)
            except BossElectronError as exc:
                if not str(exc).startswith(("uia3_action_dispatch_failed", "uia3_no_supported_action_pattern")):
                    raise
                last_exc = exc

        # Coordinate click fallback on the verified live nav hyperlink
        win = getattr(self, "bound_window", None)
        backend = getattr(self, "backend", None)
        if win is not None and backend is not None and _is_live_element(target):
            click_el = getattr(backend, "click_element_point", None)
            if callable(click_el):
                try:
                    if click_el(win.hwnd, target):
                        return {"ok": True, "pattern": "click_element_point"}
                except BossElectronError as exc:
                    if str(exc) != "foreground_input_deferred":
                        last_exc = exc
                except Exception:
                    pass
            click_render = getattr(backend, "click_render_point_for_element", None)
            if callable(click_render):
                try:
                    if click_render(win.hwnd, target):
                        return {"ok": True, "pattern": "click_render_point_for_element"}
                except Exception:
                    pass

        if last_exc is not None:
            raise last_exc
        raise BossElectronError(f"{nav_key}_not_found")

    def read_current_recommend_job_title(self) -> str:
        """Read-only snapshot of the currently selected job title in BOSS Recommend top dropdown."""
        layers = getattr(self, "bound_layers", None)
        if layers is None or layers.recommend_frame is None:
            with contextlib.suppress(Exception):
                self.detect_state(ax_timeout_s=0.3)
                layers = getattr(self, "bound_layers", None)
        rec_doc = layers.recommend_frame if layers is not None else None
        if rec_doc is None or rec_doc.element is None:
            return ""
        try:
            walker = self._resolve_walker()
            # Fresh, scoped read for the mandatory pre-send job comparison.
            # Avoid copying the entire list and open resume into the UIA cache.
            header = find_element_by_automation_id(
                rec_doc.element, "headerWrap", walker=walker, control_types=(CT_GROUP,), max_nodes=20,
            )
            hdr = self._read_uia(extract_recommend_header, header, walker=walker) if _is_live_element(header) else {}
            if not hdr.get("current_job_title"):
                hdr = self.extract_recommend_header(rec_doc, walker=walker)
            return " ".join(str(hdr.get("current_job_title") or "").split()).strip()
        except Exception:
            return ""

    def diagnose_recommend_page(self) -> dict[str, Any]:
        """Read-only diagnostic snapshot of current BOSS documents, selected job, and recommend cards."""
        layers = getattr(self, "bound_layers", None)
        docs = list(getattr(self, "bound_documents", None) or [])
        walker = self._resolve_walker()
        rec_doc = layers.recommend_frame if layers is not None else None
        active_module = layers.active_module if layers is not None else "unknown"
        doc_urls = [d.sanitized_url() for d in docs]

        header_found = False
        current_job_title = ""
        recommend_list_found = False
        list_row_count = 0
        button_count = 0
        greeting_button_count = 0
        cards_count = 0
        empty_hint = ""

        if rec_doc is not None and rec_doc.element is not None:
            hdr = self.extract_recommend_header(rec_doc, walker=walker)
            header_found = bool(hdr.get("found"))
            current_job_title = str(hdr.get("current_job_title") or "")
            rec_list = find_element_by_automation_id(
                rec_doc.element,
                "recommend-list",
                walker=walker,
                control_types=(CT_GROUP,),
            )
            if _is_live_element(rec_list):
                recommend_list_found = True
                for child in iter_raw_children(rec_list, walker):
                    if _element_control_type(child) == CT_LIST:
                        list_row_count = sum(
                            1 for r in iter_raw_children(child, walker) if _element_control_type(r) == CT_LIST_ITEM
                        )
                        break

            for desc in iter_raw_descendants(rec_doc.element, walker=walker, max_nodes=800):
                ct = _element_control_type(desc)
                if ct == CT_BUTTON:
                    button_count += 1
                    bname = _element_name(desc).strip()
                    if bname in GREETING_BUTTON_NAMES or any(
                        bname.endswith(g) and len(bname) <= len(g) + 3 for g in GREETING_BUTTON_NAMES
                    ):
                        greeting_button_count += 1
                elif ct == CT_TEXT and not empty_hint:
                    txt = _element_name(desc).strip()
                    for hint in _RECOMMEND_EMPTY_HINTS:
                        if hint in txt:
                            empty_hint = hint
                            break

            try:
                cards_count = len(self.extract_recommend_cards(rec_doc, walker=walker))
            except Exception:
                cards_count = 0

        return {
            "active_module": active_module,
            "document_count": len(docs),
            "doc_urls": doc_urls,
            "recommend_frame_found": rec_doc is not None,
            "header_found": header_found,
            "current_job_title": current_job_title,
            "recommend_list_found": recommend_list_found,
            "list_row_count": list_row_count,
            "button_count": button_count,
            "greeting_button_count": greeting_button_count,
            "cards_count": cards_count,
            "empty_hint": empty_hint,
        }

    def ensure_recommend_page(
        self,
        *,
        timeout_s: float = 8.0,
        poll_interval_s: float = 0.35,
        wait_for_cards: bool = True,
        cards_wait_timeout_s: float = 4.0,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Ensure BOSS Electron is on「推荐」page with ``recommend_frame`` and cards rendered.

        When BOSS is currently on「职位」「数据」「消息」etc., automatically clicks the
        left navigation「推荐」entry (including narrow/icon-only sidebar fallback) and waits
        for the nested ``/web/frame/recommend/`` iframe, ``headerWrap``, and candidate cards
        to finish rendering.
        """
        monotonic_fn = getattr(self, "_monotonic", time.monotonic)
        sleep_fn = getattr(self, "_sleep", time.sleep)
        started = monotonic_fn()
        state_info = self.detect_state(ax_timeout_s=0.5)
        state_name = str(state_info.get("state") or "not_running")
        if state_name != "workbench_ready":
            return {
                "ok": False,
                "state": state_name,
                "reason": f"boss_not_ready:{state_name}",
                "navigated": False,
                "previous_module": str(state_info.get("active_module") or "unknown"),
                "active_module": str(state_info.get("active_module") or "unknown"),
                "recommend_frame_found": False,
                "header_found": False,
                "current_job_title": "",
                "cards_count": 0,
                "elapsed_s": round(monotonic_fn() - started, 3),
            }

        layers = getattr(self, "bound_layers", None)
        previous_module = str(state_info.get("active_module") or (layers.active_module if layers else "unknown"))
        navigated = False

        if force_refresh or layers is None or layers.recommend_frame is None or previous_module != "recommend":
            walker = self._resolve_walker()
            left_nav = self.extract_left_nav(layers.client_host if layers else None, walker=walker)
            nav_recommend = left_nav.get("nav_recommend")
            if not _is_live_element(nav_recommend):
                diag = self.diagnose_recommend_page()
                return {
                    "ok": False,
                    "state": state_name,
                    "reason": "nav_recommend_not_found",
                    "navigated": False,
                    "previous_module": previous_module,
                    **diag,
                    "elapsed_s": round(monotonic_fn() - started, 3),
                }
            try:
                self._dispatch_left_nav_click("nav_recommend", initial_element=nav_recommend, walker=walker)
                navigated = True
            except Exception as exc:
                diag = self.diagnose_recommend_page()
                return {
                    "ok": False,
                    "state": state_name,
                    "reason": f"nav_recommend_click_failed:{exc}",
                    "navigated": False,
                    "previous_module": previous_module,
                    **diag,
                    "elapsed_s": round(monotonic_fn() - started, 3),
                }

        # Poll until recommend_frame mounts and headerWrap (and optionally initial cards) finish rendering
        # Navigation and the initial state query must not consume the mount budget.
        nav_deadline = monotonic_fn() + max(0.5, float(timeout_s))
        cards_deadline: float | None = None
        header_found = False
        current_job_title = ""
        cards_count = 0

        while True:
            state_info = self.detect_state(ax_timeout_s=0.4)
            if state_info.get("state") != "workbench_ready":
                return {
                    "ok": False,
                    "state": str(state_info.get("state") or "unknown"),
                    "reason": f"boss_not_ready:{state_info.get('state')}",
                    "navigated": navigated,
                    "previous_module": previous_module,
                    "active_module": str(state_info.get("active_module") or "unknown"),
                    "recommend_frame_found": False,
                    "header_found": False,
                    "current_job_title": "",
                    "cards_count": 0,
                    "elapsed_s": round(monotonic_fn() - started, 3),
                }

            layers = getattr(self, "bound_layers", None)
            rec_doc = layers.recommend_frame if layers is not None else None
            if rec_doc is not None and rec_doc.element is not None:
                if cards_deadline is None:
                    cards_deadline = min(
                        nav_deadline,
                        monotonic_fn() + max(0.5, float(cards_wait_timeout_s)),
                    )
                hdr = self.extract_recommend_header(rec_doc)
                header_found = bool(hdr.get("found"))
                current_job_title = str(hdr.get("current_job_title") or "")
                cards = self.extract_recommend_cards(rec_doc)
                cards_count = len(cards)
                if cards_count > 0:
                    break
                if not wait_for_cards and header_found:
                    break
                if cards_deadline is not None and monotonic_fn() >= cards_deadline:
                    break

            now = monotonic_fn()
            if now >= nav_deadline:
                break
            sleep_fn(min(max(0.05, float(poll_interval_s)), max(0.0, nav_deadline - now)))

        layers = getattr(self, "bound_layers", None)
        rec_found = bool(layers is not None and layers.recommend_frame is not None)
        return {
            "ok": rec_found,
            "state": "workbench_ready",
            "reason": "ready" if rec_found else "recommend_frame_timeout",
            "navigated": navigated,
            "previous_module": previous_module,
            "active_module": str(layers.active_module if layers is not None else "unknown"),
            "recommend_frame_found": rec_found,
            "header_found": header_found,
            "current_job_title": current_job_title,
            "cards_count": cards_count,
            "doc_urls": [d.sanitized_url() for d in (getattr(self, "bound_documents", None) or [])],
            "elapsed_s": round(monotonic_fn() - started, 3),
        }

    @staticmethod
    def _is_uia_stale_or_dispatch_error(exc: Exception | str) -> bool:
        text = str(exc or "")
        lower = text.lower()
        return (
            "-2147220992" in text
            or "0x80040200" in lower
            or "uia_e_elementnotavailable" in lower
            or "uia_e_elementnotenabled" in lower
            or text.startswith(
                (
                    "uia3_action_dispatch_failed",
                    "uia3_no_supported_action_pattern",
                    "job_selector_open_failed",
                    "job_option_click_failed",
                )
            )
            or "uia3_action_dispatch_failed" in text
            or "job_selector_open_failed" in text
        )

    def _click_element_bounds_safe(
        self,
        element: Any,
        *,
        walker: Any = None,
        renderer_only: bool = False,
    ) -> tuple[bool, str]:
        """Safe coordinate-click fallback using verified live BoundingRectangle inside BOSS window."""
        if not _is_live_element(element) or _element_is_offscreen(element):
            return False, "element_not_live_or_offscreen"
        resolved_walker = self._resolve_walker(walker)
        try:
            assert_safe_action_target(element, walker=resolved_walker)
        except Exception:
            return False, "unsafe_target"
        win = getattr(self, "bound_window", None)
        backend = getattr(self, "backend", None)
        if win is None or backend is None:
            return False, "window_or_backend_unbound"
        bounds = _element_bounds(element)
        if bounds["width"] <= 0 or bounds["height"] <= 0:
            return False, "bounds_invalid"
        cx = int(bounds["x"] + bounds["width"] // 2)
        cy = int(bounds["y"] + bounds["height"] // 2)
        map_fn = getattr(backend, "map_uia_point_to_physical_screen", None)
        check_cx, check_cy = (
            map_fn(win.hwnd, cx, cy)
            if callable(map_fn)
            else (cx, cy)
        )
        win_bounds = getattr(win, "bounds", None)
        if isinstance(win_bounds, dict):
            wx = int(win_bounds.get("x") or 0)
            wy = int(win_bounds.get("y") or 0)
            ww = int(win_bounds.get("width") or 0)
            wh = int(win_bounds.get("height") or 0)
            if ww > 0 and wh > 0 and not (wx <= check_cx < wx + ww and wy <= check_cy < wy + wh):
                return False, "point_outside_boss_window"

        click_render = getattr(backend, "click_render_point_for_element", None)
        if callable(click_render):
            try:
                if renderer_only and isinstance(backend, Win32BossBackend):
                    ok = click_render(win.hwnd, element, (cx, cy), ignore_composition=True, require_renderer=True)
                    return bool(ok), "verified_renderer"
                try:
                    ok = bool(click_render(win.hwnd, element, (cx, cy), ignore_composition=True))
                except TypeError:
                    try:
                        ok = bool(click_render(win.hwnd, element, (cx, cy)))
                    except TypeError:
                        ok = bool(click_render(win.hwnd, element))
                if ok:
                    return True, "click_render_point_for_element"
            except Exception:
                pass

        if renderer_only:
            return False, "renderer_unavailable"
        click_el = getattr(backend, "click_element_point", None)
        if callable(click_el):
            try:
                try:
                    ok = bool(click_el(win.hwnd, element, (cx, cy)))
                except TypeError:
                    ok = bool(click_el(win.hwnd, element))
                if ok:
                    return True, "click_element_point"
            except Exception:
                pass

        return False, "bounds_click_unavailable"

    def _extract_live_recommend_header(
        self,
        recommend_doc: DocumentInfo | Any | None,
        *,
        walker: Any = None,
    ) -> dict[str, Any]:
        try:
            return self.extract_recommend_header(recommend_doc, walker=walker, use_cache=False)
        except TypeError:
            return self.extract_recommend_header(recommend_doc, walker=walker)

    def recommend_filter_stamp(self):
        """Read the live filter button, never a tab counter or a cached header."""
        frame = getattr(self.bound_layers, "recommend_frame", None)
        window = self.bound_window
        if not window or not frame or frame.is_offscreen:
            return None
        header = self._extract_live_recommend_header(frame)
        button = header.get("filter_button")
        title = str(header.get("current_job_title") or "").strip()
        count = header.get("filter_badge_count")
        if (not header.get("found") or not title or not _is_live_element(button)
                or _element_is_offscreen(button) or type(count) is not int or count < 0):
            return None
        return (window.pid, window.hwnd, title, count)

    def refresh_recommend_tab(self, target_job_title: str) -> bool:
        """Click only the 推荐 list item inside the live recommendation header."""
        layers = self.bound_layers
        if not layers or layers.active_module != "recommend" or not layers.recommend_frame:
            return False
        if self.extract_resume_overlay() is not None:
            return False
        header = self._extract_live_recommend_header(layers.recommend_frame)
        current = str(header.get("current_job_title") or "")
        if not header.get("found") or (target_job_title and not match_recommend_job_title(current, target_job_title)):
            return False
        tabs = [tab["element"] for tab in header.get("sub_tabs", [])
                if tab.get("name") == "推荐" and _is_live_element(tab.get("element"))
                and not _element_is_offscreen(tab["element"])]
        if len(tabs) != 1:
            return False
        return bool(self.dispatch_action_once(tabs[0]).get("ok"))

    def select_recommend_job(
        self,
        target_job_title: str,
        *,
        wait_cards_timeout_s: float = 5.0,
        poll_interval_s: float = 0.35,
        max_attempts: int = 3,
    ) -> dict[str, Any]:
        """Switch the BOSS「推荐」page top job selector to match ``target_job_title``."""
        target = " ".join(str(target_job_title or "").split()).strip()
        if not target:
            return {
                "ok": True,
                "switched": False,
                "already_selected": True,
                "reason": "no_target_job_specified",
                "current_job_title": "",
                "cards_count": 0,
            }

        monotonic_fn = getattr(self, "_monotonic", time.monotonic)
        sleep_fn = getattr(self, "_sleep", time.sleep)
        overall_started = monotonic_fn()
        total_attempts = max(1, int(max_attempts))
        last_reason = "recommend_frame_missing"
        last_current_title = ""
        last_open_route = ""
        tried_open_routes: list[str] = []

        @contextlib.contextmanager
        def _keep_maximized():
            # Limit recovery to the same window during one automated action.
            # Never unminimize a hidden window or maximize a user's normal window.
            win = getattr(self, "bound_window", None)
            hwnd = getattr(win, "hwnd", 0)
            backend = getattr(self, "backend", None)
            zoomed = getattr(backend, "visible_zoom_state", None)
            was_max = bool(hwnd and callable(zoomed) and zoomed(hwnd) is True)
            try:
                yield
            finally:
                if (was_max and getattr(self.bound_window, "hwnd", 0) == hwnd
                        and zoomed(hwnd) is False):
                    backend.maximize_window(hwnd)

        def _job_dispatch(element):
            with _keep_maximized():
                return self.dispatch_action(element)

        def _job_click(element, *, walker):
            with _keep_maximized():
                return self._click_element_bounds_safe(element, walker=walker, renderer_only=True)

        def _collect_extra_roots(primary_doc: Any) -> list[Any]:
            roots: list[Any] = []
            seen_el_ids: set[int] = set()
            if primary_doc is not None and getattr(primary_doc, "element", None) is not None:
                seen_el_ids.add(id(primary_doc.element))
            layers_now = getattr(self, "bound_layers", None)
            if layers_now is not None:
                ch = getattr(layers_now, "client_host", None)
                if ch is not None and getattr(ch, "element", None) is not None and id(ch.element) not in seen_el_ids:
                    seen_el_ids.add(id(ch.element))
                    roots.append(ch.element)
            for doc in (getattr(self, "bound_documents", None) or ()):
                doc_url = str(getattr(doc, "url", "") or "").lower()
                if "/c-resume" in doc_url or "/resume/" in doc_url:
                    continue
                el = getattr(doc, "element", None)
                if el is not None and id(el) not in seen_el_ids:
                    seen_el_ids.add(id(el))
                    roots.append(el)
            return roots

        def _option_sig(opt: dict[str, Any]) -> tuple[str, int, int, int, int]:
            ob = opt.get("bounds") or {}
            return (
                str(opt.get("label") or ""),
                int(ob.get("x") or 0),
                int(ob.get("y") or 0),
                int(ob.get("width") or 0),
                int(ob.get("height") or 0),
            )

        def _filter_pre_open_noise(
            opts: list[dict[str, Any]],
            noise_sigs: set[tuple[str, int, int, int, int]],
        ) -> list[dict[str, Any]]:
            if not opts or not noise_sigs:
                return opts
            filtered = [o for o in opts if _option_sig(o) not in noise_sigs]
            return filtered

        dd_state: dict[str, Any] = {"open": False, "hint": None}

        def _open_state(cur_rec_doc: Any, budget_s: float = 1.5) -> dict[str, Any]:
            """Time-bounded "is the dropdown popover mounted?" probe (search box / 调整顺序 footer)."""
            roots = [cur_rec_doc.element, *_collect_extra_roots(cur_rec_doc)]
            try:
                return detect_recommend_job_dropdown_open(
                    roots, walker=self._resolve_walker(), deadline=time.monotonic() + budget_s
                )
            except Exception:
                return {"open": False, "search": None, "order": None}

        def _anchor_options(cur_rec_doc: Any, hint: dict[str, Any], sel_el: Any) -> list[dict[str, Any]]:
            roots = [cur_rec_doc.element, *_collect_extra_roots(cur_rec_doc)]
            try:
                return extract_open_dropdown_options_by_anchor(
                    roots,
                    hint,
                    job_selector=sel_el,
                    walker=self._resolve_walker(),
                    deadline=time.monotonic() + 2.0,
                )
            except Exception:
                return []

        def _close_dropdown_safely() -> None:
            """Close an open-but-unreadable dropdown with Escape (never by toggling the selector)."""
            with contextlib.suppress(Exception):
                win_close = getattr(self, "bound_window", None)
                bg_esc = getattr(getattr(self, "backend", None), "send_escape_key_to_renderer", None)
                if win_close is not None and callable(bg_esc):
                    bg_esc(win_close.hwnd, all_renderers=True)
                    sleep_fn(0.2)
            dd_state["open"] = False

        def _poll_dropdown_options(
            cur_rec_doc: Any,
            sel_el: Any,
            cur_walker: Any,
            timeout_s: float,
            *,
            noise_sigs: set[tuple[str, int, int, int, int]] | None = None,
        ) -> tuple[list[dict[str, Any]], Any]:
            opts: list[dict[str, Any]] = []
            deadline = monotonic_fn() + max(0.2, float(timeout_s))
            active_doc = cur_rec_doc
            active_noise = noise_sigs or set()
            while True:
                sleep_fn(min(0.22, max(0.05, poll_interval_s)))
                extra = _collect_extra_roots(active_doc)
                opts = _filter_pre_open_noise(
                    extract_recommend_job_dropdown_options(
                        active_doc.element,
                        job_selector=sel_el,
                        walker=cur_walker,
                        extra_roots=extra,
                        deadline=time.monotonic() + 2.5,
                    ),
                    active_noise,
                )
                if not opts:
                    try:
                        self.detect_state(ax_timeout_s=0.3)
                        refreshed_layers = getattr(self, "bound_layers", None)
                        if refreshed_layers is not None and refreshed_layers.recommend_frame is not None:
                            active_doc = refreshed_layers.recommend_frame
                            extra2 = _collect_extra_roots(active_doc)
                            opts = _filter_pre_open_noise(
                                extract_recommend_job_dropdown_options(
                                    active_doc.element,
                                    job_selector=sel_el,
                                    walker=cur_walker,
                                    extra_roots=extra2,
                                    deadline=time.monotonic() + 2.5,
                                ),
                                active_noise,
                            )
                    except Exception:
                        pass
                if not opts:
                    # The popover may be mounted even though the selector-relative reader saw nothing
                    # (mixed DPI / secondary display): read it by its own anchors instead of re-clicking.
                    hint = _open_state(active_doc, 1.2)
                    dd_state["hint"] = hint
                    dd_state["open"] = bool(hint.get("open"))
                    if dd_state["open"]:
                        opts = _filter_pre_open_noise(_anchor_options(active_doc, hint, sel_el), active_noise)
                if opts:
                    dd_state["open"] = True
                if opts or monotonic_fn() >= deadline:
                    break
            return opts, active_doc

        def _find_inner_selector_triggers(sel_el: Any, cur_title: str, cur_walker: Any) -> list[Any]:
            triggers: list[Any] = []
            if not _is_live_element(sel_el):
                return triggers
            for desc in iter_raw_descendants(sel_el, walker=cur_walker, max_nodes=40):
                if desc is sel_el:
                    continue
                ct = _element_control_type(desc)
                if ct not in (CT_TEXT, CT_GROUP, CT_BUTTON):
                    continue
                b = _element_bounds(desc)
                if b["width"] <= 0 or b["height"] <= 0:
                    continue
                nm = " ".join(_element_name(desc).split()).strip()
                if cur_title and nm and (nm == cur_title or cur_title.startswith(nm) or nm in cur_title):
                    triggers.insert(0, desc)
                elif ct in (CT_BUTTON, CT_GROUP) and b["width"] >= 16:
                    triggers.append(desc)
            return triggers[:2]

        for attempt in range(1, total_attempts + 1):
            walker = self._resolve_walker()
            # Pre-switch hygiene: dismiss any residual resume detail or rejection overlay
            # that could steal clicks or obscure headerWrap right after greeting a candidate.
            with contextlib.suppress(Exception):
                layers_pre = getattr(self, "bound_layers", None)
                if layers_pre is not None and getattr(layers_pre, "resume_frame", None) is not None:
                    close_resume = getattr(self, "close_resume_detail", None)
                    if callable(close_resume):
                        close_resume()
                elif callable(getattr(self, "has_resume_rejection_prompt", None)) and self.has_resume_rejection_prompt():
                    win_pre = getattr(self, "bound_window", None)
                    bg_esc = getattr(getattr(self, "backend", None), "send_escape_key_to_renderer", None)
                    if win_pre is not None and callable(bg_esc):
                        bg_esc(win_pre.hwnd, all_renderers=True)
                        sleep_fn(0.15)
            if attempt > 1:
                # Progressive recovery: re-navigate / refresh the Recommend page to obtain fresh UIA handles
                try:
                    nav_res = self.ensure_recommend_page(
                        timeout_s=max(3.0, float(wait_cards_timeout_s)),
                        poll_interval_s=poll_interval_s,
                        wait_for_cards=False,
                        force_refresh=True,
                    )
                except TypeError:
                    nav_res = self.ensure_recommend_page(
                        timeout_s=max(3.0, float(wait_cards_timeout_s)),
                        poll_interval_s=poll_interval_s,
                        wait_for_cards=False,
                    )
                except Exception as exc:
                    last_reason = f"recommend_refresh_failed:{exc}"
                    continue
                if isinstance(nav_res, dict) and str(nav_res.get("state") or "workbench_ready") != "workbench_ready":
                    return {
                        "ok": False,
                        "switched": False,
                        "already_selected": False,
                        "reason": str(nav_res.get("reason") or f"boss_not_ready:{nav_res.get('state')}"),
                        "current_job_title": last_current_title,
                        "cards_count": 0,
                        "attempts": attempt,
                    }

            layers = getattr(self, "bound_layers", None)
            rec_doc = layers.recommend_frame if layers is not None else None
            if rec_doc is None or not _is_live_element(rec_doc.element):
                try:
                    state_info = self.detect_state(ax_timeout_s=0.4)
                except Exception as exc:
                    last_reason = f"detect_state_failed:{exc}"
                    continue
                if isinstance(state_info, dict) and str(state_info.get("state") or "workbench_ready") != "workbench_ready":
                    return {
                        "ok": False,
                        "switched": False,
                        "already_selected": False,
                        "reason": f"boss_not_ready:{state_info.get('state')}",
                        "current_job_title": last_current_title,
                        "cards_count": 0,
                        "attempts": attempt,
                    }
                layers = getattr(self, "bound_layers", None)
                rec_doc = layers.recommend_frame if layers is not None else None
                if rec_doc is None or rec_doc.element is None:
                    last_reason = "recommend_frame_missing"
                    continue

            hdr = self._extract_live_recommend_header(rec_doc, walker=walker)
            current_title = str(hdr.get("current_job_title") or "")
            if current_title:
                last_current_title = current_title
            if current_title and match_recommend_job_title(current_title, target) > 0:
                cards = self.extract_recommend_cards(rec_doc, walker=walker)
                return {
                    "ok": True,
                    "switched": False,
                    "already_selected": True,
                    "reason": "already_selected",
                    "current_job_title": current_title,
                    "cards_count": len(cards),
                    "attempts": attempt,
                }

            selector_el = hdr.get("job_selector")
            if not _is_live_element(selector_el):
                # Discard stale layer binding once and re-enumerate live header before giving up this round
                with contextlib.suppress(Exception):
                    state_info = self.detect_state(ax_timeout_s=0.4)
                    if isinstance(state_info, dict) and str(state_info.get("state") or "workbench_ready") != "workbench_ready":
                        return {
                            "ok": False,
                            "switched": False,
                            "already_selected": False,
                            "reason": f"boss_not_ready:{state_info.get('state')}",
                            "current_job_title": last_current_title,
                            "cards_count": 0,
                            "attempts": attempt,
                        }
                    layers = getattr(self, "bound_layers", None)
                    rec_doc = layers.recommend_frame if layers is not None else rec_doc
                    if rec_doc is not None and rec_doc.element is not None:
                        hdr = self._extract_live_recommend_header(rec_doc, walker=walker)
                        current_title = str(hdr.get("current_job_title") or current_title)
                        if current_title:
                            last_current_title = current_title
                        selector_el = hdr.get("job_selector")
                if not _is_live_element(selector_el):
                    last_reason = "job_selector_not_found"
                    continue

            def _pick_best_option(opts: list[dict[str, Any]]) -> dict[str, Any] | None:
                chosen: dict[str, Any] | None = None
                chosen_rank: tuple[int, int, int] = (0, 0, 0)
                for opt in opts:
                    score = match_recommend_job_title(opt["label"], target)
                    if score <= 0 or opt.get("is_closed") or opt.get("is_pending"):
                        continue
                    rank = (score, 0 if opt.get("is_closed") else 1, 0 if opt.get("is_pending") else 1)
                    if rank > chosen_rank:
                        chosen_rank = rank
                        chosen = opt
                return chosen

            def _fresh_option(doc):
                if doc is None or not _is_live_element(doc.element):
                    return None
                fresh_walker = self._resolve_walker()
                live_selector = self._extract_live_recommend_header(doc, walker=fresh_walker).get("job_selector")
                if not _is_live_element(live_selector):
                    return None
                choices = extract_recommend_job_dropdown_options(
                    doc.element, job_selector=live_selector, walker=fresh_walker,
                    extra_roots=_collect_extra_roots(doc), deadline=time.monotonic() + 1.2,
                )
                picked = _pick_best_option(_filter_pre_open_noise(choices, pre_open_noise_sigs))
                if picked is None:
                    hint = _open_state(doc, 1.0)
                    if hint.get("open"):
                        choices = _anchor_options(doc, hint, live_selector)
                        picked = _pick_best_option(_filter_pre_open_noise(choices, pre_open_noise_sigs))
                return picked

            def _page_dropdown_for_target(
                opts: list[dict[str, Any]],
                cur_rec_doc: Any,
                sel_el: Any,
                cur_walker: Any,
            ) -> tuple[list[dict[str, Any]], Any, dict[str, Any] | None]:
                win_dd = getattr(self, "bound_window", None)
                wheel = getattr(getattr(self, "backend", None), "scroll_render_point_wheel", None)
                if win_dd is None or not callable(wheel):
                    return opts, cur_rec_doc, None

                def _key(o: dict[str, Any]) -> str:
                    return " ".join(str(o.get("label") or "").split()).strip()

                seen = {_key(o) for o in opts}
                merged_opts = list(opts)
                cur_opts = list(opts)
                stagnant = 0
                for page_no in range(24):
                    anchor = (cur_opts[-1].get("bounds") or {}) if cur_opts else {}
                    if int(anchor.get("width") or 0) <= 0 or int(anchor.get("height") or 0) <= 0:
                        break
                    cx = int(anchor["x"]) + int(anchor["width"]) // 2
                    cy = int(anchor["y"]) + int(anchor["height"]) // 2
                    w_res = wheel(win_dd.hwnd, cx, cy, delta=-120, notches=3)
                    if not isinstance(w_res, dict) or not w_res.get("ok"):
                        break
                    sleep_fn(min(0.35, 0.14 + 0.01 * page_no))
                    cur_opts = _filter_pre_open_noise(
                        extract_recommend_job_dropdown_options(
                            cur_rec_doc.element,
                            job_selector=sel_el,
                            walker=cur_walker,
                            extra_roots=_collect_extra_roots(cur_rec_doc),
                            deadline=time.monotonic() + 2.5,
                        ),
                        pre_open_noise_sigs,
                    )
                    fresh = [o for o in cur_opts if _key(o) and _key(o) not in seen]
                    if not fresh:
                        # Re-bind live handles once (the list re-renders while it scrolls) before
                        # concluding the page added nothing.
                        with contextlib.suppress(Exception):
                            self.detect_state(ax_timeout_s=0.3)
                            layers_pg = getattr(self, "bound_layers", None)
                            if layers_pg is not None and layers_pg.recommend_frame is not None:
                                cur_rec_doc = layers_pg.recommend_frame
                        hint_pg = _open_state(cur_rec_doc, 1.0)
                        if hint_pg.get("open"):
                            cur_opts = _filter_pre_open_noise(
                                extract_recommend_job_dropdown_options(
                                    cur_rec_doc.element,
                                    job_selector=sel_el,
                                    walker=cur_walker,
                                    extra_roots=_collect_extra_roots(cur_rec_doc),
                                    deadline=time.monotonic() + 2.5,
                                ),
                                pre_open_noise_sigs,
                            ) or _anchor_options(cur_rec_doc, hint_pg, sel_el)
                    if not cur_opts:
                        break
                    fresh = [o for o in cur_opts if _key(o) and _key(o) not in seen]
                    for o in fresh:
                        seen.add(_key(o))
                        merged_opts.append(o)
                    picked = _pick_best_option(cur_opts)
                    if picked is not None:
                        return merged_opts, cur_rec_doc, picked
                    stagnant = 0 if fresh else stagnant + 1
                    if stagnant >= 2:
                        break
                return merged_opts, cur_rec_doc, None
            # Snapshot pre-open candidates BEFORE clicking selector_el so pre-existing page widgets
            # (banners/notices/drawers) can never masquerade as an opened dropdown and skip open_route.
            pre_open_options = extract_recommend_job_dropdown_options(
                rec_doc.element,
                job_selector=selector_el,
                walker=walker,
                extra_roots=_collect_extra_roots(rec_doc),
                deadline=time.monotonic() + 2.5,
            )
            attempt_budget_deadline = monotonic_fn() + 20.0
            dd_state["open"] = False
            pre_open_noise_sigs: set[tuple[str, int, int, int, int]] = set()
            open_ok = False
            open_route = "uia"
            open_err: Exception | None = None
            options: list[dict[str, Any]] = []

            if pre_open_options:
                if _pick_best_option(pre_open_options) is not None:
                    open_ok = True
                    open_route = "already_open"
                    tried_open_routes.append(f"a{attempt}:already_open")
                    options = pre_open_options
                elif current_title and any(
                    match_recommend_job_title(str(o.get("label") or ""), current_title) > 0
                    for o in pre_open_options
                ):
                    # Dropdown is already genuinely open (contains current job), keep as real options
                    open_ok = True
                    open_route = "already_open"
                    tried_open_routes.append(f"a{attempt}:already_open")
                    options = pre_open_options
                else:
                    # Options below the selector that match neither target nor current job: they are
                    # either page noise or a genuinely open dropdown.  The popover anchors decide —
                    # an open dropdown must never be treated as noise (that read as 'empty' forever).
                    pre_hint = _open_state(rec_doc, 1.5)
                    if pre_hint.get("open"):
                        dd_state["open"] = True
                        open_ok = True
                        open_route = "already_open"
                        tried_open_routes.append(f"a{attempt}:already_open")
                        options = pre_open_options
                    else:
                        pre_open_noise_sigs = {_option_sig(o) for o in pre_open_options}
            else:
                # Nothing readable yet: if the popover is nevertheless mounted (a previous click opened
                # it), read it by anchors instead of clicking the selector again (which would close it).
                pre_hint = _open_state(rec_doc, 1.5)
                if pre_hint.get("open"):
                    anchor_opts = _anchor_options(rec_doc, pre_hint, selector_el)
                    if anchor_opts:
                        dd_state["open"] = True
                        open_ok = True
                        open_route = "already_open_anchor"
                        tried_open_routes.append(f"a{attempt}:already_open_anchor")
                        options = anchor_opts
                    else:
                        _close_dropdown_safely()

            if not options:
                # Open top job selector dropdown with multi-strategy escalation:
                # 1) UIA Invoke/Legacy (with stale-handle rebind)
                # 2) If UIA succeeded silently yet dropdown options are still empty -> safe mixed-DPI bounds/render click
                # 3) If still empty -> inner title/arrow trigger click inside job_selector
                try:
                    _job_dispatch(selector_el)
                    open_ok = True
                    tried_open_routes.append(f"a{attempt}:uia")
                except Exception as exc:
                    open_err = exc
                    if self._is_uia_stale_or_dispatch_error(exc):
                        # Discard stale UIA refs, re-bind window & recommend_frame, re-enumerate live header
                        try:
                            state_info = self.detect_state(ax_timeout_s=0.4)
                        except Exception:
                            state_info = None
                        if isinstance(state_info, dict) and str(state_info.get("state") or "workbench_ready") != "workbench_ready":
                            return {
                                "ok": False,
                                "switched": False,
                                "already_selected": False,
                                "reason": f"boss_not_ready:{state_info.get('state')}",
                                "current_job_title": last_current_title,
                                "cards_count": 0,
                                "attempts": attempt,
                                "open_route": open_route,
                                "tried_open_routes": list(tried_open_routes),
                                "option_route": "",
                                "elapsed_s": round(monotonic_fn() - overall_started, 3),
                            }
                        layers = getattr(self, "bound_layers", None)
                        fresh_rec_doc = layers.recommend_frame if layers is not None else None
                        if fresh_rec_doc is not None and fresh_rec_doc.element is not None:
                            rec_doc = fresh_rec_doc
                            walker = self._resolve_walker()
                            hdr_fresh = self._extract_live_recommend_header(rec_doc, walker=walker)
                            fresh_title = str(hdr_fresh.get("current_job_title") or "")
                            if fresh_title:
                                current_title = fresh_title
                                last_current_title = fresh_title
                                if match_recommend_job_title(fresh_title, target) > 0:
                                    cards = self.extract_recommend_cards(rec_doc, walker=walker)
                                    return {
                                        "ok": True,
                                        "switched": False,
                                        "already_selected": True,
                                        "reason": "already_selected",
                                        "current_job_title": fresh_title,
                                        "cards_count": len(cards),
                                        "attempts": attempt,
                                        "open_route": "",
                                        "option_route": "",
                                        "elapsed_s": round(monotonic_fn() - overall_started, 3),
                                    }
                            fresh_selector = hdr_fresh.get("job_selector")
                            if _is_live_element(fresh_selector):
                                selector_el = fresh_selector
                                try:
                                    _job_dispatch(selector_el)
                                    open_ok = True
                                    open_route = "uia_rebind"
                                    tried_open_routes.append(f"a{attempt}:uia_rebind")
                                except Exception as exc2:
                                    open_err = exc2
                                    if self._is_uia_stale_or_dispatch_error(exc2):
                                        clicked, click_route = _job_click(selector_el, walker=walker)
                                        if clicked:
                                            open_ok = True
                                            open_route = f"bounds_fallback:{click_route}"
                                            tried_open_routes.append(f"a{attempt}:{open_route}")
                            elif _is_live_element(selector_el):
                                clicked, click_route = _job_click(selector_el, walker=walker)
                                if clicked:
                                    open_ok = True
                                    open_route = f"bounds_fallback:{click_route}"
                                    tried_open_routes.append(f"a{attempt}:{open_route}")

                if not open_ok:
                    last_reason = f"job_selector_open_failed:{open_err}"
                    continue

                options, rec_doc = _poll_dropdown_options(
                    rec_doc, selector_el, walker, 0.9, noise_sigs=pre_open_noise_sigs
                )

                # Strategy 2: UIA Invoke on outer CT_GROUP often returns S_OK without opening Vue/BOSS dropdown.
                # Escalate immediately to verified mixed-DPI bounds/render click on job_selector!
                if not options and not open_route.startswith("bounds_fallback") and not dd_state["open"]:
                    clicked, click_route = _job_click(selector_el, walker=walker)
                    if clicked:
                        open_route = f"bounds_after_empty:{click_route}"
                        tried_open_routes.append(f"a{attempt}:{open_route}")
                        options, rec_doc = _poll_dropdown_options(
                            rec_doc, selector_el, walker, 0.9, noise_sigs=pre_open_noise_sigs
                        )

                # Strategy 3: Click inner title text / arrow button inside job_selector.
                # Never click while the popover is already mounted (a click would close it) and never
                # past the per-attempt time budget.
                if not options and dd_state["open"]:
                    # A mounted popup can finish rendering after the first UIA snapshot.
                    options, rec_doc = _poll_dropdown_options(
                        rec_doc, selector_el, walker, 1.8, noise_sigs=pre_open_noise_sigs
                    )
                    if not options:
                        last_reason = "job_selector_dropdown_empty"
                        _close_dropdown_safely()
                        continue
                if not options:
                    inner_triggers = _find_inner_selector_triggers(selector_el, current_title, walker)
                    for idx_t, trig in enumerate(inner_triggers):
                        if monotonic_fn() >= attempt_budget_deadline:
                            break
                        if idx_t > 0:
                            hint_now = _open_state(rec_doc, 1.0)
                            if hint_now.get("open"):
                                dd_state["open"] = True
                                options = _anchor_options(rec_doc, hint_now, selector_el)
                                if options:
                                    open_route = "already_open_anchor"
                                    break
                                _close_dropdown_safely()
                                break
                        trig_ok = False
                        trig_route = ""
                        clicked, click_route = _job_click(trig, walker=walker)
                        if clicked:
                            trig_ok = True
                            trig_route = f"inner_bounds_{idx_t}:{click_route}"
                        else:
                            with contextlib.suppress(Exception):
                                _job_dispatch(trig)
                                trig_ok = True
                                trig_route = f"inner_uia_{idx_t}"
                        if trig_ok:
                            open_route = trig_route
                            tried_open_routes.append(f"a{attempt}:{trig_route}")
                            options, rec_doc = _poll_dropdown_options(
                                rec_doc, selector_el, walker, 0.8, noise_sigs=pre_open_noise_sigs
                            )
                            if options:
                                break

            last_open_route = open_route
            if not options:
                last_reason = "job_selector_dropdown_empty"
                continue

            option_labels = [
                " ".join(str(o.get("label") or "").split()).strip()[:120]
                for o in options[:20]
                if str(o.get("label") or "").strip()
            ]
            best_opt = _pick_best_option(options)
            if best_opt is None:
                hint = _open_state(rec_doc, 1.0)
                if hint.get("open"):
                    anchored = _filter_pre_open_noise(_anchor_options(rec_doc, hint, selector_el), pre_open_noise_sigs)
                    if anchored:
                        options = anchored
                        best_opt = _pick_best_option(anchored)
            if best_opt is None and options:
                # Long dropdowns (6–12+ jobs) only render the first screen: page it with background
                # wheel notches (zero focus steal) until the target shows up or the list ends.
                options, rec_doc, best_opt = _page_dropdown_for_target(options, rec_doc, selector_el, walker)
                option_labels = [
                    " ".join(str(o.get("label") or "").split()).strip()[:120]
                    for o in options[:40]
                    if str(o.get("label") or "").strip()
                ]
            if best_opt is None:
                # Close dropdown cleanly before returning (Escape first, then selector toggle fallback)
                closed_dropdown = False
                with contextlib.suppress(Exception):
                    win_close = getattr(self, "bound_window", None)
                    bg_esc = getattr(getattr(self, "backend", None), "send_escape_key_to_renderer", None)
                    if win_close is not None and callable(bg_esc):
                        bg_esc(win_close.hwnd, all_renderers=True)
                        closed_dropdown = True
                if not closed_dropdown:
                    try:
                        _job_dispatch(selector_el)
                    except Exception:
                        with contextlib.suppress(Exception):
                            _job_click(selector_el, walker=walker)
                return {
                    "ok": False,
                    "switched": False,
                    "already_selected": False,
                    "reason": "target_job_not_in_dropdown",
                    "target_job_title": target,
                    "current_job_title": current_title,
                    "options_count": len(options),
                    "option_labels": option_labels,
                    "cards_count": 0,
                    "attempts": attempt,
                    "open_route": open_route,
                    "tried_open_routes": list(tried_open_routes),
                    "option_route": "",
                    "elapsed_s": round(monotonic_fn() - overall_started, 3),
                }

            prev_cards = self.extract_recommend_cards(rec_doc, walker=walker)
            prev_first_texts = tuple(prev_cards[0].texts[:4]) if prev_cards else ()

            opt_ok = False
            option_route = "uia"
            opt_err: Exception | None = None
            try:
                _job_dispatch(best_opt["element"])
                opt_ok = True
            except Exception as exc:
                opt_err = exc
                if self._is_uia_stale_or_dispatch_error(exc):
                    with contextlib.suppress(Exception):
                        self.detect_state(ax_timeout_s=0.35)
                    layers_opt = getattr(self, "bound_layers", None)
                    if layers_opt is not None and layers_opt.recommend_frame is not None:
                        rec_doc = layers_opt.recommend_frame
                    fresh_best = _fresh_option(rec_doc)
                    if fresh_best is not None:
                        best_opt = fresh_best
                        try:
                            _job_dispatch(best_opt["element"])
                            opt_ok = True
                            option_route = "uia_rebind"
                        except Exception as exc2:
                            opt_err = exc2
                            if self._is_uia_stale_or_dispatch_error(exc2):
                                clicked, click_route = _job_click(
                                    best_opt["element"], walker=self._resolve_walker()
                                )
                                if clicked:
                                    opt_ok = True
                                    option_route = f"bounds_fallback:{click_route}"

            if not opt_ok:
                last_reason = f"job_option_click_failed:{opt_err}"
                continue

            # Wait for header confirmation and refreshed candidate cards to render
            switch_started = monotonic_fn()
            switch_deadline = switch_started + max(0.8, float(wait_cards_timeout_s))
            min_refresh_settle_s = min(1.0, max(0.35, float(wait_cards_timeout_s) * 0.25))
            new_title = current_title
            cards_count = 0
            header_matched = False
            tried_option_bounds_fallback = option_route.startswith("bounds_fallback")

            while True:
                sleep_fn(min(max(0.05, float(poll_interval_s)), max(0.05, switch_deadline - monotonic_fn())))
                self.detect_state(ax_timeout_s=0.35)
                layers = getattr(self, "bound_layers", None)
                rec_doc = layers.recommend_frame if layers is not None else None
                new_title = ""
                header_matched = False
                if rec_doc is not None and rec_doc.element is not None:
                    hdr2 = self._extract_live_recommend_header(rec_doc, walker=walker)
                    new_title = str(hdr2.get("current_job_title") or "")
                    cards2 = self.extract_recommend_cards(rec_doc, walker=walker)
                    cards_count = len(cards2)
                    header_matched = bool(new_title and match_recommend_job_title(new_title, target) > 0)
                    first_changed = (
                        bool(cards2)
                        and (not prev_first_texts or tuple(cards2[0].texts[:4]) != prev_first_texts)
                    )
                    elapsed = monotonic_fn() - switch_started
                    if header_matched and cards_count > 0 and (first_changed or elapsed >= min_refresh_settle_s):
                        break
                    # If UIA dispatch on option didn't flip the header after 1.1s, try verified bounds click once
                    if not header_matched and not tried_option_bounds_fallback and elapsed >= 1.1:
                        tried_option_bounds_fallback = True
                        # The dropdown re-renders its option nodes after the first click.  Rebind
                        # the target option before falling back to coordinates, otherwise the old
                        # UIA node can remain valid-looking but point at no clickable item.
                        fresh_best = None
                        with contextlib.suppress(Exception):
                            layers_fb = getattr(self, "bound_layers", None)
                            live_doc_fb = layers_fb.recommend_frame if layers_fb is not None else rec_doc
                            fresh_best = _fresh_option(live_doc_fb)
                        click_target = fresh_best.get("element") if fresh_best else None
                        if _is_live_element(click_target):
                            clicked_fb, route_fb = _job_click(
                                click_target, walker=self._resolve_walker()
                            )
                            if clicked_fb:
                                option_route = f"bounds_after_no_flip:{route_fb}"
                if monotonic_fn() >= switch_deadline:
                    break

            if new_title:
                last_current_title = new_title
            if not new_title or not header_matched:
                last_reason = f"job_switch_not_confirmed:current={new_title}"
                continue

            return {
                "ok": True,
                "switched": True,
                "already_selected": False,
                "reason": "switched",
                "previous_job_title": current_title,
                "current_job_title": new_title,
                "selected_option": str(best_opt["label"]),
                "match_score": match_recommend_job_title(str(best_opt["label"]), target),
                "options_count": len(options),
                "cards_count": cards_count,
                "elapsed_s": round(monotonic_fn() - overall_started, 3),
                "attempts": attempt,
                "open_route": open_route,
                "tried_open_routes": list(tried_open_routes),
                "option_route": option_route,
            }

        return {
            "ok": False,
            "switched": False,
            "already_selected": False,
            "reason": last_reason,
            "target_job_title": target,
            "current_job_title": last_current_title,
            "options_count": 0,
            "cards_count": 0,
            "attempts": total_attempts,
            "open_route": last_open_route,
            "tried_open_routes": list(tried_open_routes),
            "elapsed_s": round(monotonic_fn() - overall_started, 3),
        }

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

    def current_display_info(self) -> tuple[str, str]:
        """Return ``('secondary', '副屏')`` or ``('primary', '主屏')`` for clear logging."""
        if self.is_on_secondary_display():
            return "secondary", "副屏"
        return "primary", "主屏"

    def has_resume_rejection_prompt(self) -> bool:
        """Identify the BOSS reason prompt without touching any of its controls."""
        layers = getattr(self, "bound_layers", None)
        if layers is None:
            return False
        walker = self._resolve_walker(None)

        def contains_prompt(root, *, walker, skip_nested_docs: bool = False):
            # Modal rejection prompts never live inside the heavy recommend-list or headerWrap subtrees;
            # walking the live RawViewWalker directly avoids copying 14+ cards via BuildUpdatedCache.
            def _skip(n: Any) -> bool:
                if _element_automation_id(n) in ("recommend-list", "headerWrap"):
                    return True
                if skip_nested_docs and n is not root and _element_control_type(n) == CT_DOCUMENT:
                    return True
                return False

            labels = {
                re.sub(r"[\s，,。]", "", _element_name(node))
                for node in iter_raw_descendants(
                    root,
                    walker=walker,
                    max_nodes=320,
                    skip_subtree=_skip,
                )
                if _element_control_type(node) in (CT_TEXT, CT_GROUP) and not _element_is_offscreen(node)
            }
            for subtitle in ("推荐更合适牛人", "推荐更合适的牛人"):
                if f"选择原因{subtitle}" in labels or {"选择原因", subtitle} <= labels:
                    return True
            return False

        docs_to_scan = (
            (layers.recommend_frame, False),
            (layers.client_host, True),
            (layers.resume_frame, False),
        )
        return any(
            contains_prompt(doc.element, walker=walker, skip_nested_docs=skip_docs)
            for doc, skip_docs in docs_to_scan
            if doc is not None and not doc.is_offscreen and _is_live_element(doc.element)
        )

    def _scan_recommend_filter_panel(self, rec_root: Any, *, walker: Any = None) -> dict[str, Any]:
        """Scan open BOSS Recommend「筛选」panel controls and isolate the two age handles from click options."""
        w = self._resolve_walker(walker)
        section_headers: dict[str, dict[str, Any]] = {}
        clear_btn: Any = None
        confirm_btn: Any = None
        vip_popup_close: Any = None
        vip_popup_detected = False

        section_key_patterns: tuple[tuple[str, re.Pattern[str]], ...] = (
            ("gender", re.compile(r"^性别(?:\s*[\[【(（].*?[\]】)）])?$")),
            ("age", re.compile(r"^年龄(?:\s*[\[【(（].*?[\]】)）])?$")),
            ("activity", re.compile(r"^活跃度(?:\s*[\[【(（].*?[\]】)）])?$")),
            ("education", re.compile(r"^学历(?:要求)?(?:\s*[\[【(（].*?[\]】)）])?$")),
            ("salary_range", re.compile(r"^薪资(?:待遇)?(?:\s*[\[【(（].*?[\]】)）])?$")),
            ("experience", re.compile(r"^(?:工作)?经验(?:要求)?(?:\s*[\[【(（].*?[\]】)）])?$")),
            ("intention", re.compile(r"^求职意向(?:\s*[\[【(（].*?[\]】)）])?$")),
        )
        vip_hint_re = re.compile(r"(?:开通|升级|购买).{0,10}(?:VIP|vip|会员|权益)|(?:VIP|vip|专享)权益|会员专享")
        vip_close_labels = frozenset({"关闭", "取消", "我知道了", "知道了", "暂不开通", "以后再说", "×", "✕", "✖"})

        scroll_targets = {}
        age_nodes = []
        all_nodes: list[tuple[Any, int, str, dict[str, int], str]] = []
        for node in iter_raw_descendants(
            rec_root,
            walker=w,
            max_nodes=1400,
            skip_subtree=lambda n: _element_automation_id(n) == "recommend-list",
        ):
            ct = _element_control_type(node)
            if ct == CT_SLIDER:
                if not _element_is_offscreen(node):
                    age_nodes.append(node)
                continue
            nm = " ".join(_element_name(node).split()).strip()
            if _element_is_offscreen(node):
                # Keep scroll anchors only. Never dispatch clicks on clipped controls.
                if nm:
                    scroll_targets.setdefault(nm, node)
                    for key, pattern in section_key_patterns:
                        if key in ("education", "salary_range") and pattern.match(nm):
                            scroll_targets.setdefault(key, node)
                continue
            b = _element_bounds(node)
            cls = _element_class_name(node)
            all_nodes.append((node, ct, nm, b, cls))
            if nm and vip_hint_re.search(nm):
                vip_popup_detected = True
            for sec_key, sec_pat in section_key_patterns:
                if nm and sec_pat.match(nm) and sec_key not in section_headers:
                    section_headers[sec_key] = {"node": node, "bounds": b, "label": nm}
            if ct in (CT_BUTTON, CT_GROUP, CT_HYPERLINK, CT_TEXT):
                if nm in ("清除", "重置") and clear_btn is None:
                    clear_btn = node
                elif nm == "确定" and confirm_btn is None:
                    confirm_btn = node

        # Also check client_host for top-level VIP paywall modal if triggered outside iframe
        layers = getattr(self, "bound_layers", None)
        host_doc = layers.client_host if layers is not None else None
        scan_roots_for_vip = [rec_root]
        if host_doc is not None and _is_live_element(host_doc.element):
            scan_roots_for_vip.append(host_doc.element)
        for v_root in scan_roots_for_vip:
            for v_node in iter_raw_descendants(
                v_root,
                walker=w,
                max_nodes=450,
                skip_subtree=lambda n: _element_control_type(n) == CT_DOCUMENT or _element_automation_id(n) == "recommend-list",
            ):
                if _element_is_offscreen(v_node):
                    continue
                v_nm = " ".join(_element_name(v_node).split()).strip()
                v_cls = set(_element_class_name(v_node).split())
                v_ct = _element_control_type(v_node)
                if v_nm and vip_hint_re.search(v_nm):
                    vip_popup_detected = True
                if vip_popup_detected and vip_popup_close is None:
                    if v_ct in (CT_BUTTON, CT_GROUP, CT_HYPERLINK) and (
                        v_nm in vip_close_labels or bool(v_cls & {"close", "close-btn", "boss-popup__close", "dialog-close"})
                    ) and v_nm not in FORBIDDEN_DESTRUCTIVE_NAMES:
                        vip_popup_close = v_node

        panel_open = bool(confirm_btn is not None and len(section_headers) >= 2)
        # Only the previous-filter banner may authorize this click. A standalone
        # “应用” elsewhere in the recommendation document is unrelated.
        previous_prompt = next((box for _, _, text, box, _ in all_nodes
                                if re.fullmatch(r"(?:是否)?(?:应用|沿用|使用)上次的?筛选条件[?？]?",
                                                "".join(text.split()))), None)
        previous_button = None
        if panel_open and previous_prompt is not None:
            for el, kind, label, box, _ in all_nodes:
                if label not in ("应用", "沿用", "使用") or kind not in (CT_BUTTON, CT_TEXT, CT_GROUP, CT_HYPERLINK):
                    continue
                if not _element_prop(el, "CurrentIsEnabled", True):
                    continue
                if _bounds_available(previous_prompt) and _bounds_available(box):
                    if (box["x"] <= previous_prompt["x"] or
                            box["y"] > previous_prompt["y"] + previous_prompt["height"] or
                            previous_prompt["y"] > box["y"] + box["height"]):
                        continue
                previous_button = el
                if kind == CT_BUTTON:
                    break
        if clear_btn is not None and _element_control_type(clear_btn) == CT_TEXT:
            with contextlib.suppress(Exception):
                p = w.GetParentElement(clear_btn)
                if _is_live_element(p) and _element_control_type(p) in (CT_BUTTON, CT_GROUP, CT_HYPERLINK):
                    clear_btn = p
        if confirm_btn is not None and _element_control_type(confirm_btn) == CT_TEXT:
            with contextlib.suppress(Exception):
                p = w.GetParentElement(confirm_btn)
                if _is_live_element(p) and _element_control_type(p) in (CT_BUTTON, CT_GROUP, CT_HYPERLINK):
                    confirm_btn = p

        # Partition option nodes into sections by vertical Y band (with DOM subtree fallback when mock bounds are 0)
        ordered_secs = sorted(
            [(k, info["bounds"]["y"], info["node"]) for k, info in section_headers.items()],
            key=lambda it: it[1],
        )
        has_y_bands = len(ordered_secs) >= 2 and len({y for _, y, _ in ordered_secs if y != 0}) >= 2

        options_by_section: dict[str, dict[str, dict[str, Any]]] = {
            "gender": {},
            "activity": {},
            "education": {},
            "salary_range": {},
        }
        unique_label_to_sec = {
            "男": "gender",
            "女": "gender",
            "刚刚活跃": "activity",
            "今日活跃": "activity",
            "3日内活跃": "activity",
            "本周活跃": "activity",
            "本月活跃": "activity",
            "初中及以下": "education",
            "中专/中技": "education",
            "高中": "education",
            "大专": "education",
            "本科": "education",
            "硕士": "education",
            "博士": "education",
            "3K以下": "salary_range",
            "3-5K": "salary_range",
            "5-10K": "salary_range",
            "10-20K": "salary_range",
            "20-50K": "salary_range",
            "50K以上": "salary_range",
        }

        for node, ct, nm, b, cls in all_nodes:
            if not nm or ct not in (CT_BUTTON, CT_LIST_ITEM, CT_CHECKBOX, CT_RADIO_BUTTON, CT_GROUP, CT_TEXT, CT_HYPERLINK):
                continue
            clean_opt = re.sub(r"\s*(?:VIP|vip|皇冠|专享)$", "", nm).strip()
            target_sec = ""
            if has_y_bands and b["height"] > 0:
                ny = b["y"]
                for idx_s, (s_key, s_y, _) in enumerate(ordered_secs):
                    next_y = ordered_secs[idx_s + 1][1] if idx_s + 1 < len(ordered_secs) else 10**9
                    if s_y - 10 <= ny < next_y - 4:
                        target_sec = s_key
                        break
            if not target_sec and clean_opt in unique_label_to_sec:
                target_sec = unique_label_to_sec[clean_opt]
            if target_sec == "age" or target_sec not in options_by_section:
                # Strictly never touch options inside the age section
                continue
            if any(sec_info["node"] is node for sec_info in section_headers.values()):
                continue

            click_node = node
            cls_tokens = set(cls.lower().split())
            if ct == CT_TEXT:
                with contextlib.suppress(Exception):
                    parent = w.GetParentElement(node)
                    if _is_live_element(parent) and _element_control_type(parent) in (
                        CT_BUTTON, CT_LIST_ITEM, CT_CHECKBOX, CT_RADIO_BUTTON, CT_GROUP, CT_HYPERLINK
                    ):
                        click_node = parent
                        cls_tokens |= set(_element_class_name(parent).lower().split())

            enabled = bool(_element_prop(click_node, "CurrentIsEnabled", True))
            vip_locked = (
                not enabled
                or bool(cls_tokens & {"disabled", "is-disabled", "vip-disabled", "vip-lock", "locked"})
                or ("vip" in nm.lower() and clean_opt != nm)
            )
            bucket = options_by_section[target_sec]
            # Prefer clickable button/item over bare text wrapper
            prev_entry = bucket.get(clean_opt)
            if prev_entry is None or _element_control_type(prev_entry["element"]) == CT_TEXT:
                bucket[clean_opt] = {
                    "element": click_node,
                    "label": clean_opt,
                    "vip_locked": vip_locked,
                }

        # Only use handles on the labelled age row of the open filter.
        age_row = []
        age_labels = []
        if panel_open and "age" in section_headers:
            age_box = section_headers["age"]["bounds"]
            center = age_box["y"] + age_box["height"] / 2
            # Some Electron builds expose only the two values above a custom track.
            # Keep coordinates local to the visible labelled row, never the screen.
            for node, ct, nm, box, cls in all_nodes:
                if (ct == CT_TEXT and re.fullmatch(r"(?:[1-9][0-9]岁?|不限)", nm)
                        and _bounds_available(box) and box["x"] > age_box["x"] + age_box["width"]
                        and 0 < center - box["y"] - box["height"] / 2 <= 3 * age_box["height"]
                        and _element_prop(node, "CurrentIsEnabled", True)):
                    age_labels.append((box["x"] + box["width"] // 2, round(center),
                                       None if nm == "不限" else int(nm.rstrip("岁")), box["y"]))
            age_labels.sort(key=lambda entry: entry[0])
            if len(age_labels) != 2 or abs(age_labels[0][3] - age_labels[1][3]) > age_box["height"] / 2:
                age_labels = []
            for node in age_nodes:
                box = _element_bounds(node)
                if (_bounds_available(box) and box["x"] > age_box["x"]
                        and abs(box["y"] + box["height"] / 2 - center) <= max(36, age_box["height"])):
                    age_row.append(node)
            age_row.sort(key=lambda n: _element_bounds(n)["x"])

        return {
            "open": panel_open,
            "previous_prompt": previous_prompt is not None,
            "previous_button": previous_button,
            "scroll_targets": scroll_targets,
            "age_handles": age_row,
            "age_labels": age_labels,
            "sections": section_headers,
            "options": options_by_section,
            "clear_button": clear_btn,
            "confirm_button": confirm_btn,
            "vip_popup_detected": vip_popup_detected,
            "vip_popup_close": vip_popup_close,
        }

    def _drag_custom_age(self, panel, norm, cleared, refresh, sleep_fn, poll_interval_s):
        drag = getattr(self.backend, "drag_age_handle", None)
        window = getattr(self, "bound_window", None)
        labels = self._read_age_labels(panel)
        if (not cleared or not labels or not callable(drag) or not window or panel["vip_popup_detected"]
                or panel["age_handles"] or not panel["open"]
                or labels[0][2] != 16 or labels[1][2] is not None):
            return False, False
        start, end = labels[0][0], labels[1][0]
        row_y = labels[0][1]
        if end - start < 120:
            return False, False
        goals = (norm["age_min"] or 16, norm["age_max"])
        initial = (16, None)
        touched = False
        # Calibrate from the first displayed change, without assuming a fixed upper age.
        scale = (end - start) / 46
        for index in (0, 1):
            goal = goals[index]
            if goal == initial[index]:
                continue
            if goal <= 16:
                return False, touched
            # Track rounding can put a small correction back on the same tick.
            # Bracket the requested value with observed drag destinations.
            lower, upper = start, end
            for _ in range(5):
                labels = panel["age_labels"]
                x, y, value, _top = labels[index]
                if value == goal:
                    break
                if abs(y - row_y) > 3 or not start <= x <= end:
                    return False, touched
                target = round(start + (goal - 16) * scale)
                if not lower < target < upper:
                    target = round((lower + upper) / 2) if upper - lower < 3 * scale else (
                        lower + round(scale * .65) if target <= lower else upper - round(scale * .65))
                if not lower < target < upper or (index and target <= labels[0][0]):
                    return False, touched
                touched = True
                if not drag(window.hwnd, panel["sections"]["age"]["node"], (x, y), target):
                    return False, touched
                sleep_fn(max(0.15, float(poll_interval_s)))
                panel = refresh()
                if not panel or not self._read_age_labels(panel):
                    return False, touched
                actual_x, _, actual, _ = panel["age_labels"][index]
                if actual is None or actual <= 16:
                    return False, touched
                if actual < goal:
                    lower = target
                else:
                    upper = target
                scale = (actual_x - start) / (actual - 16)
            if panel["age_labels"][index][2] != goal:
                return False, touched
        return tuple(item[2] for item in panel["age_labels"]) == goals, touched

    def _read_age_labels(self, panel):
        """Custom BOSS tracks may expose only the age heading, not the handles."""
        if (not panel["open"] or panel["vip_popup_detected"] or panel.get("age_handles")
                or "age" not in panel["sections"]):
            return []
        if panel.get("age_labels"):
            return panel["age_labels"]
        header = panel["sections"]["age"]
        box = header["bounds"]
        activity = panel["sections"].get("activity", {}).get("bounds")
        if not activity or not _bounds_available(box) or abs(activity["x"] - box["x"]) > box["height"]:
            return []
        step = activity["y"] - box["y"]
        if not 1.8 * box["height"] < step < 4.5 * box["height"]:
            return []
        # Crop the label band relative to the two live headers, in the current monitor's DPI.
        area = dict(x=box["x"] + round(1.75 * step), y=box["y"] - round(.94 * step),
                    width=round(10.6 * step), height=round(1.59 * step))
        try:
            import resume_ocr
            frame = self.capture_region_frame(area)
            if not frame.get("ok") or _element_bounds(header["node"]) != box:
                return []
            width, height = frame["width"], frame["height"]
            result = resume_ocr.run_rapidocr_on_bgra(frame["bgra"], width, height)
            labels = []
            for item in result.get("boxes", []):
                text = item["text"].strip()
                if not re.fullmatch(r"(?:[1-9][0-9]岁?|不限)", text) or item["score"] < 0.92:
                    continue
                x1, y1, x2, y2 = item["box"]
                x = area["x"] + round((x1 + x2) * area["width"] / (2 * width))
                top = area["y"] + round((y1 + y2) * area["height"] / (2 * height))
                if .15 * step < box["y"] - top < .85 * step:
                    labels.append((x, box["y"] + box["height"] // 2,
                                   None if text == "不限" else int(text.rstrip("岁")), top))
            labels.sort(key=lambda entry: entry[0])
            if len(labels) != 2 or abs(labels[0][3] - labels[1][3]) > step * .15:
                return []
            if labels[0][2] is None or not 16 <= labels[0][2] <= (labels[1][2] or 99):
                return []
            panel["age_labels"] = labels
            return labels
        except Exception:
            return []

    @staticmethod
    def _age_range_controls(panel):
        if not panel["open"] or panel["vip_popup_detected"] or len(panel["age_handles"]) != 2:
            return None
        controls = []
        for node in panel["age_handles"]:
            if _element_is_offscreen(node) or not _element_prop(node, "CurrentIsEnabled", True):
                return None
            try:
                pattern = node.GetCurrentPattern(10003)  # UIA_RangeValuePatternId
                if not hasattr(pattern, "SetValue"):
                    import comtypes.gen.UIAutomationClient as U
                    pattern = pattern.QueryInterface(U.IUIAutomationRangeValuePattern)
                if pattern.CurrentIsReadOnly:
                    return None
                controls.append((pattern, pattern.CurrentMinimum, pattern.CurrentMaximum, pattern.CurrentValue))
            except Exception:
                return None
        return controls

    def _click_filter_control(self, element: Any, *, walker: Any = None) -> bool:
        if not _is_live_element(element):
            return False
        try:
            res = self.dispatch_action(element)
            if isinstance(res, dict) and res.get("ok"):
                return True
        except Exception:
            pass
        ok, _ = self._click_element_bounds_safe(element, walker=walker)
        return bool(ok)

    def _same_filter_frame(self, before, after, header, walker):
        if not isinstance(before, DocumentInfo) or not isinstance(after, DocumentInfo):
            return False
        if (not before.source_hwnd or before.source_hwnd != after.source_hwnd
                or not before.runtime_id or before.runtime_id != after.runtime_id
                or not before.url or before.url != after.url
                or before.is_offscreen or after.is_offscreen or not _is_live_element(after.element)):
            return False
        job = str(header.get("current_job_title") or "").strip()
        if not job:
            return False
        live = self._extract_live_recommend_header(after, walker=walker)
        return bool(live.get("found") and str(live.get("current_job_title") or "").strip() == job)

    def apply_recommend_filters(
        self,
        list_filters: dict[str, Any] | None,
        *,
        force_clear: bool = False,
        timeout_s: float = 6.0,
        poll_interval_s: float = 0.2,
    ) -> dict[str, Any]:
        """Stage 1: Apply wordbook ``list_filters`` via BOSS Recommend top-right「筛选」panel.

        - Prefer the job-specific previous filters. Only clear when the banner is absent.
        - Applies exact Chinese labels for ``性别``, ``活跃度``, ``学历要求``, ``薪资待遇``.
        - Verify both age bounds before proceeding. Retain the independent card check.
        - Detects non-VIP grayed/intercepted ``性别`` or ``活跃度``, safely closes VIP prompts,
          and reports ``vip_degraded`` so Stage 2 card filtering seamlessly enforces gender.
        """
        import hr_job

        norm = hr_job.normalize_list_filters(list_filters)
        has_active = hr_job.has_active_panel_list_filters(norm)
        sleep_fn = getattr(self, "_sleep", time.sleep)
        monotonic_fn = getattr(self, "_monotonic", time.monotonic)
        walker = self._resolve_walker()

        layers = getattr(self, "bound_layers", None)
        rec_doc = layers.recommend_frame if layers is not None else None
        if rec_doc is None or not _is_live_element(rec_doc.element):
            self.detect_state(ax_timeout_s=0.35)
            layers = getattr(self, "bound_layers", None)
            rec_doc = layers.recommend_frame if layers is not None else None
        if rec_doc is None or not _is_live_element(rec_doc.element):
            return {"ok": False, "applied": False, "reason": "recommend_frame_missing", "vip_degraded": []}

        hdr = self._extract_live_recommend_header(rec_doc, walker=walker)
        filter_btn = hdr.get("filter_button")
        if not _is_live_element(filter_btn):
            if not has_active:
                return {
                    "ok": True,
                    "applied": False,
                    "cleared": False,
                    "selected": {},
                    "vip_degraded": [],
                    "reason": "filter_button_not_needed",
                }
            return {"ok": False, "applied": False, "reason": "filter_button_not_found", "vip_degraded": []}

        if not self._click_filter_control(filter_btn, walker=walker):
            return {"ok": False, "applied": False, "reason": "filter_button_click_failed", "vip_degraded": []}

        open_deadline = monotonic_fn() + min(2.2, max(0.6, float(timeout_s) * 0.45))
        panel = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)
        # A single cold scan can exceed the entire deadline. Allow one fresh
        # observation of the same job without clicking the toggle a second time.
        first_poll = True
        while not panel["open"] and (first_poll or monotonic_fn() < open_deadline):
            first_poll = False
            sleep_fn(max(0.05, float(poll_interval_s)))
            current = getattr(self.bound_layers, "recommend_frame", None)
            if current is not rec_doc:
                # detect_state rebuilds DocumentInfo on every watchdog tick.
                # Rebind only to the same visible UIA document, window and job.
                if not self._same_filter_frame(rec_doc, current, hdr, walker):
                    return {"ok": False, "applied": False, "reason": "recommend_frame_changed", "vip_degraded": []}
                rec_doc = current
            panel = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)
        if not panel["open"]:
            return {"ok": False, "applied": False, "reason": "filter_panel_open_timeout", "vip_degraded": []}

        if panel.get("previous_prompt"):
            failure = {"ok": False, "applied": False, "cleared": False, "vip_degraded": []}
            previous = panel.get("previous_button")
            if not _is_live_element(previous) or not self._click_filter_control(previous, walker=walker):
                return {**failure, "reason": "上次筛选条件应用失败"}
            for step in ("应用", "确定"):
                until = monotonic_fn() + min(2.5, max(0.6, float(timeout_s) * 0.45))
                while True:
                    sleep_fn(max(0.08, float(poll_interval_s)))
                    panel = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)
                    if not panel["open"]:
                        return {"ok": True, "applied": True, "cleared": False, "selected": {},
                                "reason": "previous_filters_applied", "vip_degraded": []}
                    if step == "应用" and not panel.get("previous_prompt"):
                        break
                    if monotonic_fn() >= until:
                        return {**failure, "reason": f"未能确认上次筛选条件已{step}"}
                if not self._click_filter_control(panel.get("confirm_button"), walker=walker):
                    return {**failure, "reason": "上次筛选条件确认失败"}

        cleared = False
        if _is_live_element(panel.get("clear_button")):
            cleared = self._click_filter_control(panel["clear_button"], walker=walker)
            if cleared:
                sleep_fn(max(0.05, float(poll_interval_s) * 0.6))
                panel = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)

        vip_degraded: list[str] = []
        selected: dict[str, Any] = {}

        def _dismiss_vip_if_needed(field_name: str) -> bool:
            nonlocal panel
            scan_after = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)
            if not scan_after["vip_popup_detected"]:
                panel = scan_after
                return False
            if field_name not in vip_degraded:
                vip_degraded.append(field_name)
            close_el = scan_after.get("vip_popup_close")
            if _is_live_element(close_el):
                self._click_filter_control(close_el, walker=walker)
            else:
                bg_esc = getattr(self.backend, "send_escape_key_to_renderer", None)
                win = getattr(self, "bound_window", None)
                if callable(bg_esc) and win is not None:
                    with contextlib.suppress(Exception):
                        bg_esc(win.hwnd)
            sleep_fn(max(0.05, float(poll_interval_s) * 0.8))
            panel = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)
            if not panel["open"] and _is_live_element(filter_btn):
                self._click_filter_control(filter_btn, walker=walker)
                sleep_fn(max(0.05, float(poll_interval_s)))
                panel = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)
            return True

        age_error = ""
        if norm["age_min"] is not None or norm["age_max"] is not None:
            controls = self._age_range_controls(panel)
            age_ok = False
            touched = False
            initial_controls = tuple(item[3] for item in controls) if controls and cleared else None
            if controls:
                lo = norm["age_min"] if norm["age_min"] is not None else controls[0][1]
                hi = norm["age_max"] if norm["age_max"] is not None else controls[1][2]
                # Move the outer bound first if replacing a non-overlapping range.
                order = (1, 0) if lo > controls[1][3] else (0, 1)
                for index in order:
                    pattern, minimum, maximum, current = controls[index]
                    wanted = (lo, hi)[index]
                    if not minimum <= wanted <= maximum:
                        break
                    if current == wanted:
                        continue
                    try:
                        touched = True
                        pattern.SetValue(float(wanted))
                    except Exception:
                        break
                    sleep_fn(max(0.1, float(poll_interval_s)))
                    if _dismiss_vip_if_needed("age"):
                        break
                    controls = self._age_range_controls(panel)
                    if not controls or controls[index][3] != wanted:
                        break
                else:
                    age_ok = (controls[0][3], controls[1][3]) == (lo, hi)
            else:
                def refresh_age():
                    return None if _dismiss_vip_if_needed("age") else panel
                age_ok, touched = self._drag_custom_age(panel, norm, cleared, refresh_age, sleep_fn, poll_interval_s)
            if age_ok:
                selected["age"] = [norm["age_min"], norm["age_max"]]
            else:
                age_error = "年龄范围未确认，已保留卡片年龄核对"
                if touched:
                    # Never submit a partially updated range.
                    if not _is_live_element(panel.get("clear_button")) or not self._click_filter_control(panel["clear_button"], walker=walker):
                        return {"ok": False, "applied": False, "reason": age_error, "vip_degraded": vip_degraded}
                    sleep_fn(max(0.1, float(poll_interval_s)))
                    panel = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)
                    restored = self._age_range_controls(panel)
                    if not (restored and tuple(item[3] for item in restored) == initial_controls
                            or tuple(item[2] for item in self._read_age_labels(panel)) == (16, None)):
                        cancel = getattr(self.backend, "send_escape_key_to_renderer", None)
                        if callable(cancel) and self.bound_window:
                            with contextlib.suppress(Exception):
                                cancel(self.bound_window.hwnd)
                        return {"ok": False, "applied": False, "reason": age_error, "vip_degraded": vip_degraded}

        # 1) Gender (single-select, VIP-sensitive)
        if norm["gender"] != "不限":
            g_opt = (panel["options"].get("gender") or {}).get(norm["gender"])
            if g_opt is None or g_opt.get("vip_locked"):
                vip_degraded.append("gender")
            else:
                if self._click_filter_control(g_opt["element"], walker=walker):
                    sleep_fn(max(0.04, float(poll_interval_s) * 0.5))
                    if not _dismiss_vip_if_needed("gender"):
                        selected["gender"] = norm["gender"]
                else:
                    vip_degraded.append("gender")

        # 2) Activity (single-select, VIP-sensitive)
        if norm["activity"] != "不限":
            a_opt = (panel["options"].get("activity") or {}).get(norm["activity"])
            if a_opt is None or a_opt.get("vip_locked"):
                vip_degraded.append("activity")
            else:
                if self._click_filter_control(a_opt["element"], walker=walker):
                    sleep_fn(max(0.04, float(poll_interval_s) * 0.5))
                    if not _dismiss_vip_if_needed("activity"):
                        selected["activity"] = norm["activity"]
                else:
                    vip_degraded.append("activity")

        def reveal_option(section, label):
            nonlocal panel
            for attempt in range(3):
                if not panel["open"] or panel["vip_popup_detected"]:
                    return None
                opt = panel["options"][section].get(label)
                footer = panel.get("confirm_button")
                if opt and section in panel["sections"]:
                    bounds = _element_bounds(opt["element"])
                    bottom = _element_bounds(footer)["y"]
                    if not bottom or bounds["y"] + bounds["height"] <= bottom:
                        return opt
                if attempt == 2:
                    break
                targets = panel.get("scroll_targets", {})
                target = opt["element"] if opt else targets.get(label)
                if target is None:
                    target = targets.get(section)
                moved = False
                if target is not None and attempt == 0:
                    with contextlib.suppress(Exception):
                        moved = scroll_element_into_view(target)["ok"]
                if not moved:
                    # Virtualized options may not exist yet. Scroll the panel only.
                    anchor = max(panel["sections"].values(), key=lambda item: item["bounds"]["y"])["node"]
                    with contextlib.suppress(Exception):
                        for _ in range(7):
                            anchor = walker.GetParentElement(anchor)
                            if not _is_live_element(anchor) or _element_control_type(anchor) == CT_DOCUMENT:
                                break
                            scroller = _vertical_scroll_pattern(anchor)
                            if scroller is not None:
                                scroller.SetScrollPercent(-1.0, 100.0)
                                break
                sleep_fn(max(0.12, float(poll_interval_s)))
                panel = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)
            return None

        picked_edu = []
        for edu_label in norm["education"]:
            opt = reveal_option("education", edu_label)
            if opt and not opt["vip_locked"] and self._click_filter_control(opt["element"], walker=walker):
                picked_edu.append(edu_label)
                sleep_fn(max(0.03, float(poll_interval_s) * 0.4))
                panel = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)
        if picked_edu:
            selected["education"] = picked_edu

        salary = norm["salary_range"]
        salary_error = ""
        if salary != "不限":
            opt = reveal_option("salary_range", salary)
            if not opt or opt["vip_locked"]:
                salary_error = "薪资待遇选项不可用"
            elif _is_element_selected(opt["element"], walker):
                selected["salary_range"] = salary
            elif not self._click_filter_control(opt["element"], walker=walker):
                salary_error = "薪资待遇点击失败"
            else:
                for _ in range(3):
                    sleep_fn(max(0.1, float(poll_interval_s)))
                    panel = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)
                    current = panel["options"]["salary_range"].get(salary)
                    if current and _is_element_selected(current["element"], walker):
                        selected["salary_range"] = salary
                        break
                else:
                    salary_error = "未能确认薪资待遇已选中"

        confirm_el = panel.get("confirm_button")
        if not _is_live_element(confirm_el):
            panel = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)
            confirm_el = panel.get("confirm_button")
        if not _is_live_element(confirm_el) or not self._click_filter_control(confirm_el, walker=walker):
            return {
                "ok": False,
                "applied": False,
                "cleared": cleared,
                "selected": selected,
                "vip_degraded": vip_degraded,
                "reason": "filter_confirm_click_failed",
            }

        # Wait briefly for panel dismissal & refreshed candidate list
        refresh_deadline = monotonic_fn() + min(2.5, max(0.5, float(timeout_s) * 0.45))
        cards_count = 0
        after_scan = panel
        while monotonic_fn() < refresh_deadline:
            sleep_fn(max(0.05, float(poll_interval_s)))
            after_scan = self._scan_recommend_filter_panel(rec_doc.element, walker=walker)
            cards = self.extract_recommend_cards(rec_doc, walker=walker)
            cards_count = len(cards)
            if not after_scan["open"]:
                break

        if age_error or salary_error or after_scan["open"]:
            errors = [age_error, f"{salary_error}（{salary}）" if salary_error else "",
                      "筛选面板未关闭" if after_scan["open"] else ""]
            return {
                "ok": False, "applied": False, "cleared": cleared, "selected": selected,
                "vip_degraded": vip_degraded,
                "reason": "，".join(filter(None, errors)),
            }

        return {
            "ok": True,
            "applied": True,
            "cleared": cleared,
            "selected": selected,
            "vip_degraded": vip_degraded,
            "cards_count": cards_count,
            "reason": "applied_with_vip_fallback" if vip_degraded else "applied",
        }

    def dismiss_resume_overlay_fallback(self, overlay: ResumeOverlay | None = None, *, prefer_render=False) -> bool:
        """Close the same live resume via fresh UIA close, render-child close click, or Escape.

        Note: Does NOT abort on ``win.rect != previous.rect`` because ``switch_display``,
        DWM maximize, or companion sidebar docking legitimately updates ``win.rect`` while
        keeping the same ``win.hwnd``.
        """
        previous = self.bound_window
        if overlay is None or previous is None:
            return False
        state = self.detect_state(ax_timeout_s=0.25)
        is_chat_overlay = getattr(overlay, "resume_anchor_id", "") == "chat-online-resume"
        current = self.extract_chat_resume_overlay() if is_chat_overlay else self.extract_resume_overlay()
        win = self.bound_window
        expected_mod = "chat" if is_chat_overlay else "recommend"
        if (
            win is None
            or win.hwnd != previous.hwnd
            or state.get("active_module") != expected_mod
            or (not is_chat_overlay and _detect_state_chat_abort_reason(state))
            or self.detect_boss_app_error_window()
            or self.has_resume_rejection_prompt()
        ):
            _close_step("fallback:window_module_or_prompt")
            return False
        if current is None:
            # The close button may finish while the fallback is checking the
            # surface. Leave the newly exposed page alone; the caller observes it again.
            frame = self.bound_layers.chat_frame if is_chat_overlay else self.bound_layers.recommend_frame
            return bool(frame and not frame.is_offscreen and _is_live_element(frame.element)
                        and (not overlay.native_account_id or self.read_bound_native_account_id() == overlay.native_account_id))
        if not is_chat_overlay and not same_resume_dialog_for_close(overlay, current):
            _close_step("fallback:identity_changed")
            return False
        if current.close_button is not None and _is_live_element(current.close_button):
            try:
                if not prefer_render and self.dispatch_action(current.close_button).get("ok"):
                    return True
            except BossElectronError:
                pass
            click_render = getattr(self.backend, "click_render_point_for_element", None)
            if callable(click_render):
                try:
                    with self._noactivate_scope():
                        if resume_close_action(self, win.hwnd, click_render, "render_x", current.close_button):
                            return True
                except Exception:
                    pass
        esc_fn = getattr(self.backend, "send_escape_key_message", None)
        if callable(esc_fn) and resume_close_mode(self, win.hwnd) == "foreground":
            try:
                if esc_fn(win.hwnd):
                    _close_step("foreground_esc:queued")
                    return True
            except Exception:
                pass
        bg_esc = getattr(self.backend, "send_escape_key_to_renderer", None)
        if callable(bg_esc):
            try:
                return resume_close_action(self, win.hwnd, bg_esc, "esc")
            except Exception:
                return False
        return False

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
            # Never fail switching to primary even if monitor enumeration temporarily returned empty
            return {
                "ok": True,
                "state": "primary_guaranteed",
                "hwnd": target_hwnd,
                "display_target": "primary",
                "display": "主屏",
                "on_secondary_display": False,
                "monitor_count": max(1, len(monitors)),
                "secondary_display_available": False,
                "message": "BOSS 已位于主屏",
            }

        backend = getattr(self, "backend", None)
        move_fn = getattr(backend, "move_window_to_monitor", None)
        if callable(move_fn):
            want_fg = (desired == "primary")
            try:
                res = dict(move_fn(target_hwnd, target_mon, activate_on_primary=want_fg))
            except TypeError:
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
        if res.get("ok") and callable(move_fn):
            # Immediately rebind UIA documents, layers, and live window geometry on the new display
            with contextlib.suppress(Exception):
                self.detect_state(ax_timeout_s=0.3)
        if res.get("ok") and getattr(self, "bound_window", None) is not None:
            self.bound_window.is_on_primary_monitor = not on_sec
            if target_mon.get("device"):
                self.bound_window.monitor_device = str(target_mon["device"])
            wr = target_mon.get("work_rect")
            if isinstance(wr, (list, tuple)) and len(wr) == 4:
                self.bound_window.monitor_work = (int(wr[0]), int(wr[1]), int(wr[2]), int(wr[3]))
            moved_rect = res.get("rect")
            if isinstance(moved_rect, (list, tuple)) and len(moved_rect) == 4:
                self.bound_window.rect = (
                    int(moved_rect[0]),
                    int(moved_rect[1]),
                    int(moved_rect[2]),
                    int(moved_rect[3]),
                )
                self.bound_window.width = max(0, int(moved_rect[2]) - int(moved_rect[0]))
                self.bound_window.height = max(0, int(moved_rect[3]) - int(moved_rect[1]))
            mon_dpi = int(target_mon.get("dpi") or 0)
            if mon_dpi > 0:
                self.bound_window.dpi = mon_dpi

        res["display_target"] = final_target
        res["display"] = "副屏" if on_sec else "主屏"
        res["on_secondary_display"] = on_sec
        res["monitor_count"] = len(monitors)
        res["secondary_display_available"] = secondary_available
        res.setdefault("message", "BOSS 已切换至副屏" if on_sec else "BOSS 已拉回主屏")
        return res

    def recall_to_primary(self, hwnd: int | None = None) -> dict[str, Any]:
        """Bring live BOSS main window back onto primary display and foreground.

        Always re-enumerates live BOSS top-level windows when ``hwnd`` is not explicitly given
        so stale/destroyed HWNDs or Chromium helper windows never mislead recall.
        """
        target_hwnd = int(hwnd or 0)
        if not target_hwnd:
            state = self.detect_state(ax_timeout_s=0.2)
            win = state.get("window")
            if isinstance(win, dict) and win.get("hwnd"):
                target_hwnd = int(win["hwnd"])
            else:
                recoverable = self.find_recoverable_boss_windows()
                if recoverable:
                    target_hwnd = int(recoverable[0].hwnd)
                elif getattr(self, "bound_window", None) is not None:
                    target_hwnd = int(self.bound_window.hwnd)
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
        if res.get("ok"):
            # Refresh live window state immediately after recall so bound_window reflects primary visibility
            try:
                refreshed = self.detect_state(ax_timeout_s=0.2)
                res["boss_state"] = refreshed.get("state")
                res["window"] = refreshed.get("window")
            except Exception:
                pass
            if getattr(self, "bound_window", None) is not None:
                self.bound_window.is_on_primary_monitor = True
                if res.get("brought_to_foreground"):
                    self.bound_window.is_foreground = True
        return res

    def _find_doc_matching(
        self,
        docs: list[DocumentInfo],
        predicate: Callable[[DocumentInfo], bool],
    ) -> DocumentInfo | None:
        for doc in docs:
            if doc.element is not None and not doc.is_offscreen and predicate(doc):
                return doc
        return None

    def _try_select_open_jobs_filter(
        self,
        job_doc_element: Any,
        *,
        walker: Any = None,
    ) -> bool:
        """Click the「开放中」status filter tab on BOSS「职位」page when present.

        Locates a container whose direct/near children contain both an「开放中」tab and at least
        one sibling status tab (``待开放`` / ``已关闭`` / ``审核未通过`` / ``全部``) so we never
        misclick a job card's own status text.
        """
        if not _is_live_element(job_doc_element):
            return False

        def _node_label(node: Any) -> str:
            nm = " ".join(_element_name(node).split()).strip()
            if nm:
                return nm
            txts = [
                " ".join(_element_name(n).split()).strip()
                for n in iter_raw_descendants(node, walker=walker, max_nodes=8)
                if _element_control_type(n) in (CT_TEXT, CT_HYPERLINK) and _element_name(n).strip()
            ]
            return " ".join(txts).strip()

        for desc in iter_raw_descendants(job_doc_element, walker=walker, max_nodes=450):
            if _element_is_offscreen(desc):
                continue
            children = iter_raw_children(desc, walker)
            if len(children) < 2 or len(children) > 12:
                continue
            open_tab: Any = None
            has_sibling_status = False
            for child in children:
                if _element_is_offscreen(child):
                    continue
                lbl = _node_label(child)
                if not lbl or len(lbl) > 20:
                    continue
                if _OPEN_JOB_FILTER_TAB_RE.match(lbl) and open_tab is None:
                    open_tab = child
                elif any(
                    lbl == other or lbl.startswith(other)
                    for other in _OTHER_JOB_FILTER_TABS
                ):
                    has_sibling_status = True
            if open_tab is not None and has_sibling_status:
                if _is_element_selected(open_tab, walker):
                    return True
                action = _element_legacy_default_action(open_tab).strip().lower()
                ct = _element_control_type(open_tab)
                if action in CLICKABLE_CARD_OPEN_ACTIONS or ct in (CT_BUTTON, CT_HYPERLINK, CT_LIST_ITEM, CT_GROUP, CT_TEXT):
                    try:
                        self.dispatch_action(open_tab)
                        self._sleep(0.25)
                        return True
                    except Exception:
                        return False

        # Some BOSS builds expose the status tabs through nested wrappers rather than as
        # direct children of one tab container. The first exact "开放中" node in document
        # order is the page filter and appears before any card-level status labels.
        for desc in iter_raw_descendants(job_doc_element, walker=walker, max_nodes=900):
            if _element_is_offscreen(desc) or _node_label(desc) != "开放中":
                continue
            if _is_element_selected(desc, walker):
                return True
            action = _element_legacy_default_action(desc).strip().lower()
            ct = _element_control_type(desc)
            if action in CLICKABLE_CARD_OPEN_ACTIONS or ct in (CT_BUTTON, CT_HYPERLINK, CT_LIST_ITEM, CT_GROUP, CT_TEXT):
                try:
                    self.dispatch_action(desc)
                    self._sleep(0.25)
                    return True
                except Exception:
                    return False
        return False

    def _page_data_recruit_dropdown(
        self,
        data_doc: DocumentInfo,
        open_items: list[Any],
        jobs: list[dict[str, Any]],
        *,
        walker: Any = None,
        include_closed: bool = False,
        max_pages: int = 24,
    ) -> list[dict[str, Any]]:
        """Page the open「全部职位」dropdown with background wheel notches and merge every screen.

        A short dropdown costs one extra read: if the first notch yields nothing new the list is
        already complete.  Longer lists (12–30+ jobs) are walked until two consecutive pages add
        nothing, preserving BOSS order and de-duplicating through ``merge_boss_published_jobs``.
        """
        win = getattr(self, "bound_window", None)
        wheel = getattr(getattr(self, "backend", None), "scroll_render_point_wheel", None)
        if win is None or not callable(wheel) or len(open_items) < 5:
            # Fast path: a handful of options always fits the dropdown without scrolling.
            return jobs
        merged = merge_boss_published_jobs(jobs, [])
        current = open_items
        stagnant = 0
        for page_no in range(max_pages):
            anchor = _element_bounds(current[-1][1]) if current else {}
            if int(anchor.get("width") or 0) <= 0 or int(anchor.get("height") or 0) <= 0:
                break
            try:
                w_res = wheel(
                    win.hwnd,
                    int(anchor["x"]) + int(anchor["width"]) // 2,
                    int(anchor["y"]) + int(anchor["height"]) // 2,
                    delta=-120,
                    notches=3,
                )
            except Exception:
                break
            if not isinstance(w_res, dict) or not w_res.get("ok"):
                break
            self._sleep(min(0.35, 0.14 + 0.01 * page_no))
            nxt = _extract_data_recruit_dropdown_elements(
                data_doc.element, walker=walker, include_closed=include_closed
            )
            if not nxt:
                break
            before = len(merged)
            merged = merge_boss_published_jobs(merged + [job for job, _el in nxt], [])
            current = nxt
            stagnant = 0 if len(merged) > before else stagnant + 1
            if stagnant >= (1 if page_no == 0 else 2):
                break
        return merged

    def _read_data_recruit_dropdown_jobs(
        self,
        data_doc: DocumentInfo,
        *,
        walker: Any = None,
        include_closed: bool = False,
    ) -> list[dict[str, Any]]:
        """Read in-use job titles from BOSS「数据」page top-right「全部职位」dropdown."""
        if data_doc.element is None:
            return []
        # First check if dropdown items are already visible in the DOM
        open_items = _extract_data_recruit_dropdown_elements(
            data_doc.element, walker=walker, include_closed=include_closed
        )
        if open_items:
            return [job for job, _el in open_items]

        # Otherwise click the top-right「全部职位」trigger, read options, and close cleanly
        trigger = _find_clickable_node_matching(
            data_doc.element,
            lambda txt, _n: txt == "全部职位" or txt.startswith("全部职位"),
            walker=walker,
        )
        if not _is_live_element(trigger):
            return []
        jobs: list[dict[str, Any]] = []
        try:
            self.dispatch_action(trigger)
            self._sleep(0.25)
            open_items = _extract_data_recruit_dropdown_elements(
                data_doc.element, walker=walker, include_closed=include_closed
            )
            jobs = [job for job, _el in open_items]
            jobs = self._page_data_recruit_dropdown(
                data_doc, open_items, jobs, walker=walker, include_closed=include_closed
            )
        except Exception:
            jobs = []
        finally:
            try:
                self.dispatch_action(trigger)
            except Exception:
                pass
        return jobs

    def _read_job_list_paged(
        self,
        doc: DocumentInfo,
        *,
        walker: Any,
        win: Any,
        allow_navigation: bool,
        is_unsafe: Callable[[list[DocumentInfo]], Any],
        paging_meta: dict[str, Any] | None = None,
        config: Any = None,
        trace_page: Callable[..., None] | None = None,
    ) -> list[dict[str, Any]]:
        """Read every card of the BOSS「职位」list, page by page, in BOSS order.

        Shared by the one-click self-check and the stand-alone「拉取岗位」button (both go through
        ``fetch_published_jobs``).  Policy lives in :mod:`job_paging`; this method only supplies the
        UIA callbacks.  Scrolling prefers ``ScrollPattern`` (percent, viewport-sized steps) and falls
        back to ``ScrollItemPattern`` on the next hidden card, both zero-focus-steal.
        """
        from job_paging import PagedJobReader, PageObservation, PagingConfig, job_identity_key, next_percent_step

        def observe_doc(current: DocumentInfo) -> tuple[list[dict[str, Any]], list[tuple[Any, bool]]]:
            sink: list[tuple[Any, bool]] = []
            with uia_observation(self):
                cards = extract_published_jobs_from_document(
                    current.element, walker=walker, doc_url=current.url, card_sink=sink
                )
            return cards, sink

        first_cards, first_sink = observe_doc(doc)
        if not first_cards or not allow_navigation or win is None:
            return first_cards

        st: dict[str, Any] = {
            "doc": doc,
            "sink": first_sink,
            "pattern": _performance_scroller(doc.element, doc.element, walker),
            "blocked": False,
            "lost": False,
            "fresh": True,
        }
        pattern0 = st["pattern"]
        initial_percent: float | None = None
        if pattern0 is not None:
            try:
                initial_percent = float(pattern0.CurrentVerticalScrollPercent)
            except Exception:
                initial_percent = None
        has_hidden_cards = any(off for _n, off in first_sink)
        wheel_fn = getattr(getattr(self, "backend", None), "scroll_render_point_wheel", None)
        # On high-DPI displays even two visible cards may fill a virtualized viewport.
        st["wheel"] = pattern0 is None and not has_hidden_cards and callable(wheel_fn)
        if st["wheel"] and len(first_cards) < 4 and first_sink:
            viewport = _element_bounds(doc.element)
            last = _element_bounds(first_sink[-1][0])
            spare = viewport["y"] + viewport["height"] - last["y"] - last["height"]
            if last["height"] > 0 and last["y"] >= viewport["y"] and spare >= last["height"]:
                st["wheel"] = False

        def wheel_point() -> tuple[int, int] | None:
            # Target the document viewport first. A card midpoint can route WM_MOUSEWHEEL
            # to an inner Chromium widget and leave the job list unchanged.
            doc_bounds = _element_bounds(st["doc"].element)
            if int(doc_bounds.get("width") or 0) > 0 and int(doc_bounds.get("height") or 0) > 0:
                return int(doc_bounds["x"]) + int(doc_bounds["width"]) // 2, int(doc_bounds["y"]) + int(doc_bounds["height"]) // 2
            nodes = [n for n, off in st["sink"] if not off]
            targets = [nodes[len(nodes) // 2]] if nodes else []
            targets.append(st["doc"].element)
            for node in targets:
                b = _element_bounds(node)
                if int(b.get("width") or 0) > 0 and int(b.get("height") or 0) > 0:
                    return int(b["x"]) + int(b["width"]) // 2, int(b["y"]) + int(b["height"]) // 2
            return None

        def wheel_scroll(delta: int, notches: int) -> bool:
            point = wheel_point()
            if point is None:
                return False
            res = wheel_fn(win.hwnd, point[0], point[1], delta=delta, notches=notches)
            if paging_meta is not None:
                paging_meta.setdefault("scroll_calls", []).append({"ok": bool(isinstance(res, dict) and res.get("ok")), "point": [point[0], point[1]], "posted": int(res.get("posted", 0)) if isinstance(res, dict) else 0})
            return bool(isinstance(res, dict) and res.get("ok"))

        def refresh_doc() -> bool:
            """Re-resolve the live document before every page; freeze on any BOSS anomaly."""
            latest = self.discover_documents(win.hwnd, timeout_s=0.25)
            if is_unsafe(latest):
                st["blocked"] = True
                return False
            current = self._find_doc_matching(
                latest, lambda d: d.url == doc.url and not d.is_offscreen
            )
            if current is None:
                st["lost"] = True
                return False
            if current.element is not st["doc"].element:
                st["doc"] = current
                st["pattern"] = _performance_scroller(current.element, current.element, walker)
            return True

        def observe() -> Any:
            now = self._monotonic()
            first_read = bool(st.pop("fresh", False))
            # Re-resolve the document once per page (not on every settle poll).
            if not first_read and now - float(st.get("refreshed_at", 0.0)) >= 0.3:
                st["refreshed_at"] = now
                if not refresh_doc():
                    return PageObservation(jobs=[], position=None, scrollable=False, at_bottom=False)
            cards, sink = observe_doc(st["doc"])
            st["sink"] = sink
            pattern = st["pattern"]
            position: float | None = None
            scrollable = False
            at_bottom = False
            if pattern is not None:
                try:
                    position = float(pattern.CurrentVerticalScrollPercent)
                    scrollable = bool(pattern.CurrentVerticallyScrollable)
                    at_bottom = position >= 99.5
                except Exception:
                    st["pattern"] = None
                    pattern = None
            if pattern is None:
                hidden = any(off for _n, off in sink)
                scrollable = hidden or has_hidden_cards or bool(st["wheel"])
                at_bottom = not hidden and not st["wheel"]
            return PageObservation(jobs=cards, position=position, scrollable=scrollable, at_bottom=at_bottom)

        def scroll_to_top() -> bool:
            pattern = st["pattern"]
            if pattern is not None:
                pattern.SetScrollPercent(-1.0, 0.0)
                self._sleep(0.12)
                return True
            if st["wheel"]:
                previous: tuple[str, ...] | None = None
                for _ in range(15):
                    cards, st["sink"] = observe_doc(st["doc"])
                    sig = tuple(job_identity_key(c) for c in cards)
                    if sig == previous or not wheel_scroll(120, 10):
                        break
                    previous = sig
                    self._sleep(0.1)
                return True
            for _ in range(12):
                sink = st["sink"]
                if not sink or not sink[0][1]:
                    break
                scroll_element_into_view(sink[0][0])
                self._sleep(0.12)
                cards, st["sink"] = observe_doc(st["doc"])
            return True

        scroll_no = 0

        def scroll_next(obs: Any) -> bool:
            nonlocal scroll_no
            scroll_no += 1
            if trace_page and (scroll_no <= 3 or scroll_no % 5 == 0):
                route = "wheel" if st["wheel"] else "pattern" if st["pattern"] is not None else "item"
                trace_page("scroll", step=scroll_no, visible=len(obs.jobs), route=route)
            pattern = st["pattern"]
            if pattern is not None:
                before = float(obs.position if obs.position is not None else pattern.CurrentVerticalScrollPercent)
                try:
                    view = float(pattern.CurrentVerticalViewSize)  # percent of the content in view
                except Exception:
                    view = 0.0
                target = next_percent_step(before, view if view > 0 else None)
                pattern.SetScrollPercent(-1.0, target)
                after = float(pattern.CurrentVerticalScrollPercent)
                if after - before > 0.2:
                    return True
                # Chromium can report the old percentage until the compositor updates.
                # Let the pager settle and check for progress instead of declaring bottom.
                if 0 <= before < 99.5 and target > before:
                    return True
                if not any(off for _n, off in st["sink"]):
                    return False
            if st["wheel"]:
                return wheel_scroll(-120, min(3, max(1, len(obs.jobs) - 1)))
            sink = st["sink"]
            visible_idx = [i for i, (_n, off) in enumerate(sink) if not off]
            hidden_after = [i for i, (_n, off) in enumerate(sink) if off and visible_idx and i > visible_idx[-1]]
            if not visible_idx or not hidden_after:
                return False
            target_idx = min(hidden_after[-1], visible_idx[-1] + max(1, len(visible_idx) - 1))
            scroll_element_into_view(sink[target_idx][0])
            return True

        def restore() -> None:
            if st["wheel"]:
                with contextlib.suppress(Exception):
                    wheel_scroll(120, 15)
                return
            pattern = st["pattern"]
            if pattern is not None and initial_percent is not None:
                try:
                    pattern.SetScrollPercent(-1.0, initial_percent)
                except Exception:
                    pass

        reader = PagedJobReader(
            observe=observe,
            scroll_to_top=scroll_to_top,
            scroll_next=scroll_next,
            restore=restore,
            is_unsafe=lambda: bool(st["blocked"] or st["lost"]),
            merge=merge_boss_published_jobs,
            config=config or PagingConfig(),
            sleep=self._sleep,
            monotonic=self._monotonic,
        )
        result = reader.read()
        if paging_meta is not None:
            paging_meta.update(
                {
                    "pages": result.pages,
                    "reason": result.reason,
                    "complete": bool(result.complete and not st["lost"]
                                     and not (result.reason == "stagnant" and st["pattern"] is not None)),
                    "elapsed_ms": int(result.elapsed_s * 1000),
                    "count": len(result.jobs),
                    "subtitle_fragments": result.subtitle_fragments,
                }
            )
        if st["blocked"]:
            return []
        if st["lost"] and paging_meta is not None:
            paging_meta["complete"] = False
        return result.jobs

    def fetch_published_jobs(
        self,
        *,
        allow_navigation: bool = True,
        include_closed: bool = False,
        include_data_dropdown: bool = True,
        wait_seconds: float = 2.5,
        confirm_management: bool = False,
        visual_fallback: bool = False,
        trace: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Fetch all published jobs from the currently logged-in BOSS Electron account.

        Strategy order:
        1. Verify BOSS process & login state (fail with actionable hint if not running/tray/login).
        2. Position B (primary): Read BOSS「职位」page (``/job/list``) structured job cards —
           strictly extracts Row-1 published job title (stripping ``集``/``竞`` badges), Row-2
           company/city/salary subtitle, status (``开放中``/``待开放``/``已关闭``), and real-time
           counts (``看过我``, ``沟通过``, ``感兴趣``) while rejecting promo banners.
        3. Position A (fallback only): When ``include_data_dropdown=True`` and Position B
           (「职位」/job/list) failed or returned no usable jobs, read the「数据」page
           top-right「全部职位」dropdown as a fallback.
        4. Fallback: Recommend job selector dropdown or active recommend header.
        """
        from job_ocr import VisualReadError

        visual_fallback = visual_fallback and allow_navigation and not include_closed
        confirm_management = confirm_management or visual_fallback
        fetch_started = self._monotonic()
        def mark(stage, **fields):
            if trace:
                ms = int((self._monotonic() - fetch_started) * 1000)
                trace(f"+{ms}ms {stage} " + " ".join(f"{k}={v}" for k, v in fields.items()))

        mark("detect")
        state_info = self.detect_state(ax_timeout_s=0.35)
        state_name = str(state_info.get("state") or "not_running")
        mark("state", state=state_name)
        abort = _detect_state_chat_abort_reason(state_info)
        if ((abort and abort.startswith("anomaly:"))
                or (getattr(self, "backend", None) is not None and self.detect_boss_app_error_window())):
            return {"ok": False, "code": "boss_operation_blocked", "jobs": [], "total_count": 0}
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
            reason = state_info.get("window_unavailable_reason")
            message = {
                "minimized": "BOSS 主窗口已最小化，请点击「唤起 BOSS」还原窗口后重试",
                "hidden": "BOSS 主窗口已隐藏，请点击「唤起 BOSS」显示窗口后重试",
            }.get(reason, "检测到 BOSS 进程，但主窗口尚不可用，请点击「唤起 BOSS」后重试")
            return {
                "ok": False,
                "code": "boss_tray_hidden",
                "message": message,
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
        mark("documents", count=len(docs), visible=sum(not d.is_offscreen for d in docs),
             width=getattr(win, "width", 0), height=getattr(win, "height", 0))
        initial_account_id, account_label = _performance_account(self, docs, walker)
        layers = self.classify_document_layers(docs)
        left_nav = self.extract_left_nav(layers.client_host, walker=walker) if layers.client_host else {}
        prev_module = str(state_info.get("active_module") or layers.active_module or "recommend")
        mark("navigation", module=prev_module, jobs_nav=bool(_is_live_element(left_nav.get("nav_jobs"))),
             account_id=bool(initial_account_id), account_label=bool(account_label))
        navigated = False

        navigated_to_data = False
        job_list_items: list[dict[str, Any]] = []
        data_dropdown_items: list[dict[str, Any]] = []
        sources_used: list[str] = []
        paging_meta: dict[str, Any] = {}
        # Once the account's Job Management document is present, it is the only
        # authoritative source for this fetch.  A temporarily empty document can
        # happen during a page transition.  Falling back to Data/Recommend in
        # that state imports selector items from another context and creates
        # phantom jobs.
        job_list_page_seen = False
        job_list_has_known_cards = False

        def _document_has_job_cards(doc: DocumentInfo | None) -> bool:
            # This hint only gates legacy fallback. The confirmed reader already
            # recounts every container after selecting the open filter.
            if confirm_management:
                return False
            if doc is None or doc.element is None:
                return False
            return any(
                "job-item-container" in _element_class_name(node).split()
                for node in iter_raw_descendants(doc.element, walker=walker, max_nodes=6000)
            )

        def _document_job_card_count(doc: DocumentInfo | None) -> int:
            if doc is None or doc.element is None:
                return 0
            return sum(
                1
                for node in iter_raw_descendants(doc.element, walker=walker, max_nodes=6000)
                if "job-item-container" in _element_class_name(node).split()
            )

        def unsafe(current_docs):
            return (self.detect_boss_app_error_window()
                    or _detect_state_chat_abort_reason({"documents": current_docs})
                    or any(LOGIN_ROUTE_RE.search(d.url or "") for d in current_docs))

        expected_rows = 0
        management_confirmed = False

        def read_visual(doc):
            from job_ocr import read_visual_jobs, recognize

            def live_bounds():
                if self._monotonic() - fetch_started > 51:
                    raise VisualReadError("budget")
                fresh = self.discover_documents(win.hwnd, timeout_s=0.35)
                if unsafe(fresh):
                    raise VisualReadError("blocked")
                current = _find_job_list_doc(fresh)
                if not current or current.is_offscreen or current.url != doc.url:
                    raise VisualReadError("page_lost")
                bounds = _element_bounds(current.element)
                if not _bounds_available(bounds):
                    raise VisualReadError("missing_bounds")
                return bounds

            def scroll(delta, notches):
                bounds = live_bounds()
                result = backend.scroll_render_point_wheel(
                    win.hwnd, bounds["x"] + bounds["width"] // 2, bounds["y"] + bounds["height"] // 2,
                    delta=delta, notches=notches,
                )
                if not result.get("ok"):
                    raise VisualReadError("scroll_failed")
                self._sleep(0.45)

            def snapshot():
                return recognize(self.capture_region_frame(live_bounds(), hwnd=win.hwnd))

            mark("ocr_start")
            try:
                return read_visual_jobs(snapshot, scroll, mark)
            except VisualReadError:
                raise
            except Exception as err:
                mark("ocr_error", error=type(err).__name__)
                raise VisualReadError("reader_failed") from err

        def read_cards(doc):
            nonlocal expected_rows, management_confirmed
            if visual_fallback:
                cards, pages = read_visual(doc)
                paging_meta.update(complete=True, method="visual_ocr", pages=pages)
                management_confirmed = True
                mark("ocr_verified", jobs=len(cards), pages=pages)
                return cards
            from job_paging import PagingConfig
            mark("scan_cards")
            with uia_observation(self):
                expected_rows = _document_job_card_count(doc)
            mark("paging", containers=expected_rows)
            remaining = 60.0 - (self._monotonic() - fetch_started)
            if remaining <= 0 or paging_meta.get("reason") == "time":
                paging_meta.update(reason="time", complete=False)
                return []
            paging_meta.clear()
            cards = self._read_job_list_paged(
                doc,
                walker=walker,
                win=win,
                allow_navigation=allow_navigation,
                is_unsafe=unsafe,
                paging_meta=paging_meta,
                config=PagingConfig(total_budget_s=remaining),
                trace_page=mark if trace else None,
            )
            mark("snapshot", parsed=len(cards), active=sum(is_open_boss_job(c) for c in cards),
                 subtitle_fragments=paging_meta.get("subtitle_fragments", 0),
                 clipped=sum(str(c.get("title") or "").endswith(("…", "...")) for c in cards),
                 pages=paging_meta.get("pages", 0), reason=paging_meta.get("reason", "empty"),
                 complete=paging_meta.get("complete", False), scrolls=len(paging_meta.get("scroll_calls", [])))
            return cards

        try:
            def _find_job_list_doc(doc_list: list[DocumentInfo]) -> DocumentInfo | None:
                # Prefer the inner /web/frame/job* iframe when present, then fall back to /web/client/job/list.
                inner = self._find_doc_matching(
                    doc_list,
                    lambda d: not d.is_offscreen and "/web/frame/job" in (d.url or "").lower(),
                )
                if inner is not None:
                    return inner
                return self._find_doc_matching(
                    doc_list,
                    lambda d: bool(
                        BOSS_JOB_LIST_URL_RE.match(d.url) or "/job/list" in (d.url or "").lower()
                    ),
                )

            # Selecting the status tab reloads the Chromium list. Poll the new document
            # without dispatching the same tab again while its cards are still loading.
            open_filter_ready = include_closed

            def ensure_open_filter(doc):
                nonlocal open_filter_ready
                if not open_filter_ready:
                    mark("filter_probe")
                    with uia_observation(self):
                        open_filter_ready = self._try_select_open_jobs_filter(doc.element, walker=walker)
                    mark("filter", ready=open_filter_ready)

            # 1) Position B: Read an already-open Job Management document, or navigate to「职位」
            open_job_doc = _find_job_list_doc(docs)
            mark("management", already_open=open_job_doc is not None)
            if open_job_doc is not None:
                job_list_page_seen = True
                job_list_has_known_cards = _document_has_job_cards(open_job_doc)
                ensure_open_filter(open_job_doc)
                found = read_cards(open_job_doc)
                # BOSS can expose the job-list document before its virtual cards finish
                # rendering.  Treating that first empty read as authoritative makes the
                # self-check return zero jobs and suppresses all safe fallbacks.  Re-resolve
                # the document a few times so the same account's cards have a chance to settle.
                expected_card_count = expected_rows
                if (
                    (not found or (expected_card_count > len(found) and expected_card_count >= 2))
                    and win is not None
                    and backend is not None
                ):
                    for retry_no in range(6 if confirm_management else 3):
                        self._sleep(0.25 + retry_no * 0.2)
                        retry_docs = self.discover_documents(win.hwnd, timeout_s=0.35)
                        if unsafe(retry_docs):
                            return {"ok": False, "code": "boss_operation_blocked", "jobs": []}
                        retry_doc = _find_job_list_doc(retry_docs)
                        if retry_doc is None:
                            continue
                        job_list_page_seen = True
                        job_list_has_known_cards = (
                            job_list_has_known_cards or _document_has_job_cards(retry_doc)
                        )
                        ensure_open_filter(retry_doc)
                        found = read_cards(retry_doc)
                        expected_card_count = expected_rows
                        if found and (
                            expected_card_count <= len(found) or retry_no == 2
                        ):
                            open_job_doc = retry_doc
                            break
                if found:
                    job_list_items = found
                    sources_used.append("job_management")

            if not job_list_page_seen and allow_navigation and win is not None and backend is not None:
                nav_jobs = left_nav.get("nav_jobs")
                if _is_live_element(nav_jobs):
                    try:
                        mark("enter_jobs")
                        self._dispatch_left_nav_click("nav_jobs", initial_element=nav_jobs, walker=walker)
                        mark("wait_document")
                        navigated = True
                        deadline = self._monotonic() + max(12.0 if confirm_management else 0.3, float(wait_seconds))
                        while self._monotonic() < deadline:
                            self._sleep(0.25)
                            nav_docs = self.discover_documents(win.hwnd, timeout_s=0.25)
                            if unsafe(nav_docs):
                                return {"ok": False, "code": "boss_operation_blocked", "jobs": []}
                            jdoc = _find_job_list_doc(nav_docs)
                            if jdoc is not None:
                                job_list_page_seen = True
                                job_list_has_known_cards = _document_has_job_cards(jdoc)
                                ensure_open_filter(jdoc)
                                found = read_cards(jdoc)
                                if found:
                                    job_list_items = found
                                    if "job_management" not in sources_used:
                                        sources_used.append("job_management")
                                    if confirm_management or any(item.get("metrics_complete") for item in found):
                                        break
                    except VisualReadError:
                        raise
                    except Exception as err:
                        mark("navigation_error", error=type(err).__name__)

            # Keep the same job page open until two independent UIA snapshots agree.
            # Re-entering from chat between reads can discard the still-loading job frame.
            if confirm_management and not management_confirmed and job_list_items and win is not None and backend is not None:
                from job_paging import _confirmed_job_set

                def snapshot():
                    if len(job_list_items) < expected_rows:
                        return None
                    return _confirmed_job_set({
                        "source": "job_management", "paging": paging_meta,
                        "jobs": [j for j in job_list_items if include_closed or is_open_boss_job(j)],
                    })

                previous = snapshot()
                for delay in (0.55, 0.8, 1.2):
                    # A slow first scan leaves too little of the worker's 60 s budget
                    # for another scan. Let the parent compare two complete visits.
                    if (previous or paging_meta.get("complete")) and self._monotonic() - fetch_started >= 26.0:
                        mark("verify_next_worker")
                        break
                    # Clipped names need ID-based enrichment and another full worker read.
                    if any(j.get("boss_job_id") and j["title"].endswith(("…", "...")) for j in job_list_items):
                        break
                    if paging_meta.get("reason") == "time":
                        break
                    self._sleep(delay)
                    fresh = self.discover_documents(win.hwnd, timeout_s=0.6)
                    if unsafe(fresh):
                        return {"ok": False, "code": "boss_operation_blocked", "jobs": []}
                    fresh_id, fresh_label = _performance_account(self, fresh, walker)
                    if ((initial_account_id and fresh_id and fresh_id != initial_account_id)
                            or (account_label and fresh_label and fresh_label != account_label)):
                        return {"ok": False, "code": "boss_account_changed", "jobs": [],
                                "message": "读取期间 BOSS 账号已切换，请重新拉取岗位。"}
                    initial_account_id = initial_account_id or fresh_id
                    account_label = account_label or fresh_label
                    current_doc = _find_job_list_doc(fresh)
                    job_list_items = read_cards(current_doc) if current_doc else []
                    current = snapshot()
                    mark("verify", valid=bool(current), same=bool(current and current == previous))
                    if current is not None and current == previous:
                        management_confirmed = True
                        break
                    previous = current
                else:
                    if paging_meta.get("complete", True):
                        paging_meta.update(complete=False, reason="unstable")

            # 2) Position A (fallback only): Skip「数据」page dropdown completely whenever
            # Position B (「职位」/job/list) already yielded usable jobs, preventing an extra jump.
            has_primary_jobs = bool(
                job_list_items
                if include_closed
                else [j for j in job_list_items if is_open_boss_job(j)]
            )
            # Job Management is authoritative once it yielded usable cards.  The Data-Recruit
            # selector may retain a different previously selected job and must not contaminate
            # the account-wide published-job result.
            needs_full_title = any(j.get("boss_job_id") and j["title"].endswith(("…", "..."))
                                   for j in job_list_items)
            if include_data_dropdown and (needs_full_title or (not confirm_management and not has_primary_jobs and not job_list_has_known_cards)):
                if win is not None and backend is not None and unsafe(self.discover_documents(win.hwnd, timeout_s=0.25)):
                    return {"ok": False, "code": "boss_operation_blocked", "jobs": []}
                open_data_doc = self._find_doc_matching(
                    docs,
                    lambda d: bool(
                        BOSS_DATA_RECRUIT_URL_RE.match(d.url) or "/data-recruit" in (d.url or "").lower()
                    ),
                )
                if open_data_doc is not None:
                    dd_jobs = self._read_data_recruit_dropdown_jobs(
                        open_data_doc, walker=walker, include_closed=include_closed
                    )
                    if dd_jobs:
                        data_dropdown_items = dd_jobs
                        sources_used.append("data_recruit_dropdown")
                elif allow_navigation and win is not None and backend is not None:
                    nav_data = left_nav.get("nav_data")
                    if _is_live_element(nav_data):
                        try:
                            self._dispatch_left_nav_click("nav_data", initial_element=nav_data, walker=walker)
                            navigated_to_data = True
                            navigated = True
                            deadline = self._monotonic() + max(0.3, float(wait_seconds))
                            while self._monotonic() < deadline:
                                self._sleep(0.25)
                                nav_docs = self.discover_documents(win.hwnd, timeout_s=0.25)
                                if unsafe(nav_docs):
                                    return {"ok": False, "code": "boss_operation_blocked", "jobs": []}
                                ddoc = self._find_doc_matching(
                                    nav_docs,
                                    lambda d: bool(
                                        BOSS_DATA_RECRUIT_URL_RE.match(d.url)
                                        or "/data-recruit" in (d.url or "").lower()
                                    ),
                                )
                                if ddoc is not None:
                                    dd_jobs = self._read_data_recruit_dropdown_jobs(
                                        ddoc, walker=walker, include_closed=include_closed
                                    )
                                    if dd_jobs:
                                        data_dropdown_items = dd_jobs
                                        sources_used.append("data_recruit_dropdown")
                                    break
                        except Exception:
                            pass
        except VisualReadError as err:
            mark("ocr_rejected", reason=str(err))
            if str(err) == "blocked":
                return {"ok": False, "code": "boss_operation_blocked", "jobs": []}
            return {"ok": False, "code": "job_ocr_unverified", "jobs": [], "total_count": 0,
                    "paging": {"method": "visual_ocr", "complete": False, "reason": str(err)},
                    "message": "视觉 OCR 未能核对完整岗位和三项数据，请在 BOSS 职位管理中确认在招列表后重试。"}
        finally:
            if navigated and not unsafe(self.discover_documents(win.hwnd, timeout_s=0.25)):
                mark("restore", module=prev_module)
                restore_map = {
                    "recommend": ("nav_recommend", left_nav.get("nav_recommend")),
                    "chat": ("nav_chat", left_nav.get("nav_chat")),
                    "jobs": ("nav_jobs", left_nav.get("nav_jobs")),
                    "data": ("nav_data", left_nav.get("nav_data")),
                }
                restore_entry = restore_map.get(prev_module)
                if restore_entry and (prev_module != "jobs" or navigated_to_data) and _is_live_element(restore_entry[1]):
                    try:
                        self._dispatch_left_nav_click(restore_entry[0], initial_element=restore_entry[1], walker=walker)
                    except Exception:
                        pass

        # Recommendation is a fallback only.  Its selector/header is conversation-scoped and
        # can point at a single job unrelated to the account-wide list.
        recommend_items: list[dict[str, Any]] = []
        if job_list_items:
            # Data can complete a clipped title, never add membership to a management list.
            data_dropdown_items = _verified_title_completions(job_list_items, data_dropdown_items)
        extracted = merge_boss_published_jobs(job_list_items, data_dropdown_items)
        source_used = sources_used[0] if sources_used else "none"

        # 3) Fallback: Recommend job selector dropdown or active recommend header
        if not confirm_management and not extracted and not job_list_has_known_cards:
            rec_doc = layers.recommend_frame or layers.client_host
            if rec_doc is not None and rec_doc.element is not None:
                found = extract_published_jobs_from_document(
                    rec_doc.element, walker=walker, doc_url=rec_doc.url
                )
                if found:
                    extracted = found
                    recommend_items = found
                    sources_used.append("recommend_dropdown")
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
                            self.dispatch_action(selector_el)
                        except Exception:
                            pass

        if win is not None and backend is not None:
            final_docs = self.discover_documents(win.hwnd, timeout_s=0.35)
            if unsafe(final_docs):
                return {"ok": False, "code": "boss_operation_blocked", "jobs": []}
            final_account_id, final_label = _performance_account(self, final_docs, walker)
            if ((initial_account_id and final_account_id and initial_account_id != final_account_id)
                    or (account_label and final_label and final_label != account_label)):
                return {"ok": False, "code": "boss_account_changed", "jobs": [],
                        "message": "读取期间 BOSS 账号已切换，请重新拉取岗位。"}
        if job_list_items and len(job_list_items) < expected_rows:
            paging_meta.update(complete=False, reason="missing_cards", expected_rows=expected_rows)
        active_jobs = [j for j in extracted if is_open_boss_job(j)]
        closed_jobs = [j for j in extracted if not is_open_boss_job(j)]
        returned_jobs = extracted if include_closed else active_jobs
        paging_incomplete = bool(paging_meta) and not paging_meta.get("complete", True)
        source_counts = {
            "job_management": len([j for j in job_list_items if include_closed or is_open_boss_job(j)]),
            "data_recruit_dropdown": len([j for j in data_dropdown_items if include_closed or is_open_boss_job(j)]),
            "recommend_dropdown": len([j for j in recommend_items if include_closed or is_open_boss_job(j)]),
        }
        mark("result", source=source_used, jobs=len(returned_jobs), confirmed=management_confirmed,
             complete=not paging_incomplete)
        source_summary = (
            f"sources=job_management:{source_counts['job_management']},"
            f"data_recruit_dropdown:{source_counts['data_recruit_dropdown']},"
            f"recommend_dropdown:{source_counts['recommend_dropdown']};merged:{len(returned_jobs)};"
            f"elapsed_ms:{int((self._monotonic() - fetch_started) * 1000)};"
            f"paged:{bool(paging_meta.get('pages', 0) > 1)}"
        )

        return {
            "ok": True,
            "code": "ok" if returned_jobs else "no_published_jobs_found",
            "message": (
                (
                    f"已拉取 {len(returned_jobs)} 个 BOSS 已发布岗位"
                    + ("（岗位列表可能未读完，请稍后再拉取一次）" if paging_incomplete else "")
                )
                if returned_jobs
                else "当前未在 BOSS 工作台读取到已发布岗位，请确认已发布在招职位或进入「职位管理」后点击重试"
            ),
            "paging": dict(paging_meta),
            "management_confirmed": management_confirmed,
            "source_counts": source_counts,
            "source_summary": source_summary,
            "action_hint": "" if returned_jobs else "open_boss_jobs",
            "source": source_used,
            "sources": sources_used,
            "account_label": account_label or "当前BOSS账号",
            "observed_account_label": account_label,
            "boss_account_id": initial_account_id or None,
            "jobs": returned_jobs,
            "total_count": len(returned_jobs),
            "active_count": len(active_jobs),
            "closed_count": len(closed_jobs),
            "fetched_at": time.strftime("%H:%M:%S"),
        }

    def collect_monthly_performance(
        self, jobs: list[dict[str, Any]], *, today: str, allow_navigation: bool = True,
        job_account: tuple[str, str] = ("", ""),
        discover_jobs: bool = False,
        progress: Callable[[int, int], None] | None = None,
        jobs_deadline: float | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Read the current month's detail table in each verifiable open-job scope."""
        if today.endswith("-01") or getattr(self, "backend", None) is None:
            return {}
        procs = self.backend.list_boss_processes()
        if not procs:
            return {}
        state = self.detect_state(ax_timeout_s=0.35)
        win = getattr(self, "bound_window", None)
        if not win or _detect_state_chat_abort_reason(state):
            return {}
        walker = self._resolve_walker()
        initial = self.discover_documents(win.hwnd, timeout_s=0.35)
        left = self.classify_document_layers(initial).client_host
        nav = self.extract_left_nav(left, walker=walker) if left else {}
        account, label = _performance_account(self, initial, walker)
        expected_account, expected_label = job_account
        if (expected_account and account and expected_account != account) or (
            expected_label and label and not account and expected_label != label
        ):
            jobs = []
        blocked = False
        moved = False
        checking_jobs = False

        def jobs_expired():
            return checking_jobs and jobs_deadline is not None and time.monotonic() >= jobs_deadline

        def read():
            with uia_observation(self):
                return read_checked()

        def read_checked():
            nonlocal blocked
            if cancel and cancel():
                blocked = True
            if blocked:
                return None
            docs = self.discover_documents(win.hwnd, timeout_s=0.25)
            observed_account, observed_label = _performance_account(self, docs, walker)
            blocked = bool(
                not docs or self.detect_boss_app_error_window()
                or _detect_state_chat_abort_reason({"documents": docs})
                or any(LOGIN_ROUTE_RE.search(doc.url or "") for doc in docs)
                or (account and observed_account and observed_account != account)
                or (label and not account and observed_label and observed_label != label)
            )
            if blocked:
                return None
            matches = [doc.element for doc in docs if doc.element is not None and not doc.is_offscreen
                       and BOSS_DATA_RECRUIT_URL_RE.match(doc.url)]
            return matches[0] if len(matches) == 1 else None

        def wait_for(observe, timeout=8.0):
            deadline = self._monotonic() + timeout
            while not blocked and not jobs_expired():
                value = observe()
                if value or self._monotonic() >= deadline:
                    return value
                self._sleep(0.15)
            return None

        def click(node):
            if blocked or (cancel and cancel()) or not _is_live_element(node):
                return False
            try:
                self.dispatch_action_once(node)
                return True
            except Exception:
                click_render = getattr(getattr(self, "backend", None), "click_render_point_for_element", None)
                if callable(click_render) and win is not None:
                    try:
                        return bool(click_render(win.hwnd, node))
                    except Exception:
                        return False
                return False

        def named(doc, label):
            with uia_observation(self):
                return _find_clickable_node_matching(
                    doc, lambda name, _: name == label, walker=walker,
                    control_types=(CT_BUTTON, CT_HYPERLINK, CT_GROUP, CT_TEXT, 50019),
                )

        def header():
            with uia_observation(self):
                doc = read_checked()
                return _overview_filter(doc, walker, date_filter=False) if doc is not None else None

        month = today[:7]

        def page(scope):
            with uia_observation(self):
                doc = read_checked()
                if doc is None:
                    return None
                current = _overview_filter(doc, walker, date_filter=False)
                selected = _overview_filter_label(current, walker) if current is not None else ""
                if not selected or (scope is not None and selected != scope):
                    return None
                months = set()
                for node in iter_raw_descendants(
                    doc, walker=walker, max_nodes=1800,
                    skip_subtree=lambda node: _element_control_type(node) in (50028, 50036),
                ):
                    if _element_is_offscreen(node):
                        continue
                    for raw_text in (_element_name(node).strip(), _element_value(node).strip()):
                        if raw_text and (match := _MONTHLY_MONTH.fullmatch(raw_text)):
                            months.add(f"{int(match[1]):04d}-{int(match[2]):02d}")
                table, headers, rows = _monthly_visible_table(doc, walker)
                if table is None or months != {month}:
                    return None
                parsed = parse_monthly_performance_rows(headers, rows, month=month, today=today)
                return (doc, table, parsed, current, selected) if parsed else None

        def stable_page(scope):
            candidate = page(scope)
            if not candidate or not candidate[2]:
                return None
            self._sleep(0.35)
            settled = page(scope)
            return settled if settled and settled[2] == candidate[2] else None

        def collect(scope, first):
            doc, table, rows = first[:3]
            def scroll_read(pattern, percent):
                if blocked or jobs_expired() or (cancel and cancel()):
                    return None
                pattern.SetScrollPercent(-1.0, percent)
                self._sleep(0.125)
                visible = wait_for(lambda: page(scope), timeout=1.5)
                return visible[2] if visible else None

            def restore(pattern):
                if read() is not None:
                    with contextlib.suppress(Exception):
                        pattern.SetScrollPercent(-1.0, 0.0)

            return _collect_monthly_pages(
                rows, today, job=scope != "全部职位",
                scroller=lambda: _performance_scroller(doc, table, walker),
                scroll_read=scroll_read, restore=restore,
            )

        def choose(scope, job=None, trigger=None):
            if trigger is None:
                trigger = header()
            if not click(trigger):
                return False
            self._sleep(0.10)
            def find_option(doc):
                with uia_observation(self):
                    if job is None:
                        direct = _find_clickable_node_matching(
                            doc, lambda name, _: name == scope, walker=walker, control_types=(CT_LIST_ITEM,),
                        )
                        if direct is not None:
                            return direct
                        # BOSS Electron ListItems often have empty CurrentName with text in child Text nodes.
                        for desc in iter_raw_descendants(doc, walker=walker, max_nodes=1200):
                            if _element_is_offscreen(desc) or _element_control_type(desc) != CT_LIST_ITEM:
                                continue
                            child_text = " ".join(
                                _element_name(ch).strip()
                                for ch in iter_raw_descendants(desc, walker=walker, max_nodes=12)
                                if _element_control_type(ch) in (CT_TEXT, CT_HYPERLINK) and _element_name(ch).strip()
                            ).strip()
                            if child_text == scope:
                                return desc
                        return None
                    pairs = _extract_data_recruit_dropdown_elements(doc, walker=walker)
                    options = [node for item, node in pairs if _monthly_job_match(job, item)]
                    return options[0] if len(options) == 1 else None

            doc = read()
            if doc is not None and click(find_option(doc)):
                return True
            try:
                with uia_observation(self):
                    menus = [node for node in iter_raw_descendants(doc, walker=walker, max_nodes=1200)
                             if not _element_is_offscreen(node)
                             and "ui-select-dropdown" in _element_class_name(node).split()]
                if len(menus) == 1 and (pattern := _vertical_scroll_pattern(menus[0])) is not None:
                    for step in range(21):
                        if jobs_expired() or read() is None:
                            return False
                        pattern.SetScrollPercent(-1.0, step * 5.0)
                        self._sleep(0.125)
                        if click(find_option(read())):
                            return True
            except Exception:
                pass
            click(header())
            return False

        result: dict[str, Any] = {"boss_account_label": label, "boss_account_id": account or None,
                                  "scopes": [], "skipped_count": 0}
        try:
            doc = next((d.element for d in initial if not d.is_offscreen and BOSS_DATA_RECRUIT_URL_RE.match(d.url)), None)
            if doc is None and allow_navigation and not blocked and not (cancel and cancel()):
                try:
                    self._dispatch_left_nav_click("nav_data", initial_element=nav.get("nav_data"), walker=walker)
                    moved = True
                except Exception:
                    moved = False
                doc = wait_for(read) if moved else None
            if doc is None or not allow_navigation:
                return result
            monthly = named(doc, "月报") or wait_for(lambda: named(read(), "月报"))
            if not _is_element_selected(monthly, walker) and not click(monthly):
                return result
            self._sleep(0.12)
            details = wait_for(lambda: named(read(), "明细数据"))
            if not _is_element_selected(details, walker) and not click(details):
                return result
            self._sleep(0.15)
            first = wait_for(lambda: page(None))
            if first is None:
                return result
            if first[4] != "全部职位":
                baseline = first
                if not choose("全部职位", trigger=baseline[3]):
                    return result
                old = {row["stat_date"]: row for row in baseline[2]}
                old_table = _monthly_table_identity(baseline)
                first = wait_for(lambda: _changed_monthly_page(
                    page("全部职位"), old, old_table,
                ))
                if first is None and not blocked:
                    # A single job can have the exact same values as the aggregate.
                    first = stable_page("全部职位")
            if first is None:
                return result
            all_rows = collect("全部职位", first)
            if all_rows:
                result["scopes"].append({"items": all_rows})
            checking_jobs = True
            if not jobs and discover_jobs and not blocked and not jobs_expired():
                trigger = header()
                if click(trigger):
                    self._sleep(0.2)
                    dd_doc = read()
                    if dd_doc is not None:
                        with uia_observation(self):
                            pairs = _extract_data_recruit_dropdown_elements(dd_doc, walker=walker)
                            jobs = [item for item, _ in pairs if item.get("title")]
                    click(header())
                    self._sleep(0.125)
            yesterday = f"{today[:8]}{int(today[-2:]) - 1:02d}"
            baseline = first if not discover_jobs else None
            for index, job in enumerate(jobs):
                if blocked:
                    break
                if jobs_expired():
                    result["skipped_count"] += len(jobs) - index
                    break
                if progress:
                    progress(index + 1, len(jobs))
                title = job.get("title", "")
                # Without a unique visible selected label, scope cannot be verified.
                if not title or sum(other.get("title") == title for other in jobs) != 1:
                    result["skipped_count"] += 1
                    continue
                try:
                    baseline = baseline or page(None)
                    if not baseline:
                        result["skipped_count"] += 1
                        continue
                    old_rows = {row["stat_date"]: row for row in baseline[2]}
                    trigger = baseline[3]
                    old_table = _monthly_table_identity(baseline)
                    baseline = None
                    if choose(title, job, trigger):
                        self._sleep(0.16)
                        first = wait_for(lambda: _changed_monthly_page(
                            page(title), old_rows, old_table,
                        ), timeout=1.5)
                        if first is None and not blocked and not jobs_expired():
                            # Reused Vue table: fast path only for two matching zero tails.
                            candidate = stable_page(title)
                            if candidate and _monthly_zero_tail(candidate[2], yesterday):
                                first = candidate
                            else:
                                first = wait_for(lambda: _changed_monthly_page(
                                    page(title), old_rows, old_table,
                                ), timeout=4.5)
                                if first is None and not blocked and not jobs_expired():
                                    first = stable_page(title)
                        baseline = first
                        rows = collect(title, first) if first is not None else []
                        if _monthly_zero_tail(rows, yesterday):
                            result["zero_count"] = result.get("zero_count", 0) + 1
                            continue
                        if rows and rows[-1]["stat_date"] == yesterday:
                            scope = {"boss_job_title": title, "items": rows}
                            if job.get("boss_job_id"):
                                scope["boss_job_id"] = job["boss_job_id"]
                            result["scopes"].append(scope)
                            if len(rows) != int(today[-2:]) - 1:
                                result["skipped_count"] += 1
                            continue
                except Exception:
                    pass
                result["skipped_count"] += 1
            checking_jobs = False
            if not blocked and jobs:
                trigger = baseline[3] if baseline else header()
                selected = baseline[4] if baseline else _overview_filter_label(trigger, walker)
                if selected not in ("", "全部职位"):
                    choose("全部职位", trigger=trigger)
            return {} if blocked else result
        finally:
            if moved and not blocked and read() is not None:
                previous_nav = {"recommend": "nav_recommend", "chat": "nav_chat", "jobs": "nav_jobs"}
                nav_key = previous_nav.get(state.get("active_module"), "nav_recommend")
                with contextlib.suppress(Exception):
                    self._dispatch_left_nav_click(nav_key, initial_element=nav.get(nav_key), walker=walker)

    def collect_daily_performance(
        self,
        *,
        stat_date: str | None = None,
        collect_per_job: bool = True,
        per_job_timeout_s: float = 5.0,
        max_jobs: int = 20,
        wait_seconds: float = 5.0,
        allow_navigation: bool = True,
        cancel: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Collect yesterday's 8 recruiter performance KPIs from BOSS「数据」→「数据概览」.

        Selects ``回查YYYY-MM-DD`` (yesterday) in the date selector, captures the ``all_jobs``
        aggregate across all 8 metrics (``我看过``, ``看过我``, ``我打招呼``, ``牛人新招呼``,
        ``我沟通``, ``收获简历``, ``交换电话微信``, ``接受面试``), and best-effort iterates
        each valid job in the top-right「全部职位」dropdown for ``per_job`` metrics without
        blocking global summary on any slow or unselectable job.
        """
        start_yesterday = yesterday_china_iso()
        target_date = str(stat_date or start_yesterday).strip()
        target_label = format_boss_backcheck_date_label(target_date)

        state_info = self.detect_state(ax_timeout_s=0.35)
        state_name = str(state_info.get("state") or "not_running")
        abort_reason = _detect_state_chat_abort_reason(state_info)
        if not abort_reason and getattr(self, "backend", None) is not None and self.detect_boss_app_error_window():
            abort_reason = "anomaly:boss_app_error"
        if abort_reason:
            return {
                "ok": False,
                "code": abort_reason if abort_reason.startswith("anomaly:") else f"boss_{state_name}",
                "message": "BOSS 客户端尚未登录工作台，暂无法采集昨日业绩数据",
                "stat_date": target_date,
                "date_label": target_label,
                "date_selected": False,
                "boss_account_label": "",
                "records": [],
                "all_jobs_metrics": {},
                "per_job_count": 0,
                "discovered_job_titles": [],
                "skipped_jobs": [],
                "collected_at": time.strftime("%H:%M:%S"),
            }

        walker = self._resolve_walker()
        win = getattr(self, "bound_window", None)
        backend = getattr(self, "backend", None)
        docs = (
            self.discover_documents(win.hwnd, timeout_s=0.35)
            if (win is not None and backend is not None)
            else []
        )
        account_id = _extract_boss_account_id(docs, walker)
        account_label = ""
        for doc in docs:
            if doc.element is not None:
                found_acc = extract_boss_account_name(doc.element, walker=walker)
                if found_acc:
                    account_label = found_acc
                    break

        layers = self.classify_document_layers(docs)
        left_nav = self.extract_left_nav(layers.client_host, walker=walker) if layers.client_host else {}
        prev_module = str(state_info.get("active_module") or layers.active_module or "recommend")
        navigated = False

        data_doc = self._find_doc_matching(
            docs,
            lambda d: bool(
                BOSS_DATA_RECRUIT_URL_RE.match(d.url) or "/data-recruit" in (d.url or "").lower()
            ),
        )

        records: list[dict[str, Any]] = []
        all_metrics: dict[str, int] = {}
        discovered_titles: list[str] = []
        skipped_jobs: list[str] = []
        blocked = False

        try:
            if data_doc is None and allow_navigation and win is not None and backend is not None:
                nav_data = left_nav.get("nav_data")
                if _is_live_element(nav_data):
                    try:
                        invoke = _resolve_invoke_action(nav_data)
                        if invoke is None:
                            self._dispatch_left_nav_click("nav_data", initial_element=nav_data, walker=walker)
                        else:
                            assert_safe_action_target(nav_data, walker=walker)
                            try:
                                with self._noactivate_scope():
                                    invoke()
                            except Exception:
                                self._dispatch_left_nav_click("nav_data", initial_element=nav_data, walker=walker)
                        navigated = True
                        deadline = self._monotonic() + max(0.3, float(wait_seconds))
                        while self._monotonic() < deadline:
                            self._sleep(0.25)
                            nav_docs = self.discover_documents(win.hwnd, timeout_s=0.25)
                            data_doc = self._find_doc_matching(
                                nav_docs,
                                lambda d: bool(
                                    BOSS_DATA_RECRUIT_URL_RE.match(d.url)
                                    or "/data-recruit" in (d.url or "").lower()
                                ),
                            )
                            if data_doc is not None:
                                break
                    except Exception:
                        data_doc = None

            if data_doc is None or data_doc.element is None:
                return {
                    "ok": False,
                    "code": "data_page_unavailable",
                    "message": "未能定位 BOSS 左侧「数据」页文档节点，请打开「数据」页后重试",
                    "stat_date": target_date,
                    "date_label": target_label,
                    "date_selected": False,
                    "boss_account_label": account_label or "当前BOSS账号",
                    "records": [],
                    "all_jobs_metrics": all_metrics,
                    "per_job_count": 0,
                    "discovered_job_titles": [],
                    "skipped_jobs": [],
                    "collected_at": time.strftime("%H:%M:%S"),
                }

            def read_document() -> Any:
                nonlocal blocked
                if cancel and cancel():
                    blocked = True
                if blocked:
                    return None
                fresh_docs = self.discover_documents(win.hwnd, timeout_s=0.25) if win and backend else []
                blocked = bool(
                    self.detect_boss_app_error_window()
                    or _detect_state_chat_abort_reason({"documents": fresh_docs})
                    or any(LOGIN_ROUTE_RE.search(doc.url or "") for doc in fresh_docs)
                )
                if blocked:
                    return None
                matches = [
                    doc.element for doc in fresh_docs
                    if doc.element is not None and not doc.is_offscreen
                    and BOSS_DATA_RECRUIT_URL_RE.match(doc.url)
                ]
                return matches[0] if len(matches) == 1 else None

            if allow_navigation:
                visible = read_document()
                overview = _find_clickable_node_matching(
                    visible, lambda label, _: label == "数据概览", walker=walker,
                    control_types=(CT_BUTTON, CT_HYPERLINK, CT_GROUP, CT_TEXT, 50019),
                )
                if _is_live_element(overview) and not _is_element_selected(overview, walker):
                    try:
                        self.dispatch_action_once(overview)
                    except BossElectronError:
                        pass

            def snapshot(doc: Any) -> tuple[str, str, dict[str, Any]]:
                date_control, scope_control = _overview_filters(doc, walker)

                def filters() -> tuple[str, str]:
                    if (date_control is None or scope_control is None
                            or _element_is_offscreen(date_control) or _element_is_offscreen(scope_control)):
                        return "", ""
                    return (
                        _overview_selected_date(date_control, start_yesterday, walker),
                        _overview_filter_label(scope_control, walker),
                    )

                original_bounds = (_element_bounds(date_control), _element_bounds(scope_control))
                selected = filters()
                parsed = extract_performance_metrics_from_document(doc, walker=walker)
                final_bounds = (_element_bounds(date_control), _element_bounds(scope_control))
                actual_date, scope = selected if original_bounds == final_bounds and selected == filters() else ("", "")
                return actual_date, scope, parsed

            def current_filters() -> tuple[str, str]:
                date_control, scope_control = _overview_filters(read_document(), walker)
                return (
                    _overview_selected_date(date_control, start_yesterday, walker),
                    _overview_filter_label(scope_control, walker),
                )

            def wait_for_snapshot(
                expected_date: str, scope: str, before: dict[str, Any], timeout: float, *, switched: bool,
            ) -> dict[str, Any]:
                deadline = self._monotonic() + max(0.75, timeout)
                last = None
                stable_since = 0.0
                observed_busy = False
                observed_cleared = False
                result: dict[str, Any] = {}
                verified_partial: dict[str, Any] = {}
                while self._monotonic() < deadline and not blocked and yesterday_china_iso() == start_yesterday:
                    actual_date, current_scope, parsed = snapshot(read_document())
                    if actual_date == expected_date and current_scope == scope:
                        result = parsed
                        observed_busy |= parsed["busy"]
                        observed_cleared |= parsed["metrics_cleared_while_loading"]
                        content_date = parsed["content_date"]
                        changed = parsed["metrics"] != before["metrics"]
                        new_content_date = content_date == expected_date and content_date != before["content_date"]
                        # Some responses replace the data before UIA ever exposes a spinner.
                        complete_change = changed and (
                            parsed["found_count"] == before["found_count"] == len(_PERFORMANCE_METRIC_KEYS)
                        )
                        refreshed = new_content_date or (
                            observed_busy and (changed or observed_cleared or content_date == expected_date)
                        ) or complete_change
                        fresh = refreshed if switched else content_date == expected_date
                        if fresh and not parsed["busy"] and content_date in ("", expected_date):
                            signature = (parsed["raw_metrics"], parsed["metric_status"])
                            if signature != last:
                                stable_since = self._monotonic()
                                verified_partial = {}
                            elif self._monotonic() - stable_since >= 0.5:
                                if parsed["found_count"] == len(_PERFORMANCE_METRIC_KEYS):
                                    return {**parsed, "verified": True}
                                if parsed["found_count"]:
                                    verified_partial = {**parsed, "verified": True}
                            last = signature
                        else:
                            last = None
                            verified_partial = {}
                    else:
                        last = None
                        verified_partial = {}
                    self._sleep(0.125)
                return verified_partial or result

            def dispatch(
                node: Any, *, once: bool = False, option: bool = False, prefer_invoke: bool = False,
            ) -> bool:
                if node is None or blocked or (cancel and cancel()) or yesterday_china_iso() != start_yesterday:
                    return False
                invoke = _resolve_invoke_action(node) if prefer_invoke else None
                if invoke is not None:
                    try:
                        assert_safe_action_target(node, walker=walker)
                    except BossElectronError:
                        return False
                    try:
                        with self._noactivate_scope():
                            invoke()
                    except Exception:
                        pass  # Verify the UI before deciding whether the action took effect.
                    return True
                try:
                    action = self.dispatch_action_once if once else self.dispatch_action
                    return bool(action(node).get("ok"))
                except BossElectronError as exc:
                    if once and str(exc).startswith("uia3_action_dispatch_failed"):
                        return True  # The provider may have scheduled the action before raising.
                    if option and str(exc).startswith("uia3_no_supported_action_pattern"):
                        try:
                            pattern = node.GetCurrentPattern(PAT_SELECTION_ITEM)
                            if pattern is None:
                                return False
                            if not hasattr(pattern, "Select"):
                                import comtypes.gen.UIAutomationClient as U

                                pattern = pattern.QueryInterface(U.IUIAutomationSelectionItemPattern)
                        except Exception:
                            return False
                        try:
                            pattern.Select()
                        except Exception:
                            pass  # Wait for verified selection even if the provider raised.
                        return True
                    return False

            def select_filter(matches: Callable[[str], bool], *, date_filter: bool, pending_date: str = "") -> bool:
                def matching_options(doc: Any) -> list[Any]:
                    return [
                        node for node in iter_raw_descendants(doc, walker=walker, max_nodes=1800)
                        if (_element_control_type(node) == CT_LIST_ITEM
                            or "ui-select-item" in _element_class_name(node).split())
                        and not _element_is_offscreen(node)
                        and matches(_overview_filter_label(node, walker))
                    ]

                doc = read_document()
                if pending_date:
                    # Only retry while the same date menu is still visibly open on the original date.
                    selector = _overview_filter(doc, walker, date_filter=True)
                    options = matching_options(doc)
                    click = getattr(backend, "click_element_point", None)
                    if (win is None or not callable(click) or len(options) != 1
                            or _overview_selected_date(selector, start_yesterday, walker) != pending_date
                            or _overview_filter_label(_overview_filter(doc, walker, date_filter=False), walker) != "全部职位"
                            or yesterday_china_iso() != start_yesterday):
                        return False
                    try:
                        return click(win.hwnd, options[0])
                    except BossElectronError:
                        return False
                opened_here = not matching_options(doc)
                if opened_here and not dispatch(
                    _overview_filter(doc, walker, date_filter=date_filter), once=True, prefer_invoke=True,
                ):
                    return False
                deadline = self._monotonic() + min(2.5, max(0.65, float(wait_seconds)))
                while self._monotonic() < deadline and not blocked and yesterday_china_iso() == start_yesterday:
                    doc = read_document()
                    options = matching_options(doc)
                    if len(options) == 1:
                        if dispatch(options[0], once=True, option=True, prefer_invoke=True):
                            return True
                        break
                    if options:
                        break
                    self._sleep(0.125)
                if opened_here:
                    dispatch(
                        _overview_filter(read_document(), walker, date_filter=date_filter),
                        once=True, prefer_invoke=True,
                    )
                return False

            def record(parsed: dict[str, Any], job_title: str = "", job_id: str = "") -> dict[str, Any]:
                metrics = parsed.get("metrics", {}) if parsed.get("verified") else {}
                item = {
                    "scope_type": "per_job" if job_title else "all_jobs",
                    "boss_job_title": job_title,
                    "unified_company_id": None,
                    "unified_job_id": None,
                    **metrics,
                    "raw_metrics": parsed.get("raw_metrics", {}) if metrics else {},
                    "collection_status": (
                        "success" if len(metrics) == len(_PERFORMANCE_METRIC_KEYS)
                        else "partial" if metrics else "failed"
                    ),
                    "metric_status": parsed.get("metric_status", {}),
                }
                if job_id:
                    item["boss_job_id"] = job_id
                return item

            actual_date, scope, before = snapshot(read_document())
            baseline_deadline = self._monotonic() + max(0.75, float(wait_seconds))
            while (not blocked and not (actual_date and scope and before["found_count"])
                   and self._monotonic() < baseline_deadline and yesterday_china_iso() == start_yesterday):
                self._sleep(0.125)
                actual_date, scope, before = snapshot(read_document())
            summary: dict[str, Any] = {}
            failure_code = "performance_date_unverified"
            if actual_date and scope and yesterday_china_iso() == start_yesterday:
                if scope != "全部职位":
                    if select_filter(lambda label: label == "全部职位", date_filter=False):
                        before = wait_for_snapshot(actual_date, "全部职位", before, wait_seconds, switched=True)
                        scope = "全部职位" if before.get("verified") else ""
                    else:
                        scope = ""
                if scope == "全部职位":
                    if actual_date == target_date and before["content_date"] != target_date:
                        # Without an independently dated result, establish a fresh baseline first.
                        today = (datetime.fromisoformat(start_yesterday) + timedelta(days=1)).date().isoformat()
                        if select_filter(lambda label: label in ("今日", "今日数据", today), date_filter=True):
                            before = wait_for_snapshot(today, scope, before, wait_seconds, switched=True)
                        else:
                            before = {}
                        actual_date = today if before.get("verified") else ""
                    if actual_date:
                        switched = actual_date != target_date
                        def target_option(label: str) -> bool:
                            return label in (target_label, target_date) or (
                                target_date == start_yesterday and label in ("昨日", "昨日数据", "昨天")
                            )

                        if not switched or select_filter(target_option, date_filter=True):
                            summary = wait_for_snapshot(target_date, scope, before, wait_seconds, switched=switched)
                        if (switched and not summary.get("verified")
                                and select_filter(target_option, date_filter=True, pending_date=actual_date)):
                            summary = wait_for_snapshot(target_date, scope, before, wait_seconds, switched=True)
                    if current_filters()[0] == target_date:
                        failure_code = ("performance_metrics_incomplete" if 0 < summary.get("found_count", 0)
                                        < len(_PERFORMANCE_METRIC_KEYS) else "performance_refresh_unverified")

            if summary.get("verified"):
                all_metrics = dict(summary["metrics"])
                records.append(record(summary))

            if records and collect_per_job and dispatch(
                _overview_filter(read_document(), walker, date_filter=False), prefer_invoke=True,
            ):
                self._sleep(0.125)
                pairs = _extract_data_recruit_dropdown_elements(read_document(), walker=walker, include_closed=False)
                discovered_titles = [job["title"] for job, _ in pairs if is_open_boss_job(job)]
                previous = summary
                menu_open = True
                for job, _ in pairs[:max(0, int(max_jobs))]:
                    title = job["title"]
                    if yesterday_china_iso() != start_yesterday:
                        break
                    if not is_open_boss_job(job) or discovered_titles.count(title) != 1:
                        skipped_jobs.append(title)
                        continue
                    if not menu_open:
                        if not dispatch(_overview_filter(read_document(), walker, date_filter=False), prefer_invoke=True):
                            skipped_jobs.append(title)
                            break
                        self._sleep(0.125)
                        menu_open = True
                    current_pairs = _extract_data_recruit_dropdown_elements(
                        read_document(), walker=walker, include_closed=False,
                    )
                    options = [node for item, node in current_pairs if item["key"] == job["key"]]
                    if len(options) != 1 or not dispatch(options[0], once=True, option=True, prefer_invoke=True):
                        records.append(record({}, title, job.get("boss_job_id", "")))
                        skipped_jobs.append(title)
                        break
                    menu_open = False
                    parsed = wait_for_snapshot(target_date, title, previous, per_job_timeout_s, switched=True)
                    if parsed.get("verified"):
                        records.append(record(parsed, title, job.get("boss_job_id", "")))
                    else:
                        records.append(record(parsed, title, job.get("boss_job_id", "")))
                        skipped_jobs.append(title)
                    previous = parsed if parsed.get("verified") else snapshot(read_document())[2]

                if menu_open:
                    dispatch(_overview_filter(read_document(), walker, date_filter=False), prefer_invoke=True)
                if current_filters()[1] != "全部职位":
                    select_filter(lambda label: label == "全部职位", date_filter=False)

            captured_date, _ = current_filters()
            day_changed = yesterday_china_iso() != start_yesterday
            if day_changed or captured_date != target_date:
                records.clear()
                all_metrics = {}
                failure_code = "performance_day_changed" if day_changed else "performance_date_unverified"
            date_selected = captured_date == target_date and not day_changed
        finally:
            if navigated and not blocked:
                current_docs = self.discover_documents(win.hwnd, timeout_s=0.25)
                if (_detect_state_chat_abort_reason({"documents": current_docs})
                        or self.classify_documents(current_docs) != "workbench_ready"):
                    current_docs = []
                restore_map = {
                    "recommend": left_nav.get("nav_recommend"),
                    "chat": left_nav.get("nav_chat"),
                    "jobs": left_nav.get("nav_jobs"),
                    "data": left_nav.get("nav_data"),
                }
                restore_target = restore_map.get(prev_module)
                if current_docs and _is_live_element(restore_target):
                    try:
                        self.dispatch_action(restore_target)
                    except Exception:
                        pass

        per_job_count = sum(
            r["scope_type"] == "per_job" and r["collection_status"] != "failed" for r in records
        )
        ok = len(records) > 0
        return {
            "ok": ok,
            "code": "ok" if ok and records[0]["collection_status"] == "success" else failure_code,
            "message": (
                f"已采集昨日（{target_date}）业绩汇总"
                + (f"及 {per_job_count} 个单岗位数据" if per_job_count else "")
                if ok
                else f"未在 BOSS「数据」页读取到昨日（{target_date}）业绩指标"
            ),
            "stat_date": target_date,
            "date_label": target_label,
            "date_selected": date_selected,
            "captured_stat_date": captured_date if ok and date_selected else None,
            "boss_account_id": account_id or None,
            "metric_status": summary.get("metric_status", {}),
            "boss_account_label": account_label or "当前BOSS账号",
            "records": records,
            "all_jobs_metrics": all_metrics,
            "per_job_count": per_job_count,
            "discovered_job_titles": discovered_titles,
            "skipped_jobs": skipped_jobs,
            "collected_at": time.strftime("%H:%M:%S"),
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
        # The BOSS workbench can report ready before its resume/document tree is mounted.
        # Give that tree up to ten seconds to appear, returning immediately once detected.
        if state_info.get("state") == "workbench_ready" and not docs:
            wait_deadline = time.monotonic() + 10.0
            while not docs and time.monotonic() < wait_deadline:
                time.sleep(0.5)
                refreshed = self.detect_state()
                if refreshed.get("state") != "workbench_ready":
                    break
                state_info = refreshed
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
            # BOSS may still be painting the resume surface when startup check reaches
            # the screenshot/readability step. Retry for up to ten seconds and continue
            # as soon as a valid frame is available.
            cap = self.capture_window_frame(state_info["window"]["hwnd"])
            wait_deadline = time.monotonic() + 10.0
            while not cap.get("ok") and time.monotonic() < wait_deadline:
                time.sleep(0.5)
                cap = self.capture_window_frame(state_info["window"]["hwnd"])
            screenshot_result = {
                "ok": cap["ok"],
                "reason": cap["reason"],
                "fallback_decision": cap["fallback_decision"],
                "backend": cap.get("backend"),
                "flags": cap.get("flags"),
                "width": cap.get("width"),
                "height": cap.get("height"),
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

    # ------------------------------------------------------------------ Native Chat / Auto-Reply Operations

    def _find_chat_document(self) -> DocumentInfo | None:
        docs = list(getattr(self, "bound_documents", None) or [])
        for doc in docs:
            if not doc.is_offscreen and BOSS_CHAT_URL_RE.match(doc.url or ""):
                return doc
        layers = getattr(self, "bound_layers", None)
        if (layers is not None and layers.client_host is not None and not layers.client_host.is_offscreen
                and BOSS_CHAT_URL_RE.match(layers.client_host.url or "")):
            return layers.client_host
        return None

    def read_unread_chat_badge(self, *, refresh_state: bool = True) -> int:
        """Read left-nav「消息」unread red-badge count with zero focus and zero page navigation."""
        if refresh_state or not getattr(self, "bound_documents", None):
            with contextlib.suppress(Exception):
                self.detect_state(ax_timeout_s=0.25)
        layers = getattr(self, "bound_layers", None)
        host_doc = layers.client_host if layers is not None else None
        if host_doc is None or not _is_live_element(host_doc.element):
            chat_doc = self._find_chat_document()
            if chat_doc is not None and _is_live_element(chat_doc.element):
                host_doc = chat_doc
        if host_doc is None or not _is_live_element(host_doc.element):
            return 0

        return self._read_uia(self._chat_badge_in_document, host_doc.element)

    @staticmethod
    def _chat_badge_in_document(root, *, walker):
        left_nav = extract_left_nav(root, walker=walker)
        nav_chat = left_nav.get("nav_chat")
        chat_bounds = _element_bounds(nav_chat) if _is_live_element(nav_chat) else {"x": 0, "y": 0, "width": 0, "height": 0}

        def _parse_badge_num(raw: str) -> int | None:
            s = str(raw or "").strip()
            m_named = re.fullmatch(r"(?:消息|沟通)\s*(\d{1,4})\+?", s)
            if m_named:
                return int(m_named.group(1))
            m_num = re.fullmatch(r"(\d{1,4})\+?", s)
            if m_num:
                return int(m_num.group(1))
            return None

        if _is_live_element(nav_chat):
            direct_val = _parse_badge_num(_element_name(nav_chat))
            if direct_val is not None and direct_val > 0:
                return direct_val
            for sub in iter_raw_descendants(nav_chat, walker=walker, max_nodes=16):
                if _element_is_offscreen(sub):
                    continue
                v = _parse_badge_num(_element_name(sub))
                if v is not None and v > 0:
                    return v

        best_count = 0
        for desc in iter_raw_descendants(root, walker=walker, max_nodes=260):
            if _element_is_offscreen(desc):
                continue
            ct = _element_control_type(desc)
            nm = " ".join(_element_name(desc).split()).strip()
            cls = _element_class_name(desc)
            if nm:
                m_menu = re.fullmatch(r"(?:消息|沟通)\s+(\d{1,4})\+?", nm)
                if m_menu:
                    return int(m_menu.group(1))
            if any(tok in cls for tok in ("menu-chat", "chat-global-entry")):
                for sub in iter_raw_descendants(desc, walker=walker, max_nodes=20):
                    if _element_is_offscreen(sub):
                        continue
                    v = _parse_badge_num(_element_name(sub))
                    if v is not None and v > best_count:
                        best_count = v
            elif ct == CT_TEXT and chat_bounds["width"] > 0 and nm:
                v = _parse_badge_num(nm)
                if v is not None and v > 0:
                    b = _element_bounds(desc)
                    if (
                        b["width"] > 0
                        and abs(b["x"] - chat_bounds["x"]) <= max(72, chat_bounds["width"] + 24)
                        and abs(b["y"] - chat_bounds["y"]) <= max(48, chat_bounds["height"] + 16)
                    ):
                        best_count = max(best_count, v)
        return best_count

    def ensure_chat_page(
        self,
        *,
        timeout_s: float = 8.0,
        poll_interval_s: float = 0.3,
    ) -> dict[str, Any]:
        """Ensure BOSS Electron is on「消息」page (``/web/client/index`` or ``/web/chat/index``)."""
        monotonic_fn = getattr(self, "_monotonic", time.monotonic)
        sleep_fn = getattr(self, "_sleep", time.sleep)
        started = monotonic_fn()
        state_info = self.detect_state(ax_timeout_s=0.45)
        state_name = str(state_info.get("state") or "not_running")
        if state_name != "workbench_ready":
            return {
                "ok": False,
                "state": state_name,
                "reason": f"boss_not_ready:{state_name}",
                "navigated": False,
                "previous_module": str(state_info.get("active_module") or "unknown"),
                "active_module": str(state_info.get("active_module") or "unknown"),
            }

        layers = getattr(self, "bound_layers", None)
        previous_module = str(state_info.get("active_module") or (layers.active_module if layers else "unknown"))
        chat_doc = self._find_chat_document()
        navigated = False

        if chat_doc is None or previous_module != "chat":
            walker = self._resolve_walker()
            left_nav = self.extract_left_nav(layers.client_host if layers else None, walker=walker)
            nav_chat = left_nav.get("nav_chat")
            if not _is_live_element(nav_chat):
                return {
                    "ok": False,
                    "state": state_name,
                    "reason": "nav_chat_not_found",
                    "navigated": False,
                    "previous_module": previous_module,
                    "active_module": previous_module,
                }
            try:
                self._dispatch_left_nav_click("nav_chat", initial_element=nav_chat, walker=walker)
                navigated = True
            except Exception as exc:
                return {
                    "ok": False,
                    "state": state_name,
                    "reason": f"nav_chat_click_failed:{exc}",
                    "navigated": False,
                    "previous_module": previous_module,
                    "active_module": previous_module,
                }

        deadline = started + max(0.5, float(timeout_s))
        while navigated or chat_doc is None or not _is_live_element(chat_doc.element):
            state_info = self.detect_state(ax_timeout_s=0.4)
            if state_info.get("state") != "workbench_ready":
                return {
                    "ok": False,
                    "state": str(state_info.get("state") or "unknown"),
                    "reason": f"boss_not_ready:{state_info.get('state')}",
                    "navigated": navigated,
                    "previous_module": previous_module,
                    "active_module": str(state_info.get("active_module") or "unknown"),
                }
            chat_doc = self._find_chat_document()
            if chat_doc is not None and _is_live_element(chat_doc.element):
                break
            now = monotonic_fn()
            if now >= deadline:
                break
            sleep_fn(min(max(0.05, float(poll_interval_s)), max(0.0, deadline - now)))

        ok = chat_doc is not None and _is_live_element(chat_doc.element)
        return {
            "ok": ok,
            "state": "workbench_ready",
            "reason": "ready" if ok else "chat_document_timeout",
            "navigated": navigated,
            "previous_module": previous_module,
            "active_module": "chat" if ok else str((getattr(self, "bound_layers", None) or DocumentLayers()).active_module),
            "elapsed_s": round(monotonic_fn() - started, 3),
        }

    def scan_chat_conversations(
        self,
        chat_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
        max_items: int = 40,
        recover_unread_tab: bool = False,
        known_job_titles: Any = (),
    ) -> list[dict[str, Any]]:
        """Scan BOSS chat sidebar conversation list items (both class-aware and RawView semantic)."""
        doc_obj = chat_doc if chat_doc is not None else self._find_chat_document()
        root = doc_obj.element if isinstance(doc_obj, DocumentInfo) else doc_obj
        if not _is_live_element(root):
            return []
        resolved_walker = self._resolve_walker(walker)
        items = self._read_uia(extract_chat_conversations,
            root, walker=resolved_walker, max_items=max_items, known_job_titles=known_job_titles,
        )
        if recover_unread_tab and not any(it.get("is_unread") for it in items):
            # Try clicking the「未读」filter pill if unread badge > 0 but unread rows are scrolled below viewport
            unread_tab = _find_clickable_node_matching(
                root,
                lambda txt, _n: txt == "未读" or bool(re.fullmatch(r"未读\s*[（(]?\d+\+?[)）]?", txt)),
                walker=resolved_walker,
                control_types=(CT_LIST_ITEM, CT_TAB_ITEM, CT_BUTTON, CT_GROUP, CT_TEXT),
            )
            if _is_live_element(unread_tab):
                with contextlib.suppress(Exception):
                    self.dispatch_action(unread_tab)
                    self._sleep(0.35)
                    self.detect_state(ax_timeout_s=0.3)
                    refreshed_doc = self._find_chat_document()
                    if refreshed_doc is not None and _is_live_element(refreshed_doc.element):
                        switched_items = self._read_uia(extract_chat_conversations,
                            refreshed_doc.element, walker=resolved_walker, max_items=max_items,
                            known_job_titles=known_job_titles,
                        )
                        if switched_items:
                            for s_it in switched_items:
                                s_it["is_unread"] = True
                                if not s_it.get("unread_count"):
                                    s_it["unread_count"] = 1
                            return switched_items
        return items

    def _click_chat_row(
        self, target: dict[str, Any], known_job_titles: Any, *,
        coordinate_only: bool = False, prefer_coordinate: bool = False,
        before_action: Callable[[], bool] | None = None,
    ) -> tuple[bool, tuple[int, int] | None]:
        """Reacquire the target row by identity before using its current physical bounds."""
        rows = self.scan_chat_conversations(known_job_titles=known_job_titles)
        matches = [
            row for row in rows
            if row.get("conversation_id") == target["conversation_id"]
            and row.get("candidate_name") == target["candidate_name"]
            and row.get("job_title") == target["job_title"]
            and (not target.get("native_conversation_id")
                 or row.get("native_conversation_id") == target["native_conversation_id"])
            and (not target.get("native_candidate_id")
                 or row.get("native_candidate_id") == target["native_candidate_id"])
            and (not target.get("native_geek_id") or row.get("native_geek_id") == target["native_geek_id"])
            and not row.get("native_identity_conflict")
            and row.get("identity_collision_count", 1) == target.get("identity_collision_count", 1)
            and (not target.get("require_unread") or row.get("is_unread"))
        ]
        window = self.bound_window
        if target.get("_recovery") and sum(
            (row.get("candidate_name"), row.get("job_title")) ==
            (target["candidate_name"], target["job_title"]) for row in rows
        ) != 1:
            return False, None
        if len(matches) != 1 or window is None:
            return False, None
        if matches[0].get("is_selected") is not False or matches[0].get("identity_ambiguous"):
            return False, None
        # On lists with neither a selected row nor a native thread ID, Invoke
        # can acknowledge the accessibility action without selecting the row.
        coordinate_only |= (
            prefer_coordinate and not matches[0].get("native_conversation_id")
            and not any(row.get("is_selected") for row in rows)
        )
        row = matches[0]["element"]
        if not _is_live_element(row) or _element_is_offscreen(row):
            return False, None
        walker = self._resolve_walker(None)
        name_nodes = [
            child for child in iter_raw_descendants(row, walker=walker, max_nodes=40)
            if _element_control_type(child) == CT_GROUP and not _element_is_offscreen(child)
            and " ".join(_element_name(child).split()) == target["candidate_name"]
            and not iter_raw_children(child, walker)
        ]
        name_node = name_nodes[0] if len(name_nodes) == 1 else None
        if not coordinate_only:
            # Prefer LegacyIAccessible.DoDefaultAction on the name node under WS_EX_NOACTIVATE
            # (verified 0 EVENT_SYSTEM_FOREGROUND, 0 EVENT_OBJECT_FOCUS, 0 IME drop), falling back
            # to InvokePattern under WS_EX_NOACTIVATE before row-level dispatch.
            name_legacy = None
            name_invoke = None
            if name_node is not None:
                try:
                    assert_safe_action_target(name_node, walker=walker)
                    try:
                        leg_pat = name_node.GetCurrentPattern(PAT_LEGACY)
                        if leg_pat is not None:
                            if not hasattr(leg_pat, "DoDefaultAction"):
                                import comtypes.gen.UIAutomationClient as U

                                leg_pat = leg_pat.QueryInterface(U.IUIAutomationLegacyIAccessiblePattern)
                            if callable(getattr(leg_pat, "DoDefaultAction", None)):
                                name_legacy = leg_pat.DoDefaultAction
                    except Exception:
                        name_legacy = None
                    name_invoke = _resolve_invoke_action(name_node)
                except BossElectronError:
                    pass
            if before_action is not None and not before_action():
                return False, None
            if name_legacy is not None or name_invoke is not None:
                import focus_guard

                with self._noactivate_scope(), focus_guard.self_input_scope():
                    dispatched = False
                    if name_legacy is not None:
                        try:
                            name_legacy()
                            dispatched = True
                        except Exception:
                            dispatched = False
                    if not dispatched and name_invoke is not None:
                        try:
                            name_invoke()
                        except Exception:
                            # The provider may deliver the action before reporting an error.
                            pass
                return True, None
            try:
                self.dispatch_action_once(row)
                return True, None
            except BossElectronError as exc:
                if str(exc).startswith("uia3_action_dispatch_failed"):
                    return True, None  # An invoked action may complete after the provider reports failure.
                if not str(exc).startswith("uia3_no_supported_action_pattern"):
                    return False, None
        bounds = _element_bounds(row)
        if bounds["width"] <= 0 or bounds["height"] <= 0:
            return False, None
        x = bounds["x"] + bounds["width"] // 2
        y = bounds["y"] + bounds["height"] // 2
        if name_node is not None:
            name_bounds = _element_bounds(name_node)
            nx = name_bounds["x"] + name_bounds["width"] // 2
            ny = name_bounds["y"] + name_bounds["height"] // 2
            if (
                name_bounds["width"] > 0 and name_bounds["height"] > 0
                and bounds["x"] <= nx < bounds["x"] + bounds["width"]
                and bounds["y"] <= ny < bounds["y"] + bounds["height"]
            ):
                x, y = nx, ny
        if before_action is not None and not before_action():
            return False, None
        click_direct = (
            getattr(self.backend, "click_chat_point_direct", None)
            if getattr(self, "_chat_ignore_foreground_guard", False)
            else None
        )
        if callable(click_direct):
            did_click = bool(click_direct(window.hwnd, row, (x, y)))
            return did_click, (x, y) if did_click else None
        click_element = getattr(self.backend, "click_element_point", None)
        did_click = (click_element(window.hwnd, row, (x, y)) if callable(click_element)
                     else self.backend.click_screen_point(window.hwnd, x, y))
        return did_click, (x, y) if did_click else None

    def open_chat_conversation(
        self,
        item: dict[str, Any],
        *,
        known_job_titles: Any = (),
        timeout_s: float = 4.5,
        poll_interval_s: float = 0.2,
        cancel_check_fn: Callable[[], str | None] | None = None,
        ignore_foreground_guard: bool = True,
    ) -> dict[str, Any]:
        """Open a row and verify the right pane before permitting any reply."""
        prev_ignore_fg = getattr(self, "_chat_ignore_foreground_guard", False)
        self._chat_ignore_foreground_guard = bool(ignore_foreground_guard)
        try:
            return self._open_chat_conversation_impl(
                item,
                known_job_titles=known_job_titles,
                timeout_s=timeout_s,
                poll_interval_s=poll_interval_s,
                cancel_check_fn=cancel_check_fn,
            )
        finally:
            self._chat_ignore_foreground_guard = prev_ignore_fg

    def _open_chat_conversation_impl(
        self,
        item: dict[str, Any],
        *,
        known_job_titles: Any = (),
        timeout_s: float = 4.5,
        poll_interval_s: float = 0.2,
        cancel_check_fn: Callable[[], str | None] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(item, dict) or item.get("native_identity_conflict"):
            return {"ok": False, "reason": "conversation_identity_incomplete"}
        expected_name = " ".join(str(item.get("candidate_name") or "").split())
        expected_job = " ".join(str(item.get("job_title") or "").split())
        expected_id = str(item.get("conversation_id") or "").strip()
        if (
            not expected_name or expected_name in _PLACEHOLDER_CHAT_CANDIDATE_NAMES
            or not expected_job or expected_job in _PLACEHOLDER_CHAT_JOB_TITLES or not expected_id
        ):
            return {"ok": False, "reason": "conversation_identity_incomplete"}

        target = dict(item, candidate_name=expected_name, job_title=expected_job, conversation_id=expected_id)
        was_selected = bool(item.get("is_selected"))
        clicked = False
        uia_action_dispatched = False
        click_points: list[tuple[int, int]] = []
        last_dialog: dict[str, Any] = {}
        reason = "conversation_row_not_clickable"
        switch_timeout = max(0.15, float(timeout_s))
        phase_timeout = max(0.15, switch_timeout / 2)
        attempt = 0
        baseline: tuple[Any, ...] | None = None
        prefer_coordinate = False
        pane_unchanged = True
        fallback_block: dict[str, Any] = {}

        def pane_identity(dialog: dict[str, Any]) -> tuple[Any, ...] | None:
            diagnostics = dialog.get("chat_diagnostics") or {}
            if dialog.get("ok") and dialog.get("candidate_name") and dialog.get("job_title"):
                return (dialog["candidate_name"], dialog["job_title"], dialog.get("selected_row_id"),
                        *_chat_native_expectations(dialog).values())
            if (dialog.get("reason") == "no_open_chat_dialog"
                    and diagnostics.get("selected_row_count") == 0
                    and not diagnostics.get("has_header_name") and not diagnostics.get("has_header_title")):
                return ("empty",)
            return None

        def before_action(*, verify_unchanged: bool) -> bool:
            if verify_unchanged:
                current = self.read_current_chat_dialog(known_job_titles=known_job_titles)
                if baseline is None or pane_identity(current) != baseline:
                    return False
            cancel = cancel_check_fn() if cancel_check_fn is not None else None
            state = self.detect_state(ax_timeout_s=0.3)
            abort = _detect_state_chat_abort_reason(state)
            if not abort and state.get("active_module") not in (None, "", "unknown", "chat"):
                abort = "chat_page_not_open"
            error = self.detect_boss_app_error_window()
            cancel = cancel or (cancel_check_fn() if cancel_check_fn is not None else None)
            if target.get("native_account_id") and self.read_bound_native_account_id() != target["native_account_id"]:
                abort = abort or "conversation_account_mismatch"
            if cancel or abort or error is not None:
                fallback_block.update(ok=False, reason=f"cancelled:{cancel}" if cancel else abort or "boss_app_error")
                if error is not None:
                    fallback_block["boss_error"] = error
                return False
            return True

        def _maybe_clear_lingering_resume_overlay(*, force_scan: bool = False) -> bool:
            layers = getattr(self, "bound_layers", None)
            has_resume_frame = bool(layers is not None and getattr(layers, "resume_frame", None) is not None)
            if not force_scan and not has_resume_frame:
                return False
            extract_fn = getattr(self, "extract_chat_resume_overlay", None)
            close_fn = getattr(self, "close_chat_online_resume", None)
            if not callable(extract_fn) or not callable(close_fn):
                return False
            if has_resume_frame:
                fallback_block.update(ok=False, reason="conversation_open_failed",
                                      detail_reason="resume_overlay_blocked")
            with contextlib.suppress(Exception):
                try:
                    ov = extract_fn(refresh_state=False)
                except TypeError:
                    ov = extract_fn()
                if ov is not None:
                    if cancel_check_fn and cancel_check_fn():
                        fallback_block.update(ok=False, reason="cancelled:before_overlay_close")
                        return False
                    kwargs = {}
                    if getattr(close_fn, "__func__", None) is BossElectronAdapter.close_chat_online_resume:
                        kwargs["cancel_check_fn"] = cancel_check_fn
                    fallback_block.update(ok=False, reason="conversation_open_failed",
                                          detail_reason="resume_overlay_blocked")
                    if close_fn(ov, timeout_s=2.5, **kwargs):
                        fallback_block.clear()
                        return True
            return False

        def _dialog_shows_overlay_obstruction(dialog: dict[str, Any]) -> bool:
            if not isinstance(dialog, dict):
                return False
            diag = dialog.get("chat_diagnostics") or {}
            msg_cnt = int(diag.get("message_row_count") or 0)
            list_cnt = int(diag.get("transcript_list_count") or 0)
            if msg_cnt == 0 and list_cnt >= 3:
                return True
            if not dialog.get("ok") and msg_cnt == 0 and diag.get("has_header_name"):
                return True
            return False

        overlay_rescue_done = False
        input_deadline = self._monotonic() + switch_timeout
        while attempt < 2:
            cancel = cancel_check_fn() if cancel_check_fn is not None else None
            if cancel:
                return {"ok": False, "reason": f"cancelled:{cancel}"}
            state = self.detect_state(ax_timeout_s=0.3)
            app_error = self.detect_boss_app_error_window()
            if app_error is not None:
                return {"ok": False, "reason": "boss_app_error", "boss_error": app_error,
                        "detail_reason": "boss_error_dialog_blocks_chat_pane"}
            abort = _detect_state_chat_abort_reason(state)
            if abort is not None:
                return {"ok": False, "reason": abort}
            if not overlay_rescue_done and _maybe_clear_lingering_resume_overlay(force_scan=False):
                overlay_rescue_done = True
                clicked = was_selected = False
                baseline = None
            if fallback_block:
                return fallback_block
            retry_coordinate = bool(attempt and clicked and not click_points and pane_unchanged
                                    and not was_selected)
            if retry_coordinate or (not clicked and not was_selected):
                cancel = cancel_check_fn() if cancel_check_fn is not None else None
                if cancel:
                    return {"ok": False, "reason": f"cancelled:{cancel}"}
                try:
                    if not attempt:
                        initial = self.read_current_chat_dialog(known_job_titles=known_job_titles)
                        if not overlay_rescue_done and _dialog_shows_overlay_obstruction(initial):
                            if _maybe_clear_lingering_resume_overlay(force_scan=True):
                                overlay_rescue_done = True
                                initial = self.read_current_chat_dialog(known_job_titles=known_job_titles)
                        if fallback_block:
                            return fallback_block
                        baseline = pane_identity(initial)
                        prefer_coordinate = (
                            initial.get("ok") and baseline is not None
                            and not initial.get("selected_row_id")
                            and (initial.get("chat_diagnostics") or {}).get("selected_row_count") == 0
                            and not target.get("native_conversation_id")
                        )
                        if initial.get("selected_row_id") == expected_id:
                            was_selected = True
                    did_click, point = (False, None) if was_selected else self._click_chat_row(
                        target, known_job_titles, coordinate_only=retry_coordinate,
                        prefer_coordinate=prefer_coordinate,
                        before_action=lambda: before_action(verify_unchanged=retry_coordinate),
                    )
                except BossElectronError as exc:
                    if str(exc) != "foreground_input_deferred":
                        raise
                    if retry_coordinate or self._monotonic() >= input_deadline:
                        return {"ok": False, "reason": "foreground_input_deferred"}
                    self._sleep(0.15)
                    continue
                if did_click and point is None:
                    uia_action_dispatched = True
                if point is not None:
                    click_points.append(point)
                if fallback_block:
                    return fallback_block
                clicked |= did_click
                if not did_click and not was_selected and not retry_coordinate:
                    attempt += 1
                    continue

            # UIA discovery and the baseline read can outlast the verification
            # interval. Budget each verification phase from the dispatch.
            can_retry = not attempt and clicked and not click_points and not was_selected
            deadline = self._monotonic() + (phase_timeout if can_retry or attempt else switch_timeout)
            late_read = False
            while True:
                cancel = cancel_check_fn() if cancel_check_fn is not None else None
                if cancel:
                    return {"ok": False, "reason": f"cancelled:{cancel}"}
                app_error = self.detect_boss_app_error_window()
                if app_error is not None:
                    return {"ok": False, "reason": "boss_app_error", "boss_error": app_error,
                            "detail_reason": "boss_error_dialog_blocks_chat_pane"}
                abort = _detect_state_chat_abort_reason(self.detect_state(ax_timeout_s=0.3))
                if abort is not None:
                    return {"ok": False, "reason": abort}
                last_dialog = self.read_current_chat_dialog(known_job_titles=known_job_titles)
                pane_unchanged &= baseline is not None and pane_identity(last_dialog) == baseline
                reason = str(last_dialog.get("reason") or "conversation_not_opened")
                if reason == "conversation_account_mismatch":
                    return {"ok": False, "reason": "conversation_mismatch", "detail_reason": reason}
                if last_dialog.get("ok"):
                    matched, reason = _chat_dialog_matches_expected(
                        last_dialog,
                        expected_name=expected_name,
                        expected_job=expected_job,
                        expected_conv_id=expected_id,
                        **_chat_native_expectations(target),
                    )
                    selected_id = last_dialog.get("selected_row_id")
                    # A present selection must be the exact target. When two visible rows
                    # share the header identity, the header alone cannot identify either.
                    if matched and (
                        (selected_id and selected_id != expected_id)
                        or (not selected_id and (item.get("identity_slot") or
                            last_dialog.get("chat_diagnostics", {}).get("same_header_identity_count", 0) > 1))
                    ):
                        matched, reason = False, "conversation_id_mismatch"
                    if matched:
                        return last_dialog
                    if reason == "conversation_account_mismatch" or (
                        reason == "conversation_id_mismatch" and _chat_native_conflict(target, last_dialog)
                    ):
                        return {"ok": False, "reason": "conversation_mismatch", "detail_reason": reason}
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    # A slow UIA pass can consume the whole budget during pane replacement.
                    # Make one final read with the same identity gates, never a blind second click.
                    if (not late_read and not can_retry and (clicked or was_selected)
                            and reason in ("no_open_chat_dialog", "chat_document_missing",
                                           "conversation_not_opened", "dialog_unavailable",
                                           "conversation_identity_incomplete", "chat_editor_missing",
                                           "missing_job_identity")):
                        late_read = True
                        self._sleep(.18)
                        continue
                    break
                self._sleep(min(max(0.05, float(poll_interval_s)), remaining))
            if not can_retry:
                if (
                    not attempt
                    and not overlay_rescue_done
                    and (_dialog_shows_overlay_obstruction(last_dialog) or pane_unchanged)
                    and _maybe_clear_lingering_resume_overlay(force_scan=True)
                ):
                    overlay_rescue_done = True
                    clicked = False
                    was_selected = False
                    attempt += 1
                    continue
                break
            attempt += 1

        if fallback_block:
            return fallback_block
        diagnostics = dict(last_dialog.get("chat_diagnostics") or {})
        diagnostics["click_points"] = click_points
        diagnostics["uia_action_dispatched"] = uia_action_dispatched
        return {
            "ok": False,
            "reason": "conversation_switch_timeout" if clicked else (
                "conversation_mismatch" if was_selected else "conversation_row_not_clickable"
            ),
            "detail_reason": reason,
            "chat_diagnostics": diagnostics,
        }

    def read_current_chat_dialog(
        self,
        chat_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
        known_job_titles: Any = (),
    ) -> dict[str, Any]:
        """Read the currently open BOSS chat dialog directly (zero conversation switch, zero unread requirement)."""
        doc_obj = chat_doc if chat_doc is not None else self._find_chat_document()
        if doc_obj is None:
            self.detect_state(ax_timeout_s=0.35)
            doc_obj = self._find_chat_document()
        root = doc_obj.element if isinstance(doc_obj, DocumentInfo) else doc_obj
        if not _is_live_element(root):
            return {
                "ok": False,
                "reason": "chat_page_not_open",
                "message": "当前 BOSS 未处于「消息」聊天界面，请先在 BOSS 打开一个聊天对话框",
            }
        account = self.read_bound_native_account_id()
        dialog = self._read_uia(
            extract_current_chat_dialog, root, walker=walker, known_job_titles=known_job_titles,
        )
        current_account = self.read_bound_native_account_id()
        if account != current_account or (
            account and dialog.get("native_account_id") not in (None, "", account)
        ):
            return {"ok": False, "reason": "conversation_account_mismatch"}
        if account and dialog.get("ok"):
            dialog["native_account_id"] = account
        return dialog

    def read_full_chat_dialog(
        self,
        chat_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
        known_job_titles: Any = (),
        max_scroll_steps: int = 12,
        scroll_pause_s: float = 0.22,
        cancel_check_fn: Callable[[], str | None] | None = None,
        safety_check_fn: Callable[[], dict[str, Any] | None] | None = None,
    ) -> dict[str, Any]:
        """Read full chat history by scrolling the transcript upward and deduplicating chronologically."""
        initial = self.read_current_chat_dialog(
            chat_doc=chat_doc,
            walker=walker,
            known_job_titles=known_job_titles,
        )
        if not initial.get("ok") or int(max_scroll_steps or 0) <= 0:
            return initial

        scroller = _find_chat_transcript_scroller(
            initial.get("_transcript_node"),
            walker=self._resolve_walker(walker),
        )
        if scroller is None:
            out = dict(initial)
            out["history_scrolled"] = False
            out["history_scroll_steps"] = 0
            return out

        def _read_vertical_percent(pat: Any) -> float | None:
            try:
                val = float(getattr(pat, "CurrentVerticalScrollPercent", -1.0))
                return val if val >= 0.0 else None
            except Exception:
                return None

        def _is_vertically_scrollable(pat: Any) -> bool:
            try:
                val = getattr(pat, "CurrentVerticallyScrollable", None)
                if val is not None:
                    return bool(val)
            except Exception:
                pass
            pct = _read_vertical_percent(pat)
            return pct is None or pct > 0.0

        def _top_signature(dlg: dict[str, Any]) -> tuple[Any, ...]:
            items = dlg.get("all_messages") or dlg.get("archive_messages") or dlg.get("messages") or []
            head = items[:3]
            return tuple(
                (
                    str(m.get("native_id") or ""),
                    str(m.get("role") or ""),
                    str(m.get("kind") or "text"),
                    _normalize_chat_editor_text(str(m.get("text") or m.get("card_text") or "")),
                    str(m.get("sent_at_text") or ""),
                )
                for m in head
            )

        if not _is_vertically_scrollable(scroller):
            out = dict(initial)
            out["history_scrolled"] = False
            out["history_scroll_steps"] = 0
            return out

        start_pct = _read_vertical_percent(scroller)
        if start_pct is not None and start_pct <= 0.5:
            out = dict(initial)
            out["history_scrolled"] = False
            out["history_scroll_steps"] = 0
            return out

        frames: list[dict[str, Any]] = [initial]
        expected_name = str(initial.get("candidate_name") or "")
        expected_job = str(initial.get("job_title") or "")
        expected_cid = str(initial.get("conversation_id") or "")
        native_exp = _chat_native_expectations(initial)
        prev_sig = _top_signature(initial)
        prev_pct = start_pct
        unchanged_steps = 0
        scrolled_any = False
        sleep_fn = getattr(self, "_sleep", time.sleep)
        steps_limit = max(1, int(max_scroll_steps))

        try:
            for step in range(steps_limit):
                if cancel_check_fn is not None and cancel_check_fn():
                    break
                if safety_check_fn is not None and safety_check_fn() is not None:
                    break
                cur_scroller = _find_chat_transcript_scroller(
                    frames[0].get("_transcript_node"),
                    walker=self._resolve_walker(walker),
                ) or scroller
                if cur_scroller is None:
                    break
                moved = False
                cur_pct = _read_vertical_percent(cur_scroller)
                if cur_pct is not None and cur_pct <= 0.5:
                    break
                try:
                    if hasattr(cur_scroller, "Scroll"):
                        # ScrollAmount_NoAmount=2, ScrollAmount_LargeDecrement=0
                        cur_scroller.Scroll(2, 0)
                        moved = True
                except Exception:
                    moved = False
                if not moved and hasattr(cur_scroller, "SetScrollPercent"):
                    try:
                        base_pct = cur_pct if cur_pct is not None else max(0.0, 100.0 - (step + 1) * 20.0)
                        next_pct = max(0.0, base_pct - 25.0)
                        cur_scroller.SetScrollPercent(-1.0, next_pct)
                        moved = True
                    except Exception:
                        moved = False
                if not moved:
                    break
                scrolled_any = True
                if scroll_pause_s > 0:
                    sleep_fn(float(scroll_pause_s))
                snap = self.read_current_chat_dialog(
                    chat_doc=chat_doc,
                    walker=walker,
                    known_job_titles=known_job_titles,
                )
                if not snap.get("ok"):
                    break
                matched, _ = _chat_dialog_matches_expected(
                    snap,
                    expected_name=expected_name,
                    expected_job=expected_job,
                    expected_conv_id=expected_cid,
                    **native_exp,
                )
                if not matched:
                    break
                sig = _top_signature(snap)
                new_pct = _read_vertical_percent(
                    _find_chat_transcript_scroller(snap.get("_transcript_node"), walker=self._resolve_walker(walker))
                    or cur_scroller
                )
                if sig == prev_sig and (new_pct is None or prev_pct is None or abs(new_pct - prev_pct) < 0.5):
                    unchanged_steps += 1
                    if unchanged_steps >= 2:
                        break
                else:
                    unchanged_steps = 0
                    frames.insert(0, snap)
                    prev_sig = sig
                    prev_pct = new_pct
                if new_pct is not None and new_pct <= 0.5:
                    break
        finally:
            if scrolled_any:
                with contextlib.suppress(Exception):
                    restore_scroller = _find_chat_transcript_scroller(
                        frames[-1].get("_transcript_node"),
                        walker=self._resolve_walker(walker),
                    ) or scroller
                    if restore_scroller is not None and hasattr(restore_scroller, "SetScrollPercent"):
                        restore_scroller.SetScrollPercent(-1.0, 100.0)
                        if scroll_pause_s > 0:
                            sleep_fn(min(0.15, float(scroll_pause_s)))

        return merge_chat_dialog_snapshots(frames)

    def _find_chat_conversation_list_container_and_scroller(
        self,
        chat_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
    ) -> tuple[Any, Any]:
        """Locate the left-hand chat conversation list container and its ScrollPattern (if exposed)."""
        doc_obj = chat_doc if chat_doc is not None else self._find_chat_document()
        root = doc_obj.element if isinstance(doc_obj, DocumentInfo) else doc_obj
        if not _is_live_element(root):
            return None, None
        resolved_walker = self._resolve_walker(walker)

        def _scan() -> tuple[Any, Any]:
            doc_b = _element_bounds(root)
            doc_x = doc_b["x"]
            doc_w = max(1, doc_b["width"])
            has_doc_bounds = doc_b["width"] > 0 and doc_b["height"] > 0
            best_pat_score: tuple[int, int, int, int] = (-1, -1, -1, -1)
            best_pat: Any = None
            best_pat_node: Any = None
            best_box_score: tuple[int, int, int] = (-1, -1, -1)
            best_box_node: Any = None
            list_classes = {"user-list", "chat-user-list", "geek-list", "scroll-box", "user-list-content", "chat-user"}
            for desc in iter_raw_descendants(root, walker=resolved_walker, max_nodes=1400):
                if _element_is_offscreen(desc):
                    continue
                b = _element_bounds(desc)
                if has_doc_bounds and b["width"] > 0:
                    if b["x"] > doc_x + doc_w * 0.42:
                        continue
                    if b["x"] + b["width"] > doc_x + doc_w * 0.52 and b["width"] > doc_w * 0.48:
                        continue
                ct = _element_control_type(desc)
                cls = set(_element_class_name(desc).split())
                class_hit = 1 if (cls & list_classes) else 0
                is_list_ct = 1 if ct == CT_LIST else 0
                if not (ct in (CT_LIST, CT_GROUP, CT_PANE) or class_hit):
                    continue
                h = max(0, b["height"])
                w = max(0, b["width"])
                if (class_hit or is_list_ct) and (not has_doc_bounds or (w >= 100 and h >= 120)):
                    box_score = (class_hit * 2 + is_list_ct, h, w)
                    if box_score > best_box_score:
                        best_box_score = box_score
                        best_box_node = desc
                pat = _vertical_scroll_pattern(desc)
                if pat is not None:
                    scrollable_flag = 1
                    try:
                        if getattr(pat, "CurrentVerticallyScrollable", None) is False:
                            scrollable_flag = 0
                    except Exception:
                        pass
                    pat_score = (scrollable_flag, class_hit * 2 + is_list_ct, h, w)
                    if pat_score > best_pat_score:
                        best_pat_score = pat_score
                        best_pat = pat
                        best_pat_node = desc
            return (best_pat_node or best_box_node), best_pat

        if hasattr(self, "_read_uia"):
            try:
                return self._read_uia(_scan)
            except Exception:
                return _scan()
        return _scan()

    def _find_chat_conversation_list_scroller(
        self,
        chat_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
    ) -> Any:
        _node, pat = self._find_chat_conversation_list_container_and_scroller(chat_doc=chat_doc, walker=walker)
        return pat

    def _resolve_chat_list_viewport(
        self,
        chat_doc: DocumentInfo | Any | None = None,
        *,
        walker: Any = None,
        rows: list[dict[str, Any]] | None = None,
        container_node: Any = None,
    ) -> dict[str, int] | None:
        """Compute a strictly left-pane viewport box and target point for scrolling the chat list."""
        doc_obj = chat_doc if chat_doc is not None else self._find_chat_document()
        root = doc_obj.element if isinstance(doc_obj, DocumentInfo) else doc_obj
        doc_b = _element_bounds(root) if _is_live_element(root) else {"x": 0, "y": 0, "width": 0, "height": 0}
        has_doc = doc_b["width"] >= 200 and doc_b["height"] >= 160
        doc_x, doc_y = int(doc_b["x"]), int(doc_b["y"])
        doc_w, doc_h = int(doc_b["width"]), int(doc_b["height"])
        max_left_right_edge = (doc_x + int(doc_w * 0.42)) if has_doc else None

        row_boxes: list[dict[str, int]] = []
        row_heights: list[int] = []
        for r in rows or []:
            rb = r.get("bounds") if isinstance(r, dict) else None
            if not isinstance(rb, dict):
                continue
            rw, rh = int(rb.get("width") or 0), int(rb.get("height") or 0)
            rx, ry = int(rb.get("x") or 0), int(rb.get("y") or 0)
            if rw < 60 or rh < 24:
                continue
            if has_doc and rx > doc_x + doc_w * 0.42:
                continue
            row_boxes.append({"x": rx, "y": ry, "width": rw, "height": rh})
            row_heights.append(rh)

        vp: dict[str, int] | None = None
        if row_boxes:
            min_x = min(b["x"] for b in row_boxes)
            min_y = min(b["y"] for b in row_boxes)
            max_r = max(b["x"] + b["width"] for b in row_boxes)
            max_b = max(b["y"] + b["height"] for b in row_boxes)
            if max_left_right_edge is not None:
                max_r = min(max_r, max_left_right_edge)
            if max_r > min_x + 40 and max_b > min_y + 24:
                vp = {"x": min_x, "y": min_y, "width": max_r - min_x, "height": max_b - min_y}

        if vp is None and _is_live_element(container_node):
            cb = _element_bounds(container_node)
            if cb["width"] >= 80 and cb["height"] >= 80:
                cx0, cy0 = int(cb["x"]), int(cb["y"])
                cr = cx0 + int(cb["width"])
                if max_left_right_edge is not None:
                    cr = min(cr, max_left_right_edge)
                if cr > cx0 + 40:
                    vp = {"x": cx0, "y": cy0, "width": cr - cx0, "height": int(cb["height"])}

        if vp is None and has_doc:
            vp = {
                "x": doc_x + int(doc_w * 0.04),
                "y": doc_y + int(doc_h * 0.20),
                "width": max(80, int(doc_w * 0.24)),
                "height": max(120, int(doc_h * 0.70)),
            }
        if vp is None:
            return None

        center_x = vp["x"] + vp["width"] // 2
        if has_doc:
            strict_max_x = doc_x + int(doc_w * 0.36)
            center_x = min(center_x, strict_max_x)
            center_x = max(doc_x + 12, center_x)
        center_y = vp["y"] + vp["height"] // 2
        avg_row_h = int(round(sum(row_heights) / len(row_heights))) if row_heights else 68
        return {
            **vp,
            "center_x": int(center_x),
            "center_y": int(center_y),
            "avg_row_height": max(32, avg_row_h),
        }

    def reset_chat_conversation_list_top(
        self,
        *,
        chat_doc: DocumentInfo | Any | None = None,
        known_job_titles: Any = (),
        max_bursts: int = 12,
    ) -> bool:
        """Scroll the left-hand chat conversation list back to the top (ScrollPattern + WM_MOUSEWHEEL fallback)."""
        container_node, pat = self._find_chat_conversation_list_container_and_scroller(chat_doc=chat_doc)
        if pat is not None:
            try:
                cur_pct = float(getattr(pat, "CurrentVerticalScrollPercent", -1.0))
            except Exception:
                cur_pct = -1.0
            if 0.0 <= cur_pct <= 0.5:
                return True
            try:
                pat.SetScrollPercent(-1.0, 0.0)
                after_pct = float(getattr(pat, "CurrentVerticalScrollPercent", 0.0))
                if after_pct < 0.0 or after_pct <= 1.0:
                    return True
            except Exception:
                pass

        win = getattr(self, "bound_window", None)
        scroll_wheel = getattr(getattr(self, "backend", None), "scroll_render_point_wheel", None)
        if win is None or not callable(scroll_wheel):
            return False

        def _row_sig(scan_rows: list[dict[str, Any]]) -> tuple[str, ...]:
            return tuple(
                str(r.get("native_conversation_id") or r.get("conversation_id") or r.get("candidate_name") or "")
                for r in scan_rows[:6]
            )

        rows = self.scan_chat_conversations(chat_doc=chat_doc, recover_unread_tab=False, known_job_titles=known_job_titles)
        vp = self._resolve_chat_list_viewport(chat_doc=chat_doc, rows=rows, container_node=container_node)
        if vp is None:
            return False

        prev_sig = _row_sig(rows)
        unchanged = 0
        moved_any = False
        sleep_fn = getattr(self, "_sleep", time.sleep)
        for _ in range(max(1, int(max_bursts))):
            w_res = scroll_wheel(win.hwnd, vp["center_x"], vp["center_y"], delta=120, notches=8)
            if not isinstance(w_res, dict) or not w_res.get("ok"):
                break
            moved_any = True
            sleep_fn(0.08)
            after_rows = self.scan_chat_conversations(
                chat_doc=chat_doc, recover_unread_tab=False, known_job_titles=known_job_titles,
            )
            cur_sig = _row_sig(after_rows)
            if cur_sig == prev_sig:
                unchanged += 1
                if unchanged >= 2 or not prev_sig:
                    return True
            else:
                unchanged = 0
                prev_sig = cur_sig
        return moved_any

    def scroll_chat_conversation_list(
        self,
        *,
        chat_doc: DocumentInfo | Any | None = None,
        direction: str = "down",
        step_percent: float = 18.0,
        step_ratio: float = 0.72,
        boost: bool = False,
        known_job_titles: Any = (),
        rows: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Scroll the left-hand BOSS chat conversation list down or up by ~65%-80% of its viewport.

        Uses UIA ``ScrollPattern`` when exposed and responsive, and automatically falls back to
        background ``WM_MOUSEWHEEL`` targeted strictly at the left conversation list viewport
        center (plus ``ScrollItemPattern`` fallback) for Electron virtual lists that hide
        ``ScrollPattern``.
        """
        clamped_ratio = max(0.55, min(0.85, float(step_ratio or 0.72)))
        boost_scale = 1.45 if boost else 1.0
        win = getattr(self, "bound_window", None)
        scroll_wheel = getattr(getattr(self, "backend", None), "scroll_render_point_wheel", None)
        has_wheel_fallback = bool(win is not None and callable(scroll_wheel))

        container_node, pat = self._find_chat_conversation_list_container_and_scroller(chat_doc=chat_doc)
        if pat is not None:
            scrollable = True
            try:
                scrollable = getattr(pat, "CurrentVerticallyScrollable", True)
            except Exception:
                scrollable = True
            if scrollable is False and not has_wheel_fallback:
                return {"ok": True, "moved": False, "at_end": True, "percent": 100.0, "method": "uia_scroll_pattern"}
            if scrollable is not False:
                try:
                    cur_pct = float(getattr(pat, "CurrentVerticalScrollPercent", -1.0))
                except Exception:
                    cur_pct = -1.0
                try:
                    view_size = float(getattr(pat, "CurrentVerticalViewSize", -1.0))
                except Exception:
                    view_size = -1.0
                if 0.0 < view_size < 100.0:
                    eff_step = min(95.0, max(abs(float(step_percent)), view_size * clamped_ratio)) * boost_scale
                else:
                    eff_step = abs(float(step_percent)) * boost_scale
                delta_pct = eff_step if direction == "down" else -eff_step
                if cur_pct >= 0.0:
                    if direction == "down" and cur_pct >= 99.5:
                        if not has_wheel_fallback:
                            return {"ok": True, "moved": False, "at_end": True, "percent": cur_pct, "method": "uia_scroll_pattern"}
                    elif direction == "up" and cur_pct <= 0.5:
                        return {"ok": True, "moved": False, "at_end": True, "percent": cur_pct, "method": "uia_scroll_pattern"}
                    else:
                        target_pct = max(0.0, min(100.0, cur_pct + delta_pct))
                        try:
                            pat.SetScrollPercent(-1.0, target_pct)
                            after_pct = float(getattr(pat, "CurrentVerticalScrollPercent", target_pct))
                            if after_pct < 0.0 or abs(after_pct - cur_pct) >= 0.2:
                                reached_edge = after_pct >= 99.5 if direction == "down" else after_pct <= 0.5
                                return {
                                    "ok": True,
                                    "moved": True,
                                    "at_end": False,
                                    "reached_bottom": reached_edge if direction == "down" else False,
                                    "percent": after_pct if after_pct >= 0.0 else target_pct,
                                    "method": "uia_scroll_pattern",
                                }
                        except Exception:
                            pass
                if hasattr(pat, "Scroll"):
                    try:
                        # ScrollAmount_LargeIncrement=4, ScrollAmount_LargeDecrement=0
                        pat.Scroll(2, 4 if direction == "down" else 0)
                        after_pct = float(getattr(pat, "CurrentVerticalScrollPercent", -1.0))
                        if cur_pct < 0.0 or after_pct < 0.0 or abs(after_pct - cur_pct) >= 0.2 or not has_wheel_fallback:
                            return {
                                "ok": True,
                                "moved": True,
                                "at_end": False,
                                "percent": after_pct if after_pct >= 0.0 else cur_pct,
                                "method": "uia_scroll_pattern",
                            }
                    except Exception:
                        if not has_wheel_fallback:
                            return {"ok": False, "moved": False, "at_end": True, "reason": "scroll_failed"}

        # Strategy 2: Background WM_MOUSEWHEEL targeted strictly at the left conversation list viewport center
        if has_wheel_fallback:
            eff_rows = rows
            if eff_rows is None:
                with contextlib.suppress(Exception):
                    eff_rows = self.scan_chat_conversations(
                        chat_doc=chat_doc, recover_unread_tab=False, known_job_titles=known_job_titles,
                    )
            vp = self._resolve_chat_list_viewport(
                chat_doc=chat_doc, rows=eff_rows, container_node=container_node,
            )
            if vp is not None:
                target_px = float(vp["height"]) * clamped_ratio * boost_scale
                px_per_notch = max(85.0, min(140.0, float(vp["avg_row_height"]) * 1.45))
                notches = max(3, min(14, int(round(target_px / px_per_notch))))
                wheel_delta = -120 if direction == "down" else 120
                w_res = scroll_wheel(
                    win.hwnd,
                    vp["center_x"],
                    vp["center_y"],
                    delta=wheel_delta,
                    notches=notches,
                )
                if isinstance(w_res, dict) and w_res.get("ok"):
                    return {
                        "ok": True,
                        "moved": True,
                        "at_end": False,
                        "method": "wm_mousewheel",
                        "notches": notches,
                        "target_point": [vp["center_x"], vp["center_y"]],
                        "viewport": {
                            "x": vp["x"],
                            "y": vp["y"],
                            "width": vp["width"],
                            "height": vp["height"],
                        },
                    }

        # Strategy 3: UIA ScrollItemPattern on the edge row if available
        candidate_rows = rows or []
        if candidate_rows:
            edge_row = candidate_rows[-1] if direction == "down" else candidate_rows[0]
            el = edge_row.get("element") if isinstance(edge_row, dict) else None
            if _is_live_element(el) and _supports_scroll_item(el):
                try:
                    scroll_element_into_view(el)
                    return {
                        "ok": True,
                        "moved": True,
                        "at_end": False,
                        "method": "uia_scroll_item",
                    }
                except Exception:
                    pass

        return {"ok": False, "moved": False, "at_end": True, "reason": "scroller_not_found"}

    def _click_uia_or_direct(
        self,
        element: Any,
        *,
        walker: Any = None,
        prefer_direct: bool = False,
    ) -> tuple[bool, str]:
        """Invoke a UIA control (or close parent up to depth 2) with direct coordinate fallback."""
        if not _is_live_element(element):
            return False, "element_not_live"
        resolved_walker = self._resolve_walker(walker)

        def _try_uia() -> tuple[bool, str]:
            node = element
            with self._noactivate_scope():
                for depth in range(3):
                    if not _is_live_element(node):
                        break
                    try:
                        assert_safe_action_target(node, walker=resolved_walker)
                    except BossElectronError:
                        break
                    try:
                        pat = node.GetCurrentPattern(PAT_LEGACY)
                        if pat is not None and not hasattr(pat, "DoDefaultAction"):
                            import comtypes.gen.UIAutomationClient as U

                            pat = pat.QueryInterface(U.IUIAutomationLegacyIAccessiblePattern)
                        if pat is not None and getattr(pat, "CurrentDefaultAction", ""):
                            import focus_guard

                            with focus_guard.self_input_scope():
                                try:
                                    pat.DoDefaultAction()
                                    return True, f"uia_legacy_d{depth}"
                                except Exception:
                                    pass
                    except Exception:
                        pass
                    inv = _resolve_invoke_action(node)
                    if inv is not None:
                        import focus_guard

                        with focus_guard.self_input_scope():
                            try:
                                inv()
                                return True, f"uia_invoke_d{depth}"
                            except Exception:
                                pass
                    try:
                        parent = resolved_walker.GetParentElement(node) if resolved_walker is not None else None
                        if parent is None or _element_control_type(parent) in (CT_DOCUMENT, CT_WINDOW):
                            break
                        node = parent
                    except Exception:
                        break
            return False, ""

        def _try_direct() -> tuple[bool, str]:
            win = getattr(self, "bound_window", None)
            if win is None:
                return False, "window_unbound"
            bounds = _element_bounds(element)
            if bounds["width"] <= 0 or bounds["height"] <= 0:
                return False, "bounds_invalid"
            cx = bounds["x"] + bounds["width"] // 2
            cy = bounds["y"] + bounds["height"] // 2
            click_direct = getattr(getattr(self, "backend", None), "click_chat_point_direct", None)
            if callable(click_direct):
                try:
                    if bool(click_direct(win.hwnd, element, (cx, cy))):
                        return True, "direct_click"
                except Exception:
                    pass
            click_el = getattr(getattr(self, "backend", None), "click_element_point", None)
            if callable(click_el):
                try:
                    if bool(click_el(win.hwnd, element, (cx, cy))):
                        return True, "element_click"
                except Exception:
                    pass
            click_pt = getattr(getattr(self, "backend", None), "click_screen_point", None)
            if callable(click_pt):
                try:
                    if bool(click_pt(win.hwnd, cx, cy)):
                        return True, "screen_click"
                except Exception:
                    pass
            return False, "click_failed"

        if prefer_direct:
            ok, route = _try_direct()
            if ok:
                return True, route
            return _try_uia()
        ok, route = _try_uia()
        if ok:
            return True, route
        return _try_direct()

    def inspect_chat_exchange_button(
        self,
        kind: str,
        *,
        chat_doc: DocumentInfo | Any | None = None,
        walker: Any = None,
    ) -> dict[str, Any]:
        """Inspect availability and enabled state of BOSS chat toolbar exchange button (wechat/phone/resume)."""
        norm_kind = str(kind or "").strip().lower()
        if norm_kind not in EXCHANGE_TOOLBAR_LABELS:
            return {"ok": False, "found": False, "enabled": False, "kind": norm_kind, "reason": "unsupported_exchange_kind"}
        doc_obj = chat_doc if chat_doc is not None else self._find_chat_document()
        if doc_obj is None:
            self.detect_state(ax_timeout_s=0.3)
            doc_obj = self._find_chat_document()
        root = doc_obj.element if isinstance(doc_obj, DocumentInfo) else doc_obj
        if not _is_live_element(root):
            return {"ok": False, "found": False, "enabled": False, "kind": norm_kind, "reason": "chat_page_not_open"}
        resolved_walker = self._resolve_walker(walker)
        buttons = self._read_uia(extract_chat_exchange_buttons, root, walker=resolved_walker)
        entry = buttons.get(norm_kind)
        if not entry:
            return {"ok": False, "found": False, "enabled": False, "kind": norm_kind, "reason": "toolbar_target_not_found"}
        return {
            "ok": True,
            "found": True,
            "enabled": bool(entry.get("enabled", True)),
            "disabled": not bool(entry.get("enabled", True)),
            "kind": norm_kind,
            "label": str(entry.get("label") or ""),
            "bounds": dict(entry.get("bounds") or {}),
            "element": entry.get("element"),
            "reason": "ready" if entry.get("enabled", True) else "toolbar_target_disabled",
        }

    def _find_exchange_confirm_dialog(
        self,
        kind: str,
        *,
        chat_doc: DocumentInfo | Any | None = None,
        walker: Any = None,
    ) -> dict[str, Any]:
        """Locate BOSS secondary confirmation modal for exchange WeChat/phone/resume and any blocked toast."""
        resolved_walker = self._resolve_walker(walker)
        roots: list[Any] = []
        doc_obj = chat_doc if chat_doc is not None else self._find_chat_document()
        doc_root = doc_obj.element if isinstance(doc_obj, DocumentInfo) else doc_obj
        if _is_live_element(doc_root):
            roots.append(doc_root)
        layers = getattr(self, "bound_layers", None)
        if layers is not None and _is_live_element(getattr(layers, "client_host", None)):
            if layers.client_host is not doc_root:
                roots.append(layers.client_host)
        win = getattr(self, "bound_window", None)
        if win is not None and getattr(self, "backend", None) is not None:
            get_root = getattr(self.backend, "element_from_handle", None)
            if callable(get_root):
                with contextlib.suppress(Exception):
                    win_root = get_root(win.hwnd)
                    if _is_live_element(win_root) and win_root not in roots:
                        roots.append(win_root)

        patterns = EXCHANGE_CONFIRM_DIALOG_PATTERNS.get(kind, ())
        for root in roots:
            prompts: list[tuple[dict[str, int], str]] = []
            confirms: list[tuple[dict[str, int], Any, str]] = []
            cancels: list[tuple[dict[str, int], Any]] = []
            blocked_toast = ""
            for desc in iter_raw_descendants(root, walker=resolved_walker, max_nodes=1400):
                if _element_is_offscreen(desc):
                    continue
                nm = " ".join(_element_name(desc).split()).strip()
                if not nm:
                    continue
                if any(pat in nm for pat in EXCHANGE_BLOCKED_TOAST_PATTERNS):
                    blocked_toast = nm
                ct = _element_control_type(desc)
                b = _element_bounds(desc)
                if any(pat in nm for pat in patterns):
                    prompts.append((b, nm))
                if nm in ("确定", "确认", "发送", "同意", "OK") and ct in (CT_BUTTON, CT_HYPERLINK, CT_GROUP, CT_TEXT):
                    confirms.append((b, desc, nm))
                elif nm == "取消" and ct in (CT_BUTTON, CT_HYPERLINK, CT_GROUP, CT_TEXT):
                    cancels.append((b, desc))
            if blocked_toast:
                return {"found": False, "blocked": True, "blocked_text": blocked_toast}
            if prompts:
                p_box, p_text = prompts[0]
                px = p_box["x"] + p_box["width"] / 2
                py = p_box["y"] + p_box["height"] / 2

                def _dist(item: tuple[dict[str, int], Any, str]) -> tuple[int, float]:
                    ib, node, _ = item
                    ix = ib["x"] + ib["width"] / 2
                    iy = ib["y"] + ib["height"] / 2
                    ct_rank = 0 if _element_control_type(node) in (CT_BUTTON, CT_HYPERLINK) else 1
                    return ct_rank, abs(ix - px) + abs(iy - py)

                confirm_el = None
                if confirms:
                    confirms.sort(key=_dist)
                    confirm_el = confirms[0][1]
                cancel_el = cancels[0][1] if cancels else None
                return {
                    "found": True,
                    "blocked": False,
                    "prompt_text": p_text,
                    "confirm_element": confirm_el,
                    "cancel_element": cancel_el,
                }
        return {"found": False, "blocked": False}

    def request_chat_exchange(
        self,
        kind: str,
        *,
        expected_candidate_name: str = "",
        expected_job_title: str = "",
        expected_conversation_id: str = "",
        expected_native_conv_id: str = "",
        expected_native_candidate_id: str = "",
        expected_native_geek_id: str = "",
        expected_native_account_id: str = "",
        safety_check_fn: Callable[[], dict[str, Any] | None] | None = None,
        cancel_check_fn: Callable[[], str | None] | None = None,
        confirm_timeout_s: float = 2.2,
        poll_interval_s: float = 0.2,
    ) -> dict[str, Any]:
        """Click BOSS chat toolbar exchange button (wechat/phone/resume) and confirm secondary modal with explicit receipt."""
        norm_kind = str(kind or "").strip().lower()
        if norm_kind not in EXCHANGE_TOOLBAR_LABELS:
            return {"ok": False, "state": "error", "kind": norm_kind, "reason": "unsupported_exchange_kind"}

        if cancel_check_fn is not None:
            creason = cancel_check_fn()
            if creason:
                return {"ok": False, "state": "cancelled", "kind": norm_kind, "reason": f"cancelled:{creason}"}
        if safety_check_fn is not None:
            alert = safety_check_fn()
            if alert is not None:
                return {
                    "ok": False,
                    "state": "frozen",
                    "kind": norm_kind,
                    "reason": f"anomaly:{alert.get('code') or 'anomaly_active'}",
                    "active_alert": alert,
                }

        before_dialog = self.read_current_chat_dialog()
        if not before_dialog.get("ok"):
            return {
                "ok": False,
                "state": "error",
                "kind": norm_kind,
                "reason": str(before_dialog.get("reason") or "dialog_unavailable"),
            }
        if before_dialog.get("closed"):
            return {"ok": False, "state": "disabled", "disabled": True, "kind": norm_kind, "reason": "conversation_closed"}
        if expected_candidate_name or expected_job_title or expected_conversation_id or expected_native_conv_id:
            matched, m_reason = _chat_dialog_matches_expected(
                before_dialog,
                expected_name=expected_candidate_name,
                expected_job=expected_job_title,
                expected_conv_id=expected_conversation_id,
                expected_native_conv_id=expected_native_conv_id,
                expected_native_candidate_id=expected_native_candidate_id,
                expected_native_geek_id=expected_native_geek_id,
                expected_native_account_id=expected_native_account_id,
            )
            if not matched:
                return {
                    "ok": False,
                    "state": "error",
                    "kind": norm_kind,
                    "reason": f"conversation_changed_before_exchange:{m_reason}",
                }

        before_exchange_count = sum(
            1
            for m in (before_dialog.get("archive_messages") or ())
            if m.get("kind") == "contact_exchange"
        )

        btn_info = self.inspect_chat_exchange_button(norm_kind)
        if not btn_info.get("found"):
            return {
                "ok": False,
                "state": "unavailable",
                "disabled": True,
                "kind": norm_kind,
                "reason": str(btn_info.get("reason") or "toolbar_target_not_found"),
            }
        if not btn_info.get("enabled"):
            return {
                "ok": False,
                "state": "disabled",
                "disabled": True,
                "kind": norm_kind,
                "label": str(btn_info.get("label") or ""),
                "reason": "toolbar_target_disabled",
            }

        clicked, click_route = self._click_uia_or_direct(btn_info["element"])
        if not clicked:
            return {
                "ok": False,
                "state": "error",
                "kind": norm_kind,
                "label": str(btn_info.get("label") or ""),
                "reason": f"exchange_button_click_failed:{click_route}",
            }

        monotonic_fn = getattr(self, "_monotonic", time.monotonic)
        sleep_fn = getattr(self, "_sleep", time.sleep)
        deadline = monotonic_fn() + max(0.3, float(confirm_timeout_s))
        confirmed_dialog = False
        confirm_route = ""
        saw_dialog = False
        while True:
            if cancel_check_fn is not None:
                creason = cancel_check_fn()
                if creason:
                    return {
                        "ok": False,
                        "state": "cancelled",
                        "kind": norm_kind,
                        "label": str(btn_info.get("label") or ""),
                        "route": click_route,
                        "reason": f"cancelled:{creason}",
                    }
            if safety_check_fn is not None:
                alert = safety_check_fn()
                if alert is not None:
                    return {
                        "ok": False,
                        "state": "frozen",
                        "kind": norm_kind,
                        "label": str(btn_info.get("label") or ""),
                        "route": click_route,
                        "reason": f"anomaly:{alert.get('code') or 'anomaly_active'}",
                        "active_alert": alert,
                    }

            modal = self._find_exchange_confirm_dialog(norm_kind)
            if modal.get("blocked"):
                return {
                    "ok": False,
                    "state": "disabled",
                    "disabled": True,
                    "kind": norm_kind,
                    "label": str(btn_info.get("label") or ""),
                    "route": click_route,
                    "reason": "exchange_blocked_by_boss",
                    "blocked_text": str(modal.get("blocked_text") or ""),
                }
            if modal.get("found"):
                saw_dialog = True
                confirm_el = modal.get("confirm_element")
                if confirm_el is None:
                    cancel_el = modal.get("cancel_element")
                    if cancel_el is not None:
                        with contextlib.suppress(Exception):
                            self._click_uia_or_direct(cancel_el)
                    return {
                        "ok": False,
                        "state": "error",
                        "kind": norm_kind,
                        "label": str(btn_info.get("label") or ""),
                        "route": click_route,
                        "reason": f"exchange_confirm_unavailable:{norm_kind}",
                    }
                c_ok, c_route = self._click_uia_or_direct(confirm_el)
                if not c_ok:
                    return {
                        "ok": False,
                        "state": "error",
                        "kind": norm_kind,
                        "label": str(btn_info.get("label") or ""),
                        "route": click_route,
                        "reason": f"exchange_confirm_click_failed:{c_route}",
                    }
                confirmed_dialog = True
                confirm_route = c_route
                sleep_fn(min(0.2, float(poll_interval_s)))
                break

            after_check = self.read_current_chat_dialog()
            if after_check.get("ok"):
                after_exchange_count = sum(
                    1
                    for m in (after_check.get("archive_messages") or ())
                    if m.get("kind") == "contact_exchange"
                )
                if after_exchange_count > before_exchange_count:
                    return {
                        "ok": True,
                        "state": "exchange_sent",
                        "kind": norm_kind,
                        "label": str(btn_info.get("label") or ""),
                        "route": click_route,
                        "confirm_route": "",
                        "confirmed_dialog": False,
                        "receipt_observed": True,
                        "reason": "exchange_bubble_observed",
                    }

            remaining = deadline - monotonic_fn()
            if remaining <= 0:
                break
            sleep_fn(min(max(0.05, float(poll_interval_s)), remaining))

        receipt_observed = False
        after_dialog = self.read_current_chat_dialog()
        if after_dialog.get("ok"):
            after_exchange_count = sum(
                1
                for m in (after_dialog.get("archive_messages") or ())
                if m.get("kind") == "contact_exchange"
            )
            receipt_observed = after_exchange_count > before_exchange_count
        if confirmed_dialog:
            still_modal = self._find_exchange_confirm_dialog(norm_kind)
            if still_modal.get("blocked"):
                return {
                    "ok": False,
                    "state": "disabled",
                    "disabled": True,
                    "kind": norm_kind,
                    "label": str(btn_info.get("label") or ""),
                    "route": click_route,
                    "confirm_route": confirm_route,
                    "reason": "exchange_blocked_by_boss",
                    "blocked_text": str(still_modal.get("blocked_text") or ""),
                }
            if still_modal.get("found") and not receipt_observed:
                return {
                    "ok": False,
                    "state": "error",
                    "kind": norm_kind,
                    "label": str(btn_info.get("label") or ""),
                    "route": click_route,
                    "confirm_route": confirm_route,
                    "reason": "exchange_confirm_not_dismissed",
                }
            return {
                "ok": True,
                "state": "exchange_sent",
                "kind": norm_kind,
                "label": str(btn_info.get("label") or ""),
                "route": click_route,
                "confirm_route": confirm_route,
                "confirmed_dialog": True,
                "receipt_observed": receipt_observed,
                "reason": "exchange_confirmed",
            }
        btn_after = self.inspect_chat_exchange_button(norm_kind)
        if btn_after.get("found") and not btn_after.get("enabled"):
            return {
                "ok": True,
                "state": "exchange_sent",
                "kind": norm_kind,
                "label": str(btn_info.get("label") or ""),
                "route": click_route,
                "confirm_route": "",
                "confirmed_dialog": False,
                "receipt_observed": True,
                "reason": "exchange_button_disabled_after_click",
            }
        return {
            "ok": True,
            "state": "exchange_clicked",
            "kind": norm_kind,
            "label": str(btn_info.get("label") or ""),
            "route": click_route,
            "confirm_route": "",
            "confirmed_dialog": saw_dialog,
            "receipt_observed": receipt_observed,
            "reason": "exchange_clicked_no_modal",
        }

    def send_chat_reply_segments(
        self,
        segments: list[str],
        *,
        expected_candidate_name: str = "",
        expected_job_title: str = "",
        expected_conversation_id: str = "",
        expected_selected_row_id: str = "",
        expected_messages: tuple[tuple[str, str, str], ...] | None = None,
        expected_row_identity: dict[str, str] | None = None,
        expected_native_conv_id: str = "",
        expected_native_candidate_id: str = "",
        expected_native_geek_id: str = "",
        expected_native_account_id: str = "",
        safety_check_fn: Callable[[], dict[str, Any] | None] | None = None,
        cancel_check_fn: Callable[[], str | None] | None = None,
        on_archive_receipt: Callable[[dict[str, Any], tuple[str, ...]], None] | None = None,
        receipt_timeout_s: float = 3.2,
        poll_interval_s: float = 0.15,
        ignore_foreground_guard: bool = True,
    ) -> dict[str, Any]:
        """Write and submit 1–3 single-line reply segments with per-segment safety, cancellation, and identity gates."""
        prev_ignore_fg = getattr(self, "_chat_ignore_foreground_guard", False)
        prev_activate = getattr(self, "_chat_activate_on_write", False)
        self._chat_ignore_foreground_guard = bool(ignore_foreground_guard)
        self._chat_activate_on_write = False
        try:
            return self._send_chat_reply_segments_impl(
                segments,
                expected_candidate_name=expected_candidate_name,
                expected_job_title=expected_job_title,
                expected_conversation_id=expected_conversation_id,
                expected_selected_row_id=expected_selected_row_id,
                expected_messages=expected_messages,
                expected_row_identity=expected_row_identity,
                expected_native_conv_id=expected_native_conv_id,
                expected_native_candidate_id=expected_native_candidate_id,
                expected_native_geek_id=expected_native_geek_id,
                expected_native_account_id=expected_native_account_id,
                safety_check_fn=safety_check_fn,
                cancel_check_fn=cancel_check_fn,
                on_archive_receipt=on_archive_receipt,
                receipt_timeout_s=receipt_timeout_s,
                poll_interval_s=poll_interval_s,
            )
        finally:
            self._chat_ignore_foreground_guard = prev_ignore_fg
            self._chat_activate_on_write = prev_activate

    def _send_chat_reply_segments_impl(
        self,
        segments: list[str],
        *,
        expected_candidate_name: str = "",
        expected_job_title: str = "",
        expected_conversation_id: str = "",
        expected_selected_row_id: str = "",
        expected_messages: tuple[tuple[str, str, str], ...] | None = None,
        expected_row_identity: dict[str, str] | None = None,
        expected_native_conv_id: str = "",
        expected_native_candidate_id: str = "",
        expected_native_geek_id: str = "",
        expected_native_account_id: str = "",
        safety_check_fn: Callable[[], dict[str, Any] | None] | None = None,
        cancel_check_fn: Callable[[], str | None] | None = None,
        on_archive_receipt: Callable[[dict[str, Any], tuple[str, ...]], None] | None = None,
        receipt_timeout_s: float = 3.2,
        poll_interval_s: float = 0.15,
    ) -> dict[str, Any]:
        clean_segments = [
            re.sub(r"[\r\n\0]+", " ", str(seg or "")).strip()
            for seg in (segments or [])
            if str(seg or "").strip()
        ]
        if not clean_segments or len(clean_segments) > 5:
            return {"ok": False, "reason": "reply_segments_invalid"}

        monotonic_fn = getattr(self, "_monotonic", time.monotonic)
        sleep_fn = getattr(self, "_sleep", time.sleep)
        sent_texts: list[str] = []
        locked_name = " ".join(str(expected_candidate_name or "").split()).strip()
        locked_job = " ".join(str(expected_job_title or "").split()).strip()
        locked_conv_id = str(expected_conversation_id or "").strip()
        locked_row_id = str(expected_selected_row_id or "").strip()
        locked_messages = expected_messages
        initial_messages = None
        last_receipt_dialog: dict[str, Any] | None = None
        native_identity = {
            "expected_native_conv_id": expected_native_conv_id,
            "expected_native_candidate_id": expected_native_candidate_id,
            "expected_native_geek_id": expected_native_geek_id,
            "expected_native_account_id": expected_native_account_id,
        }

        def _msg_entry_matches(a: tuple[str, str, str], b: tuple[str, str, str]) -> bool:
            aid_a, role_a, body_a = a
            aid_b, role_b, body_b = b
            if role_a != role_b or _normalize_chat_editor_text(body_a) != _normalize_chat_editor_text(body_b):
                return False
            if aid_a.startswith("aid:") and aid_b.startswith("aid:"):
                return aid_a == aid_b
            return True

        def _transcript_continuity(
            before_seq: tuple[tuple[str, str, str], ...],
            after_seq: tuple[tuple[str, str, str], ...],
            *,
            allow_appended: bool,
            allow_top_scroll: bool,
        ) -> tuple[bool, tuple[tuple[str, str, str], ...]]:
            n = len(before_seq)
            m = len(after_seq)
            if not allow_appended:
                if m == n and all(_msg_entry_matches(before_seq[i], after_seq[i]) for i in range(n)):
                    return True, ()
                return False, ()
            if n == 0:
                return True, after_seq
            if m >= n and all(_msg_entry_matches(before_seq[i], after_seq[i]) for i in range(n)):
                return True, after_seq[n:]
            if allow_top_scroll and n >= 2:
                # Sending a new bubble in a full chat viewport can scroll 1..k oldest visible
                # bubbles above the viewport (CurrentIsOffscreen=True). Require the remaining
                # visible tail of before_seq to match the prefix of after_seq AND at least one
                # newly appended bubble at the bottom.
                max_scroll = min(n - 1, 4)
                for k in range(1, max_scroll + 1):
                    kept = n - k
                    if m > kept and all(_msg_entry_matches(before_seq[k + i], after_seq[i]) for i in range(kept)):
                        return True, after_seq[kept:]
            return False, ()

        def verify_dialog(
            dialog: dict[str, Any], *, receipt: bool = False, allow_row_refresh: bool = False,
        ) -> tuple[bool, str]:
            if latest_turn_recalled(dialog):
                return False, "message_recalled"
            if not receipt and initial_messages is not None and _chat_message_identity(dialog) != initial_messages:
                return False, "chat_turn_changed"
            observed = _chat_native_expectations(dialog)
            if any(expected and observed.get(key) and observed[key] != expected
                   for key, expected in (expected_row_identity or {}).items()):
                return False, "conversation_id_mismatch"
            matched, reason = _chat_dialog_matches_expected(
                dialog, expected_name=locked_name, expected_job=locked_job,
                expected_conv_id=locked_conv_id, require_native_ids=True, **native_identity,
            )
            if not matched:
                return False, reason
            if (locked_conv_id.startswith("boss-conv-") or locked_row_id.startswith("boss-conv-")
                    or (not locked_row_id and native_identity["expected_native_conv_id"])):
                # A stable conversation ID does not imply an unchanged turn.
                # The generation history can include older off-screen messages.
                if not receipt and locked_messages is not None:
                    live = _chat_message_identity(dialog)
                    common = min(len(live), len(locked_messages))
                    if bool(live) != bool(locked_messages) or any(
                        not _msg_entry_matches(locked_messages[-i], live[-i]) for i in range(1, common + 1)
                    ):
                        return False, "chat_turn_changed"
                return True, "ok"
            if locked_row_id and dialog.get("selected_row_id") != locked_row_id and not allow_row_refresh:
                return False, "conversation_id_mismatch"
            if not locked_row_id and locked_messages is not None:
                diagnostics = dialog.get("chat_diagnostics") or {}
                matches = diagnostics.get("same_header_identity_count")
                if ((not (locked_name and locked_job) and locked_conv_id != dialog.get("conversation_id"))
                        or matches not in (0, 1) or (matches == 0 and not locked_messages)
                        or diagnostics.get("selected_row_count", 0) > 1):
                    return False, "conversation_id_mismatch"
            if locked_messages is not None:
                observed_messages = _chat_message_identity(dialog)
                ok_transcript, _ = _transcript_continuity(
                    locked_messages,
                    observed_messages,
                    allow_appended=receipt,
                    allow_top_scroll=receipt,
                )
                if not ok_transcript:
                    return False, "conversation_id_mismatch"
            return True, "ok"

        def can_refresh_selected_row(before: dict[str, Any], after: dict[str, Any]) -> bool:
            # A derived conv-* row key hashes the preview and clock, which BOSS updates
            # immediately upon sending. Allow rebinding around a verified receipt when
            # the header identity is unique in the conversation list and no native ID
            # disappeared or conflicted (supporting live Electron DOMs without geekId=).
            row_id = str(after.get("selected_row_id") or "")
            candidate_id = native_identity["expected_native_candidate_id"]
            expected_acc = native_identity["expected_native_account_id"]
            if not (
                locked_row_id.startswith("conv-") and row_id.startswith("conv-")
                and row_id != locked_row_id
                and locked_messages is not None
                and not after.get("native_identity_conflict")
                and all(
                    snapshot.get("chat_diagnostics", {}).get("same_header_identity_count") == 1
                    for snapshot in (before, after)
                )
            ):
                return False
            if expected_acc and after.get("native_account_id") not in ("", None, expected_acc):
                return False
            before_row_cand = str(before.get("selected_row_native_candidate_id") or "")
            after_row_cand = str(after.get("selected_row_native_candidate_id") or "")
            if candidate_id:
                return before_row_cand == candidate_id and after_row_cand == candidate_id
            return not before_row_cand and not after_row_cand

        def _check_cancel() -> dict[str, Any] | None:
            if cancel_check_fn is not None:
                creason = cancel_check_fn()
                if creason:
                    return {
                        "ok": False,
                        "reason": f"cancelled:{creason}",
                        "cancelled": True,
                        "sent_texts": list(sent_texts),
                    }
            return None

        def _check_abort_gates() -> dict[str, Any] | None:
            cancelled = _check_cancel()
            if cancelled is not None:
                return cancelled
            st = self.detect_state(ax_timeout_s=0.25)
            st_abort = _detect_state_chat_abort_reason(st)
            if not st_abort and st.get("active_module") not in (None, "", "unknown", "chat"):
                return {"ok": False, "reason": "conversation_changed_before_send", "sent_texts": list(sent_texts)}
            if st_abort is not None:
                alert = None
                if safety_check_fn is not None:
                    with contextlib.suppress(Exception):
                        alert = safety_check_fn()
                code = str((alert or {}).get("code") or "")
                reason = f"anomaly:{code}" if code else st_abort
                return {
                    "ok": False,
                    "reason": reason,
                    "frozen": True,
                    "active_alert": alert,
                    "sent_texts": list(sent_texts),
                }
            if safety_check_fn is not None:
                alert = safety_check_fn()
                if alert is not None:
                    return {
                        "ok": False,
                        "reason": f"anomaly:{alert.get('code') or 'anomaly_active'}",
                        "frozen": True,
                        "active_alert": alert,
                        "sent_texts": list(sent_texts),
                    }
            return None

        idx = 0
        foreground_deadline = None
        while idx < len(clean_segments):
            text = clean_segments[idx]
            gate = _check_abort_gates()
            if gate is not None:
                return gate

            dialog = self.read_current_chat_dialog()
            # A bubble append can temporarily detach the selected row. Only wait
            # for missing metadata, never recover a mismatching identity or draft.
            if (idx and last_receipt_dialog and locked_row_id and dialog.get("ok")
                    and not dialog.get("selected_row_id") and not dialog.get("closed")
                    and not dialog.get("draft") and not dialog.get("native_identity_conflict")
                    and not latest_turn_recalled(dialog)
                    and _chat_message_identity(dialog) == _chat_message_identity(last_receipt_dialog)
                    and _chat_dialog_matches_expected(dialog, expected_name=locked_name,
                        expected_job=locked_job, expected_conv_id=locked_conv_id,
                        require_native_ids=True, **native_identity)[0]):
                sleep_fn(.15)
                gate = _check_abort_gates()
                if gate is not None:
                    return gate
                dialog = self.read_current_chat_dialog()
                if not dialog.get("selected_row_id"):
                    return {"ok": False, "reason": "conversation_changed_before_send",
                            "sent_texts": list(sent_texts)}
            if not dialog.get("ok"):
                return {"ok": False, "reason": str(dialog.get("reason") or "dialog_unavailable"), "sent_texts": sent_texts}
            if dialog.get("closed"):
                return {"ok": False, "reason": "conversation_closed", "sent_texts": sent_texts}

            if not idx and locked_messages is None:
                initial_messages = _chat_message_identity(dialog)
            late_row_refresh = (
                last_receipt_dialog is not None
                and can_refresh_selected_row(last_receipt_dialog, dialog)
            )
            matched, m_reason = verify_dialog(dialog, allow_row_refresh=late_row_refresh)
            if not matched:
                fail_code = (
                    "conversation_changed_before_send"
                    if m_reason in ("conversation_candidate_mismatch", "conversation_job_mismatch",
                                    "conversation_id_mismatch", "conversation_account_mismatch")
                    else m_reason
                )
                return {
                    "ok": False,
                    "reason": fail_code,
                    "detail_reason": m_reason,
                    "sent_texts": list(sent_texts),
                }

            if late_row_refresh:
                locked_row_id = dialog["selected_row_id"]
            last_receipt_dialog = None

            # Keep the pane and row identities separate through submit and receipt checks.
            if not locked_name:
                locked_name = " ".join(str(dialog.get("candidate_name") or "").split()).strip()
            if not locked_job:
                locked_job = " ".join(str(dialog.get("job_title") or "").split()).strip()
            if not locked_conv_id:
                locked_conv_id = str(dialog.get("conversation_id") or "").strip()
            if not locked_row_id:
                locked_row_id = str(dialog.get("selected_row_id") or "").strip()
            for key, value in _chat_native_expectations(dialog).items():
                if not native_identity[key]:
                    native_identity[key] = value

            if str(dialog.get("draft") or "").strip():
                return {"ok": False, "reason": "human_draft_present", "sent_texts": sent_texts}

            editor = dialog.get("editor_element")
            send_btn = dialog.get("send_button")
            if not _is_live_element(editor):
                return {"ok": False, "reason": "chat_editor_not_found", "sent_texts": sent_texts}
            if not _is_live_element(send_btn):
                return {"ok": False, "reason": "chat_send_button_not_found", "sent_texts": sent_texts}

            before_msgs = list(dialog.get("messages") or [])
            target_norm = _normalize_chat_editor_text(text)
            # Chromium exposes a wrapped bubble as several text nodes joined
            # by newlines. Match the entire message, never a substring.
            def receipt_matches(raw):
                value = _normalize_chat_editor_text(raw)
                return value == target_norm or (
                    "\n" in value and target_norm in (
                        "".join(part.strip() for part in value.splitlines()),
                        " ".join(value.split()),
                    )
                )

            before_exact_recruiter = sum(
                1
                for m in before_msgs
                if m.get("role") == "recruiter"
                and receipt_matches(m.get("text"))
            )

            group_editor = _element_control_type(editor) == CT_GROUP
            cancelled = _check_cancel()
            if cancelled is not None:
                return cancelled
            try:
                wrote = self._write_chat_editor_text(editor, text)
            except BossElectronError as exc:
                if str(exc) != "foreground_input_deferred":
                    raise
                now = monotonic_fn()
                if foreground_deadline is None:
                    foreground_deadline = now + 4.5
                if now >= foreground_deadline:
                    return {"ok": False, "reason": "foreground_input_deferred", "sent_texts": sent_texts}
                sleep_fn(min(0.15, foreground_deadline - now))
                continue  # Reread identity, draft, cancellation and risk before any write.
            foreground_deadline = None
            retried_zero_focus_alt = False
            retried_activate_write = False
            # The provider can refresh the editor after accepting the write.
            # Always require exact readback from the newly validated dialog.
            draft_deadline = monotonic_fn() + (1.5 if wrote or group_editor else 0)
            draft_started = monotonic_fn()
            while True:
                gate_before_submit = _check_abort_gates()
                if gate_before_submit is not None:
                    return gate_before_submit

                refreshed = self.read_current_chat_dialog()
                if not refreshed.get("ok"):
                    reason = str(refreshed.get("reason") or "dialog_unavailable_before_submit")
                    return {
                        "ok": False,
                        "reason": "conversation_changed_before_submit" if reason == "conversation_selection_mismatch" else reason,
                        "sent_texts": list(sent_texts),
                    }
                if refreshed.get("closed"):
                    return {"ok": False, "reason": "conversation_closed", "sent_texts": list(sent_texts)}
                matched_pre_submit, pre_submit_reason = verify_dialog(refreshed)
                if not matched_pre_submit:
                    return {
                        "ok": False,
                        "reason": "conversation_changed_before_submit",
                        "detail_reason": pre_submit_reason,
                        "sent_texts": list(sent_texts),
                    }

                current_draft_norm = _normalize_chat_editor_text(str(refreshed.get("draft") or ""))
                if (
                    _chat_submit_ready(refreshed.get("send_button"))
                    and current_draft_norm == target_norm
                    and not refreshed.get("draft_conflict")
                ):
                    break
                alt_zero_writer = getattr(
                    getattr(self, "backend", None), "write_chat_editor_zero_focus_alternate", None
                )
                win_obj = getattr(self, "bound_window", None)
                if (
                    not retried_zero_focus_alt
                    and getattr(self, "_chat_ignore_foreground_guard", False)
                    and callable(alt_zero_writer)
                    and win_obj is not None
                    and not current_draft_norm
                    and (monotonic_fn() - draft_started) >= 0.12
                    and _is_live_element(refreshed.get("editor_element"))
                ):
                    retried_zero_focus_alt = True
                    alt_zero_writer(win_obj.hwnd, refreshed["editor_element"], text)
                    draft_deadline = max(draft_deadline, monotonic_fn() + 1.0)
                elif (
                    not retried_activate_write
                    and getattr(self, "_chat_ignore_foreground_guard", False)
                    and callable(getattr(getattr(self, "backend", None), "write_chat_editor_direct", None))
                    and not current_draft_norm
                    and (monotonic_fn() - draft_started) >= (0.28 if retried_zero_focus_alt else 0.15)
                    and _is_live_element(refreshed.get("editor_element"))
                ):
                    import focus_guard

                    retried_activate_write = True
                    # NEVER steal foreground focus from the user's primary screen during background reply!
                    # Only permit active focus repair when BOSS itself is already the OS foreground window
                    # and no IME composition window is visible.
                    allow_active_repair = (
                        win_obj is not None
                        and int(getattr(win_obj, "hwnd", 0) or 0) > 0
                        and focus_guard.foreground_window() == int(win_obj.hwnd)
                        and not focus_guard.composition_visible()
                    )
                    self._chat_activate_on_write = bool(allow_active_repair)
                    try:
                        self._write_chat_editor_text(refreshed["editor_element"], text)
                    finally:
                        self._chat_activate_on_write = False
                    draft_deadline = max(draft_deadline, monotonic_fn() + 1.0)
                remaining = draft_deadline - monotonic_fn()
                if remaining <= 0:
                    return {"ok": False, "reason": "chat_editor_write_failed", "sent_texts": sent_texts,
                            "receipt_state": "draft_conflict" if refreshed.get("draft_conflict") else
                                             "submit_disabled" if current_draft_norm == target_norm else
                                             "draft_mismatch" if current_draft_norm else "draft_empty"}
                sleep_fn(min(0.08, remaining))

            if locked_row_id or any(native_identity.values()):
                gate_before_submit = _check_abort_gates()
                if gate_before_submit is not None:
                    return gate_before_submit
                refreshed = self.read_current_chat_dialog()
                matched, reason = verify_dialog(refreshed)
                if not refreshed.get("ok") or not matched or refreshed.get("closed"):
                    return {"ok": False, "reason": "conversation_changed_before_submit",
                            "detail_reason": reason, "sent_texts": list(sent_texts)}
                if (refreshed.get("draft_conflict") or not _chat_submit_ready(refreshed.get("send_button"))
                        or _normalize_chat_editor_text(str(refreshed.get("draft") or "")) != target_norm):
                    return {"ok": False, "reason": "chat_editor_write_failed", "sent_texts": list(sent_texts)}
            live_send_btn = refreshed["send_button"]
            submitted_messages = _chat_message_identity(refreshed)
            cancelled = _check_cancel()
            if cancelled is not None:
                return cancelled
            try:
                with self._noactivate_scope():
                    _invoke_chat_submit(live_send_btn)
            except BossElectronError as exc:
                # Only fall back if UIA never attempted delivery. A slow or
                # throwing provider may have sent already, so never click again.
                if str(exc).startswith("uia3_no_supported_action_pattern"):
                    win = getattr(self, "bound_window", None)
                    direct = getattr(getattr(self, "backend", None), "click_chat_point_direct", None)
                    if not win or not callable(direct):
                        return {"ok": False, "reason": "chat_submit_unavailable", "sent_texts": sent_texts}
                    with contextlib.suppress(Exception):
                        direct(win.hwnd, live_send_btn)
                elif not str(exc).startswith("uia3_action_dispatch_failed"):
                    return {"ok": False, "reason": "chat_submit_unavailable", "sent_texts": sent_texts}

            # Verify send receipt strictly: must observe same conversation + cleared draft + genuine new recruiter bubble
            deadline = monotonic_fn() + max(0.3, float(receipt_timeout_s))
            confirmed = False
            poll_attempts = 0
            receipt_state = "dialog_unavailable"
            try:
                while True:
                    sleep_fn(min(max(0.05, float(poll_interval_s)), max(0.05, deadline - monotonic_fn())))
                    poll_attempts += 1
                    try:
                        after = self.read_current_chat_dialog()
                    except Exception:
                        if poll_attempts != 1:
                            raise
                        gate = _check_abort_gates()
                        if gate is not None:
                            return dict(gate, pending_verification=True, submit_unconfirmed=True)
                        # A replaced UIA peer can fail on the very first observation.
                        # Read only; the original submit and transcript remain pinned.
                        continue
                    if after.get("ok"):
                        observed_messages = _chat_message_identity(after)
                        transcript_ok, appended_messages = _transcript_continuity(
                            submitted_messages,
                            observed_messages,
                            allow_appended=True,
                            allow_top_scroll=True,
                        )
                        row_refresh = can_refresh_selected_row(refreshed, after) and transcript_ok
                        matched_after, after_reason = verify_dialog(
                            after, receipt=True, allow_row_refresh=row_refresh,
                        )
                        if not matched_after:
                            if (poll_attempts == 1 and locked_row_id and not after.get("selected_row_id")
                                    and not after.get("native_identity_conflict") and not after.get("closed")
                                    and not after.get("draft") and transcript_ok
                                    and verify_dialog(after, receipt=True, allow_row_refresh=True)[0]):
                                gate = _check_abort_gates()
                                if gate is not None:
                                    return dict(gate, pending_verification=True, submit_unconfirmed=True)
                                # Missing selection during repaint is not a receipt.
                                # Require the next sample to prove identity and delivery.
                                continue
                            return {
                                "ok": False,
                                "reason": "conversation_changed_during_send",
                                "detail_reason": after_reason,
                                "sent_texts": list(sent_texts),
                                "pending_verification": True,
                                "submit_unconfirmed": True,
                            }
                        draft_after = str(after.get("draft") or "").strip()
                        msgs_after = list(after.get("messages") or [])
                        after_exact_recruiter = sum(
                            1
                            for m in msgs_after
                            if m.get("role") == "recruiter"
                            and receipt_matches(m.get("text"))
                        )
                        prior_aid_ids = {
                            message_id for message_id, _, _ in submitted_messages if message_id.startswith("aid:")
                        }
                        has_appended_receipt = transcript_ok and any(
                            role == "recruiter"
                            and receipt_matches(body)
                            and (not message_id.startswith("aid:") or message_id not in prior_aid_ids)
                            for message_id, role, body in appended_messages
                        )
                        receipt_state = (
                            "draft_not_cleared" if draft_after else
                            "transcript_changed" if not transcript_ok else
                            "bubble_mismatch" if appended_messages else "bubble_not_visible"
                        )
                        if not draft_after and (after_exact_recruiter > before_exact_recruiter or has_appended_receipt):
                            if row_refresh:
                                if not has_appended_receipt:
                                    return {
                                        "ok": False, "reason": "send_receipt_unconfirmed",
                                        "receipt_state": "row_refresh_unverified", "receipt_polls": poll_attempts,
                                        "pending_verification": True, "submit_unconfirmed": True,
                                        "sent_texts": list(sent_texts),
                                    }
                                locked_row_id = after["selected_row_id"]
                            elif has_appended_receipt and refreshed.get("selected_row_native_candidate_id") == after.get(
                                "selected_row_native_candidate_id"
                            ):
                                # The list can repaint after the bubble has already been confirmed.
                                last_receipt_dialog = after
                            # If another message arrived with this receipt,
                            # the remaining generated segments are already stale.
                            interrupted = (not transcript_ok or len(appended_messages) != 1
                                           or not has_appended_receipt)
                            if locked_messages is not None:
                                locked_messages = observed_messages
                            else:
                                initial_messages = observed_messages
                            confirmed = True
                            sent_texts.append(text)
                            gate_after_confirm = _check_abort_gates()
                            if gate_after_confirm is not None:
                                return gate_after_confirm
                            if on_archive_receipt is not None:
                                before_ids = {
                                    m.get("native_id") for m in dialog.get("archive_messages", ())
                                }
                                matching_ids = [
                                    m["native_id"] for m in after.get("archive_messages", ())
                                    if m.get("native_id") and m["native_id"] not in before_ids
                                    and m["role"] == "recruiter" and m["kind"] == "text"
                                    and receipt_matches(m["text"])
                                ]
                                on_archive_receipt(after, tuple(matching_ids) if len(matching_ids) == 1 else ())
                            if interrupted:
                                return {"ok": False, "reason": "chat_turn_changed",
                                        "sent_texts": list(sent_texts)}
                            break
                    elif str(after.get("reason") or "").startswith("conversation_"):
                        return {
                            "ok": False, "reason": "conversation_changed_during_send",
                            "detail_reason": after["reason"], "sent_texts": list(sent_texts),
                            "pending_verification": True, "submit_unconfirmed": True,
                        }

                    gate_poll = _check_abort_gates()
                    if gate_poll is not None:
                        gate_poll["pending_verification"] = True
                        gate_poll["submit_unconfirmed"] = True
                        return gate_poll
                    # One slow UIA read can exhaust the entire timeout. Give
                    # the renderer another read, without submitting again.
                    if monotonic_fn() >= deadline and poll_attempts >= 2:
                        break
            except Exception as exc:
                return {
                    "ok": False, "reason": "send_receipt_unconfirmed",
                    "receipt_state": "read_error_" + type(exc).__name__, "receipt_polls": poll_attempts,
                    "pending_verification": True, "submit_unconfirmed": True,
                    "sent_texts": list(sent_texts),
                }

            if not confirmed:
                return {
                    "ok": False, "reason": "send_receipt_unconfirmed",
                    "receipt_state": receipt_state, "receipt_polls": poll_attempts,
                    "pending_verification": True, "submit_unconfirmed": True,
                    "sent_texts": list(sent_texts),
                }
            if idx + 1 < len(clean_segments):
                pause_end = monotonic_fn() + 0.18
                while monotonic_fn() < pause_end:
                    cancelled = _check_cancel()
                    if cancelled is not None:
                        return cancelled
                    rem = pause_end - monotonic_fn()
                    if rem <= 0:
                        break
                    sleep_fn(min(0.08, rem))
            idx += 1

        return {
            "ok": True,
            "reason": "sent",
            "sent_texts": sent_texts,
            "text": " ".join(sent_texts),
        }

    def _write_chat_editor_text(self, editor: Any, text: str) -> bool:
        """Write single-line or multi-line text into BOSS chat editor (zero-focus background WM_CHAR first)."""
        target_norm = _normalize_chat_editor_text(text)
        if not target_norm:
            return False

        win = getattr(self, "bound_window", None)
        if getattr(self, "_chat_ignore_foreground_guard", False):
            direct_writer = getattr(getattr(self, "backend", None), "write_chat_editor_direct", None)
            if win and callable(direct_writer):
                return bool(
                    direct_writer(
                        win.hwnd,
                        editor,
                        text,
                        activate_window=bool(getattr(self, "_chat_activate_on_write", False)),
                    )
                )

        group_editor = _element_control_type(editor) == CT_GROUP

        # The unnamed Chromium Group is not a reliable SetValue target.
        # Once any writer is called, only poll the fresh draft for confirmation.
        if not group_editor:
            for pattern_id in (PAT_VALUE, PAT_LEGACY):
                try:
                    pattern = editor.GetCurrentPattern(pattern_id)
                    if not pattern:
                        continue
                    if not hasattr(pattern, "SetValue"):
                        import comtypes.gen.UIAutomationClient as U

                        interface = (U.IUIAutomationValuePattern if pattern_id == PAT_VALUE
                                     else U.IUIAutomationLegacyIAccessiblePattern)
                        pattern = pattern.QueryInterface(interface)
                    if pattern_id == PAT_VALUE and getattr(pattern, "CurrentIsReadOnly", False):
                        continue
                    writer = pattern.SetValue
                except Exception:
                    continue
                with contextlib.suppress(Exception):
                    writer(text)
                return True

        writer = getattr(getattr(self, "backend", None), "write_focused_chat_editor", None)
        return bool(win and writer and writer(win.hwnd, editor, text))


# ------------------------------------------------------------------ Pure Chat UIA Parsing Helpers

_CHAT_CONTACT_DATE_RE = re.compile(
    r"^(?:刚刚|今天|昨天|前天|(?:今天|昨天|前天)\s*\d{1,2}:\d{2}|"
    r"(?:星期|周)[一二三四五六日天](?:\s*\d{1,2}:\d{2})?|"
    r"\d{1,2}分钟前|\d{1,2}小时前|\d{1,2}:\d{2}|"
    r"\d{2,4}[-/.]\d{1,2}(?:[-/.]\d{1,2})?|\d{1,2}月\d{1,2}日)$"
)
_CHAT_UNREAD_NUM_RE = re.compile(r"^(\d{1,3})\+?$")
_CHAT_EDITOR_OBJ_CHARS_RE = re.compile(r"[\ufeff\ufffc\u200b]+")
_CHAT_FILTER_TABS = frozenset({"全部", "未读", "新招呼", "仅沟通", "牛人", "置顶", "星标", "招呼"})
_CHAT_DELIVERY_META = frozenset({"已读", "未读", "送达", "已送达", "发送中"})
_CHAT_HEADER_CHROME = frozenset({
    "换电话", "换微信", "求简历", "约面试", "不合适", "置顶", "举报", "收藏", "转发",
    "发送", "按Enter键发送", "常用语", "表情", "图片", "附件", "更多", "查看简历", "电子简历",
    "在线", "刚刚活跃", "今日活跃", "近一周活跃", "本月活跃",
})
_CHAT_SYSTEM_NOTICE_MARKERS = (
    "该职位是集招职位",
    "该职位为集招职位",
    "回复需消耗沟通权益",
    "本条消息不消耗权益",
    "使用企业VIP回复",
    "请求交换微信",
    "请求交换电话",
    "请求交换简历",
    "交换微信已发送",
    "交换电话已发送",
    "交换简历已发送",
    "撤回了一条消息",
    "对方撤回了一条消息",
)
_CHAT_CLOSED_RE = re.compile(r"^(?:沟通职位已关闭|沟通已关闭|对方已关闭沟通)")
_CHAT_POSITION_CARD_RE = re.compile(r"(?:(?:\d{4}年)?\d{1,2}月\d{1,2}日\s*)?沟通的?职位\s*[-－—：:]\s*(.+)")
_CHAT_PURE_CLOCK_RE = re.compile(
    r"^(?:(?:今天|昨天|前天|(?:星期|周)[一二三四五六日天]|\d{2,4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?|\d{1,2}月\d{1,2}日)\s*)?\d{1,2}:\d{2}(?::\d{2})?$"
)
_CHAT_TIME_FULL_DATE_RE = re.compile(
    r"^(?P<year>\d{4})[-/.年](?P<month>\d{1,2})[-/.月](?P<day>\d{1,2})日?"
    r"(?:\s+(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?)?$"
)
_CHAT_TIME_SHORT_YEAR_DATE_RE = re.compile(
    r"^(?P<year>\d{2})[-/.](?P<month>\d{1,2})[-/.](?P<day>\d{1,2})"
    r"(?:\s+(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?)?$"
)
_CHAT_TIME_REL_DAY_RE = re.compile(
    r"^(?P<day>今天|昨天|前天)(?:\s*(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?)?$"
)
_CHAT_TIME_WEEKDAY_RE = re.compile(
    r"^(?:星期|周)(?P<weekday>[一二三四五六日天])(?:\s*(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?)?$"
)
_CHAT_WEEKDAY_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_CHAT_TIME_MONTH_DAY_RE = re.compile(
    r"^(?P<month>\d{1,2})[-/.月](?P<day>\d{1,2})日?"
    r"(?:\s+(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?)?$"
)
_CHAT_TIME_CLOCK_RE = re.compile(r"^(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?$")
_CHAT_TIME_JUST_NOW_RE = re.compile(r"^刚刚$")
_CHAT_TIME_MINUTES_AGO_RE = re.compile(r"^(?P<value>\d{1,4})分钟前$")
_CHAT_TIME_HOURS_AGO_RE = re.compile(r"^(?P<value>\d{1,3})小时前$")
_CHAT_TIME_DAYS_AGO_RE = re.compile(r"^(?P<value>\d{1,3})天前$")
_FULLWIDTH_CHAT_TRANSLATION = str.maketrans("０１２３４５６７８９：", "0123456789:")
_CHAT_PREVIEW_READ_PREFIX_RE = re.compile(r"^(?:\[已读\]|【已读】|［已读］)")
_CHAT_PREVIEW_SENT_PREFIX_RE = re.compile(r"^(?:\[送达\]|【送达】|［送达］|\[已送达\]|【已送达】|［已送达］)")
_CHAT_STANDALONE_SENT_LABELS = frozenset({"送达", "已送达", "[送达]", "【送达】", "［送达］", "[已送达]", "【已送达】", "［已送达］"})
_CHAT_STANDALONE_READ_LABELS = frozenset({"已读", "[已读]", "【已读】", "［已读］"})
_CHAT_DELIVERY_STATUS_CLASSES = frozenset({"status", "read-status", "msg-status", "delivery", "delivery-status", "status-read", "status-unread", "status-delivered"})


def _normalize_bubble_delivery_status(raw: str) -> str:
    clean = " ".join(str(raw or "").split()).strip()
    if clean in _CHAT_STANDALONE_SENT_LABELS:
        return "delivered"
    if clean in _CHAT_STANDALONE_READ_LABELS:
        return "read"
    if clean in ("未读", "[未读]", "【未读】", "［未读］"):
        return "unread"
    if clean == "发送中":
        return "sending"
    return ""


def classify_chat_row_followup_state(
    preview: str,
    *,
    unread_count: int = 0,
    is_unread: bool = False,
    delivery_tag: str = "",
) -> tuple[str, str]:
    """Classify a BOSS chat list row into one of the three real UI states.

    - ``[已读]`` / standalone ``已读`` status tag -> ``("peer_read_unreplied", "[已读]")``
    - ``[送达]`` / ``【送达】`` / standalone ``送达`` status tag -> ``("sent_unread", "[送达]")``
    - No ``[已读]``/``[送达]`` status tag (or unread badge) -> ``("we_unreplied", "")``

    Plain candidate message text that happens to contain ``送达`` (e.g. ``快递什么时候送达``
    or ``送达地址在哪``) is NOT misclassified as ``sent_unread``.
    """
    clean = " ".join(str(preview or "").split()).strip()
    tag_clean = " ".join(str(delivery_tag or "").split()).strip()
    if int(unread_count or 0) > 0:
        return "we_unreplied", ""
    if tag_clean in _CHAT_STANDALONE_READ_LABELS:
        return "peer_read_unreplied", "[已读]"
    if tag_clean in _CHAT_STANDALONE_SENT_LABELS:
        return "sent_unread", "[送达]"
    m_read = _CHAT_PREVIEW_READ_PREFIX_RE.match(clean)
    if m_read or clean in _CHAT_STANDALONE_READ_LABELS:
        return "peer_read_unreplied", "[已读]"
    m_sent = _CHAT_PREVIEW_SENT_PREFIX_RE.match(clean)
    if m_sent or clean in _CHAT_STANDALONE_SENT_LABELS:
        return "sent_unread", "[送达]"
    if is_unread:
        return "we_unreplied", ""
    return "we_unreplied", ""


def _normalize_chat_time_text(raw: str) -> str:
    text = str(raw or "").translate(_FULLWIDTH_CHAT_TRANSLATION)
    text = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text)
    return " ".join(text.split()).strip()


def _is_chat_time_text(raw: str) -> bool:
    clean = _normalize_chat_time_text(raw)
    if not clean:
        return False
    if _CHAT_PURE_CLOCK_RE.fullmatch(clean) or _CHAT_CONTACT_DATE_RE.fullmatch(clean):
        return True
    return any(
        pattern.fullmatch(clean)
        for pattern in (
            _CHAT_TIME_FULL_DATE_RE,
            _CHAT_TIME_SHORT_YEAR_DATE_RE,
            _CHAT_TIME_REL_DAY_RE,
            _CHAT_TIME_WEEKDAY_RE,
            _CHAT_TIME_MONTH_DAY_RE,
            _CHAT_TIME_CLOCK_RE,
            _CHAT_TIME_JUST_NOW_RE,
            _CHAT_TIME_MINUTES_AGO_RE,
            _CHAT_TIME_HOURS_AGO_RE,
            _CHAT_TIME_DAYS_AGO_RE,
        )
    )


def _chat_observed_datetime(observed_at: datetime | None = None) -> datetime:
    if observed_at is None:
        return datetime.now().astimezone().replace(microsecond=0)
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return observed_at.replace(microsecond=0)


def _parse_chat_sent_time(raw: str, observed_dt: datetime) -> dict[str, Any]:
    """Parse a visible BOSS timestamp using the desktop observation time as anchor.

    Never invents an absolute send time for ambiguous text such as ``刚刚`` or a
    pure clock more than 12 hours away from the observation instant.
    """
    text = _normalize_chat_time_text(raw)
    result: dict[str, Any] = {
        "sent_at": None,
        "sent_at_text": text or None,
        "sent_at_precision": "unknown",
        "recognized": False,
    }
    if not text:
        return result
    tz = observed_dt.tzinfo

    def _make(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> datetime | None:
        try:
            return datetime(year, month, day, hour, minute, second, tzinfo=tz)
        except (ValueError, TypeError):
            return None

    def _accept(dt: datetime | None, precision: str) -> dict[str, Any]:
        result["recognized"] = True
        result["sent_at_precision"] = precision
        if dt is not None:
            result["sent_at"] = dt.replace(microsecond=0).isoformat()
        return result

    match = _CHAT_TIME_FULL_DATE_RE.fullmatch(text)
    if match:
        has_time = match.group("hour") is not None
        dt = _make(
            int(match["year"]), int(match["month"]), int(match["day"]),
            int(match["hour"] or 0), int(match["minute"] or 0), int(match["second"] or 0),
        )
        if dt is None:
            return result
        return _accept(dt, "minute" if has_time else "day")

    match = _CHAT_TIME_SHORT_YEAR_DATE_RE.fullmatch(text)
    if match:
        has_time = match.group("hour") is not None
        dt = _make(
            2000 + int(match["year"]), int(match["month"]), int(match["day"]),
            int(match["hour"] or 0), int(match["minute"] or 0), int(match["second"] or 0),
        )
        if dt is None:
            return result
        return _accept(dt, "minute" if has_time else "day")

    match = _CHAT_TIME_REL_DAY_RE.fullmatch(text)
    if match:
        offset = {"今天": 0, "昨天": 1, "前天": 2}[match["day"]]
        has_time = match.group("hour") is not None
        base_date = (observed_dt - timedelta(days=offset)).date()
        dt = _make(
            base_date.year, base_date.month, base_date.day,
            int(match["hour"] or 0), int(match["minute"] or 0), int(match["second"] or 0),
        )
        if dt is None:
            return result
        return _accept(dt, "minute" if has_time else "day")

    match = _CHAT_TIME_WEEKDAY_RE.fullmatch(text)
    if match:
        target_wd = _CHAT_WEEKDAY_MAP[match["weekday"]]
        delta = (observed_dt.weekday() - target_wd) % 7
        if delta == 0:
            delta = 7
        has_time = match.group("hour") is not None
        base_date = (observed_dt - timedelta(days=delta)).date()
        dt = _make(
            base_date.year, base_date.month, base_date.day,
            int(match["hour"] or 0), int(match["minute"] or 0), int(match["second"] or 0),
        )
        if dt is None:
            return result
        return _accept(dt, "minute" if has_time else "day")

    match = _CHAT_TIME_MONTH_DAY_RE.fullmatch(text)
    if match:
        has_time = match.group("hour") is not None
        month, day = int(match["month"]), int(match["day"])
        year = observed_dt.year
        probe = _make(year, month, day)
        if probe is None:
            probe = _make(year - 1, month, day)
            if probe is None:
                return result
            year -= 1
        elif probe.date() > observed_dt.date():
            year -= 1
        dt = _make(
            year, month, day,
            int(match["hour"] or 0), int(match["minute"] or 0), int(match["second"] or 0),
        )
        if dt is None:
            return result
        return _accept(dt, "minute" if has_time else "day")

    match = _CHAT_TIME_CLOCK_RE.fullmatch(text)
    if match:
        hour, minute = int(match["hour"]), int(match["minute"])
        second = int(match["second"] or 0)
        if hour > 23 or minute > 59 or second > 59:
            return result
        candidate = datetime(
            observed_dt.year, observed_dt.month, observed_dt.day, hour, minute, second, tzinfo=tz,
        )
        if candidate > observed_dt + timedelta(minutes=2):
            candidate -= timedelta(days=1)
        delta_seconds = (observed_dt - candidate).total_seconds()
        if -120 <= delta_seconds <= 12 * 3600:
            return _accept(candidate, "minute")
        result["recognized"] = True
        result["sent_at_precision"] = "minute"
        return result

    if _CHAT_TIME_JUST_NOW_RE.fullmatch(text):
        result["recognized"] = True
        return result

    match = _CHAT_TIME_MINUTES_AGO_RE.fullmatch(text)
    if match:
        value = int(match["value"])
        result["recognized"] = True
        if value <= 720:
            result["sent_at"] = (observed_dt - timedelta(minutes=value)).replace(microsecond=0).isoformat()
            result["sent_at_precision"] = "minute"
        return result

    match = _CHAT_TIME_HOURS_AGO_RE.fullmatch(text)
    if match:
        value = int(match["value"])
        result["recognized"] = True
        if value <= 12:
            result["sent_at"] = (observed_dt - timedelta(hours=value)).replace(microsecond=0).isoformat()
            result["sent_at_precision"] = "minute"
        return result

    match = _CHAT_TIME_DAYS_AGO_RE.fullmatch(text)
    if match:
        value = int(match["value"])
        result["recognized"] = True
        if value <= 366:
            base_date = (observed_dt - timedelta(days=value)).date()
            dt = _make(base_date.year, base_date.month, base_date.day)
            if dt is not None:
                result["sent_at"] = dt.isoformat()
                result["sent_at_precision"] = "day"
        return result

    return result


def parse_chat_list_date(raw: str, observed_at: datetime | None = None) -> dict[str, Any]:
    """Parse a BOSS chat sidebar right-hand date/time label into calendar date and days_ago.

    Handles ``17:42``, ``刚刚``, ``今天``, ``昨天``, ``前天``, ``星期一..星期日``/``周一..周日``,
    ``M月D日``, ``MM-DD``, ``YYYY-MM-DD``, ``YY-MM-DD`` and relative minutes/hours/days.
    """
    observed_dt = _chat_observed_datetime(observed_at)
    today = observed_dt.date()
    text = _normalize_chat_time_text(raw)
    if not text:
        return {"recognized": False, "raw": "", "date": None, "days_ago": None}
    if _CHAT_TIME_CLOCK_RE.fullmatch(text) or _CHAT_TIME_JUST_NOW_RE.fullmatch(text):
        return {"recognized": True, "raw": text, "date": today.isoformat(), "days_ago": 0}
    m_min = _CHAT_TIME_MINUTES_AGO_RE.fullmatch(text)
    if m_min:
        dt = observed_dt - timedelta(minutes=int(m_min["value"]))
        return {"recognized": True, "raw": text, "date": dt.date().isoformat(), "days_ago": max(0, (today - dt.date()).days)}
    m_hr = _CHAT_TIME_HOURS_AGO_RE.fullmatch(text)
    if m_hr:
        dt = observed_dt - timedelta(hours=int(m_hr["value"]))
        return {"recognized": True, "raw": text, "date": dt.date().isoformat(), "days_ago": max(0, (today - dt.date()).days)}
    parsed = _parse_chat_sent_time(text, observed_dt)
    if parsed.get("recognized") and parsed.get("sent_at"):
        dt = datetime.fromisoformat(str(parsed["sent_at"]))
        days_ago = (today - dt.date()).days
        return {"recognized": True, "raw": text, "date": dt.date().isoformat(), "days_ago": days_ago}
    return {"recognized": False, "raw": text, "date": None, "days_ago": None}


_CUSTOM_DATE_RANGE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*(?:\.\.|~|,|到|至)\s*(\d{4}-\d{2}-\d{2})$")


def is_chat_list_date_in_range(
    raw: str,
    date_range: str,
    *,
    observed_at: datetime | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Return ``(in_range, parsed_date_info)`` for ``today``/``yesterday``/``recent_3d``/``recent_7d``/``all``
    or custom ``YYYY-MM-DD..YYYY-MM-DD`` ranges.

    Populates ``parsed_date_info["before_range_start"]`` and ``parsed_date_info["after_range_end"]``
    so callers only trigger date-boundary early stopping when rows are strictly older than range start.
    """
    parsed = parse_chat_list_date(raw, observed_at=observed_at)
    parsed["before_range_start"] = False
    parsed["after_range_end"] = False
    norm_range = str(date_range or "today").strip().lower()
    if norm_range == "all" and not start_date and not end_date:
        return True, parsed
    if not parsed.get("recognized") or parsed.get("days_ago") is None:
        return False, parsed

    days_ago = int(parsed["days_ago"])
    row_iso = str(parsed.get("date") or "")

    eff_start = str(start_date or "").strip()
    eff_end = str(end_date or "").strip()
    if not eff_start and not eff_end:
        m_custom = _CUSTOM_DATE_RANGE_RE.fullmatch(norm_range)
        if m_custom:
            eff_start, eff_end = m_custom.group(1), m_custom.group(2)

    if eff_start or eff_end:
        if not row_iso:
            return False, parsed
        if eff_start and row_iso < eff_start:
            parsed["before_range_start"] = True
            return False, parsed
        if eff_end and row_iso > eff_end:
            parsed["after_range_end"] = True
            return False, parsed
        return True, parsed

    if norm_range == "today":
        parsed["before_range_start"] = days_ago > 0
        parsed["after_range_end"] = days_ago < 0
        return days_ago == 0, parsed
    if norm_range == "yesterday":
        parsed["before_range_start"] = days_ago > 1
        parsed["after_range_end"] = days_ago < 1
        return days_ago == 1, parsed
    if norm_range == "recent_3d":
        parsed["before_range_start"] = days_ago > 2
        parsed["after_range_end"] = days_ago < 0
        return 0 <= days_ago <= 2, parsed
    if norm_range == "recent_7d":
        parsed["before_range_start"] = days_ago > 6
        parsed["after_range_end"] = days_ago < 0
        return 0 <= days_ago <= 6, parsed

    parsed["before_range_start"] = days_ago > 0
    parsed["after_range_end"] = days_ago < 0
    return days_ago == 0, parsed


def _normalize_chat_editor_text(raw: str) -> str:
    return _CHAT_EDITOR_OBJ_CHARS_RE.sub("", str(raw or "")).strip()


def _read_chat_editor_raw(editor: Any, *, walker: Any = None) -> str:
    val = _element_value(editor)
    if val:
        return val
    try:
        tp = editor.GetCurrentPattern(10014)  # TextPattern
        if tp is not None and hasattr(tp, "DocumentRange"):
            return str(tp.DocumentRange.GetText(-1) or "")
    except Exception:
        pass
    if _element_control_type(editor) == CT_GROUP:
        parts: list[str] = []
        children = list(iter_raw_children(editor, walker))
        has_br = any(_element_control_type(c) == CT_CUSTOM for c in children)
        for child in children:
            ct = _element_control_type(child)
            if ct == CT_TEXT:
                parts.append(_element_name(child))
            elif ct == CT_CUSTOM:
                parts.append("\n")
            elif ct == CT_GROUP:
                line_txt = "".join(
                    "\n" if _element_control_type(gc) == CT_CUSTOM else _element_name(gc)
                    for gc in iter_raw_children(child, walker)
                    if _element_control_type(gc) in (CT_TEXT, CT_CUSTOM)
                )
                if parts and not parts[-1].endswith("\n"):
                    parts.append("\n")
                parts.append(line_txt)
        return "".join(parts) if has_br else "\n".join(parts)
    nm = _element_name(editor).strip()
    if nm and not nm.startswith(("请输入", "按Enter", "回复", "输入消息")):
        return nm
    return ""


def _chat_submit_ready(element: Any) -> bool:
    return (_is_live_element(element) and not _element_is_offscreen(element)
            and bool(_element_prop(element, "CurrentIsEnabled", True))
            and not {"disabled", "is-disabled", "btn-disabled"}.intersection(_element_class_name(element).split()))


def _invoke_chat_submit(element: Any) -> dict[str, Any]:
    """Invoke BOSS chat Send button — prefers zero-focus LegacyIAccessiblePattern (10018) before InvokePattern (10000)."""
    if element is None:
        raise BossElectronError("chat_submit_element_none")
    assert_safe_action_target(element)
    return dispatch_uia3_action(element, retry_after_dispatch=False)


_PLACEHOLDER_CHAT_CANDIDATE_NAMES: frozenset[str] = frozenset({"当前候选人", "候选人", "未知候选人"})
_PLACEHOLDER_CHAT_JOB_TITLES: frozenset[str] = frozenset({"当前岗位", "未知岗位", "未映射岗位"})


def _make_chat_conversation_id(candidate_name: str, job_title: str) -> str:
    seed = f"{candidate_name.strip()}::{job_title.strip()}"
    return "conv-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:20]


def _detect_state_chat_abort_reason(state_info: dict[str, Any] | None) -> str | None:
    if not isinstance(state_info, dict):
        return None
    if state_info.get("security_hits"):
        return "anomaly:human_verification_required"
    st_name = str(state_info.get("state") or "").strip()
    if st_name == "security_verification":
        return "anomaly:human_verification_required"
    for doc in state_info.get("documents") or []:
        url = str(doc.get("url") or "") if isinstance(doc, dict) else str(getattr(doc, "url", "") or "")
        low = url.lower()
        if "/safe/verify" in low or "captcha" in low or "security-check" in low:
            return "anomaly:human_verification_required"
    if st_name in ("login_required", "qr_login"):
        return "anomaly:login_expired"
    if st_name and st_name != "workbench_ready":
        return f"boss_not_ready:{st_name}"
    return None


def classify_boss_error_window(window: dict[str, Any] | None) -> dict[str, Any] | None:
    """Classify a BOSS-owned popup and return only fixed diagnostic labels."""
    if not isinstance(window, dict) or window.get("is_visible") is False:
        return None
    title = " ".join(str(window.get("title") or "").split())
    for candidate in (title, *(window.get("texts") or ())):
        if BOSS_APP_ERROR_TEXT_RE.search(" ".join(str(candidate).split())):
            return {"title": "Error", "text_summary": "BOSS Electron JavaScript error",
                    "matched_signal": "javascript_error"}
    if window.get("class_name") == BOSS_ERROR_DIALOG_CLASS and BOSS_APP_ERROR_TITLE_RE.fullmatch(title):
        return {"title": "Error", "text_summary": "BOSS native error dialog", "matched_signal": "native_error_dialog"}
    return None


def _has_valid_chat_identity(dialog: dict[str, Any] | None) -> tuple[bool, str]:
    if not isinstance(dialog, dict):
        return False, "dialog_unavailable"
    if dialog.get("native_identity_conflict"):
        return False, "conversation_id_mismatch"
    if (not dialog.get("selected_row_id") and not dialog.get("pane_native_conversation_id")
            and (dialog.get("chat_diagnostics") or {}).get("same_header_identity_count", 0) > 1):
        return False, "conversation_identity_ambiguous"
    cname = " ".join(str(dialog.get("candidate_name") or "").split()).strip()
    if (not cname or cname in _PLACEHOLDER_CHAT_CANDIDATE_NAMES
            or (re.fullmatch(r"[*＊•·\s]+", cname) and not _chat_native_expectations(dialog)["expected_native_conv_id"])):
        return False, "missing_candidate_identity"
    jtitle = " ".join(str(dialog.get("job_title") or "").split()).strip()
    if not jtitle or jtitle in _PLACEHOLDER_CHAT_JOB_TITLES or jtitle.endswith(("...", "…")):
        return False, "missing_job_identity"
    cid = str(dialog.get("conversation_id") or "").strip()
    if not cid:
        return False, "missing_conversation_id"
    return True, "ok"


def _chat_job_titles_compatible(expected_job: str, actual_job: str) -> bool:
    exp = " ".join(str(expected_job or "").split()).strip()
    act = " ".join(str(actual_job or "").split()).strip()
    if not exp or not act:
        return False
    if exp == act:
        return True
    if exp.endswith(("...", "…")):
        prefix = exp.rstrip(".…").strip()
        return len(prefix) >= 2 and act.startswith(prefix)
    if act.endswith(("...", "…")):
        prefix = act.rstrip(".…").strip()
        return len(prefix) >= 2 and exp.startswith(prefix)
    return False


def _chat_native_expectations(dialog: dict[str, Any]) -> dict[str, str]:
    return {
        "expected_native_conv_id": str(
            dialog.get("native_conversation_id") or dialog.get("pane_native_conversation_id") or ""
        ),
        "expected_native_candidate_id": str(dialog.get("native_candidate_id") or ""),
        "expected_native_geek_id": str(dialog.get("native_geek_id") or ""),
        "expected_native_account_id": str(dialog.get("native_account_id") or ""),
    }


def latest_turn_recalled(dialog: dict[str, Any]) -> bool:
    # Ordinary messages exclude notices. Inspect the ordered full pane so a
    # withdrawal cannot make a previous candidate question look unanswered.
    for msg in reversed(dialog.get("all_messages") or dialog.get("archive_messages") or dialog.get("messages") or []):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") in ("candidate", "recruiter"):
            return False
        if msg.get("role") == "system" and "撤回了一条消息" in str(msg.get("text") or msg.get("card_text") or ""):
            return True
    return False


def _chat_message_identity(dialog: dict[str, Any]) -> tuple[tuple[str, str, str], ...]:
    return tuple(
        (str(message.get("id") or ""), str(message.get("role") or ""), str(message.get("text") or ""))
        for message in dialog.get("messages") or ()
    )


def _chat_native_conflict(expected: dict[str, Any], observed: dict[str, Any]) -> bool:
    observed_ids = _chat_native_expectations(observed)
    return bool(observed.get("native_identity_conflict")) or any(
        value and observed_ids[key] and value != observed_ids[key]
        for key, value in _chat_native_expectations(expected).items()
    )


def _chat_dialog_matches_expected(
    dialog: dict[str, Any] | None,
    *,
    expected_name: str = "",
    expected_job: str = "",
    expected_conv_id: str = "",
    expected_native_conv_id: str = "",
    expected_native_candidate_id: str = "",
    expected_native_geek_id: str = "",
    expected_native_account_id: str = "",
    require_native_ids: bool = False,
) -> tuple[bool, str]:
    valid_id, id_reason = _has_valid_chat_identity(dialog)
    if not valid_id:
        return False, id_reason
    assert isinstance(dialog, dict)
    if expected_native_account_id and dialog.get("native_account_id") != expected_native_account_id:
        return False, "conversation_account_mismatch"
    cur_name = " ".join(str(dialog.get("candidate_name") or "").split()).strip()
    cur_job = " ".join(str(dialog.get("job_title") or "").split()).strip()
    cur_cid = str(dialog.get("conversation_id") or "").strip()
    exp_name = " ".join(str(expected_name or "").split()).strip()
    exp_job = " ".join(str(expected_job or "").split()).strip()
    exp_cid = str(expected_conv_id or "").strip()
    exp_native = str(expected_native_conv_id or "").strip()
    if not exp_native and exp_cid.startswith("boss-conv-"):
        exp_native = exp_cid
    dialog_native = _chat_native_expectations(dialog)["expected_native_conv_id"].strip()
    selected_row_id = str(dialog.get("selected_row_id") or "").strip()
    if not dialog_native and selected_row_id.startswith("boss-conv-"):
        dialog_native = selected_row_id

    if exp_name and cur_name != exp_name:
        return False, "conversation_candidate_mismatch"
    if exp_job and not _chat_job_titles_compatible(exp_job, cur_job):
        return False, "conversation_job_mismatch"
    for key, expected_id in (
        ("native_candidate_id", expected_native_candidate_id),
        ("native_geek_id", expected_native_geek_id),
    ):
        observed_id = str(dialog.get(key) or "").strip()
        if expected_id and (observed_id or require_native_ids) and observed_id != expected_id:
            return False, "conversation_id_mismatch"
    if exp_native:
        observed_native = dialog_native or (cur_cid if cur_cid.startswith("boss-conv-") else "")
        if (observed_native or require_native_ids) and observed_native != exp_native:
            return False, "conversation_id_mismatch"
        return True, "ok"
    if exp_cid and cur_cid and exp_cid != cur_cid:
        # A composite row id carries preview/date/position while the right
        # pane derives its id from (name, job). Both are derived from the same
        # verified name+job pair, so accept them as the same conversation.
        if exp_cid.startswith("conv-") and cur_cid.startswith("conv-"):
            return True, "ok"
        # Allow conversation_id difference ONLY when sidebar job title had ellipsis truncation of the full header title
        if (
            exp_name
            and exp_job
            and exp_job != cur_job
            and _chat_job_titles_compatible(exp_job, cur_job)
            and exp_cid == _make_chat_conversation_id(exp_name, exp_job)
            and cur_cid == _make_chat_conversation_id(cur_name, cur_job)
        ):
            return True, "ok"
        return False, "conversation_id_mismatch"
    return True, "ok"


def _looks_like_chat_message_snippet(text: str) -> bool:
    s = " ".join(str(text or "").split()).strip()
    if not s:
        return False
    if s in _CHAT_DELIVERY_META:
        return True
    if s.startswith((
        "[送达]", "【送达】", "［送达］", "[已送达]", "【已送达】", "［已送达］",
        "[已读]", "【已读】", "［已读］", "[未读]", "[新招呼]",
        "您好", "你好", "请问", "在吗", "嗨", "刚刚看了", "还招人吗",
    )):
        return True
    if s.endswith(("?", "？", "。", "！", "!", "~", "～")):
        return True
    return False


_CHAT_TITLE_KEYWORDS = (
    "岗位", "职位", "工程师", "经理", "主管", "专员", "助理", "总监", "主任", "组长", "班长",
    "会计", "出纳", "人事", "行政", "运营", "设计", "开发", "测试", "销售", "客服", "司机",
    "保安", "厨师", "店长", "导购", "文员", "秘书", "质检", "检验", "操作", "技工", "普工",
    "包装", "装配", "维修", "维护", "采购", "仓管", "客服", "顾问", "代表", "策划", "编辑",
)
_CHAT_TITLE_SUFFIX_RE = re.compile(r"(?:员|师|长|工|管|主任|经理|主管|总监|助理|专员|顾问|代表|文员|秘书)$")
_CHAT_MASKED_NAME_PREFIX_RE = re.compile(r"^([\u4e00-\u9fa5A-Za-z]{1,3}(?:\*{1,4}|＊{1,4}))(.+)$")
_CHAT_CONVERSATION_ID_TOKEN_RE = re.compile(
    r"(?:conversation[_-]?id|conversationid|chat[_-]?id|chatid|session[_-]?id|sessionid)"
    r"\s*[=:_/?#-]\s*([A-Za-z0-9_-]{4,})",
    re.I,
)
_CHAT_CANDIDATE_ID_TOKEN_RE = re.compile(
    r"(?:friend[_-]?id|friendid|boss[_-]?id|bossid|geek[_-]?id|geekid|uid)"
    r"\s*[=:_/?#-]\s*([A-Za-z0-9_-]{4,})",
    re.I,
)
_CHAT_MESSAGE_ID_RE = re.compile(r"(?:^|[?&#;])(?:messageId|msgId)=([A-Za-z0-9_-]{4,128})(?=$|[&#;])", re.I)
_CHAT_MESSAGE_SEQ_RE = re.compile(r"(?:^|[?&#;])(?:messageSeq|msgSeq)=([0-9]{1,18})(?=$|[&#;])", re.I)
# Kept as a compatibility alias for callers that only care about conversation ids.
_CHAT_NATIVE_ID_TOKEN_RE = _CHAT_CONVERSATION_ID_TOKEN_RE
_CHAT_NATIVE_OPAQUE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,}$")


def _clean_chat_source_text(raw: Any, max_length: int) -> str:
    text = str(raw or "").replace("\x00", " ")
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    text = " ".join(text.split()).strip()
    return text[:max_length].strip()


def _chat_source_name_metadata(candidate_name: Any) -> tuple[str | None, bool | None]:
    name = _clean_chat_source_text(candidate_name, 128)
    if not name or name in _PLACEHOLDER_CHAT_CANDIDATE_NAMES:
        return None, None
    masked = ("*" in name or "＊" in name or bool(_CHAT_MASKED_NAME_PREFIX_RE.fullmatch(name)))
    return name, masked


def _chat_source_job_metadata(job_title: Any) -> tuple[str | None, bool | None]:
    title = _clean_chat_source_text(job_title, 160)
    if not title or title in _PLACEHOLDER_CHAT_JOB_TITLES:
        return None, None
    return title, title.endswith(("...", "…"))


def _normalize_known_chat_job_titles(known_job_titles: Any) -> tuple[str, ...]:
    if known_job_titles is None:
        return ()
    if isinstance(known_job_titles, str):
        known_job_titles = [known_job_titles]
    titles: set[str] = set()
    with contextlib.suppress(Exception):
        for title in known_job_titles:
            clean = " ".join(str(title or "").split()).strip()
            if clean:
                titles.add(clean)
    return tuple(sorted(titles, key=len, reverse=True))


def _chat_title_matches_known(text: str, known_titles: tuple[str, ...]) -> bool:
    clean = " ".join(str(text or "").split()).strip()
    if not clean:
        return False
    return any(clean == known for known in known_titles)


def _looks_like_chat_job_title(text: str) -> bool:
    """Conservative title-like check used only to classify a row's second line."""
    clean = " ".join(str(text or "").split()).strip()
    if not clean or len(clean) > 28:
        return False
    if clean in _CHAT_FILTER_TABS or clean in _CHAT_DELIVERY_META or clean in _CHAT_HEADER_CHROME:
        return False
    if _CHAT_CONTACT_DATE_RE.fullmatch(clean) or _CHAT_UNREAD_NUM_RE.fullmatch(clean):
        return False
    if clean.startswith(("[", "【", "（", "(")):
        return False
    if _looks_like_chat_message_snippet(clean):
        return False
    if any(keyword in clean for keyword in _CHAT_TITLE_KEYWORDS):
        return True
    return bool(_CHAT_TITLE_SUFFIX_RE.search(clean))


def _split_combined_chat_header(text: str, known_titles: tuple[str, ...] = ()) -> tuple[str, str] | None:
    """Split a coalesced ``name + job title`` UIA header (with or without a space)."""
    clean = " ".join(str(text or "").split()).strip()
    if not clean:
        return None
    name, separator, rest = clean.partition(" ")
    if separator and name.strip() and rest.strip():
        return name.strip(), rest.strip()
    for title in known_titles:
        if title and len(clean) > len(title) and clean.endswith(title):
            candidate = clean[: -len(title)].strip()
            if candidate and not _looks_like_chat_message_snippet(candidate):
                return candidate, title
    masked = _CHAT_MASKED_NAME_PREFIX_RE.fullmatch(clean)
    if masked:
        candidate_name, candidate_title = masked.group(1).strip(), masked.group(2).strip()
        if candidate_title and _looks_like_chat_job_title(candidate_title):
            return candidate_name, candidate_title
    return None


def _chat_native_id_sources(row: Any, descendants: Iterable[Any]) -> list[tuple[str, str]]:
    candidates: list[tuple[str, str]] = []
    own_aid = _element_automation_id(row).strip()
    if own_aid:
        candidates.append((own_aid, "row_automation_id"))
    own_value = _element_value(row).strip()
    if own_value:
        candidates.append((own_value, "row_url"))
    for sub in descendants:
        aid = _element_automation_id(sub).strip()
        if aid:
            candidates.append((aid, "descendant_automation_id"))
        if _element_control_type(sub) == CT_HYPERLINK:
            href = _element_value(sub).strip()
            if href:
                candidates.append((href, "descendant_href"))
    return candidates


def _extract_chat_native_row_identity(row: Any, sources: list[tuple[str, str]]) -> tuple[str, str]:
    """Read a stable native conversation id if BOSS exposes one (id / href / data attr).

    Candidate-level ids (geekId/friendId/bossId/uid) are deliberately excluded:
    only conversation/chat/session tokens may define a conversation identity.
    """
    own_aid = _element_automation_id(row).strip()
    for raw, source in sources:
        match = _CHAT_CONVERSATION_ID_TOKEN_RE.search(raw)
        if match:
            token = match.group(1).strip("_-")
            if len(token) >= 4:
                return token, source
    # Some BOSS builds put the opaque conversation id directly in the row's
    # AutomationId without a key prefix. Only accept long, digit-bearing values
    # so generic labels such as "geek-item" are never treated as identities.
    if own_aid and _CHAT_NATIVE_OPAQUE_ID_RE.fullmatch(own_aid) and any(ch.isdigit() for ch in own_aid):
        return own_aid, "row_automation_id"
    return "", ""


def _extract_chat_native_candidate_identity(sources: list[tuple[str, str]]) -> tuple[str, str]:
    """Read a verified candidate-level native token kept separate from conversation ids."""
    for raw, source in sources:
        match = _CHAT_CANDIDATE_ID_TOKEN_RE.search(raw)
        if match:
            token = match.group(1).strip("_-")
            if len(token) >= 4:
                return token, source
    return "", ""


def _extract_geek_ids(values: Any) -> set[str]:
    # Only the same explicit namespace is comparable across resume and chat.
    # Bare UIA runtime IDs and friend/boss/uid tokens can collide with geek IDs.
    return {
        match.group(1)
        for value in values
        for match in re.finditer(
            r"(?<![\w])geek[_-]?id\s*[=:]\s*([A-Za-z0-9_-]{4,})(?![\w%-])",
            value or "", re.I,
        )
    }


def _unique_geek_id(values: Any) -> str:
    ids = _extract_geek_ids(values)
    return next(iter(ids)) if len(ids) == 1 else ""


def _chat_native_conversation_id(token: str) -> str:
    return "boss-conv-" + hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()[:20]


def parse_chat_contact_row_texts(
    values: list[str],
    known_job_titles: Any = (),
) -> dict[str, Any] | None:
    """Parse ordered UIA texts inside one BOSS chat conversation list row.

    BOSS exposes the header line (masked name + timestamp), the applied job
    title line and the message preview. Depending on the Electron AXTree the
    job title can be a separate header text, a coalesced header text, or the
    first lower line. ``known_job_titles`` (cloud/published titles) removes the
    guesswork between "job title" and "message preview".
    """
    tokens = [" ".join(str(v or "").split()).strip() for v in (values or []) if str(v or "").strip()]
    if not tokens:
        return None
    if len(tokens) == 1 and tokens[0] in _CHAT_FILTER_TABS:
        return None
    if tokens[0] in _CHAT_FILTER_TABS and len(tokens) <= 2:
        return None

    known_titles = _normalize_known_chat_job_titles(known_job_titles)
    unread_count = 0
    idx = 0
    m_unread = _CHAT_UNREAD_NUM_RE.fullmatch(tokens[0])
    if m_unread:
        unread_count = int(m_unread.group(1))
        idx = 1

    rem = tokens[idx:]
    if len(rem) < 2:
        return None

    date_str = ""
    candidate_name = ""
    job_title = ""
    preview = ""
    preview_tokens: list[str] = []
    job_in_header = False
    title_source = "none"
    layout = "no_timestamp"

    if _CHAT_CONTACT_DATE_RE.fullmatch(rem[0]):
        layout = "timestamp_first"
        # Standard BOSS row order: [unread], date, candidate_name, job_title, [preview...]
        date_str = rem[0]
        if len(rem) < 2:
            return None
        candidate_name = rem[1]
        job_title = rem[2] if len(rem) >= 3 else ""
        preview_tokens = rem[3:] if len(rem) >= 4 else []
        preview = " ".join(preview_tokens)
    elif len(rem) >= 2 and _CHAT_CONTACT_DATE_RE.fullmatch(rem[1]):
        layout = "timestamp_after_name"
        # Alternate row order: [unread], candidate_name, date, job_title, [preview...]
        candidate_name = rem[0]
        date_str = rem[1]
        job_title = rem[2] if len(rem) >= 3 else ""
        preview_tokens = rem[3:] if len(rem) >= 4 else []
        preview = " ".join(preview_tokens)
    elif len(rem) >= 3 and _CHAT_CONTACT_DATE_RE.fullmatch(rem[2]):
        layout = "timestamp_after_title"
        # Current layout: candidate and job share the first line with the timestamp.
        candidate_name, job_title, date_str = rem[:3]
        preview_tokens = rem[3:]
        preview = " ".join(preview_tokens)
        job_in_header = True
        title_source = "row_header"
    else:
        candidate_name = rem[0]
        job_title = rem[1] if len(rem) >= 2 else ""
        preview_tokens = rem[2:] if len(rem) >= 3 else []
        preview = " ".join(preview_tokens)
        if job_title:
            title_source = "row_header"

    # Three visible fields mean the header is one text node and the last line is
    # either the applied job title or the message preview. BOSS desktop chat
    # rows put the applied title on the second line, above the preview, so a
    # title-like second line must be recovered instead of being discarded.
    if len(rem) == 3 and layout in ("timestamp_first", "timestamp_after_name"):
        trailing = job_title
        split = _split_combined_chat_header(candidate_name, known_titles)
        if split is not None:
            candidate_name, job_title = split
            preview_tokens = [trailing] if trailing else []
            preview = trailing
            layout = "combined_header"
            title_source = "combined_header"
        elif _chat_title_matches_known(trailing, known_titles):
            job_title = trailing
            preview_tokens = []
            preview = ""
            layout = "positioned_second_line"
            title_source = "known_job_title"
        elif _looks_like_chat_job_title(trailing):
            job_title = trailing
            preview_tokens = []
            preview = ""
            layout = "positioned_second_line"
            title_source = "positioned_second_line"
        else:
            job_title = ""
            preview_tokens = [trailing] if trailing else []
            preview = trailing
            title_source = "none"

    if not candidate_name or candidate_name in _CHAT_FILTER_TABS or _looks_like_chat_message_snippet(candidate_name):
        return None
    title_looks_like_preview = bool(job_title and not job_in_header and _looks_like_chat_message_snippet(job_title))
    if title_looks_like_preview:
        preview_tokens = [job_title, *preview_tokens]
        preview = " ".join(part for part in (job_title, preview) if part)
        job_title = ""
        title_source = "none"
    leading_delivery_tag = ""
    if preview_tokens and preview_tokens[0] in (_CHAT_STANDALONE_SENT_LABELS | _CHAT_STANDALONE_READ_LABELS):
        leading_delivery_tag = preview_tokens[0]
    outbound_preview = bool(
        leading_delivery_tag
        or preview.startswith((
            "[送达]", "[已读]", "[未读]", "【送达】", "【已读】", "［送达］", "［已读］",
            "[已送达]", "【已送达】", "［已送达］",
        ))
    )
    is_unread = bool(unread_count > 0 or ("[新招呼]" in preview and not outbound_preview))
    followup_state, delivery_prefix = classify_chat_row_followup_state(
        preview,
        unread_count=unread_count,
        is_unread=is_unread,
        delivery_tag=leading_delivery_tag,
    )
    return {
        "unread_count": unread_count,
        "is_unread": is_unread,
        "date": date_str,
        "candidate_name": candidate_name,
        "job_title": job_title,
        "preview": preview,
        "followup_state": followup_state,
        "delivery_prefix": delivery_prefix,
        "chat_diagnostics": {
            "layout": layout,
            "token_count": len(tokens),
            "title_looks_like_preview": title_looks_like_preview or (not job_title and _looks_like_chat_message_snippet(preview)),
            "title_source": title_source,
        },
    }


def _is_element_selected(node: Any, walker: Any = None) -> bool:
    cls = _element_class_name(node).lower()
    if any(k in cls.split() for k in ("selected", "current", "active", "is-active")):
        return True
    try:
        tree = _uia_read_tree.get()
        if tree is not None and id(node) in tree.children:
            selected = node.GetCachedPropertyValue(30079)  # SelectionItem.IsSelected
        else:
            sp = node.GetCurrentPattern(10010)
            selected = getattr(sp, "CurrentIsSelected", False)
        if selected in (True, -1):
            return True
    except Exception:
        pass
    for child in iter_raw_children(node, walker)[:3]:
        c_cls = _element_class_name(child).lower()
        if any(k in c_cls.split() for k in ("selected", "current", "active")):
            return True
    return False


def _chat_rows_same_visual_row(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """True when two extracted entries are the same rendered row (RawView duplicates)."""
    lb = left.get("bounds") or {}
    rb = right.get("bounds") or {}
    lh, rh = int(lb.get("height") or 0), int(rb.get("height") or 0)
    if not lh or not rh:
        return False
    if abs(int(lb.get("x") or 0) - int(rb.get("x") or 0)) > 40:
        return False
    return abs(int(lb.get("y") or 0) - int(rb.get("y") or 0)) < max(6, min(lh, rh) // 2)


def _collect_chat_header_row_labels(
    positioned: list[tuple[dict[str, int], str]],
    other_labels: list[tuple[dict[str, int], str]],
    clock: dict[str, int],
    stamp: str,
) -> list[tuple[dict[str, int], str]]:
    """Collect the labels that share one conversation row's header line.

    Current BOSS Electron builds render the masked candidate name and the
    applied job title as **leaf Groups** (``ControlType=50026`` with no child),
    while the timestamp and the unread badge number stay ``Text`` nodes. The
    unread badge / avatar containers are Groups that own children, so they are
    already absent from ``other_labels``. Labels are ordered by x; the left-most
    non-badge label is the candidate and every following label is a title
    candidate.
    """
    labels: list[tuple[dict[str, int], str]] = []
    clock_center = clock["y"] + clock["height"] / 2
    tolerance = max(10.0, clock["height"] / 2)
    for bounds, raw in [*positioned, *other_labels]:
        clean = " ".join(str(raw or "").split()).strip()
        if not clean or clean == stamp:
            continue
        if bounds["width"] <= 0 or bounds["height"] <= 0:
            continue
        if bounds["x"] >= clock["x"]:
            continue
        if abs((bounds["y"] + bounds["height"] / 2) - clock_center) > tolerance:
            continue
        if _CHAT_UNREAD_NUM_RE.fullmatch(clean) or _CHAT_CONTACT_DATE_RE.fullmatch(clean):
            continue
        if clean in _CHAT_FILTER_TABS or clean in _CHAT_DELIVERY_META or clean in _CHAT_HEADER_CHROME:
            continue
        if _looks_like_chat_message_snippet(clean):
            continue
        labels.append((bounds, clean))
    labels.sort(key=lambda pair: (pair[0]["x"], pair[0]["y"]))
    deduped: list[tuple[dict[str, int], str]] = []
    for bounds, label in labels:
        if any(
            prev_label == label and abs(prev_bounds["x"] - bounds["x"]) <= 4
            for prev_bounds, prev_label in deduped
        ):
            continue
        deduped.append((bounds, label))
    return deduped


def _finalize_chat_conversation_identities(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge duplicate scans and disambiguate same-screen rows that share a composite key.

    Native conversation ids are authoritative. When BOSS exposes no native id,
    the composite key (masked name + job title + date + preview) is unique in
    most cases; two visually distinct rows that still collide (e.g. two masked
    ``陈**`` rows applying to the same job with identical previews) get a
    stable row-position slot instead of being marked ambiguous and handed off.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for item in items:
        key = str(item.get("conversation_id") or "")
        if not key:
            continue
        bucket = grouped.setdefault(key, [])
        if not bucket:
            order.append(key)
        duplicate = next((existing for existing in bucket if _chat_rows_same_visual_row(existing, item)), None)
        if duplicate is not None:
            duplicate["is_selected"] = bool(duplicate.get("is_selected")) or bool(item.get("is_selected"))
            duplicate["is_unread"] = bool(duplicate.get("is_unread")) or bool(item.get("is_unread"))
            duplicate["unread_count"] = max(int(duplicate.get("unread_count") or 0), int(item.get("unread_count") or 0))
            continue
        bucket.append(item)

    resolved: list[dict[str, Any]] = []
    for key in order:
        bucket = grouped[key]
        if len(bucket) == 1:
            resolved.append(bucket[0])
            continue
        if bucket[0].get("identity_source") == "native_row_id":
            head = bucket[0]
            for duplicate in bucket[1:]:
                head["is_selected"] = bool(head.get("is_selected")) or bool(duplicate.get("is_selected"))
                head["is_unread"] = bool(head.get("is_unread")) or bool(duplicate.get("is_unread"))
                head["unread_count"] = max(int(head.get("unread_count") or 0), int(duplicate.get("unread_count") or 0))
            resolved.append(head)
            continue
        bucket.sort(key=lambda it: (
            int((it.get("bounds") or {}).get("y") or 0),
            int((it.get("bounds") or {}).get("x") or 0),
        ))
        for rank, item in enumerate(bucket):
            item["identity_slot"] = rank + 1
            item["identity_collision_count"] = len(bucket)
            item["identity_source"] = "composite_position"
            item["identity_conflict_source"] = "shared_composite_key"
            item["conversation_id"] = f"{key}-r{rank + 1:02d}"
            diagnostics = item.setdefault("chat_diagnostics", {})
            diagnostics["identity_slot"] = rank + 1
            diagnostics["identity_collision_count"] = len(bucket)
            diagnostics["identity_conflict_source"] = "shared_composite_key"
            resolved.append(item)
    resolved.sort(key=lambda it: (
        int((it.get("bounds") or {}).get("y") or 0),
        int((it.get("bounds") or {}).get("x") or 0),
    ))
    return resolved


def extract_chat_conversations(
    chat_doc_element: Any,
    *,
    walker: Any = None,
    max_items: int = 40,
    known_job_titles: Any = (),
) -> list[dict[str, Any]]:
    """Extract conversation rows from the left-hand conversation list of BOSS Chat page."""
    if not _is_live_element(chat_doc_element):
        return []
    known_titles = _normalize_known_chat_job_titles(known_job_titles)
    doc_b = _element_bounds(chat_doc_element)
    doc_x = doc_b["x"]
    doc_w = max(1, doc_b["width"])
    has_doc_bounds = doc_b["width"] > 0 and doc_b["height"] > 0

    candidate_rows: list[Any] = []
    # A selected list item in the right pane or a collection nested in a row
    # belongs to that collection, even when it uses the usual chat row class.
    pending = deque((node, False) for node in iter_raw_children(chat_doc_element, walker))
    for _ in range(1200):
        if not pending:
            break
        desc, inside_row = pending.popleft()
        if _element_is_offscreen(desc):
            continue
        ct = _element_control_type(desc)
        classes = set(_element_class_name(desc).split())
        if classes & (_CHAT_TITLE_NAME_CLASSES | {"chat-header"}):
            continue
        if inside_row and _unrelated_chat_identity_subtree(desc, ct, classes):
            continue
        b = _element_bounds(desc)
        if has_doc_bounds and b["width"] > 0 and b["x"] > doc_x + doc_w * 0.42:
            continue
        if "geek-item-wrap" in classes or (
            ct == CT_LIST_ITEM and (not has_doc_bounds or (b["width"] >= 100 and b["height"] >= 36))
        ):
            candidate_rows.append(desc)
            inside_row = True
        pending.extend((child, inside_row) for child in iter_raw_children(desc, walker))

    extracted: list[dict[str, Any]] = []
    for row in candidate_rows:
        if len(extracted) >= max_items * 2:
            break
        texts: list[str] = []
        positioned: list[tuple[dict[str, int], str]] = []
        semantic_titles: set[str] = set()
        other_labels: list[tuple[dict[str, int], str]] = []
        has_unread_class = False
        row_delivery_tag = ""
        has_pinned_badge = False
        text_source = "descendant_text"
        lower_texts: list[str] = []
        row_nodes = list(_chat_scoped_descendants(row, walker, 40))
        for sub, ct, classes, _, _, _ in row_nodes:
            s_cls = " ".join(classes).lower()
            s_cls_set = set(s_cls.split())
            if any(k in s_cls for k in ("badge-count", "red-point", "unread-dot", "badge-dot")):
                has_unread_class = True
            if set(s_cls.split()) & {"position-name", "source-job", "job-title", "job-name"}:
                title = " ".join(_element_name(sub).split())
                if title:
                    semantic_titles.add(title)
            if ct == CT_TEXT:
                t = " ".join(_element_name(sub).split()).strip()
                if t:
                    if t == "置顶" or t == "已置顶":
                        has_pinned_badge = True
                    if not row_delivery_tag and (s_cls_set & _CHAT_DELIVERY_STATUS_CLASSES) and t in (
                        _CHAT_STANDALONE_SENT_LABELS | _CHAT_STANDALONE_READ_LABELS
                    ):
                        row_delivery_tag = t
                    texts.append(t)
                    positioned.append((_element_bounds(sub), t))
            elif ct in (CT_GROUP, CT_HYPERLINK):
                # Chromium may expose the job chip as a named leaf rather than
                # a Text descendant. Only use it if its position proves that
                # it follows the candidate on this row's visual header.
                label = " ".join(_element_name(sub).split())
                if label in ("置顶", "已置顶"):
                    has_pinned_badge = True
                if not row_delivery_tag and (s_cls_set & _CHAT_DELIVERY_STATUS_CLASSES) and label in (
                    _CHAT_STANDALONE_SENT_LABELS | _CHAT_STANDALONE_READ_LABELS
                ):
                    row_delivery_tag = label
                if label and not iter_raw_children(sub, walker):
                    other_labels.append((_element_bounds(sub), label))
        if not texts:
            text_source = "row_name"
            own = " ".join(_element_name(row).split()).strip()
            if own:
                texts = [own]
        # Prefer the visual header when RawView visits the preview before the name/job.
        clocks = [(b, t) for b, t in positioned if b["height"] and _CHAT_CONTACT_DATE_RE.fullmatch(t)]
        structured_header: list[tuple[dict[str, int], str]] = []
        if len(clocks) == 1:
            clock, stamp = clocks[0]
            header = sorted(
                (b["x"], i) for i, (b, t) in enumerate(positioned)
                if b["height"] and b["x"] < clock["x"] and t != stamp
                and abs((b["y"] + b["height"] / 2) - (clock["y"] + clock["height"] / 2)) <= clock["height"] / 2
            )
            header_texts = [positioned[i][1] for _, i in header]
            lower = [
                (b, t) for b, t in positioned
                if b["height"] and b["y"] >= clock["y"] + clock["height"] and t != stamp
            ]
            lower.sort(key=lambda pair: (pair[0]["y"], pair[0]["x"]))
            structured_header = _collect_chat_header_row_labels(positioned, other_labels, clock, stamp)
            if len(structured_header) >= 2:
                # Current BOSS builds expose the masked candidate name and the
                # applied job title as leaf Groups on the timestamp line. Rebuild
                # an ordered text view the parser understands, then take the
                # title from the header labels explicitly below.
                unread_hint = next(
                    (t for _b, t in positioned if _CHAT_UNREAD_NUM_RE.fullmatch(t)),
                    "",
                )
                header_name = structured_header[0][1]
                lower_texts = [t for _b, t in lower]
                texts = [
                    *([unread_hint] if unread_hint else []),
                    stamp, header_name, *lower_texts,
                ]
                text_source = "positioned_header"
            elif len(header_texts) == 2 or (
                len(header_texts) == 3 and _CHAT_UNREAD_NUM_RE.fullmatch(header_texts[0])
            ):
                used = {i for _, i in header}
                texts = [*header_texts, stamp, *(t for i, (_, t) in enumerate(positioned) if i not in used and t != stamp)]
                text_source = "positioned_header"
                if len(header_texts) >= 2:
                    title_candidate = header_texts[-1]
                    if title_candidate and not _chat_title_matches_known(title_candidate, known_titles) \
                            and _looks_like_chat_job_title(title_candidate):
                        semantic_titles.add(title_candidate)
            elif len(header_texts) == 1:
                # Some clients coalesce the two header labels, and enumerate
                # the lower line first. Bounds establish which text is the header.
                lower_texts = [t for _b, t in lower]
                name_bounds = positioned[header[0][1]][0]
                chip_titles = {
                    label for b, label in other_labels
                    if b["height"] and b["width"] and name_bounds["width"]
                    and name_bounds["x"] + name_bounds["width"] <= b["x"] < clock["x"]
                    and abs(b["y"] + b["height"]/2 - clock["y"] - clock["height"]/2) <= clock["height"]/2
                }
                semantic_titles.update(chip_titles)
                if len(positioned) == 3 and len(lower) == 1:
                    texts = [stamp, header_texts[0], lower[0][1]]
                    text_source = "positioned_header"
        parsed = parse_chat_contact_row_texts(texts, known_job_titles=known_titles)
        if parsed is None:
            continue
        title_conflict = False
        parsed_title_source = str(parsed["chat_diagnostics"].get("title_source") or "none")
        if len(structured_header) >= 2:
            # Name = left-most non-badge header label; every following label is
            # a title candidate. Known published titles disambiguate first, then
            # a single positional candidate is authoritative. Two or more
            # candidates without a known-title match stay a real conflict so the
            # row is handed off instead of silently mapping the wrong job.
            header_name = structured_header[0][1]
            title_candidates: list[str] = []
            for _bounds, label in structured_header[1:]:
                if label == header_name or label in title_candidates:
                    continue
                title_candidates.append(label)
            known_candidates = [t for t in title_candidates if _chat_title_matches_known(t, known_titles)]
            if len(known_candidates) == 1:
                parsed["job_title"] = known_candidates[0]
                title_source = "known_job_title"
            elif len(known_candidates) > 1:
                parsed["job_title"] = ""
                title_source = "row_header_group_conflict"
                title_conflict = True
            elif len(title_candidates) == 1:
                parsed["job_title"] = title_candidates[0]
                title_source = "row_header_group"
            elif title_candidates:
                parsed["job_title"] = ""
                title_source = "row_header_group_conflict"
                title_conflict = True
            else:
                parsed["job_title"] = ""
                title_source = "none"
            parsed["candidate_name"] = header_name
            parsed["preview"] = " ".join(lower_texts).strip()
            parsed["chat_diagnostics"]["layout"] = "structured_header"
            parsed["chat_diagnostics"]["title_source"] = title_source
            parsed["chat_diagnostics"]["title_candidates"] = title_candidates
            text_source = "positioned_header"
        else:
            semantic_titles = {
                label for label in semantic_titles
                if label and label != parsed["candidate_name"]
                and not _CHAT_UNREAD_NUM_RE.fullmatch(label)
                and not _CHAT_CONTACT_DATE_RE.fullmatch(label)
            }
            if semantic_titles:
                # Explicit DOM/class labels win over the second-line heuristic. A
                # single label is authoritative; conflicting labels must not be
                # guessed, but they are a title problem, never an identity problem.
                if parsed["job_title"] and parsed_title_source in ("row_header", "combined_header", "known_job_title"):
                    semantic_titles.add(parsed["job_title"])
                semantic_titles.discard("")
                if len(semantic_titles) == 1:
                    parsed["job_title"] = next(iter(semantic_titles))
                    text_source = "row_job_label"
                    parsed["chat_diagnostics"]["title_source"] = "row_job_label"
                else:
                    parsed["job_title"] = ""
                    title_conflict = True
                    text_source = "row_job_label"
                    parsed["chat_diagnostics"]["title_source"] = "row_job_label_conflict"
            elif not parsed["job_title"] and lower_texts:
                # Geometry fallback: the second visible line is the applied job
                # title when it is known/title-like; otherwise keep it as preview.
                recovered = next(
                    (t for t in lower_texts if _chat_title_matches_known(t, known_titles)),
                    "",
                )
                if not recovered:
                    non_preview = [
                        t for t in lower_texts
                        if not _looks_like_chat_message_snippet(t)
                        and not _CHAT_CONTACT_DATE_RE.fullmatch(t)
                        and t not in _CHAT_DELIVERY_META
                    ]
                    if len(non_preview) == 1 and _looks_like_chat_job_title(non_preview[0]):
                        recovered = non_preview[0]
                if recovered:
                    parsed["job_title"] = recovered
                    remaining = [t for t in lower_texts if t != recovered]
                    parsed["preview"] = " ".join(remaining).strip() or parsed["preview"]
                    parsed["chat_diagnostics"]["title_source"] = "positioned_second_line"
        if has_unread_class and not parsed["is_unread"]:
            parsed["is_unread"] = True
            parsed["unread_count"] = max(1, int(parsed["unread_count"] or 0))
        if not row_delivery_tag and lower_texts:
            non_job_lower = [t for t in lower_texts if t != parsed.get("job_title")]
            if non_job_lower and non_job_lower[0] in (_CHAT_STANDALONE_SENT_LABELS | _CHAT_STANDALONE_READ_LABELS):
                row_delivery_tag = non_job_lower[0]
        if not row_delivery_tag and parsed.get("delivery_prefix"):
            row_delivery_tag = str(parsed.get("delivery_prefix") or "")
        followup_state, delivery_prefix = classify_chat_row_followup_state(
            str(parsed.get("preview") or ""),
            unread_count=int(parsed.get("unread_count") or 0),
            is_unread=bool(parsed.get("is_unread")),
            delivery_tag=row_delivery_tag,
        )
        parsed["followup_state"] = followup_state
        parsed["delivery_prefix"] = delivery_prefix
        row_classes_low = _element_class_name(row).lower()
        is_pinned = (
            has_pinned_badge
            or any(tok in row_classes_low for tok in ("top", "pinned", "is-top", "sticky"))
            or any(
                "置顶" in " ".join(c).lower() or any(tok in " ".join(c).lower() for tok in ("icon-top", "top-tag", "pinned"))
                for _, _, c, _, _, _ in row_nodes
            )
        )
        sources = _chat_native_id_sources(row, (entry[0] for entry in row_nodes))
        native_token, native_source = _extract_chat_native_row_identity(row, sources)
        native_conv_id = _chat_native_conversation_id(native_token) if native_token else ""
        native_candidate_token, native_candidate_source = _extract_chat_native_candidate_identity(sources)
        geek_ids = _extract_geek_ids(raw for raw, _ in sources)
        native_geek_id = next(iter(geek_ids)) if len(geek_ids) == 1 else ""
        name_norm = " ".join(str(parsed.get("candidate_name") or "").split()).strip()
        title_norm = " ".join(str(parsed.get("job_title") or "").split()).strip()
        date_norm = " ".join(str(parsed.get("date") or "").split()).strip()
        preview_norm = " ".join(str(parsed.get("preview") or "").split()).strip()
        identity_base_id = _make_chat_conversation_id(name_norm, title_norm) if name_norm else ""
        if native_conv_id:
            conv_id = native_conv_id
            identity_source = "native_row_id"
        elif name_norm:
            composite_seed = "\x1f".join((name_norm, title_norm, date_norm, preview_norm))
            conv_id = "conv-" + hashlib.sha256(composite_seed.encode("utf-8")).hexdigest()[:20]
            identity_source = "composite"
        else:
            continue
        parsed["chat_diagnostics"].update(
            text_source=text_source,
            has_native_row_id=bool(native_conv_id),
            native_id_source=native_source,
            has_native_candidate_id=bool(native_candidate_token),
            native_candidate_id_source=native_candidate_source,
            title_source=parsed["chat_diagnostics"].get("title_source") or "none",
            title_conflict=title_conflict,
            identity_source=identity_source,
        )
        selected = _is_element_selected(row, walker)
        bounds = _element_bounds(row)
        item = {
            **parsed,
            "conversation_id": conv_id,
            "identity_base_id": identity_base_id,
            "native_conversation_id": native_conv_id,
            "native_candidate_id": native_candidate_token,
            "native_geek_id": native_geek_id,
            "native_identity_conflict": len(geek_ids) > 1,
            "identity_source": identity_source,
            "identity_conflict_source": "",
            "identity_slot": 0,
            "identity_ambiguous": False,
            "title_conflict": title_conflict,
            "is_selected": selected,
            "is_pinned": is_pinned,
            "bounds": bounds,
            "element": row,
        }
        extracted.append(item)
    return _finalize_chat_conversation_identities(extracted)[:max_items]


def _chat_send_control(area: Any, walker: Any) -> Any | None:
    """Accept a unique Send control, never a substring from chat text."""
    def is_send(node):
        if _element_control_type(node) not in (CT_BUTTON, CT_GROUP) or _element_is_offscreen(node):
            return False
        name = _element_name(node).strip()
        if name and name != "发送":
            return False
        labels = [n for n in iter_raw_children(node, walker) if not _element_is_offscreen(n)]
        if not labels:
            return name == "发送"
        return (len(labels) == 1 and _element_control_type(labels[0]) == CT_TEXT
                and _element_name(labels[0]).strip() == "发送")

    if is_send(area):
        return area
    matches = [node for node in iter_raw_children(area, walker) if is_send(node)]
    return matches[0] if len(matches) == 1 else None


def _match_group_chat_composer(
    group: Any, bounds: dict[str, int], *, walker: Any,
) -> tuple[Any, Any] | None:
    """Match Chromium's editor and Send siblings relative to their own container."""
    children = [node for node in iter_raw_children(group, walker) if not _element_is_offscreen(node)]
    if len(children) == 3 and (
        "chat-toolbar" in _element_class_name(children[0]).split()
        or _element_prop(children[0], "CurrentAriaRole", "") == "toolbar"
    ):
        children = children[1:]
    if len(children) != 2:
        return None
    editor, send_area = children
    if (_element_control_type(editor) not in (CT_GROUP, CT_EDIT)
            or _element_control_type(send_area) not in (CT_GROUP, CT_BUTTON, CT_PANE)
            or "搜索" in _element_name(editor)
            or _element_prop(editor, "CurrentAriaRole", "") == "searchbox"):
        return None
    eb = _element_bounds(editor)
    sb = _element_bounds(send_area)
    w, h = bounds["width"], bounds["height"]
    dx, dy = eb["x"] - bounds["x"], eb["y"] - bounds["y"]
    # A scaled footer can span the full editor. Only use the nested button's
    # geometry when it is unique, visible and contained in that footer.
    button = _chat_send_control(send_area, walker)
    if button is None:
        return None
    if sb["width"] > w*.55 or sb["x"] < bounds["x"]+w*.43:
        bb = _element_bounds(button)
        if (button is send_area or sb["x"] < bounds["x"]-3
                or sb["x"]+sb["width"] > bounds["x"]+w+6
                or bb["height"] <= 0 or bb["x"] < sb["x"]-3 or bb["y"] < sb["y"]-3
                or bb["x"]+bb["width"] > sb["x"]+sb["width"]+6
                or bb["y"]+bb["height"] > min(sb["y"]+sb["height"], bounds["y"]+h)+6):
            return None
        sb = bb
    # DPI rounding, CSS padding and a wrapped toolbar change the offsets.
    # The editor must span the panel with a smaller action area on the lower right.
    if not (w > 0 and h > 0 and -3 <= dx <= max(6, w*.09) and -3 <= dy <= max(6, h*.30)
            and w*.72 <= eb["width"] <= w+4 and dx+eb["width"] <= w+6
            and h*.25 <= eb["height"] <= h+3 and dy+eb["height"] <= h+6
            and 0 < sb["width"] <= w*.55
            and bounds["x"]+w*.43 <= sb["x"] <= bounds["x"]+w
            and sb["x"]+sb["width"] <= bounds["x"]+w+6
            and eb["y"]+eb["height"]*.4 <= sb["y"] <= bounds["y"]+h+3):
        return None
    for node in iter_raw_children(editor, walker):
        n_ct = _element_control_type(node)
        if n_ct in (CT_TEXT, CT_CUSTOM):
            continue
        if n_ct == CT_GROUP and all(
            _element_control_type(gc) in (CT_TEXT, CT_CUSTOM) for gc in iter_raw_children(node, walker)
        ):
            continue
        return None
    return editor, button


_CHAT_TITLE_NAME_CLASSES = {"name-box", "geek-name", "name-text"}
_CHAT_TITLE_JOB_CLASSES = {"position-name", "source-job"}
_CHAT_TITLE_CLASSES = _CHAT_TITLE_NAME_CLASSES | _CHAT_TITLE_JOB_CLASSES | {"chat-header"}
_CHAT_NON_TITLE_CLASS_RE = re.compile(
    r"(?:^|[-_])(?:message|transcript|quote|quoted|blockquote|reference|sidebar|side[-_]panel)(?:$|[-_])",
)
_CHAT_COLLECTION_ARIA_ROLES = frozenset({
    "list", "listitem", "listbox", "option", "combobox", "menu", "menubar",
    "menuitem", "menuitemcheckbox", "menuitemradio", "tree", "treeitem",
    "treegrid", "grid", "gridcell", "table", "rowgroup", "row", "cell",
    "rowheader", "columnheader", "tablist", "tab", "toolbar",
})
_CHAT_SELECTION_ROLES = _CHAT_COLLECTION_ARIA_ROLES - {"list", "listitem"}
_CHAT_CONTACT_COLLECTION_CLASSES = {
    "contact-list", "contacts-list", "related-contacts", "related-contact-list", "related-contacts-list",
}
_CHAT_CONTACT_LIST_NAMES = {"联系人", "相关联系人", "联系人列表", "contacts", "related contacts"}
_CHAT_CONTACT_ROW_OR_LIST_CLASSES = _CHAT_CONTACT_COLLECTION_CLASSES | {"geek-item-wrap"}
_CHAT_BUBBLE_CLASSES = {"message-item", "item-friend", "item-myself", "item-system"}
_CHAT_SIDEBAR_CLASS_RE = re.compile(r"(?:^|[-_])(?:sidebar|side[-_]panel)(?:$|[-_])")
_CHAT_UNRELATED_CLASSES = _CHAT_CONTACT_COLLECTION_CLASSES | {"item-friend", "item-myself", "item-system"}


def _auxiliary_chat_collection(node: Any, ct: int | None = None, classes: set[str] | None = None) -> bool:
    if classes is None:
        classes = set(_element_class_name(node).split())
    if classes & _CHAT_CONTACT_ROW_OR_LIST_CLASSES or any(_CHAT_SIDEBAR_CLASS_RE.search(c) for c in classes):
        return True
    if ct is None:
        ct = _element_control_type(node)
    if ct in (CT_TEXT, CT_IMAGE):
        return False
    if ct in _CHAT_COLLECTION_TYPES and ct not in (CT_LIST, CT_LIST_ITEM):
        return True
    if ct in (CT_LIST, CT_GROUP, CT_PANE) and _element_name(node).strip().casefold() in _CHAT_CONTACT_LIST_NAMES:
        return True
    return str(_element_prop(node, "CurrentAriaRole", "")).strip().lower() in _CHAT_SELECTION_ROLES


@dataclass
class _ChatMessageList:
    node: Any
    bound_to_thread: bool = False
    owns_sections: bool = False
    rows: list[Any] = field(default_factory=list)
    bubbles: list[Any] = field(default_factory=list)
    timestamps: list[tuple[dict[str, int], str, Any]] = field(default_factory=list)


def _declared_chat_history(node: Any) -> bool:
    return ("chat-message-list" in _element_class_name(node).split()
            or _element_name(node).strip().casefold() in {"message history", "消息记录", "聊天记录"}
            or _element_prop(node, "CurrentAriaRole", "") == "log")


_CHAT_LAYOUT_TYPES = (CT_LIST, CT_GROUP, CT_PANE)
_CHAT_REFERENCE_CLASS_RE = re.compile(r"(?:^|[-_])(?:quote|quoted|blockquote|reference)(?:$|[-_])")


def _chat_record_boundary(node: Any) -> bool:
    classes = _element_class_name(node).split()
    return (any(_CHAT_REFERENCE_CLASS_RE.search(cls) for cls in classes)
            or _element_prop(node, "CurrentAriaRole", "") == "blockquote")


@dataclass(frozen=True)
class _TranscriptBranch:
    owner: _ChatMessageList | None = None
    bound: bool = False
    row_parent: bool = False
    in_date: bool = False
    in_record: bool = False
    single_history_chain: bool = False


class _ChatTranscriptScope:
    """Resolve transcript ownership before a row can contribute text, time, or a message ID."""

    def __init__(self, walker: Any, name: str, conversation_id: str, candidate_id: str):
        self.walker = walker
        self.name = name
        self.conversation_id = conversation_id
        self.candidate_id = candidate_id
        self.lists: list[_ChatMessageList] = []
        self.bubbles: list[Any] = []
        self.order: dict[int, tuple[int, ...]] = {}

    def foreign_owner(self, node: Any) -> bool:
        sources = [_element_automation_id(node)]
        if _element_control_type(node) == CT_HYPERLINK:
            sources.append(_element_value(node))
        for source in sources:
            # A native message ID is opaque, even when its value starts with "chatId-".
            owner_source = _CHAT_MESSAGE_ID_RE.sub("", source)
            owner_matches = list(_CHAT_CONVERSATION_ID_TOKEN_RE.finditer(owner_source))
            for match in owner_matches:
                if _chat_native_conversation_id(match[1].strip("_-")) != self.conversation_id:
                    return True
            for match in _CHAT_CANDIDATE_ID_TOKEN_RE.finditer(owner_source):
                if match[1].strip("_-") != self.candidate_id and (self.candidate_id or not owner_matches):
                    return True
        return False

    def visit(self, node: Any, ct: int, classes: set[str], parent: _TranscriptBranch,
              children: list[Any], path: tuple[int, ...], only_layout: bool) -> _TranscriptBranch | None:
        owner = parent.owner
        layout = ct in _CHAT_LAYOUT_TYPES
        aid = _element_automation_id(node)
        native_row = bool(_CHAT_MESSAGE_ID_RE.search(aid) or _CHAT_MESSAGE_SEQ_RE.search(aid))
        bubble = bool(classes & _CHAT_BUBBLE_CLASSES)
        if _auxiliary_chat_collection(node, ct, classes) or self.foreign_owner(node) or _chat_record_boundary(node):
            return None
        thread_marker = bool(_CHAT_CONVERSATION_ID_TOKEN_RE.search(_CHAT_MESSAGE_ID_RE.sub("", aid)))
        bound = parent.bound or thread_marker
        declared = layout and _declared_chat_history(node)
        structured = bool(owner and owner.owns_sections)
        label = _element_name(node).strip()
        # A collection and its sole layout child can expose the same history twice
        # (e.g. an accessible region around a message list). Follow that chain as
        # one source. A fork, date partition or message ends this permission.
        if (parent.single_history_chain and only_layout and layout and not (native_row or bubble)
                and not _is_chat_time_text(label)):
            visible = [child for child in children if not _element_is_offscreen(child)]
            layout_children = bool(visible) and all(
                _element_control_type(child) in (*_CHAT_LAYOUT_TYPES, CT_LIST_ITEM) for child in visible)
            wraps_layout = len(visible) == 1 and _element_control_type(visible[0]) in _CHAT_LAYOUT_TYPES
            if wraps_layout:
                child_aid = _element_automation_id(visible[0])
                wraps_layout = not (_CHAT_MESSAGE_ID_RE.search(child_aid) or _CHAT_MESSAGE_SEQ_RE.search(child_aid)
                                    or _CHAT_BUBBLE_CLASSES.intersection(_element_class_name(visible[0]).split()))
            if declared or (thread_marker and (ct == CT_LIST or layout_children)) or wraps_layout:
                owner.bound_to_thread |= bound
                owner.owns_sections |= declared or bound
                if declared:
                    owner.node = node
                return _TranscriptBranch(owner, bound, row_parent=True, single_history_chain=True)
        section = False
        wrapper = False
        if structured and (layout or ct == CT_LIST_ITEM) and not (parent.in_record or bubble or native_row):
            # A date belongs to its history only along a layout path. Separators inside
            # messages, references and nested independent collections cannot establish it.
            section = layout and _is_chat_time_text(label)
            if not label and children:
                visible = [child for child in children if not _element_is_offscreen(child)]
                records = [child for child in visible if not (_element_control_type(child) == CT_TEXT
                           and _is_chat_time_text(_element_name(child)))]
                wrapper = bool(records) and all(_element_control_type(child) in (*_CHAT_LAYOUT_TYPES, CT_LIST_ITEM)
                                                for child in records)
                section = wrapper and len(records) != len(visible)
        nested_dates = (layout and (bound or structured) and children and not (native_row or bubble) and (not owner or only_layout)
                        and all(_element_control_type(child) in _CHAT_LAYOUT_TYPES
                                and _is_chat_time_text(_element_name(child)) for child in children))
        if parent.in_record and (ct == CT_LIST or declared):
            return None
        if structured and declared:
            return None
        if structured and ct == CT_LIST:
            if not (section or (only_layout and wrapper and (parent.in_date or nested_dates))):
                return None
        elif ct == CT_LIST or declared or (not owner and nested_dates and not parent.in_record):
            owner = _ChatMessageList(node, bound, declared or bound)
            self.lists.append(owner)
            return _TranscriptBranch(owner, bound, row_parent=True, single_history_chain=True)
        if not section and self.excludes_row(node, ct, classes, parent.row_parent, structured):
            return None
        if structured and (section or wrapper):
            return _TranscriptBranch(owner, bound, row_parent=True, in_date=section or parent.in_date)

        self.order[id(node)] = path
        row = bool(owner and parent.row_parent and ct in (CT_LIST_ITEM, CT_GROUP, CT_TEXT))
        if row:
            owner.rows.append(node)
            owner.bound_to_thread |= bound
        if bubble and not (structured and parent.in_record):
            (owner.bubbles if owner else self.bubbles).append(node)
        return _TranscriptBranch(owner, bound, in_record=parent.in_record or bubble or (row and (structured or native_row)))

    def excludes_row(self, node: Any, ct: int, classes: set[str], list_child: bool, history: bool) -> bool:
        if not (ct == CT_LIST_ITEM or classes & _CHAT_BUBBLE_CLASSES or (list_child and ct == CT_GROUP)):
            return False
        name = _element_name(node).strip()
        named_row = bool(self.name and name == self.name)
        aid = _CHAT_MESSAGE_ID_RE.sub("", _element_automation_id(node))
        identified = bool(_CHAT_CONVERSATION_ID_TOKEN_RE.search(aid) or _CHAT_CANDIDATE_ID_TOKEN_RE.search(aid))
        contact_layout = (named_row or not (classes & _CHAT_BUBBLE_CLASSES)
                          or (not history and (list_child or ct == CT_LIST_ITEM)))
        labels: set[str] = set()
        foreign_name = False

        def separate(child: Any) -> bool:
            nonlocal foreign_name
            kind = _element_control_type(child)
            child_classes = set(_element_class_name(child).split())
            if (kind in (CT_LIST, CT_LIST_ITEM) or child_classes & _CHAT_BUBBLE_CLASSES
                    or _element_is_offscreen(child) or _auxiliary_chat_collection(child)
                    or _chat_record_boundary(child)
                    or child_classes & {"message-content", "bubble-content", "rich-text"}):
                return True
            if kind not in (CT_HYPERLINK, CT_BUTTON):
                # Native rows nested inside a layout group own their own fields.
                child_aid = _element_automation_id(child)
                return kind in _CHAT_LAYOUT_TYPES and bool(
                    _CHAT_MESSAGE_ID_RE.search(child_aid) or _CHAT_MESSAGE_SEQ_RE.search(child_aid))
            # The name action and preview text can be in either order, under
            # different layout wrappers. Links in a message body or quote belong
            # to that content, and an identified message already has its own owner.
            if contact_layout and not identified:
                label = _element_name(child).strip()
                foreign_name |= self.foreign_owner(child)
                if named_row and label == name:
                    labels.add(label)
            return True

        for child in iter_raw_descendants(node, walker=self.walker, max_nodes=60, skip_subtree=separate):
            if self.foreign_owner(child):
                return True
            if _element_control_type(child) == CT_TEXT:
                label = _element_name(child).strip()
                if label and label not in _CHAT_DELIVERY_META and not _is_chat_time_text(label):
                    labels.add(label)
        return foreign_name or (not identified and named_row and name in labels and len(labels) > 1)

    def message_descendants(self, row: Any) -> Iterator[Any]:
        def skip(parent: Any, node: Any) -> bool:
            ct = _element_control_type(node)
            return (ct in (CT_LIST, CT_LIST_ITEM) or _element_is_offscreen(node)
                    or (ct in _CHAT_LAYOUT_TYPES and _declared_chat_history(node))
                    or _auxiliary_chat_collection(node) or self.foreign_owner(node)
                    or self.excludes_row(node, ct, set(_element_class_name(node).split()),
                                         _element_control_type(parent) == CT_LIST, True))

        return _walk_raw_descendants(row, self.walker, 60, skip)


def _wraps_chat_list(children: list[Any], walker: Any) -> bool:
    """A wrapper around an independent list describes its records, not the current title."""
    for _ in range(60):
        if not children:
            return False
        if all(_element_control_type(child) == CT_LIST for child in children):
            return True
        if len(children) != 1 or _element_control_type(children[0]) not in (CT_PANE, CT_GROUP):
            return False
        children = iter_raw_children(children[0], walker)
    return False


def _unrelated_chat_identity_subtree(node: Any, ct: int, classes: set[str]) -> bool:
    if ct in _CHAT_COLLECTION_TYPES or ct in (CT_DOCUMENT, CT_EDIT, CT_WINDOW):
        return True
    if ct in _CHAT_LAYOUT_TYPES and _declared_chat_history(node):
        return True
    if classes & _CHAT_UNRELATED_CLASSES or any(
        _CHAT_NON_TITLE_CLASS_RE.search(cls) for cls in classes
    ):
        return True
    # Chromium can expose an ARIA collection as a generic Group, Pane or Custom control.
    aria_role = str(_element_prop(node, "CurrentAriaRole", "")).strip().lower()
    return aria_role in _CHAT_COLLECTION_ARIA_ROLES


def _chat_scoped_descendants(
    root: Any, walker: Any, limit: int, *, transcript: _ChatTranscriptScope | None = None,
) -> Iterator[tuple[Any, int, set[str], bool, bool, _ChatMessageList | None]]:
    """Keep ancestry for identity reads while the dialog reader also visits message and editor nodes."""
    doc = _element_bounds(root) if transcript else {}
    initial = _TranscriptBranch() if transcript else None
    pending = deque((node, True, False, initial, (i,), False)
                    for i, node in enumerate(iter_raw_children(root, walker)))
    for _ in range(limit):
        if not pending:
            break
        node, in_scope, in_title, branch, path, only_layout = pending.popleft()
        visible = not _element_is_offscreen(node)
        ct = _element_control_type(node)
        classes = set(_element_class_name(node).split())
        in_title = in_title or bool(classes & _CHAT_TITLE_CLASSES)
        # A sidebar or selection popup owns its rows, even when their preview
        # exposes a native message ID or uses the same CSS as a chat bubble.
        if not visible or classes & _CHAT_CONTACT_COLLECTION_CLASSES:
            continue
        if branch and ct in (CT_LIST, CT_LIST_ITEM) and doc["width"] > 0:
            box = _element_bounds(node)
            if box["width"] > 0 and box["x"] + box["width"] / 2 < doc["x"] + doc["width"] * 0.30:
                continue
        in_scope = in_scope and visible and not _unrelated_chat_identity_subtree(node, ct, classes)
        children = iter_raw_children(
            node, walker, prefer_tail=bool(branch and transcript and (
                ct == CT_LIST or (ct in _CHAT_LAYOUT_TYPES and _declared_chat_history(node))
                or (branch.owner and branch.row_parent)
            )),
        ) if in_scope or (transcript and not in_title) else []
        if branch and transcript:
            branch = transcript.visit(node, ct, classes, branch, children, path, only_layout) if visible and not in_title else None
            if branch and branch.owner and branch.owner.owns_sections:
                # Date partitions expose participant IDs just like message rows.
                # A history rendered as a Group or Pane cannot supply title identity.
                in_scope = False
        if (transcript and in_scope and not in_title and ct in (CT_PANE, CT_GROUP)
                and _CHAT_CANDIDATE_ID_TOKEN_RE.search(_element_automation_id(node))):
            in_scope = not _wraps_chat_list(children, walker)
        # Collections embedded in a title cannot provide transcript rows or composer controls either.
        if in_scope or (transcript and not in_title):
            # A date section may wrap its records in one anonymous list after its heading.
            only_child = len(children) == 1
            if branch and branch.single_history_chain and len(children) > 1:
                only_child = sum(not _element_is_offscreen(child) for child in children) == 1
            if branch and branch.in_date and not only_child:
                only_child = sum(1 for child in children if not _element_is_offscreen(child)
                                 and not (_element_control_type(child) == CT_TEXT
                                          and _is_chat_time_text(_element_name(child)))) == 1
            child_indices = range(len(children))
            if branch and branch.row_parent:
                # Spend the bounded scan on recent records first. Keep the
                # original UIA paths for chronological message and time ordering.
                child_indices = child_indices[::-1]
            pending.extend((children[i], in_scope, in_title, branch, path + (i,), only_child)
                           for i in child_indices)
            if visible:
                yield node, ct, classes, in_scope, bool(branch), branch.owner if branch else None


def _read_chat_name_field(
    root: Any, area: dict[str, int], label: str, walker: Any,
) -> tuple[str, dict[int, Any]] | None:
    """Attribute evidence inside one visible name field, regardless of wrapper roles."""
    owned = {id(root): root}
    # Keep paths so a control with a separate action is evidence only when it
    # actually wraps the displayed name. Its role never hides its descendants.
    texts = []
    named_leaves = []
    right, bottom = area["x"] + area["width"], area["y"] + area["height"]
    # UIA sibling order is significant for names rendered as separate spans.
    pending = [(child, (), False) for child in reversed(iter_raw_children(root, walker))]
    for _ in range(1800):
        if not pending:
            break
        node, ancestors, in_action = pending.pop()
        if _element_is_offscreen(node):
            continue
        ct = _element_control_type(node)
        if _unrelated_chat_identity_subtree(node, ct, set(_element_class_name(node).split())):
            continue
        box = _element_bounds(node)
        positioned = box["width"] > 0 and box["height"] > 0
        if positioned and (box["x"] >= right or box["x"] + box["width"] <= area["x"]
                           or box["y"] >= bottom or box["y"] + box["height"] <= area["y"]):
            continue
        text = " ".join(_element_name(node).split())
        is_action = ct in (CT_BUTTON, CT_HYPERLINK)
        in_action = in_action or is_action
        path = (*ancestors, (node, text if is_action else ""))
        children = iter_raw_children(node, walker)
        if positioned:
            if ct == CT_TEXT and text:
                texts.append((path, text, in_action))
            elif not children and text and (not label or text == label):
                named_leaves.append((path, text, in_action))
            elif not in_action and not text:
                owned[id(node)] = node
        pending.extend((child, path, in_action) for child in reversed(children))
    if pending:
        return None

    # A name may be split into several text runs. Drop accessory action labels
    # only when the remaining visible runs account for the field's whole name.
    if not texts:
        texts = named_leaves
    name = "".join(text for _, text, _ in texts) or label
    if label:
        name_runs = [run for run in texts if not run[2] or run[1] in label]
        fragments = [text for _, text, _ in name_runs]
        if fragments and ("".join(fragments) == label or all(text == label for text in fragments)):
            texts = name_runs
            name = label
    evidence_paths = [path for path, _, _ in texts]
    evidence_paths.extend(path for path, text, _ in named_leaves if text == name)
    for path in evidence_paths:
        for node, action_label in path:
            # A separately labelled action can contain a genuine name Text;
            # that Text proves its own identity, not the action's target.
            if not action_label or action_label in name:
                owned[id(node)] = node
    return name, owned


def _visible_chat_title_paths(document: Any, bounds: dict[str, int], *, walker: Any):
    """Yield visible title-band nodes with their UIA ancestry."""
    if bounds["width"] <= 0 or bounds["height"] <= 0:
        return
    left = bounds["x"] + bounds["width"] * 0.30
    right = bounds["x"] + bounds["width"]
    top = bounds["y"]
    bottom = top + bounds["height"] * 0.18
    # Keep the normal name band. The extra strip is only eligible for a
    # labelled position in the same compact header as the proven name.
    scan_bottom = top + bounds["height"] * 0.30
    queue = deque((node,) for node in iter_raw_children(document, walker))
    for _ in range(1800):
        if not queue:
            break
        path = queue.popleft()
        node = path[-1]
        if _element_is_offscreen(node):
            continue
        ct = _element_control_type(node)
        classes = set(_element_class_name(node).split())
        is_title = bool(classes & _CHAT_TITLE_CLASSES)
        if _unrelated_chat_identity_subtree(node, ct, classes) or (not is_title and ct in (CT_BUTTON, CT_HYPERLINK)):
            continue
        box = _element_bounds(node)
        x, y = box["x"], box["y"]
        if ct == CT_PANE and not is_title and top <= y and y + box["height"] <= bottom:
            continue
        if box["width"] > 0 and box["height"] > 0:
            if x + box["width"] <= left or x >= right or y > scan_bottom or y + box["height"] <= top:
                continue
            if left <= x < right and top <= y <= scan_bottom:
                yield path, box, ct, classes, " ".join(_element_name(node).split())
                if classes & _CHAT_TITLE_NAME_CLASSES:
                    # The name reader owns this subtree, including clickable wrappers.
                    continue
        queue.extend((*path, child) for child in iter_raw_children(node, walker))


def _read_chat_panel_header(
    document: Any, bounds: dict[str, int], *, walker: Any,
) -> tuple[str, str, str, set[str], set[str], int] | None:
    title_bottom = bounds["y"] + bounds["height"] * 0.18
    scanned = list(_visible_chat_title_paths(document, bounds, walker=walker))
    visible = [item for item in scanned if item[1]["y"] <= title_bottom]
    text_nodes = [(path, box, label) for path, box, ct, _, label in visible if ct == CT_TEXT and label]

    name = job = ""
    name_path = ()
    job_path = ()
    positioned_job_path = ()
    job_runs = []
    owned = {}
    source = "none"
    for path, _, ct, classes, label in visible:
        if not job and classes & _CHAT_TITLE_JOB_CLASSES:
            job_runs = [(child, text) for child, _, text in text_nodes
                        if len(child) > len(path) and child[len(path) - 1] is path[-1]]
            job = " ".join(text for _, text in job_runs) or label
            if job:
                source = "header_class"
                job_path = path
        if not job and ct == CT_TEXT and (position := _CHAT_POSITION_CARD_RE.fullmatch(label)):
            job = position.group(1).strip()
            if job:
                source = "header_position_card"
                positioned_job_path = path

    top_texts = [
        (path, box, label) for path, box, label in text_nodes
        if label not in _CHAT_HEADER_CHROME and label not in _CHAT_FILTER_TABS
        and label not in _CHAT_DELIVERY_META and not _CHAT_PURE_CLOCK_RE.fullmatch(label)
    ]
    fields = [(path, box, label) for path, box, _, classes, label in visible if classes & _CHAT_TITLE_NAME_CLASSES]
    fields.extend(
        (path, box, label) for path, box, label in sorted(top_texts, key=lambda item: (item[1]["y"], item[1]["x"]))
        if len(label) <= 16 and not _looks_like_chat_message_snippet(label)
        and not any(k in label for k in ("沟通职位", "经验", "本科", "大专", "K", "k"))
    )
    for path, box, label in fields:
        field = _read_chat_name_field(path[-1], box, label, walker)
        if field is None:
            return None
        name, owned = field
        if name:
            name_path = path
            break
        owned = {}
    # At high scaling the last profile line may fall below the usual title
    # band. Never promote arbitrary messages or labels from an adjacent pane.
    if not job and name_path:
        for depth, parent in enumerate(name_path[:-1]):
            pb = _element_bounds(parent)
            if (_element_control_type(parent) != CT_GROUP
                    or pb["x"] < bounds["x"] + bounds["width"] * .18
                    or pb["width"] < bounds["width"] * .22 or pb["height"] <= 0
                    or pb["y"] < bounds["y"]-3
                    or pb["y"]+pb["height"] > bounds["y"]+bounds["height"]*.35):
                continue
            below = [(path, b, label) for path, b, ct, _, label in scanned
                     if len(path) > depth and path[depth] is parent and ct == CT_TEXT and label
                     and title_bottom < b["y"] and b["y"]+b["height"] <= pb["y"]+pb["height"]+3
                     and pb["x"] <= b["x"] and b["x"]+b["width"] <= pb["x"]+pb["width"]+3]
            positions = {}
            for path, b, label in below:
                if match := _CHAT_POSITION_CARD_RE.fullmatch(label):
                    positions[match[1].strip()] = (path, "header_position_card")
                elif label.rstrip("：:") in ("沟通职位", "沟通的职位"):
                    nearby = [(other["x"], text, child) for child, other, text in below
                              if -2 <= other["x"] - b["x"] - b["width"] <= max(12, b["height"]*2)
                              and abs(other["y"] - b["y"]) <= max(4, b["height"]//2)]
                    closest = min((x for x, _, _ in nearby), default=None)
                    for x, text, child in nearby:
                        if x == closest:
                            positions[text] = (child, "header_label")
            if len(positions) > 1:
                return None
            if positions:
                job, (positioned_job_path, source) = positions.popitem()
            break
    if not job:
        for _, box, label in top_texts:
            if label.rstrip("：:") not in ("沟通职位", "沟通的职位"):
                continue
            candidates = [
                (other["x"], text, path) for path, other, text in top_texts
                if other["x"] >= box["x"] + box["width"] - 2
                and abs(other["y"] - box["y"]) <= max(4, box["height"] // 2)
            ]
            if candidates:
                _, job, positioned_job_path = min(candidates, key=lambda item: item[0])
                source = "header_label"
                break

    # Ancestors can identify the selected field. Siblings elsewhere in the
    # header (menus, separate panels) cannot vouch for the open conversation.
    title_boxes = [box for path, box, _, _, _ in scanned
                   if path is name_path or path is job_path or path is positioned_job_path]
    # On classless Chromium pages the profile contains a separate work-history
    # List beside the job label. Its enclosing header ends below both fields.
    # Do not let that List compete with the conversation transcript.
    for name_node, job_node in zip(name_path, positioned_job_path or job_path):
        if name_node is not job_node:
            break
        box = _element_bounds(name_node)
        if (box["x"] >= bounds["x"] + bounds["width"] * 0.18 and box["height"] > 0
                and box["y"] + box["height"] <= bounds["y"] + bounds["height"] * 0.35):
            title_boxes.append(box)
    scope = name_path
    for path, box, ct, classes, _ in visible:
        if len(path) >= len(name_path) or name_path[len(path) - 1] is not path[-1]:
            continue
        if "chat-header" in classes:
            scope = path
            title_boxes.append(box)
            break
        if scope is name_path and ct == CT_GROUP and box["y"] + box["height"] <= title_bottom:
            scope = path
    if scope:
        owned.update((id(node), node) for node in name_path[len(scope) - 1:])
        if len(job_path) >= len(scope) and job_path[len(scope) - 1] is scope[-1]:
            owned[id(job_path[-1])] = job_path[-1]
            for child, _ in job_runs:
                owned.update((id(node), node) for node in child[len(job_path):])
    ids = set()
    candidate_ids = set()
    for node in owned.values():
        value = _element_value(node) if _element_control_type(node) == CT_HYPERLINK else ""
        for raw in (_element_automation_id(node), value):
            candidate_ids.update(match[1].strip("_-") for match in _CHAT_CANDIDATE_ID_TOKEN_RE.finditer(raw))
            for match in _CHAT_CONVERSATION_ID_TOKEN_RE.finditer(raw):
                token = match.group(1).strip("_-")
                if len(token) >= 4:
                    ids.add(_chat_native_conversation_id(token))
    header_bottom = max((box["y"] + box["height"] for box in title_boxes if box["height"] > 0),
                        default=bounds["y"])
    return name, job, source, ids, candidate_ids, header_bottom


def _chat_history_aligned(box: dict[str, int], doc: dict[str, int], editor: dict[str, int]) -> bool:
    """A wide window may put the message pane left of the usual 30% split."""
    margin = max(6, doc["width"] * .035)
    return (editor["height"] > 0 and box["width"] >= doc["width"] * .30
            and box["x"] >= doc["x"] + doc["width"] * .15
            and abs(box["x"] - editor["x"]) <= margin
            and abs(box["x"] + box["width"] - editor["x"] - editor["width"]) <= margin)


def _chat_message_rows(
    transcript: _ChatTranscriptScope, doc: dict[str, int], header_bottom: int, editor: dict[str, int],
) -> tuple[list[Any], list[tuple[dict[str, int], str, Any]], dict[str, int], Any]:
    """Choose a single source before reading any text or de-duplicating native IDs."""
    left = doc["x"] + doc["width"] * 0.30
    right = doc["x"] + doc["width"]
    bottom = editor["y"] if editor["height"] > 0 else doc["y"] + doc["height"]
    candidates = []
    if transcript.bubbles:
        candidates.append(((False, True, False), transcript.bubbles, [], {}, None))
    for collection in transcript.lists:
        node = collection.node
        box = _element_bounds(node)
        rows = collection.bubbles or collection.rows
        if collection.bubbles:
            # Providers can stop exposing classes or IDs partway through a history.
            # Include direct rows already scoped to this collection.
            bubble_ids = {id(bubble) for bubble in collection.bubbles}
            if bubble_ids.issubset(id(row) for row in collection.rows):
                rows = collection.rows
        declared_history = _declared_chat_history(node)
        # A visible intersection anchors the list. Other visible rows may be
        # partially scrolled behind the header; their position cannot veto it.
        boxes = [box] if box["width"] > 0 and box["height"] > 0 else map(_element_bounds, rows)
        in_body = any(b["width"] > 0 and b["height"] > 0 and b["x"] < right
                      and (left <= b["x"] or _chat_history_aligned(b, doc, editor))
                      and b["y"] < bottom and b["y"] + b["height"] > header_bottom for b in boxes)
        if not collection.bubbles and not in_body and not (declared_history and not rows):
            continue
        ids = [_element_automation_id(row) for row in rows]
        has_native_message = any(_CHAT_MESSAGE_ID_RE.search(aid) or _CHAT_MESSAGE_SEQ_RE.search(aid) for aid in ids)
        if rows or declared_history:
            rank = (2 if collection.bound_to_thread else int(declared_history), bool(collection.bubbles), has_native_message)
            candidates.append((rank, rows, collection.timestamps, box, node))
    best = max((rank for rank, _, _, _, _ in candidates), default=None)
    winners = [(rows, timestamps, box, node) for rank, rows, timestamps, box, node in candidates if rank == best]
    if len(winners) != 1:
        return [], [], {}, None
    rows, timestamps, box, node = winners[0]
    return sorted(rows, key=lambda row: transcript.order[id(row)]), timestamps, box, node


def extract_current_chat_dialog(
    chat_doc_element: Any,
    *,
    walker: Any = None,
    known_job_titles: Any = (),
    observed_at: datetime | None = None,
) -> dict[str, Any]:
    """Extract the currently open right-hand conversation dialog in BOSS Chat page."""
    if not _is_live_element(chat_doc_element):
        return {"ok": False, "reason": "chat_document_missing"}
    observed_dt = _chat_observed_datetime(observed_at)
    observed_iso = observed_dt.isoformat()

    doc_b = _element_bounds(chat_doc_element)
    doc_x, doc_y = doc_b["x"], doc_b["y"]
    doc_w = max(1, doc_b["width"])
    doc_h = max(1, doc_b["height"])
    has_doc_bounds = doc_b["width"] > 0 and doc_b["height"] > 0

    editor_el: Any = None
    send_btn: Any = None
    header = _read_chat_panel_header(chat_doc_element, doc_b, walker=walker)
    if header is None:
        return {"ok": False, "reason": "conversation_identity_unverified"}
    header_name, header_job, title_source, pane_conversation_ids, header_candidate_ids, header_bottom = header
    conversations = extract_chat_conversations(
        chat_doc_element, walker=walker, max_items=40, known_job_titles=known_job_titles,
    )
    selected_rows = [c for c in conversations if c.get("is_selected")]
    selected_conv = selected_rows[0] if len(selected_rows) == 1 else None
    gender = ""
    closed = False
    account_ids: set[str] = set()
    account_id_pattern = re.compile(r"(?:^|[?&#;])(?:bossAccountId|recruiterId)=([A-Za-z0-9_-]{4,128})(?=$|[&#;])", re.I)
    candidate_ids: set[str] = set()
    pane_geek_ids: set[str] = set()
    group_composers: list[tuple[Any, Any]] = []
    composer_regions = 0
    composer_shapes = []
    editor_kind = "none"
    time_text_nodes: list[tuple[dict[str, int], str, Any]] = []

    transcript = _ChatTranscriptScope(
        walker, header_name,
        (selected_conv or {}).get("native_conversation_id")
        or (next(iter(pane_conversation_ids)) if len(pane_conversation_ids) == 1 else ""),
        (selected_conv or {}).get("native_candidate_id")
        or (next(iter(header_candidate_ids)) if len(header_candidate_ids) == 1 else ""),
    )
    nodes = _chat_scoped_descendants(chat_doc_element, walker, 1800, transcript=transcript)
    for desc, ct, cls_tokens, in_scope, in_transcript, owner in nodes:
        aid_scan = _element_automation_id(desc) if in_scope else ""
        if in_scope and "ui-dropmenu-label" in cls_tokens:
            account_id = account_id_pattern.search(aid_scan)
            if account_id:
                account_ids.add(account_id[1])
        nm = " ".join(_element_name(desc).split()).strip()
        b = _element_bounds(desc)
        has_b = b["width"] > 0 and b["height"] > 0
        rel_x = ((b["x"] - doc_x) / doc_w) if (has_doc_bounds and has_b) else 0.55
        rel_y = ((b["y"] - doc_y) / doc_h) if (has_doc_bounds and has_b) else 0.5
        if in_scope and rel_x >= 0.28:
            for raw_candidate_source in (aid_scan, _element_value(desc) if ct == CT_HYPERLINK else ""):
                if not raw_candidate_source:
                    continue
                match_candidate = _CHAT_CANDIDATE_ID_TOKEN_RE.search(raw_candidate_source)
                if match_candidate:
                    pane_geek_ids.update(_extract_geek_ids((raw_candidate_source,)))
                    token_candidate = match_candidate.group(1).strip("_-")
                    if len(token_candidate) >= 4:
                        candidate_ids.add(token_candidate)

        if ct == CT_EDIT and not _element_is_offscreen(desc):
            if "boss-chat-editor-input" in cls_tokens:
                editor_el, editor_kind = desc, "chat_edit"
            elif editor_el is None and "搜索" not in nm and rel_x >= 0.28 and (not has_doc_bounds or rel_y >= 0.50):
                editor_el, editor_kind = desc, "generic_edit"

        if (ct in (CT_GROUP, CT_PANE) and in_scope and owner is None and has_doc_bounds and has_b
                and rel_x >= .15 and rel_y >= .42 and rel_y < 1
                and b["x"] + b["width"] >= doc_x + doc_w*.53
                and b["y"] + b["height"] >= doc_y + doc_h*.73
                and b["width"] >= doc_w*.22 and b["height"] <= doc_h*.55):
            composer_regions += 1
            if len(composer_shapes) < 6:
                composer_shapes.append([b["width"], b["height"]])
            match = _match_group_chat_composer(desc, b, walker=walker)
            if match is not None:
                group_composers.append(match)

        if send_btn is None and ct in (CT_BUTTON, CT_GROUP) and not _element_is_offscreen(desc):
            if ct == CT_BUTTON and (nm in ("发送", "submit", "Send") or "submit" in cls_tokens or "btn-send" in cls_tokens):
                send_btn = desc
            elif ct == CT_GROUP and ("submit" in cls_tokens or "btn-send" in cls_tokens):
                send_btn = desc

        if ct == CT_TEXT and nm and rel_x >= 0.30:
            # A past message, job card or hidden sibling pane is not a live closure banner.
            if (in_scope and owner is None and has_doc_bounds and has_b
                    and rel_x < 1 and 0 <= rel_y < 1 and not _element_is_offscreen(desc)
                    and _CHAT_CLOSED_RE.match(nm)):
                closed = True
            if nm in ("男", "男性", "性别：男"):
                gender = "male"
            elif nm in ("女", "女性", "性别：女"):
                gender = "female"
            if in_transcript and _is_chat_time_text(nm) and (not has_doc_bounds or rel_y > 0.18):
                (owner.timestamps if owner else time_text_nodes).append((b, nm, desc))

    if len(group_composers) == 1:
        group_editor, group_send = group_composers[0]
        # Keep a verified composer pair together. A generic edit or submit
        # elsewhere in the page must not override the actual chat controls.
        if editor_el is None or "boss-chat-editor-input" not in _element_class_name(editor_el).split():
            editor_el, send_btn = group_editor, group_send
            editor_kind = "paired_composer"
        elif send_btn is None:
            send_btn = group_send
    elif len(group_composers) > 1:
        editor_el, send_btn, editor_kind = None, None, "ambiguous"

    # Fallback send button search if button label is rendered inside a child Text node
    if send_btn is None and editor_el is not None:
        send_btn = _find_clickable_node_matching(
            chat_doc_element,
            lambda txt, _n: txt == "发送",
            walker=walker,
            control_types=(CT_BUTTON, CT_GROUP),
        )

    diagnostics = {
        "selected_row_count": len(selected_rows),
        "chat_size": [doc_w, doc_h] if has_doc_bounds else [],
        "composer_regions": composer_regions,
        "composer_shapes": composer_shapes,
        "header_height": max(0, header_bottom - doc_y),
        "composer_matches": len(group_composers),
        "editor_kind": editor_kind,
        "has_send_control": send_btn is not None,
        "has_header_name": bool(header_name),
        "has_header_title": bool(header_job),
        "has_selected_row_title": bool((selected_conv or {}).get("job_title")),
        "title_source": title_source,
        "selected_identity_source": str((selected_conv or {}).get("identity_source") or "none"),
        "selected_identity_conflict_source": str((selected_conv or {}).get("identity_conflict_source") or ""),
        "same_header_identity_count": sum(
            bool(header_name and header_job and row.get("candidate_name") == header_name
                 and _chat_job_titles_compatible(str(row.get("job_title") or ""), header_job))
            for row in conversations
        ),
        "header_name": header_name or "",
        "header_name_masked": header_name or "",
    }
    if selected_conv is not None:
        if selected_conv.get("identity_ambiguous"):
            return {"ok": False, "reason": "conversation_identity_ambiguous", "chat_diagnostics": diagnostics}
        row_name = str(selected_conv.get("candidate_name") or "")
        row_job = str(selected_conv.get("job_title") or "")
        if (header_name and header_name != row_name) or (
            header_job and row_job and not _chat_job_titles_compatible(row_job, header_job)
        ):
            return {"ok": False, "reason": "conversation_selection_mismatch", "chat_diagnostics": diagnostics}
        if header_name == row_name and not header_job:
            header_job = row_job
            if header_job:
                diagnostics["title_source"] = "selected_row"

    if editor_el is None and not closed:
        if header_name or header_job or selected_conv is not None:
            ambiguous = len(group_composers) > 1
            return {
                "ok": False,
                "reason": "chat_editor_ambiguous" if ambiguous else "chat_editor_missing",
                "chat_diagnostics": diagnostics,
                "message": ("已打开会话，但检测到多个输入框，已跳过以免误发。" if ambiguous else
                            "已读到会话标题，但未识别到消息输入框。请检查聊天区域是否完整显示。"),
            }
        return {
            "ok": False,
            "reason": "no_open_chat_dialog",
            "chat_diagnostics": diagnostics,
            "message": "当前「消息」页未打开任何候选人聊天对话框，请先点击打开一个对话",
        }

    draft = _normalize_chat_editor_text(_read_chat_editor_raw(editor_el, walker=walker)) if _is_live_element(editor_el) else ""
    # Do not clear a possible human draft or retype into it when the provider
    # echoes SetValue but the contenteditable exposes only empty line breaks.
    draft_conflict = False
    if draft and _element_control_type(editor_el) == CT_GROUP:
        nodes = list(iter_raw_children(editor_el, walker))
        draft_conflict = bool(nodes) and all(_element_control_type(n) == CT_CUSTOM for n in nodes)

    # Extract ordered transcript messages (CSS-class-first, RawView list/geometry fallback)
    messages: list[dict[str, Any]] = []
    archive_messages: list[dict[str, Any]] = []
    all_messages: list[dict[str, Any]] = []
    all_message_bounds: list[dict[str, int] | None] = []
    all_message_orders: list[int] = []
    system_notices: list[dict[str, Any]] = []
    pane_left = doc_x + int(doc_w * 0.33) if has_doc_bounds else 0
    pane_right = doc_x + doc_w if has_doc_bounds else 1000
    raw_msg_containers, list_timestamps, history_box, transcript_node = _chat_message_rows(
        transcript, doc_b, header_bottom, _element_bounds(editor_el),
    )
    diagnostics["transcript_list_count"] = len(transcript.lists)
    diagnostics["message_row_count"] = len(raw_msg_containers)
    if (has_doc_bounds and history_box.get("width", 0) >= doc_w * 0.30
            and (history_box["x"] >= doc_x + doc_w * 0.30
                 or _chat_history_aligned(history_box, doc_b, _element_bounds(editor_el)))
            and history_box["x"] + history_box["width"] <= pane_right):
        pane_left = history_box["x"]
        pane_right = pane_left + history_box["width"]
    time_text_nodes.extend(list_timestamps)
    scan_order = {node_id: i for i, node_id in enumerate(sorted(transcript.order, key=transcript.order.__getitem__))}

    archive_bounds: list[dict[str, int] | None] = []
    archive_scan_orders: list[int] = []
    bubble_time_ids: set[int] = set()
    separator_candidates: list[dict[str, Any]] = []
    empty_body_skipped_count = 0
    msg_occ_counts: dict[tuple[str, str], int] = {}

    def _bounds_available(box: dict[str, int] | None) -> bool:
        return bool(box and box.get("width", 0) > 0 and box.get("height", 0) > 0)

    def _bounds_contains(outer: dict[str, int], inner: dict[str, int]) -> bool:
        if not (_bounds_available(outer) and _bounds_available(inner)):
            return False
        margin = 2
        return (
            inner["x"] >= outer["x"] - margin
            and inner["y"] >= outer["y"] - margin
            and inner["x"] + inner["width"] <= outer["x"] + outer["width"] + margin
            and inner["y"] + inner["height"] <= outer["y"] + outer["height"] + margin
        )

    for idx_m, m_node in enumerate(raw_msg_containers):
        if _element_is_offscreen(m_node):
            continue
        m_cls = set(_element_class_name(m_node).split())
        child_classes: set[str] = set()
        for ch in iter_raw_children(m_node, walker):
            child_classes.update(_element_class_name(ch).split())
        all_cls = m_cls | child_classes

        sub_texts: list[str] = []
        archive_texts: list[str] = []
        bubble_time_texts: list[str] = []
        has_delivery_tag = False
        bubble_delivery_status = ""
        card_classes = set(all_cls)
        text_bounds: list[dict[str, int]] = []
        possible_avatars: list[dict[str, int]] = []
        for sub in transcript.message_descendants(m_node):
            card_classes.update(_element_class_name(sub).split())
            kind = _element_control_type(sub)
            if kind == CT_IMAGE:
                image_bounds = _element_bounds(sub)
                w, h = image_bounds["width"], image_bounds["height"]
                if 0 < w <= (pane_right - pane_left) * 0.12 and w * 0.8 <= h <= w * 1.25:
                    possible_avatars.append(image_bounds)
            if kind == CT_TEXT:
                raw_text = _element_name(sub).strip()
                val = " ".join(raw_text.split())
                if not val:
                    continue
                norm_delivery = _normalize_bubble_delivery_status(val)
                if val in _CHAT_DELIVERY_META or norm_delivery:
                    has_delivery_tag = True
                    if norm_delivery:
                        bubble_delivery_status = norm_delivery
                    continue
                if _is_chat_time_text(val):
                    bubble_time_texts.append(val)
                    bubble_time_ids.add(id(sub))
                    continue
                m_pos = _CHAT_POSITION_CARD_RE.fullmatch(val)
                if m_pos:
                    continue
                sub_texts.append(val)
                archive_texts.append(raw_text)
                sb = _element_bounds(sub)
                if sb["width"] > 0:
                    text_bounds.append(sb)

        if not sub_texts:
            own_raw = _element_name(m_node).strip()
            own_t = " ".join(own_raw.split())
            if own_t and own_t not in _CHAT_DELIVERY_META:
                if _is_chat_time_text(own_t):
                    bubble_time_texts.append(own_t)
                    bubble_time_ids.add(id(m_node))
                else:
                    sub_texts = [own_t]
                    archive_texts = [own_raw]
                    mb = _element_bounds(m_node)
                    if mb["width"] > 0:
                        text_bounds.append(mb)
        body = "\n".join(sub_texts).strip()
        attachment = bool(card_classes & {"attachment-card", "resume-card", "file-card", "message-card-resume"}) or bool(
            re.search(
                r"(?:附件简历|在线简历|查看简历|点击查看简历|对方发送了简历|简历已发送|这是我的简历|\.(?:pdf|docx?|png|jpg)$)",
                body,
                re.I,
            )
        )
        exchange, ex_card_type, exchange_state = classify_exchange_card_text(body, card_classes)
        card_type = ""
        if exchange:
            card_type = ex_card_type
        elif attachment:
            card_type = "resume" if ("简历" in body or "resume-card" in card_classes) else "attachment"
        m_bounds = _element_bounds(m_node)
        container_order = scan_order.get(id(m_node), 10**9)
        if not body and not (attachment or exchange):
            if bubble_time_texts:
                separator_candidates.append({
                    "text": bubble_time_texts[0],
                    "bounds": m_bounds,
                    "order": container_order,
                })
            else:
                empty_body_skipped_count += 1
            continue

        # Determine role: system vs candidate vs recruiter
        if "item-system" in all_cls or "message-card-wrap" in all_cls or any(
            mk in body for mk in _CHAT_SYSTEM_NOTICE_MARKERS
        ):
            role = "system"
        elif "item-friend" in all_cls or ("figure" in child_classes and "item-myself" not in all_cls):
            role = "candidate"
        elif "item-myself" in all_cls or has_delivery_tag:
            role = "recruiter"
        elif has_doc_bounds and (text_bounds or ((attachment or exchange) and _bounds_available(m_bounds))):
            role_bounds = text_bounds or [m_bounds]
            left_edge = min(box["x"] for box in role_bounds)
            right_edge = max(box["x"] + box["width"] for box in role_bounds)
            top_edge = min(box["y"] for box in role_bounds)
            bottom_edge = max(box["y"] + box["height"] for box in role_bounds)
            avatar_sides = set()
            for box in possible_avatars:
                if box["y"] >= bottom_edge or box["y"] + box["height"] <= top_edge:
                    continue
                if box["x"] + box["width"] <= left_edge:
                    avatar_sides.add("candidate")
                elif box["x"] >= right_edge:
                    avatar_sides.add("recruiter")
            if len(avatar_sides) == 1:
                role = avatar_sides.pop()
            else:
                left_gap = abs(left_edge - pane_left)
                right_gap = abs(pane_right - right_edge)
                role = "recruiter" if right_gap + (pane_right - pane_left) * 0.06 < left_gap else "candidate"
        else:
            role = "candidate"

        if not body:
            empty_body_skipped_count += 1

        aid = _element_automation_id(m_node)
        native_id = _CHAT_MESSAGE_ID_RE.search(aid)
        sequence = _CHAT_MESSAGE_SEQ_RE.search(aid)
        internal_time_text = bubble_time_texts[0] if bubble_time_texts else ""
        parsed_internal = (
            _parse_chat_sent_time(internal_time_text, observed_dt) if internal_time_text else None
        )
        if parsed_internal is None:
            sent_state = "observed_only"
        elif parsed_internal["recognized"]:
            sent_state = "source_message"
        else:
            sent_state = "unknown"

        if role == "system" and not (attachment or exchange):
            # Keep a diagnostic signal for notice-only dialogs without changing
            # the outbox's sequence or adding a new kind to its wire format.
            system_notices.append({"role": "system", "kind": "system", "text": ""})
            if body:
                all_messages.append({
                    "id": f"aid:{aid}" if aid else f"sys-{len(all_messages)}-{hashlib.sha256(body.encode('utf-8')).hexdigest()[:10]}",
                    "native_id": native_id[1] if native_id else None,
                    "source_sequence": int(sequence[1]) if sequence else None,
                    "role": "system",
                    "kind": "system",
                    "card_type": "system_notice",
                    "text": body,
                    "card_text": body,
                    "sent_at_text": parsed_internal["sent_at_text"] if parsed_internal else None,
                    "sent_at": parsed_internal["sent_at"] if parsed_internal else None,
                    "sent_at_precision": parsed_internal["sent_at_precision"] if parsed_internal else "unknown",
                    "sent_time_state": sent_state,
                    "observed_at": observed_iso,
                })
                all_message_bounds.append(m_bounds if _bounds_available(m_bounds) else None)
                all_message_orders.append(container_order)
            continue

        message_kind = "contact_exchange" if exchange else "attachment" if attachment else "text"
        archive_entry = {
            "native_id": native_id[1] if native_id else None,
            "source_sequence": int(sequence[1]) if sequence else None,
            "role": role,
            "kind": message_kind,
            "card_type": card_type or ("text" if message_kind == "text" else message_kind),
            "exchange_state": exchange_state if exchange else None,
            "text": "\n".join(archive_texts) if message_kind == "text" else "",
            "card_text": body if message_kind != "text" else "",
            "sent_at_text": parsed_internal["sent_at_text"] if parsed_internal else None,
            "sent_at": parsed_internal["sent_at"] if parsed_internal else None,
            "sent_at_precision": parsed_internal["sent_at_precision"] if parsed_internal else "unknown",
            "sent_time_state": sent_state,
            "observed_at": observed_iso,
        }
        archive_messages.append(archive_entry)
        archive_bounds.append(m_bounds if _bounds_available(m_bounds) else None)
        archive_scan_orders.append(container_order)

        occ_body = body or card_type or message_kind
        occ_key = (role, _normalize_chat_editor_text(occ_body))
        occ_idx = msg_occ_counts.get(occ_key, 0)
        msg_occ_counts[occ_key] = occ_idx + 1
        msg_id = (
            f"aid:{aid}"
            if aid
            else f"msg-{occ_idx}-{hashlib.sha256(f'{role}:{message_kind}:{occ_key[1]}'.encode('utf-8')).hexdigest()[:12]}"
        )
        all_entry = {
            "id": msg_id,
            "native_id": native_id[1] if native_id else None,
            "source_sequence": int(sequence[1]) if sequence else None,
            "role": role,
            "kind": message_kind,
            "card_type": card_type or ("text" if message_kind == "text" else message_kind),
            "exchange_state": exchange_state if exchange else None,
            "delivery_status": bubble_delivery_status if role == "recruiter" else "",
            "text": body if message_kind == "text" else "",
            "card_text": body if message_kind != "text" else "",
            "sent_at_text": parsed_internal["sent_at_text"] if parsed_internal else None,
            "sent_at": parsed_internal["sent_at"] if parsed_internal else None,
            "sent_at_precision": parsed_internal["sent_at_precision"] if parsed_internal else "unknown",
            "sent_time_state": sent_state,
            "observed_at": observed_iso,
        }
        all_messages.append(all_entry)
        all_message_bounds.append(m_bounds if _bounds_available(m_bounds) else None)
        all_message_orders.append(container_order)
        if role == "system" or attachment or exchange or not body:
            continue

        messages.append(
            {
                "id": msg_id,
                "native_id": native_id[1] if native_id else None,
                "source_sequence": int(sequence[1]) if sequence else None,
                "role": role,
                "text": body,
                "kind": "text",
                "delivery_status": bubble_delivery_status if role == "recruiter" else "",
                "sent_at_text": parsed_internal["sent_at_text"] if parsed_internal else None,
                "sent_at": parsed_internal["sent_at"] if parsed_internal else None,
                "observed_at": observed_iso,
            }
        )

    # Time nodes sitting between bubbles (or in a time-only container) form a
    # separator bucket that governs subsequent bubbles in visual order.
    separators: list[dict[str, Any]] = list(separator_candidates)
    known_separator_keys = {
        (sep["text"], sep["bounds"].get("x", 0), sep["bounds"].get("y", 0))
        for sep in separators
        if isinstance(sep.get("bounds"), dict)
    }
    bubble_boxes = [box for box in archive_bounds if box is not None]
    for tb, time_text, time_node in time_text_nodes:
        if id(time_node) in bubble_time_ids:
            continue
        if any(_bounds_contains(box, tb) for box in bubble_boxes):
            continue
        key = (time_text, tb.get("x", 0), tb.get("y", 0))
        if key in known_separator_keys:
            continue
        known_separator_keys.add(key)
        separators.append({
            "text": time_text,
            "bounds": tb,
            "order": scan_order.get(id(time_node), 10**9),
        })
    separators.sort(
        key=lambda sep: (
            sep["bounds"]["y"] if _bounds_available(sep.get("bounds")) else 10**9,
            sep["bounds"]["x"] if _bounds_available(sep.get("bounds")) else 10**9,
            int(sep.get("order") or 0),
        )
    )
    def _apply_separator_times(
        entries: list[dict[str, Any]],
        bounds_list: list[dict[str, int] | None],
        orders_list: list[int],
    ) -> None:
        for entry, mb, m_order in zip(entries, bounds_list, orders_list):
            if entry.get("sent_time_state") != "observed_only":
                continue
            chosen: dict[str, Any] | None = None
            if _bounds_available(mb):
                preceding = [
                    sep for sep in separators
                    if _bounds_available(sep.get("bounds")) and sep["bounds"]["y"] <= mb["y"]
                ]
                if not preceding:
                    preceding = [
                        sep for sep in separators
                        if not _bounds_available(sep.get("bounds")) and int(sep.get("order") or 0) < m_order
                    ]
                if preceding:
                    chosen = max(
                        preceding,
                        key=lambda sep: (
                            sep["bounds"]["y"] if _bounds_available(sep.get("bounds")) else -1,
                            int(sep.get("order") or 0),
                        ),
                    )
            else:
                preceding = [sep for sep in separators if int(sep.get("order") or 0) < m_order]
                if preceding:
                    chosen = max(preceding, key=lambda sep: int(sep.get("order") or 0))
            if chosen is None:
                continue
            parsed_separator = _parse_chat_sent_time(chosen["text"], observed_dt)
            entry["sent_at_text"] = parsed_separator["sent_at_text"]
            entry["sent_at"] = parsed_separator["sent_at"]
            entry["sent_at_precision"] = parsed_separator["sent_at_precision"]
            entry["sent_time_state"] = "source_separator" if parsed_separator["recognized"] else "unknown"

    _apply_separator_times(archive_messages, archive_bounds, archive_scan_orders)
    _apply_separator_times(all_messages, all_message_bounds, all_message_orders)
    by_msg_id = {entry["id"]: entry for entry in all_messages if entry.get("id")}
    for msg in messages:
        matched_entry = by_msg_id.get(msg.get("id"))
        if matched_entry is not None:
            msg["sent_at_text"] = matched_entry.get("sent_at_text")
            msg["sent_at"] = matched_entry.get("sent_at")

    candidate_name = " ".join(header_name.split()).strip()
    job_title = " ".join(header_job.split()).strip()
    source_candidate_name, source_name_masked = _chat_source_name_metadata(candidate_name)
    source_job_title, job_title_truncated = _chat_source_job_metadata(job_title)
    selected_candidate_id = str((selected_conv or {}).get("native_candidate_id") or "").strip()
    if selected_candidate_id:
        candidate_ids.add(selected_candidate_id)
    if selected_geek_id := str((selected_conv or {}).get("native_geek_id") or "").strip():
        pane_geek_ids.add(selected_geek_id)
    native_candidate_id = next(iter(candidate_ids)) if len(candidate_ids) == 1 else ""
    row_id = str((selected_conv or {}).get("conversation_id") or "")
    row_base_id = str((selected_conv or {}).get("identity_base_id") or "")
    native_conv_id = str((selected_conv or {}).get("native_conversation_id") or "")
    pane_native_conv_id = next(iter(pane_conversation_ids)) if len(pane_conversation_ids) == 1 else ""
    pane_conversation_conflict = len(pane_conversation_ids) > 1 or bool(
        native_conv_id and pane_native_conv_id and native_conv_id != pane_native_conv_id
    )
    conv_id = ""
    if candidate_name and job_title:
        if row_id.startswith("boss-conv-"):
            conv_id = row_id
        else:
            conv_id = row_base_id or _make_chat_conversation_id(candidate_name, job_title)
    last_recruiter_delivery_status = ""
    dialogue_tail = [
        m for m in (messages or all_messages)
        if m.get("role") in ("candidate", "recruiter")
        and (str(m.get("text") or "").strip() or str(m.get("card_text") or "").strip())
    ]
    if dialogue_tail and dialogue_tail[-1].get("role") == "recruiter":
        last_recruiter_delivery_status = str(dialogue_tail[-1].get("delivery_status") or "")
    return {
        "ok": True,
        "reason": "ok",
        "conversation_id": conv_id,
        "native_conversation_id": native_conv_id,
        "pane_native_conversation_id": pane_native_conv_id,
        "native_account_id": next(iter(account_ids)) if len(account_ids) == 1 else "",
        "native_candidate_id": native_candidate_id,
        "native_identity_conflict": (
            len(account_ids) > 1 or len(candidate_ids) > 1 or len(pane_geek_ids) > 1
            or pane_conversation_conflict
            or bool((selected_conv or {}).get("native_identity_conflict"))
        ),
        "native_geek_id": next(iter(pane_geek_ids)) if len(pane_geek_ids) == 1 else "",
        "archive_messages": archive_messages or system_notices,
        "empty_body_skipped_count": empty_body_skipped_count,
        "selected_row_id": row_id,
        "selected_row_native_candidate_id": selected_candidate_id,
        "selected_row_followup_state": str((selected_conv or {}).get("followup_state") or ""),
        "last_recruiter_delivery_status": last_recruiter_delivery_status,
        "chat_diagnostics": diagnostics,
        "candidate_name": candidate_name,
        "source_candidate_name": source_candidate_name,
        "source_name_masked": source_name_masked,
        "candidate_gender": gender,
        "job_title": job_title,
        "source_job_title": source_job_title,
        "job_title_truncated": job_title_truncated,
        "observed_at": observed_iso,
        "closed": closed,
        "draft": draft,
        "draft_conflict": draft_conflict,
        "messages": messages,
        "all_messages": all_messages,
        "_transcript_node": transcript_node,
        "editor_element": editor_el,
        "send_button": send_btn,
    }


# ------------------------------------------------------------------ Full-History Merge & Exchange Toolbar Helpers

_EXCHANGE_REQUEST_CARD_RE = re.compile(
    r"(?:我想要和您交换(?:微信|电话|手机号|简历|联系方式).*?(?:您是否同意|是否同意)|"
    r"(?:对方|候选人|TA|ta|我)?(?:想要|想|希望)?(?:和您|与您|跟您)?(?:请求|申请)?交换(?:微信|电话|手机号|简历|联系方式).*?(?:您是否同意|是否同意|拒绝\s*同意|同意\s*拒绝)|"
    r"(?:对方|候选人).{0,16}(?:发送|发给您).{0,6}简历.{0,12}(?:是否同意|是否接收))",
    re.S | re.I,
)
_EXCHANGE_RESULT_CARD_RE = re.compile(
    r"(?:\[交换(?:微信|电话|手机号|简历)\]|"
    r"复制(?:微信号|手机号|电话号码)|"
    r"(?:的微信号|的手机号|的手机号码)\s*[:：]?|"
    r"交换(?:微信|电话|手机号|简历)(?:成功|已同意|已完成)|"
    r"(?:已同意|同意了)(?:对方|您)?(?:的)?交换(?:微信|电话|手机号|简历)|"
    r"点击查看(?:附件)?简历|查看附件简历|对方(?:已)?发送了?(?:一份)?(?:附件)?简历|简历已(?:接收|发送|交换)|拨打电话)",
    re.S | re.I,
)
_EXCHANGE_SENT_CARD_RE = re.compile(
    r"(?:(?:对方|我)?(?:请求|申请)交换(?:微信|电话|手机号|简历)|"
    r"交换(?:微信|电话|手机号|简历)已发送|"
    r"(?:同意|拒绝)交换(?:微信|电话|手机号|简历))",
    re.S | re.I,
)


def classify_exchange_card_text(
    body: str,
    card_classes: set[str] | frozenset[str] = frozenset(),
) -> tuple[bool, str, str]:
    """Classify BOSS contact-exchange request/result/sent cards.

    Returns ``(is_exchange_card, card_type, exchange_state)`` where ``exchange_state`` is
    one of ``"exchanged"``, ``"request"``, ``"sent"``, ``"card"``, or ``""``.
    """
    text = str(body or "").strip()
    has_exchange_cls = bool(set(card_classes) & {"exchange-card", "exchange-contact-card", "contact-exchange-card"})
    is_result = bool(text and _EXCHANGE_RESULT_CARD_RE.search(text))
    is_request = bool(text and _EXCHANGE_REQUEST_CARD_RE.search(text))
    is_sent = bool(text and _EXCHANGE_SENT_CARD_RE.search(text))
    is_exchange = has_exchange_cls or is_result or is_request or is_sent
    if not is_exchange:
        return False, "", ""
    if "微信" in text:
        card_type = "wechat_exchange"
    elif "电话" in text or "手机" in text:
        card_type = "phone_exchange"
    elif "简历" in text:
        card_type = "resume_exchange"
    else:
        card_type = "contact_exchange"
    if is_result:
        exchange_state = "exchanged"
    elif is_request:
        exchange_state = "request"
    elif is_sent:
        exchange_state = "sent"
    else:
        exchange_state = "card"
    return True, card_type, exchange_state


EXCHANGE_TOOLBAR_LABELS: dict[str, tuple[str, ...]] = {
    "wechat": ("换微信", "微信号", "交换微信"),
    "phone": ("换电话", "换手机", "手机号", "交换电话", "交换手机"),
    "resume": ("求简历", "要简历", "索要简历", "交换简历"),
}
EXCHANGE_CONFIRM_DIALOG_PATTERNS: dict[str, tuple[str, ...]] = {
    "wechat": ("确定与对方交换微信", "是否与对方交换微信", "与对方交换微信", "交换微信吗"),
    "phone": ("确定与对方交换电话", "确定与对方交换手机", "确定与对方交换手机号", "是否与对方交换电话", "交换电话吗", "交换手机吗"),
    "resume": ("确定与对方交换简历", "确定向对方求简历", "是否向对方求简历", "交换简历吗", "求简历吗"),
}
EXCHANGE_BLOCKED_TOAST_PATTERNS: tuple[str, ...] = (
    "今日交换次数已用完",
    "交换次数已达上限",
    "交换权益不足",
    "暂不支持交换",
    "对方回复后才可交换",
    "对方未回复前无法交换",
    "已发送过交换",
    "请勿重复发送",
)


def _find_chat_transcript_scroller(node: Any, *, walker: Any = None) -> Any:
    """Resolve UIA ScrollPattern on the chat transcript container or its close ancestor/descendant."""
    if not _is_live_element(node):
        return None
    cur = node
    for _ in range(4):
        if not _is_live_element(cur):
            break
        pat = _vertical_scroll_pattern(cur)
        if pat is not None:
            return pat
        if walker is None:
            break
        try:
            parent = walker.GetParentElement(cur)
            if parent is None or _element_control_type(parent) in (CT_DOCUMENT, CT_WINDOW):
                break
            cur = parent
        except Exception:
            break
    for child in iter_raw_children(node, walker)[:6]:
        pat = _vertical_scroll_pattern(child)
        if pat is not None:
            return pat
    return None


def _chat_merge_key(item: dict[str, Any], *, include_time: bool = True) -> tuple[Any, ...]:
    nid = str(item.get("native_id") or "").strip()
    if nid:
        return ("native", nid)
    role = str(item.get("role") or "")
    kind = str(item.get("kind") or "text")
    body = _normalize_chat_editor_text(str(item.get("text") or item.get("card_text") or ""))
    if include_time:
        return ("content", role, kind, body, str(item.get("sent_at_text") or ""))
    return ("content", role, kind, body)


def _enrich_merged_message(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = dict(existing)
    for field in ("sent_at", "sent_at_text", "sent_at_precision", "sent_time_state", "native_id", "source_sequence", "card_text", "card_type", "delivery_status"):
        if not merged.get(field) and incoming.get(field):
            merged[field] = incoming[field]
    return merged


def merge_chat_message_lists(older: list[dict[str, Any]], newer: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Chronologically merge two overlapping message slices while preserving genuine repeated turns."""
    if not older:
        return [dict(m) for m in (newer or [])]
    if not newer:
        return [dict(m) for m in (older or [])]

    acc = [dict(m) for m in older]
    inc = [dict(m) for m in newer]

    acc_native_idx = {
        str(m.get("native_id")): i
        for i, m in enumerate(acc)
        if str(m.get("native_id") or "").strip()
    }
    matched_positions = [
        (acc_native_idx[str(m.get("native_id"))], j)
        for j, m in enumerate(inc)
        if str(m.get("native_id") or "").strip() in acc_native_idx
    ]
    if matched_positions:
        for ai, ij in matched_positions:
            acc[ai] = _enrich_merged_message(acc[ai], inc[ij])
        last_matched_inc = max(ij for _, ij in matched_positions)
        seen_native = set(acc_native_idx.keys())
        for m in inc[last_matched_inc + 1 :]:
            nid = str(m.get("native_id") or "").strip()
            if nid and nid in seen_native:
                continue
            if nid:
                seen_native.add(nid)
            acc.append(m)
        return acc

    for include_time in (True, False):
        acc_keys = [_chat_merge_key(m, include_time=include_time) for m in acc]
        inc_keys = [_chat_merge_key(m, include_time=include_time) for m in inc]
        max_k = min(len(acc_keys), len(inc_keys))
        overlap = 0
        for k in range(max_k, 0, -1):
            if acc_keys[-k:] == inc_keys[:k]:
                overlap = k
                break
        if overlap > 0:
            for offset in range(overlap):
                ai = len(acc) - overlap + offset
                acc[ai] = _enrich_merged_message(acc[ai], inc[offset])
            acc.extend(inc[overlap:])
            return acc
        if len(inc_keys) <= len(acc_keys):
            for start in range(len(acc_keys) - len(inc_keys), -1, -1):
                if acc_keys[start : start + len(inc_keys)] == inc_keys:
                    for offset in range(len(inc_keys)):
                        acc[start + offset] = _enrich_merged_message(acc[start + offset], inc[offset])
                    return acc

    acc.extend(inc)
    return acc


def merge_chat_dialog_snapshots(snapshots: list[dict[str, Any]]) -> dict[str, Any]:
    """Merge chronological dialog snapshots (oldest first, newest last) into one full dialog."""
    valid = [s for s in (snapshots or []) if isinstance(s, dict) and s.get("ok")]
    if not valid:
        return dict(snapshots[-1]) if snapshots else {"ok": False, "reason": "no_valid_snapshots"}
    latest = dict(valid[-1])
    if len(valid) == 1:
        latest.setdefault("history_scrolled", False)
        latest.setdefault("history_scroll_steps", 0)
        return latest

    merged_messages: list[dict[str, Any]] = []
    merged_archive: list[dict[str, Any]] = []
    merged_all: list[dict[str, Any]] = []
    for snap in valid:
        merged_messages = merge_chat_message_lists(merged_messages, list(snap.get("messages") or []))
        merged_archive = merge_chat_message_lists(merged_archive, list(snap.get("archive_messages") or []))
        merged_all = merge_chat_message_lists(merged_all, list(snap.get("all_messages") or []))

    latest["messages"] = merged_messages
    latest["archive_messages"] = merged_archive
    latest["all_messages"] = merged_all
    merged_tail = [
        m for m in (merged_messages or merged_all)
        if m.get("role") in ("candidate", "recruiter")
        and (str(m.get("text") or "").strip() or str(m.get("card_text") or "").strip())
    ]
    if merged_tail and merged_tail[-1].get("role") == "recruiter":
        latest["last_recruiter_delivery_status"] = str(
            merged_tail[-1].get("delivery_status") or latest.get("last_recruiter_delivery_status") or ""
        )
    else:
        latest["last_recruiter_delivery_status"] = ""
    latest["history_scrolled"] = True
    latest["history_scroll_steps"] = len(valid) - 1
    return latest


def _is_exchange_node_disabled(node: Any) -> bool:
    try:
        enabled = _element_prop(node, "CurrentIsEnabled", True)
        if enabled is False:
            return True
    except Exception:
        pass
    cls = _element_class_name(node).lower()
    if any(tok in cls.split() for tok in ("disabled", "is-disabled", "btn-disabled", "unable", "invalid")):
        return True
    aria = str(_element_prop(node, "CurrentAriaProperties", "")).lower()
    if "disabled=true" in aria:
        return True
    return False


def _match_exchange_button_kind(label: str) -> tuple[str, int] | None:
    clean = " ".join(str(label or "").split()).strip()
    if not clean or len(clean) > 16:
        return None
    for kind, aliases in EXCHANGE_TOOLBAR_LABELS.items():
        for priority, alias in enumerate(aliases):
            if clean == alias:
                return kind, priority
            if clean.startswith(alias):
                suffix = clean[len(alias) :].strip()
                if re.fullmatch(r"[（(]?\d{1,3}\+?[)）]?", suffix):
                    return kind, priority + 10
    return None


def extract_chat_exchange_buttons(
    chat_doc_element: Any,
    *,
    walker: Any = None,
) -> dict[str, dict[str, Any]]:
    """Locate visible BOSS chat toolbar exchange buttons (wechat/phone/resume), excluding message bubbles."""
    if not _is_live_element(chat_doc_element):
        return {}
    doc_b = _element_bounds(chat_doc_element)
    doc_x, doc_y = doc_b["x"], doc_b["y"]
    doc_w = max(1, doc_b["width"])
    has_doc_bounds = doc_b["width"] > 0 and doc_b["height"] > 0

    def _skip_transcript(node: Any) -> bool:
        if _element_is_offscreen(node):
            return True
        cls = set(_element_class_name(node).split())
        if cls & (_CHAT_BUBBLE_CLASSES | _CHAT_CONTACT_ROW_OR_LIST_CLASSES | {"chat-message-list"}):
            return True
        if _declared_chat_history(node):
            return True
        return False

    candidates: dict[str, list[tuple[tuple[int, int, int], dict[str, Any]]]] = {}
    for desc in iter_raw_descendants(chat_doc_element, walker=walker, max_nodes=1800, skip_subtree=_skip_transcript):
        if _element_is_offscreen(desc):
            continue
        ct = _element_control_type(desc)
        if ct not in (CT_BUTTON, CT_HYPERLINK, CT_GROUP, CT_TEXT):
            continue
        nm = " ".join(_element_name(desc).split()).strip()
        if not nm:
            continue
        matched = _match_exchange_button_kind(nm)
        if matched is None:
            continue
        kind, alias_priority = matched
        b = _element_bounds(desc)
        if has_doc_bounds and b["width"] > 0 and b["height"] > 0:
            rel_x = (b["x"] - doc_x) / doc_w
            if rel_x < 0.25:
                continue
        ct_rank = {CT_BUTTON: 0, CT_HYPERLINK: 1, CT_GROUP: 2, CT_TEXT: 3}.get(ct, 4)
        area = max(0, b["width"]) * max(0, b["height"])
        disabled = _is_exchange_node_disabled(desc)
        if not disabled and walker is not None:
            with contextlib.suppress(Exception):
                parent = walker.GetParentElement(desc)
                if parent is not None and _is_exchange_node_disabled(parent):
                    disabled = True
        candidates.setdefault(kind, []).append(
            (
                (alias_priority, ct_rank, -area),
                {
                    "kind": kind,
                    "label": nm,
                    "enabled": not disabled,
                    "bounds": b,
                    "element": desc,
                },
            )
        )

    out: dict[str, dict[str, Any]] = {}
    for kind, items in candidates.items():
        items.sort(key=lambda pair: pair[0])
        out[kind] = items[0][1]
    return out
