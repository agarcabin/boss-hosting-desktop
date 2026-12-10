#!/usr/bin/env python3
"""Gate 0 read-only probe for BOSS Zhipin official Electron client.

Strictly read-only & privacy-safe:
- Zero clicks, zero Invoke/DoDefaultAction, zero focus stealing, zero keyboard/mouse input.
- Zero candidate PII written to stdout, logs, or files (strict UI-label allowlist + URL sanitization).
- Zero screenshot images saved to disk (in-memory GDI pixel statistics only).
- Zero UAC prompts during toolchain audit.

Usage:
    python tools/gate0_probe_boss_electron.py [--no-wake] [--wake-timeout 5.0] [--ax-timeout 2.0]
"""
from __future__ import annotations

import argparse
import collections
import ctypes
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


# ------------------------------------------------------------------ vendor comtypes discovery

def _ensure_comtypes() -> str:
    """Locate comtypes from current environment or sibling/known _vendor directories."""
    try:
        import comtypes  # noqa: F401
        return "env"
    except ImportError:
        pass

    repo_root = Path(__file__).resolve().parents[1]
    home = Path.home()
    candidates: list[Path] = []
    env_vendor = os.environ.get("BOSS_VENDOR_DIR", "").strip()
    if env_vendor:
        candidates.append(Path(env_vendor))
    candidates.extend([
        repo_root / "engine" / "_vendor",
        repo_root / "scripts" / "_vendor",
        repo_root / "tools" / "_vendor",
        home / ".codex" / "skills" / "boss-recruiting" / "scripts" / "_vendor",
        home / "Documents" / "ChatGPT" / "招呼托管系统" / "scripts" / "_vendor",
    ])
    for path in candidates:
        if (path / "comtypes").is_dir():
            sys.path.insert(0, str(path))
            return str(path)
    raise RuntimeError(
        "comtypes_not_found: set BOSS_VENDOR_DIR to a directory containing comtypes"
    )


VENDOR_SOURCE = _ensure_comtypes()
import comtypes  # noqa: E402
import comtypes.client  # noqa: E402

try:
    import comtypes.gen.UIAutomationClient as U  # noqa: E402
except ImportError:
    comtypes.client.GetModule("UIAutomationCore.dll")
    import comtypes.gen.UIAutomationClient as U  # noqa: E402


# ------------------------------------------------------------------ Win32 / UIA3 constants

SCOPE_CHILDREN = 2
SCOPE_DESCENDANTS = 4

P_CONTROL_TYPE = 30003
P_LOCALIZED_CONTROL_TYPE = 30004
P_NAME = 30005
P_AUTOMATION_ID = 30011
P_CLASS_NAME = 30012
P_HELP_TEXT = 30013
P_IS_CONTROL = 30016
P_IS_CONTENT = 30017
P_ITEM_TYPE = 30021
P_IS_OFFSCREEN = 30022
P_ITEM_STATUS = 30026
P_VALUE_PROP = 30045
P_ARIA_ROLE = 30101
P_ARIA_PROPERTIES = 30102

CT_BUTTON = 50000
CT_COMBOBOX = 50003
CT_EDIT = 50004
CT_HYPERLINK = 50005
CT_IMAGE = 50006
CT_LIST_ITEM = 50007
CT_LIST = 50008
CT_MENU = 50009
CT_MENU_ITEM = 50011
CT_TAB = 50018
CT_TAB_ITEM = 50019
CT_TEXT = 50020
CT_CUSTOM = 50025
CT_GROUP = 50026
CT_DOCUMENT = 50030
CT_WINDOW = 50032
CT_PANE = 50033

CONTROL_TYPE_NAMES = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
}

PAT_INVOKE = 10000
PAT_VALUE = 10002
PAT_SCROLL = 10004
PAT_EXPAND_COLLAPSE = 10005
PAT_SELECTION_ITEM = 10010
PAT_TEXT = 10014
PAT_TOGGLE = 10015
PAT_SCROLL_ITEM = 10017
PAT_LEGACY = 10018

DWMWA_EXTENDED_FRAME_BOUNDS = 9
MONITOR_DEFAULTTONEAREST = 2
MDT_EFFECTIVE_DPI = 0
PW_RENDERFULLCONTENT = 2
SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
BI_RGB = 0
DIB_RGB_COLORS = 0
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 0x00000002

# Web contract regexes from existing uia3_engine.py + Electron client routes
WEB_DOC_URL_RE = re.compile(
    r"^https://www\.zhipin\.com/web/(chat/recommend|client/recommend|frame/(recommend|c-resume)/)"
)
WEB_RECOMMENDATION_URL_RE = re.compile(
    r"^https://www\.zhipin\.com/web/(?:chat|client)/recommend(?:[/?#]|$)"
)
WEB_CLIENT_ROUTE_RE = re.compile(r"^https://www\.zhipin\.com/web/client(?:/|$)")
WEB_ANY_BOSS_RE = re.compile(r"^https://www\.zhipin\.com(?:/|$)")

# Web contract selectors from uia3_engine.py & combined_reply/session.py
WEB_CONTRACT_CLASSES = (
    # Recommendation & resume (uia3_engine.py)
    "card-item",
    "candidate-card-wrap",
    "card-inner",
    "has-viewed",
    "anonymous-geek-guide-card",
    "anonymous-geek-guide-list-wrapper",
    "lib-standard-resume",
    "boss-layer__lock-scroll",
    "resumeGreet",
    "dialog-footer",
    "turn-btn next",
    "turn-btn",
    "close-btn",
    "boss-popup__close",
    "job-select",
    "job-name",
    "position-select",
    "selected-job",
    # Chat / auto-reply (combined_reply/session.py & native_uia.py)
    "user-list b-scroll-stable",
    "user-list",
    "geek-item-wrap",
    "conversation-main",
    "message-item",
    "message-card-wrap",
    "item-system",
    "position-name",
    "name-container",
    "boss-chat-editor-input",
    "submit",
    "chat-label-item",
)

# Strict allowlist of generic BOSS UI / navigation / login strings (zero PII)
SAFE_UI_LABELS = frozenset({
    # App & top/left navigation
    "BOSS直聘",
    "首页",
    "工作台",
    "职位",
    "职位管理",
    "推荐",
    "推荐牛人",
    "搜索",
    "搜索牛人",
    "沟通",
    "消息",
    "牛人",
    "牛人管理",
    "面试",
    "面试日程",
    "道具",
    "商城",
    "道具商城",
    "数据",
    "数据分析",
    "团队",
    "公司",
    "我的",
    "个人中心",
    "设置",
    "帮助",
    "客服",
    "通知",
    "公告",
    "权益",
    "直豆",
    "下载",
    "刷新",
    "返回",
    "前进",
    "最小化",
    "最大化",
    "还原",
    "关闭",
    "关闭窗口",
    "账号",
    "安全中心",
    "意见反馈",
    "快捷键",
    "退出登录",
    # Recommendation & resume actions / filters / platform status badges
    "打招呼",
    "继续沟通",
    "继续打招呼",
    "立即沟通",
    "收藏",
    "取消收藏",
    "不合适",
    "举报",
    "筛选",
    "更多筛选",
    "筛选条件",
    "清空",
    "重置",
    "全部职位",
    "在招职位",
    "全部",
    "最新",
    "活跃",
    "新牛人",
    "精选",
    "学历",
    "经验",
    "院校",
    "薪资",
    "年龄",
    "性别",
    "活跃度",
    "求职意向",
    "牛人关键词",
    "在线",
    "刚刚活跃",
    "今日活跃",
    "3日内活跃",
    "本周活跃",
    "本月活跃",
    "近半年活跃",
    "已查看",
    "未查看",
    "已沟通",
    "已沟通过",
    "已招呼",
    "已收藏",
    "查看简历",
    "展开",
    "收起",
    "同事沟通进度",
    "经历概览",
    "牛人简历",
    "在线简历",
    "附件简历",
    "上一位",
    "下一位",
    "加载中",
    "点击加载更多",
    "没有更多了",
    "没有更多推荐牛人了",
    "没有更多候选人了",
    "没有更多牛人了",
    "暂无推荐牛人",
    "暂无符合条件的牛人",
    "没有符合条件的牛人",
    # Chat / reply controls
    "未读",
    "仅看未读",
    "新招呼",
    "沟通中",
    "已约面",
    "待处理",
    "发送",
    "submit",
    "常用语",
    "求简历",
    "换电话",
    "换微信",
    "约面试",
    "置顶",
    "确定",
    "确认",
    "取消",
    "OK",
    # Login / QR / auth screens
    "登录",
    "立即登录",
    "登录/注册",
    "扫码登录",
    "APP扫码登录",
    "微信扫码登录",
    "手机扫码登录",
    "手机号登录",
    "短信登录",
    "验证码登录",
    "密码登录",
    "发送验证码",
    "获取验证码",
    "我要招聘",
    "我要找工作",
    "BOSS直聘APP扫码登录",
    "刷新二维码",
    "重新加载",
    "二维码已失效",
    "请使用BOSS直聘APP扫码登录",
})

LOGIN_HINT_LABELS = frozenset({
    "登录",
    "立即登录",
    "登录/注册",
    "扫码登录",
    "APP扫码登录",
    "微信扫码登录",
    "手机扫码登录",
    "手机号登录",
    "短信登录",
    "验证码登录",
    "密码登录",
    "发送验证码",
    "获取验证码",
    "BOSS直聘APP扫码登录",
    "刷新二维码",
    "二维码已失效",
    "请使用BOSS直聘APP扫码登录",
})

WORKBENCH_HINT_LABELS = frozenset({
    "推荐牛人",
    "搜索牛人",
    "职位管理",
    "沟通",
    "牛人管理",
    "打招呼",
    "继续沟通",
    "同事沟通进度",
    "工作台",
})


# ------------------------------------------------------------------ Win32 ctypes declarations

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
shcore = ctypes.WinDLL("shcore", use_last_error=True)


def _enable_dpi_awareness() -> None:
    try:
        shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        pass
    try:
        user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except Exception:
        pass


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]

    def to_dict(self) -> dict[str, int]:
        return {
            "left": int(self.left),
            "top": int(self.top),
            "right": int(self.right),
            "bottom": int(self.bottom),
            "width": int(self.right - self.left),
            "height": int(self.bottom - self.top),
        }


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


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
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


# Configure Win32 signatures
kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = wintypes.BOOL
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = wintypes.BOOL
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.IsZoomed.argtypes = [wintypes.HWND]
user32.IsZoomed.restype = wintypes.BOOL
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetClientRect.restype = wintypes.BOOL
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFOEXW)]
user32.GetMonitorInfoW.restype = wintypes.BOOL
user32.GetDpiForWindow.argtypes = [wintypes.HWND]
user32.GetDpiForWindow.restype = wintypes.UINT
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
user32.PrintWindow.restype = wintypes.BOOL

dwmapi.DwmGetWindowAttribute.argtypes = [
    wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD
]
dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

shcore.GetDpiForMonitor.argtypes = [
    wintypes.HMONITOR, ctypes.c_int,
    ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT)
]
shcore.GetDpiForMonitor.restype = ctypes.c_long

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.BitBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD
]
gdi32.BitBlt.restype = wintypes.BOOL
gdi32.GetDIBits.argtypes = [
    wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
    ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT
]
gdi32.GetDIBits.restype = ctypes.c_int


# ------------------------------------------------------------------ Sanitization helpers

def sanitize_url(raw_url: str) -> dict[str, Any]:
    """Strip query/fragment and mask ID/token-like path segments."""
    if not raw_url:
        return {"present": False, "pattern": "", "has_query": False, "has_fragment": False}
    try:
        parts = urlsplit(raw_url)
    except Exception:
        return {"present": True, "pattern": "<unparseable-url>", "has_query": False, "has_fragment": False}

    scheme = (parts.scheme or "").lower()
    netloc = (parts.netloc or "").lower()
    if "@" in netloc:
        netloc = "<redacted>@" + netloc.split("@", 1)[1]

    raw_path = parts.path or ""
    if scheme == "file":
        # Avoid leaking local user directory names in file:// URLs
        segs = [s for s in raw_path.replace("\\", "/").split("/") if s]
        tail = "/".join(segs[-3:]) if len(segs) > 3 else "/".join(segs)
        pattern = f"file:///<path>/{tail}" if len(segs) > 3 else f"file:///{tail}"
    else:
        masked_segs: list[str] = []
        for seg in raw_path.split("/"):
            if not seg:
                masked_segs.append("")
                continue
            if re.fullmatch(r"\d+", seg):
                masked_segs.append("<num>")
            elif len(seg) >= 16 and re.fullmatch(r"[A-Za-z0-9_~.-]+", seg):
                masked_segs.append("<id>")
            elif re.fullmatch(r"[0-9a-fA-F-]{12,}", seg):
                masked_segs.append("<hex>")
            else:
                masked_segs.append(seg)
        norm_path = "/".join(masked_segs)
        pattern = f"{scheme}://{netloc}{norm_path}" if netloc else f"{scheme}:{norm_path}"

    fragment_route = ""
    if parts.fragment:
        hash_path = parts.fragment.split("?", 1)[0]
        hash_segs = []
        for seg in hash_path.split("/"):
            if not seg:
                hash_segs.append("")
            elif re.fullmatch(r"\d+", seg):
                hash_segs.append("<num>")
            elif len(seg) >= 16 and re.fullmatch(r"[A-Za-z0-9_~.-]+", seg):
                hash_segs.append("<id>")
            elif re.fullmatch(r"[0-9a-fA-F-]{12,}", seg):
                hash_segs.append("<hex>")
            elif re.fullmatch(r"[A-Za-z0-9_.-]+", seg):
                hash_segs.append(seg)
            else:
                hash_segs.append("<redacted>")
        fragment_route = "#" + "/".join(hash_segs)

    return {
        "present": True,
        "scheme": scheme,
        "host": netloc,
        "pattern": pattern + fragment_route,
        "base_pattern": pattern,
        "fragment_route": fragment_route,
        "has_query": bool(parts.query) or ("?" in (parts.fragment or "")),
        "has_fragment": bool(parts.fragment),
        "matches_web_doc_url_re": bool(WEB_DOC_URL_RE.match(raw_url)),
        "matches_web_recommend_re": bool(WEB_RECOMMENDATION_URL_RE.match(raw_url)),
        "matches_web_any_boss_re": bool(WEB_ANY_BOSS_RE.match(raw_url)),
    }


def sanitize_label(text: str) -> str | None:
    """Return text ONLY if it is in the strict generic BOSS UI label allowlist."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return None
    if cleaned in SAFE_UI_LABELS:
        return cleaned
    # Allow compact generic matches like "筛选·2" or "BOSS直聘 - 推荐牛人"
    if re.fullmatch(r"筛选(?:条件)?(?:\s*[·•:：]\s*\d+)?", cleaned):
        return cleaned
    if cleaned.startswith("BOSS直聘") and len(cleaned) <= 24:
        suffix = cleaned[len("BOSS直聘"):].strip(" -—|")
        if not suffix or suffix in SAFE_UI_LABELS:
            return cleaned
    return None


def sanitize_window_title(title: str) -> str:
    """Keep generic BOSS app titles; redact anything that might include account/candidate text."""
    cleaned = (title or "").strip()
    if not cleaned:
        return ""
    allowed = sanitize_label(cleaned)
    if allowed is not None:
        return allowed
    if "BOSS直聘" in cleaned:
        return f"BOSS直聘 (+redacted len={len(cleaned)})"
    return f"<redacted len={len(cleaned)}>"


def sanitize_class_name(cls: str) -> str:
    """Keep ASCII CSS/Win32 class tokens; mask any suspicious non-ASCII or long random tokens."""
    if not cls:
        return ""
    tokens = []
    for tok in cls.strip().split():
        if not re.fullmatch(r"[A-Za-z0-9_:-]+", tok):
            tokens.append("<non-ascii-token>")
        elif len(tok) > 48:
            tokens.append(tok[:24] + "...<long>")
        else:
            tokens.append(tok)
    return " ".join(tokens)


def sanitize_automation_id(aid: str) -> str:
    """Keep structural AutomationId prefix while masking long candidate/session IDs."""
    if not aid:
        return ""
    cleaned = aid.strip()
    m = re.match(r"^(geek|candidate|resume|chat|user|msg)[-_]([A-Za-z0-9_-]{8,})$", cleaned, re.I)
    if m:
        return f"{m.group(1)}-<id>"
    if re.fullmatch(r"\d{6,}", cleaned):
        return "<num-id>"
    if not re.fullmatch(r"[A-Za-z0-9_.:/-]+", cleaned):
        return f"<redacted-aid len={len(cleaned)}>"
    if len(cleaned) > 40:
        return cleaned[:20] + "...<long>"
    return cleaned


def redact_user_path(path_str: str) -> str:
    """Replace current user profile path with %USERPROFILE% for repo-safe reporting."""
    if not path_str:
        return ""
    home = str(Path.home())
    if path_str.lower().startswith(home.lower()):
        return "%USERPROFILE%" + path_str[len(home):]
    return path_str


# ------------------------------------------------------------------ Process & Window enumeration

def query_process_image(pid: int) -> str:
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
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


def list_boss_processes() -> list[dict[str, Any]]:
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == wintypes.HANDLE(-1).value or not snap:
        return []
    result: list[dict[str, Any]] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            exe = entry.szExeFile
            if exe.lower().startswith("boss-zhipin"):
                pid = int(entry.th32ProcessID)
                result.append({
                    "pid": pid,
                    "ppid": int(entry.th32ParentProcessID),
                    "exe": exe,
                    "path": query_process_image(pid),
                })
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return result


def get_window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value


def get_window_title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, len(buf))
    return buf.value


def get_window_geometry(hwnd: int) -> dict[str, Any]:
    wr = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(wr))
    cr = RECT()
    user32.GetClientRect(hwnd, ctypes.byref(cr))

    dwm = RECT()
    hr = dwmapi.DwmGetWindowAttribute(
        hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(dwm), ctypes.sizeof(dwm)
    )
    dwm_ok = (hr == 0)
    shadow_inset = None
    if dwm_ok:
        shadow_inset = {
            "left": int(dwm.left - wr.left),
            "top": int(dwm.top - wr.top),
            "right": int(wr.right - dwm.right),
            "bottom": int(wr.bottom - dwm.bottom),
        }

    hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    mon_info: dict[str, Any] = {}
    if hmon:
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            dpi_x = wintypes.UINT(0)
            dpi_y = wintypes.UINT(0)
            mon_dpi_ok = shcore.GetDpiForMonitor(
                hmon, MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y)
            ) == 0
            mon_info = {
                "device": mi.szDevice,
                "is_primary": bool(mi.dwFlags & 1),
                "rc_monitor": mi.rcMonitor.to_dict(),
                "rc_work": mi.rcWork.to_dict(),
                "dpi_x": int(dpi_x.value) if mon_dpi_ok else None,
                "dpi_y": int(dpi_y.value) if mon_dpi_ok else None,
                "scale_percent": round(int(dpi_x.value) * 100 / 96.0, 1) if mon_dpi_ok else None,
            }

    win_dpi = int(user32.GetDpiForWindow(hwnd) or 0)
    return {
        "window_rect": wr.to_dict(),
        "client_rect": cr.to_dict(),
        "dwm_ok": dwm_ok,
        "dwm_extended_frame_bounds": dwm.to_dict() if dwm_ok else None,
        "dwm_shadow_inset": shadow_inset,
        "window_dpi": win_dpi,
        "window_scale_percent": round(win_dpi * 100 / 96.0, 1) if win_dpi else None,
        "monitor": mon_info,
    }


def enum_boss_top_windows(target_pids: set[int]) -> list[dict[str, Any]]:
    windows: list[dict[str, Any]] = []
    fg = int(user32.GetForegroundWindow() or 0)
    cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        pid = wintypes.DWORD(0)
        tid = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if int(pid.value) not in target_pids:
            return True
        visible = bool(user32.IsWindowVisible(hwnd))
        cls = get_window_class(hwnd)
        title = get_window_title(hwnd)
        wr = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(wr))
        w = int(wr.right - wr.left)
        h = int(wr.bottom - wr.top)
        info: dict[str, Any] = {
            "hwnd": int(hwnd),
            "hwnd_hex": hex(int(hwnd)),
            "pid": int(pid.value),
            "tid": int(tid),
            "class_name": sanitize_class_name(cls),
            "title_sanitized": sanitize_window_title(title),
            "title_has_boss": "BOSS直聘" in title,
            "is_visible": visible,
            "is_iconic": bool(user32.IsIconic(hwnd)),
            "is_zoomed": bool(user32.IsZoomed(hwnd)),
            "is_foreground": int(hwnd) == fg,
            "width": w,
            "height": h,
        }
        if visible and w > 0 and h > 0:
            info["geometry"] = get_window_geometry(int(hwnd))
        windows.append(info)
        return True

    callback = cb_type(_cb)
    user32.EnumWindows.argtypes = [cb_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.EnumWindows(callback, 0)
    return windows


def enum_child_windows(hwnd: int) -> list[dict[str, Any]]:
    children: list[dict[str, Any]] = []
    cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(child: int, _lparam: int) -> bool:
        if len(children) >= 80:
            return False
        cls = get_window_class(child)
        vis = bool(user32.IsWindowVisible(child))
        wr = RECT()
        user32.GetWindowRect(child, ctypes.byref(wr))
        children.append({
            "hwnd": int(child),
            "hwnd_hex": hex(int(child)),
            "class_name": sanitize_class_name(cls),
            "is_visible": vis,
            "rect": wr.to_dict(),
        })
        return True

    callback = cb_type(_cb)
    user32.EnumChildWindows.argtypes = [wintypes.HWND, cb_type, wintypes.LPARAM]
    user32.EnumChildWindows.restype = wintypes.BOOL
    user32.EnumChildWindows(int(hwnd), callback, 0)
    return children


def select_main_window(windows: list[dict[str, Any]]) -> dict[str, Any] | None:
    visible = [
        w for w in windows
        if w["is_visible"] and w["width"] >= 200 and w["height"] >= 200
    ]
    if not visible:
        return None
    # Prefer Chrome_WidgetWin_0 / Chrome_WidgetWin_1 with BOSS title and largest area
    visible.sort(
        key=lambda w: (
            w["class_name"] in ("Chrome_WidgetWin_0", "Chrome_WidgetWin_1"),
            w["title_has_boss"],
            w["width"] * w["height"],
        ),
        reverse=True,
    )
    return visible[0]


def ensure_boss_visible(
    exe_path: Path, wake: bool, wake_timeout: float
) -> dict[str, Any]:
    procs_before = list_boss_processes()
    pids_before = {p["pid"] for p in procs_before if p["exe"].lower() == "boss-zhipin.exe"}
    wins_before = enum_boss_top_windows(pids_before) if pids_before else []
    main_before = select_main_window(wins_before)

    result: dict[str, Any] = {
        "exe_path": str(exe_path),
        "exe_exists": exe_path.is_file(),
        "processes_before_count": len(procs_before),
        "boss_main_pids_before": sorted(pids_before),
        "daemon_pids_before": sorted(
            p["pid"] for p in procs_before if p["exe"].lower() != "boss-zhipin.exe"
        ),
        "top_windows_before_total": len(wins_before),
        "visible_windows_before_count": sum(1 for w in wins_before if w["is_visible"]),
        "was_hidden_in_tray": bool(pids_before) and main_before is None,
        "wake_attempted": False,
        "wake_succeeded": main_before is not None,
        "wake_elapsed_ms": 0.0,
    }

    if main_before is not None:
        result["main_window"] = main_before
        result["all_top_windows"] = wins_before
        return result

    if not wake:
        result["all_top_windows"] = wins_before
        return result

    if not exe_path.is_file():
        result["wake_error"] = "boss_exe_not_found"
        result["all_top_windows"] = wins_before
        return result

    result["wake_attempted"] = True
    t0 = time.perf_counter()
    try:
        subprocess.Popen(
            [str(exe_path)],
            cwd=str(exe_path.parent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except Exception as exc:
        result["wake_error"] = f"spawn_failed:{type(exc).__name__}"
        result["all_top_windows"] = wins_before
        return result

    deadline = t0 + max(0.5, wake_timeout)
    main_after = None
    wins_after: list[dict[str, Any]] = []
    while time.perf_counter() < deadline:
        procs_now = list_boss_processes()
        pids_now = {p["pid"] for p in procs_now if p["exe"].lower() == "boss-zhipin.exe"}
        wins_after = enum_boss_top_windows(pids_now) if pids_now else []
        main_after = select_main_window(wins_after)
        if main_after is not None:
            break
        time.sleep(0.2)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    result["wake_elapsed_ms"] = elapsed_ms
    result["wake_succeeded"] = main_after is not None
    result["main_window"] = main_after
    result["all_top_windows"] = wins_after
    procs_after = list_boss_processes()
    result["processes_after_count"] = len(procs_after)
    result["boss_main_pids_after"] = sorted(
        p["pid"] for p in procs_after if p["exe"].lower() == "boss-zhipin.exe"
    )
    return result


# ------------------------------------------------------------------ UIA3 AXTree & selector probe

def _prop(el: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(el, name)
    except Exception:
        return default


def _rid_key(el: Any) -> str:
    try:
        return ",".join(str(int(v)) for v in el.GetRuntimeId())
    except Exception:
        return ""


def _bounds(el: Any) -> dict[str, float]:
    try:
        r = el.CurrentBoundingRectangle
        return {
            "left": float(r.left),
            "top": float(r.top),
            "width": float(r.right - r.left),
            "height": float(r.bottom - r.top),
        }
    except Exception:
        return {"left": 0.0, "top": 0.0, "width": 0.0, "height": 0.0}


def _pattern(el: Any, pid: int, iface: Any) -> Any:
    try:
        ptr = el.GetCurrentPattern(pid)
        if not ptr:
            return None
        return ptr.QueryInterface(iface)
    except Exception:
        return None


def _doc_url_raw(el: Any) -> tuple[str, str]:
    """Read URL via both ValuePattern (10002) and Property 30045."""
    val_url = ""
    vp = _pattern(el, PAT_VALUE, U.IUIAutomationValuePattern)
    if vp is not None:
        try:
            val_url = vp.CurrentValue or ""
        except Exception:
            val_url = ""
    prop_url = ""
    try:
        v = el.GetCurrentPropertyValue(P_VALUE_PROP)
        if isinstance(v, str):
            prop_url = v
    except Exception:
        pass
    return val_url, prop_url


def _collect_window_documents(uia: Any, hwnd: int, child_hwnds: list[int]) -> list[dict[str, Any]]:
    """Collect deduplicated Document nodes across main HWND and visible Chrome/WebView children."""
    doc_cond = uia.CreatePropertyCondition(P_CONTROL_TYPE, CT_DOCUMENT)
    seen: dict[str, dict[str, Any]] = {}
    handles = [hwnd] + [h for h in child_hwnds if h != hwnd]

    for handle in handles:
        try:
            root = uia.ElementFromHandle(int(handle))
        except Exception:
            continue
        candidates = []
        try:
            if int(_prop(root, "CurrentControlType", 0) or 0) == CT_DOCUMENT:
                candidates.append(root)
        except Exception:
            pass
        try:
            found = root.FindAll(SCOPE_DESCENDANTS, doc_cond)
            for i in range(int(found.Length)):
                candidates.append(found.GetElement(i))
        except Exception:
            pass
        for node in candidates:
            key = _rid_key(node)
            if not key or key in seen:
                continue
            seen[key] = {"element": node, "source_hwnd": handle, "rid": key}
    return list(seen.values())


def probe_uia3(
    main_hwnd: int,
    all_top_windows: list[dict[str, Any]],
    ax_timeout: float,
    max_nodes: int,
) -> dict[str, Any]:
    uia = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
    children = enum_child_windows(main_hwnd)
    chrome_children = [
        c["hwnd"] for c in children
        if c["is_visible"] and (
            "Chrome" in c["class_name"] or "WebView" in c["class_name"]
        )
    ]

    # Measure first ElementFromHandle & lazy AXTree activation
    t0 = time.perf_counter()
    try:
        root_el = uia.ElementFromHandle(int(main_hwnd))
        efh_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    except Exception as exc:
        return {
            "error": f"element_from_handle_failed:{type(exc).__name__}",
            "child_windows": children,
        }

    root_info = {
        "control_type": CONTROL_TYPE_NAMES.get(int(_prop(root_el, "CurrentControlType", 0) or 0), "Unknown"),
        "class_name": sanitize_class_name(_prop(root_el, "CurrentClassName", "") or ""),
        "automation_id": sanitize_automation_id(_prop(root_el, "CurrentAutomationId", "") or ""),
        "process_id": int(_prop(root_el, "CurrentProcessId", 0) or 0),
        "framework_id": str(_prop(root_el, "CurrentFrameworkId", "") or ""),
        "element_from_handle_ms": efh_ms,
    }

    attempts: list[dict[str, Any]] = []
    docs: list[dict[str, Any]] = []
    doc_deadline = t0 + max(0.2, ax_timeout)
    first_doc_ms: float | None = None
    attempt_idx = 0
    while True:
        attempt_idx += 1
        t_try = time.perf_counter()
        docs = _collect_window_documents(uia, main_hwnd, chrome_children)
        elapsed_total = round((time.perf_counter() - t0) * 1000.0, 2)
        try_ms = round((time.perf_counter() - t_try) * 1000.0, 2)
        attempts.append({
            "attempt": attempt_idx,
            "elapsed_ms": elapsed_total,
            "query_ms": try_ms,
            "document_count": len(docs),
        })
        if docs:
            first_doc_ms = elapsed_total
            break
        if time.perf_counter() >= doc_deadline:
            break
        time.sleep(0.2)

    # Also check same-process secondary windows (visible popups + large hidden Chrome_WidgetWin_* shells)
    secondary_windows = []
    for w in all_top_windows:
        if w["hwnd"] == main_hwnd:
            continue
        is_large_hidden_shell = (
            (not w["is_visible"])
            and w["class_name"].startswith("Chrome_WidgetWin_")
            and w["width"] >= 400
            and w["height"] >= 300
        )
        if not w["is_visible"] and not is_large_hidden_shell:
            continue
        sec_info = {
            "hwnd_hex": w["hwnd_hex"],
            "pid": w["pid"],
            "is_visible": w["is_visible"],
            "class_name": w["class_name"],
            "title_sanitized": w["title_sanitized"],
            "width": w["width"],
            "height": w["height"],
        }
        try:
            sec_el = uia.ElementFromHandle(int(w["hwnd"]))
            sec_children = enum_child_windows(int(w["hwnd"]))
            sec_chrome_children = [
                c["hwnd"] for c in sec_children
                if "Chrome" in c["class_name"] or "WebView" in c["class_name"]
            ]
            sec_docs = _collect_window_documents(uia, int(w["hwnd"]), sec_chrome_children)
            sec_info["uia_control_type"] = CONTROL_TYPE_NAMES.get(
                int(_prop(sec_el, "CurrentControlType", 0) or 0), "Unknown"
            )
            sec_info["child_window_classes"] = [c["class_name"] for c in sec_children]
            sec_info["document_count"] = len(sec_docs)
            sec_info["document_urls"] = [
                sanitize_url(_doc_url_raw(d["element"])[0] or _doc_url_raw(d["element"])[1])["pattern"]
                for d in sec_docs
            ]
        except Exception as exc:
            sec_info["uia_error"] = type(exc).__name__
        secondary_windows.append(sec_info)

    # Inspect every Document node + full tree statistics
    doc_reports: list[dict[str, Any]] = []
    all_safe_labels: dict[str, dict[str, Any]] = {}
    contract_hits: dict[str, dict[str, Any]] = {
        cls: {"total": 0, "visible": 0, "legacy_action": 0, "invoke": 0, "control_types": set()}
        for cls in WEB_CONTRACT_CLASSES
    }
    global_control_counts: collections.Counter[str] = collections.Counter()
    visible_control_counts: collections.Counter[str] = collections.Counter()
    pattern_stats_by_type: dict[str, dict[str, int]] = {}
    default_action_values: collections.Counter[str] = collections.Counter()
    scrollable_containers: list[dict[str, Any]] = []
    class_token_freq: collections.Counter[str] = collections.Counter()
    aria_role_freq: collections.Counter[str] = collections.Counter()
    class_name_nonempty_count = 0
    window_nodes_in_tree: list[dict[str, Any]] = []

    def _ensure_pat_bucket(ct_name: str) -> dict[str, int]:
        if ct_name not in pattern_stats_by_type:
            pattern_stats_by_type[ct_name] = {
                "total": 0,
                "visible": 0,
                "legacy_supported": 0,
                "legacy_has_default_action": 0,
                "invoke_supported": 0,
                "text_supported": 0,
                "scroll_supported": 0,
                "value_supported": 0,
                "selection_item_supported": 0,
                "scroll_item_supported": 0,
            }
        return pattern_stats_by_type[ct_name]

    true_cond = uia.CreateTrueCondition()

    # Probe documents (or fallback to root_el if no Document node appeared)
    probe_targets = docs if docs else [{"element": root_el, "source_hwnd": main_hwnd, "rid": _rid_key(root_el)}]
    for idx, doc_item in enumerate(probe_targets):
        doc_el = doc_item["element"]
        val_url, prop_url = _doc_url_raw(doc_el)
        chosen_url = val_url or prop_url
        url_info = sanitize_url(chosen_url)
        doc_name_raw = _prop(doc_el, "CurrentName", "") or ""
        doc_fw = str(_prop(doc_el, "CurrentFrameworkId", "") or "")
        doc_prov = str(_prop(doc_el, "CurrentProviderDescription", "") or "")
        doc_entry: dict[str, Any] = {
            "index": idx,
            "source_hwnd_hex": hex(int(doc_item["source_hwnd"])),
            "control_type": CONTROL_TYPE_NAMES.get(int(_prop(doc_el, "CurrentControlType", 0) or 0), "Unknown"),
            "framework_id": doc_fw,
            "uses_msaa_ia2_proxy": "MSAA Proxy (IAccessible2)" in doc_prov,
            "provider_description": doc_prov[:240],
            "class_name": sanitize_class_name(_prop(doc_el, "CurrentClassName", "") or ""),
            "automation_id": sanitize_automation_id(_prop(doc_el, "CurrentAutomationId", "") or ""),
            "name_sanitized": sanitize_window_title(doc_name_raw),
            "is_offscreen": bool(_prop(doc_el, "CurrentIsOffscreen", False)),
            "bounds": _bounds(doc_el),
            "url": url_info,
            "url_sources_match": (val_url == prop_url),
            "has_value_pattern_url": bool(val_url),
            "has_prop30045_url": bool(prop_url),
        }

        t_walk = time.perf_counter()
        try:
            found = doc_el.FindAll(SCOPE_DESCENDANTS, true_cond)
            total_desc = int(found.Length)
        except Exception as exc:
            doc_entry["walk_error"] = type(exc).__name__
            doc_reports.append(doc_entry)
            continue

        walk_count = min(total_desc, max_nodes)
        doc_ct_counts: collections.Counter[str] = collections.Counter()
        doc_vis_count = 0

        for i in range(walk_count):
            el = found.GetElement(i)
            ct_id = int(_prop(el, "CurrentControlType", 0) or 0)
            ct_name = CONTROL_TYPE_NAMES.get(ct_id, f"CT_{ct_id}")
            offscreen = bool(_prop(el, "CurrentIsOffscreen", False))
            raw_cls = _prop(el, "CurrentClassName", "") or ""
            san_cls = sanitize_class_name(raw_cls)
            raw_name = _prop(el, "CurrentName", "") or ""
            safe_lbl = sanitize_label(raw_name)

            doc_ct_counts[ct_name] += 1
            global_control_counts[ct_name] += 1
            if not offscreen:
                doc_vis_count += 1
                visible_control_counts[ct_name] += 1

            # Record CSS class token frequencies & ARIA roles
            if raw_cls.strip():
                class_name_nonempty_count += 1
            tokens = raw_cls.strip().split()
            token_set = set(tokens)
            for tok in tokens:
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,35}", tok):
                    class_token_freq[tok] += 1
            try:
                aria_role = el.GetCurrentPropertyValue(P_ARIA_ROLE)
                if isinstance(aria_role, str) and aria_role.strip():
                    aria_role_freq[aria_role.strip()[:32]] += 1
            except Exception:
                pass

            # Check patterns for key control types + any contract-matching / safe-labeled elements
            check_patterns = ct_id in (
                CT_BUTTON, CT_LIST_ITEM, CT_EDIT, CT_TAB_ITEM, CT_HYPERLINK,
                CT_COMBOBOX, CT_MENU_ITEM, CT_DOCUMENT, CT_WINDOW,
            ) or safe_lbl is not None

            # Also check contract class matches
            matched_contracts = []
            for contract_cls in WEB_CONTRACT_CLASSES:
                req = set(contract_cls.split())
                if req.issubset(token_set):
                    matched_contracts.append(contract_cls)
            if matched_contracts:
                check_patterns = True

            # Also check ScrollPattern on Group/Pane/List/Document/Custom containers (visible only for speed)
            check_scroll_only = (not check_patterns) and (not offscreen) and ct_id in (
                CT_GROUP, CT_PANE, CT_LIST, CT_CUSTOM, CT_TAB
            )

            has_legacy = False
            legacy_action = ""
            has_invoke = False
            has_text = False
            has_scroll = False
            has_value = False
            has_sel_item = False
            has_scroll_item = False

            if check_patterns:
                bucket = _ensure_pat_bucket(ct_name)
                bucket["total"] += 1
                if not offscreen:
                    bucket["visible"] += 1

                lp = _pattern(el, PAT_LEGACY, U.IUIAutomationLegacyIAccessiblePattern)
                if lp is not None:
                    has_legacy = True
                    bucket["legacy_supported"] += 1
                    try:
                        legacy_action = (lp.CurrentDefaultAction or "").strip()
                    except Exception:
                        legacy_action = ""
                    if legacy_action:
                        bucket["legacy_has_default_action"] += 1
                        default_action_values[legacy_action] += 1

                if _pattern(el, PAT_INVOKE, U.IUIAutomationInvokePattern) is not None:
                    has_invoke = True
                    bucket["invoke_supported"] += 1

                if _pattern(el, PAT_TEXT, U.IUIAutomationTextPattern) is not None:
                    has_text = True
                    bucket["text_supported"] += 1

                sp = _pattern(el, PAT_SCROLL, U.IUIAutomationScrollPattern)
                if sp is not None:
                    has_scroll = True
                    bucket["scroll_supported"] += 1
                    try:
                        if sp.CurrentVerticallyScrollable and len(scrollable_containers) < 25:
                            scrollable_containers.append({
                                "doc_index": idx,
                                "control_type": ct_name,
                                "class_name": san_cls,
                                "is_offscreen": offscreen,
                                "vertical_percent": round(float(sp.CurrentVerticalScrollPercent), 2),
                                "bounds": _bounds(el),
                            })
                    except Exception:
                        pass

                if _pattern(el, PAT_VALUE, U.IUIAutomationValuePattern) is not None:
                    has_value = True
                    bucket["value_supported"] += 1

                if _pattern(el, PAT_SELECTION_ITEM, U.IUIAutomationSelectionItemPattern) is not None:
                    has_sel_item = True
                    bucket["selection_item_supported"] += 1

                if _pattern(el, PAT_SCROLL_ITEM, U.IUIAutomationScrollItemPattern) is not None:
                    has_scroll_item = True
                    bucket["scroll_item_supported"] += 1

            elif check_scroll_only:
                sp = _pattern(el, PAT_SCROLL, U.IUIAutomationScrollPattern)
                if sp is not None:
                    has_scroll = True
                    bucket = _ensure_pat_bucket(ct_name)
                    bucket["scroll_supported"] += 1
                    try:
                        if sp.CurrentVerticallyScrollable and len(scrollable_containers) < 25:
                            scrollable_containers.append({
                                "doc_index": idx,
                                "control_type": ct_name,
                                "class_name": san_cls,
                                "is_offscreen": offscreen,
                                "vertical_percent": round(float(sp.CurrentVerticalScrollPercent), 2),
                                "bounds": _bounds(el),
                            })
                    except Exception:
                        pass

            for c_cls in matched_contracts:
                ch = contract_hits[c_cls]
                ch["total"] += 1
                if not offscreen:
                    ch["visible"] += 1
                if legacy_action:
                    ch["legacy_action"] += 1
                if has_invoke:
                    ch["invoke"] += 1
                ch["control_types"].add(ct_name)

            if safe_lbl is not None:
                entry = all_safe_labels.setdefault(
                    safe_lbl,
                    {
                        "count": 0,
                        "visible_count": 0,
                        "control_types": set(),
                        "sample_classes": set(),
                        "legacy_actions": set(),
                        "invoke_count": 0,
                        "doc_indices": set(),
                    },
                )
                entry["count"] += 1
                if not offscreen:
                    entry["visible_count"] += 1
                entry["control_types"].add(ct_name)
                if san_cls and len(entry["sample_classes"]) < 4:
                    entry["sample_classes"].add(san_cls)
                if legacy_action:
                    entry["legacy_actions"].add(legacy_action)
                if has_invoke:
                    entry["invoke_count"] += 1
                entry["doc_indices"].add(idx)

            if ct_id == CT_WINDOW and len(window_nodes_in_tree) < 15:
                window_nodes_in_tree.append({
                    "doc_index": idx,
                    "class_name": san_cls,
                    "title_sanitized": sanitize_window_title(raw_name),
                    "is_offscreen": offscreen,
                    "bounds": _bounds(el),
                })

        doc_entry["descendants_total"] = total_desc
        doc_entry["descendants_scanned"] = walk_count
        doc_entry["truncated"] = total_desc > max_nodes
        doc_entry["visible_descendants"] = doc_vis_count
        doc_entry["walk_elapsed_ms"] = round((time.perf_counter() - t_walk) * 1000.0, 1)
        doc_entry["control_type_counts"] = dict(doc_ct_counts.most_common(15))
        doc_reports.append(doc_entry)

    # Also check root-level Window/Pane/Button chrome (outside Document, e.g., Electron titlebar/tabs)
    root_chrome_controls: list[dict[str, Any]] = []
    try:
        top_children = root_el.FindAll(SCOPE_CHILDREN, true_cond)
        for i in range(min(int(top_children.Length), 40)):
            el = top_children.GetElement(i)
            ct_id = int(_prop(el, "CurrentControlType", 0) or 0)
            root_chrome_controls.append({
                "control_type": CONTROL_TYPE_NAMES.get(ct_id, f"CT_{ct_id}"),
                "class_name": sanitize_class_name(_prop(el, "CurrentClassName", "") or ""),
                "name_sanitized": sanitize_window_title(_prop(el, "CurrentName", "") or ""),
                "is_offscreen": bool(_prop(el, "CurrentIsOffscreen", False)),
                "bounds": _bounds(el),
            })
    except Exception:
        pass

    # Infer current page state
    found_labels = set(all_safe_labels.keys())
    found_urls = [d["url"]["pattern"] for d in doc_reports if d["url"]["present"]]
    has_login_hint = bool(found_labels & LOGIN_HINT_LABELS) or any(
        "/login" in u or "/user/" in u or "qrcode" in u.lower() for u in found_urls
    )
    has_workbench_hint = bool(found_labels & WORKBENCH_HINT_LABELS) or any(
        "/web/chat/" in u or "/web/client/" in u or "/web/frame/" in u for u in found_urls
    )

    if has_workbench_hint and not has_login_hint:
        page_state = "logged_in_workbench"
    elif has_login_hint and not has_workbench_hint:
        page_state = "login_or_qrcode_page"
    elif has_workbench_hint and has_login_hint:
        page_state = "workbench_with_login_prompt"
    else:
        page_state = "unknown_or_empty"

    # Compute pattern ratios
    pattern_summary: dict[str, Any] = {}
    for ct_name, stats in pattern_stats_by_type.items():
        tot = max(1, stats["total"])
        pattern_summary[ct_name] = {
            **stats,
            "legacy_ratio": round(stats["legacy_supported"] / tot, 4),
            "legacy_action_ratio": round(stats["legacy_has_default_action"] / tot, 4),
            "invoke_ratio": round(stats["invoke_supported"] / tot, 4),
            "text_ratio": round(stats["text_supported"] / tot, 4),
            "scroll_ratio": round(stats["scroll_supported"] / tot, 4),
        }

    # Serialize sets
    safe_labels_out = {
        k: {
            "count": v["count"],
            "visible_count": v["visible_count"],
            "control_types": sorted(v["control_types"]),
            "sample_classes": sorted(v["sample_classes"]),
            "legacy_actions": sorted(v["legacy_actions"]),
            "invoke_count": v["invoke_count"],
            "doc_indices": sorted(v["doc_indices"]),
        }
        for k, v in sorted(all_safe_labels.items())
    }
    contract_hits_out = {
        k: {
            "total": v["total"],
            "visible": v["visible"],
            "legacy_action": v["legacy_action"],
            "invoke": v["invoke"],
            "control_types": sorted(v["control_types"]),
        }
        for k, v in contract_hits.items()
        if v["total"] > 0
    }
    contract_missing = [k for k, v in contract_hits.items() if v["total"] == 0]

    # Gate 0.5 read-only semantic structure & per-document-layer analysis (zero PII)
    workbench_structure = probe_workbench_structure(uia, probe_targets, doc_reports)

    return {
        "root_element": root_info,
        "child_windows": children,
        "chrome_child_hwnds_count": len(chrome_children),
        "axtree_activation": {
            "first_document_elapsed_ms": first_doc_ms,
            "lazy_load_retries_needed": len(attempts) - 1,
            "attempts": attempts,
        },
        "secondary_windows": secondary_windows,
        "root_direct_children": root_chrome_controls,
        "documents": doc_reports,
        "inferred_page_state": page_state,
        "control_counts_total": dict(global_control_counts.most_common(20)),
        "control_counts_visible": dict(visible_control_counts.most_common(20)),
        "key_control_counts": {
            "Button": global_control_counts.get("Button", 0),
            "ListItem": global_control_counts.get("ListItem", 0),
            "Edit": global_control_counts.get("Edit", 0),
            "TabItem": global_control_counts.get("TabItem", 0),
            "Document": len(docs),
            "Button_visible": visible_control_counts.get("Button", 0),
            "ListItem_visible": visible_control_counts.get("ListItem", 0),
            "Edit_visible": visible_control_counts.get("Edit", 0),
            "TabItem_visible": visible_control_counts.get("TabItem", 0),
        },
        "pattern_support_by_type": pattern_summary,
        "legacy_default_action_values": dict(default_action_values.most_common(15)),
        "scrollable_containers": scrollable_containers,
        "window_nodes_in_tree": window_nodes_in_tree,
        "safe_ui_labels_detected": safe_labels_out,
        "web_contract_matched_classes": contract_hits_out,
        "web_contract_unmatched_classes": contract_missing,
        "class_name_nonempty_nodes": class_name_nonempty_count,
        "aria_role_counts": dict(aria_role_freq.most_common(20)),
        "top_class_tokens": dict(class_token_freq.most_common(40)),
        "workbench_structure": workbench_structure,
    }


def _sanitize_aria_properties(raw: str) -> str:
    """Keep only safe ASCII ARIA state/role properties; redact any free-text values."""
    if not raw:
        return ""
    parts_out: list[str] = []
    for pair in raw.split(";"):
        pair = pair.strip()
        if not pair or "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        k = k.strip()
        v = v.strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", k):
            continue
        if re.fullmatch(r"[A-Za-z0-9_.-]{1,24}", v) and k.lower() not in ("label", "valuetext", "description"):
            parts_out.append(f"{k}={v}")
        else:
            parts_out.append(f"{k}=<redacted len={len(v)}>")
    return ";".join(parts_out)


def _sanitize_text_slot(raw: str) -> str:
    """Return exact allowlisted UI label, empty string, or length-only redacted placeholder."""
    cleaned = re.sub(r"\s+", " ", (raw or "").strip())
    if not cleaned:
        return ""
    allowed = sanitize_label(cleaned)
    if allowed is not None:
        return allowed
    return f"<redacted len={len(cleaned)}>"


def _sanitize_url_if_url(raw: str) -> str:
    cleaned = (raw or "").strip()
    if cleaned.startswith(("http://", "https://", "file://", "about:")):
        return sanitize_url(cleaned)["pattern"]
    return ""


def _inspect_node_semantic(el: Any, depth: int = 0) -> dict[str, Any]:
    """Read-only, zero-PII semantic snapshot of a single UIA3 element."""
    ct_id = int(_prop(el, "CurrentControlType", 0) or 0)
    ct_name = CONTROL_TYPE_NAMES.get(ct_id, f"CT_{ct_id}")
    raw_name = _prop(el, "CurrentName", "") or ""
    raw_cls = _prop(el, "CurrentClassName", "") or ""
    raw_aid = _prop(el, "CurrentAutomationId", "") or ""
    offscreen = bool(_prop(el, "CurrentIsOffscreen", False))
    bounds = _bounds(el)

    loc_ct = ""
    aria_role = ""
    aria_props = ""
    item_status = ""
    is_control = None
    is_content = None
    try:
        v = el.GetCurrentPropertyValue(P_LOCALIZED_CONTROL_TYPE)
        if isinstance(v, str):
            loc_ct = v.strip()[:32]
    except Exception:
        pass
    try:
        v = el.GetCurrentPropertyValue(P_ARIA_ROLE)
        if isinstance(v, str):
            aria_role = v.strip()[:32]
    except Exception:
        pass
    try:
        v = el.GetCurrentPropertyValue(P_ARIA_PROPERTIES)
        if isinstance(v, str):
            aria_props = _sanitize_aria_properties(v)
    except Exception:
        pass
    try:
        v = el.GetCurrentPropertyValue(P_ITEM_STATUS)
        if isinstance(v, str) and v.strip():
            item_status = _sanitize_text_slot(v)
    except Exception:
        pass
    try:
        is_control = bool(el.GetCurrentPropertyValue(P_IS_CONTROL))
    except Exception:
        pass
    try:
        is_content = bool(el.GetCurrentPropertyValue(P_IS_CONTENT))
    except Exception:
        pass

    patterns: list[str] = []
    legacy_role: int | None = None
    legacy_state_hex: str | None = None
    legacy_action = ""
    url_pattern = ""
    scroll_info: dict[str, Any] | None = None
    is_selected: bool | None = None
    expand_state: int | None = None
    toggle_state: int | None = None

    lp = _pattern(el, PAT_LEGACY, U.IUIAutomationLegacyIAccessiblePattern)
    if lp is not None:
        patterns.append("Legacy")
        try:
            legacy_role = int(lp.CurrentRole)
        except Exception:
            pass
        try:
            legacy_state_hex = hex(int(lp.CurrentState))
        except Exception:
            pass
        try:
            legacy_action = (lp.CurrentDefaultAction or "").strip()[:24]
        except Exception:
            pass
        try:
            lval = lp.CurrentValue or ""
            if isinstance(lval, str):
                url_pattern = _sanitize_url_if_url(lval)
        except Exception:
            pass

    if _pattern(el, PAT_INVOKE, U.IUIAutomationInvokePattern) is not None:
        patterns.append("Invoke")

    vp = _pattern(el, PAT_VALUE, U.IUIAutomationValuePattern)
    if vp is not None:
        patterns.append("Value")
        if not url_pattern:
            try:
                vval = vp.CurrentValue or ""
                if isinstance(vval, str):
                    url_pattern = _sanitize_url_if_url(vval)
            except Exception:
                pass

    sp = _pattern(el, PAT_SCROLL, U.IUIAutomationScrollPattern)
    if sp is not None:
        patterns.append("Scroll")
        try:
            scroll_info = {
                "vertically_scrollable": bool(sp.CurrentVerticallyScrollable),
                "horizontally_scrollable": bool(sp.CurrentHorizontallyScrollable),
                "vertical_percent": round(float(sp.CurrentVerticalScrollPercent), 2),
                "vertical_view_size": round(float(sp.CurrentVerticalViewSize), 2),
                "horizontal_percent": round(float(sp.CurrentHorizontalScrollPercent), 2),
                "horizontal_view_size": round(float(sp.CurrentHorizontalViewSize), 2),
            }
        except Exception:
            scroll_info = {"supported": True}

    if _pattern(el, PAT_TEXT, U.IUIAutomationTextPattern) is not None:
        patterns.append("Text")

    sel = _pattern(el, PAT_SELECTION_ITEM, U.IUIAutomationSelectionItemPattern)
    if sel is not None:
        patterns.append("SelectionItem")
        try:
            is_selected = bool(sel.CurrentIsSelected)
        except Exception:
            pass

    ec = _pattern(el, PAT_EXPAND_COLLAPSE, U.IUIAutomationExpandCollapsePattern)
    if ec is not None:
        patterns.append("ExpandCollapse")
        try:
            expand_state = int(ec.CurrentExpandCollapseState)
        except Exception:
            pass

    tg = _pattern(el, PAT_TOGGLE, U.IUIAutomationTogglePattern)
    if tg is not None:
        patterns.append("Toggle")
        try:
            toggle_state = int(tg.CurrentToggleState)
        except Exception:
            pass

    if _pattern(el, PAT_SCROLL_ITEM, U.IUIAutomationScrollItemPattern) is not None:
        patterns.append("ScrollItem")

    info: dict[str, Any] = {
        "depth": depth,
        "control_type": ct_name,
        "localized_control_type": loc_ct,
        "label": _sanitize_text_slot(raw_name),
        "is_offscreen": offscreen,
        "bounds": {k: int(round(v)) for k, v in bounds.items()},
        "patterns": patterns,
    }
    if raw_cls.strip():
        info["class_name"] = sanitize_class_name(raw_cls)
    if raw_aid.strip():
        info["automation_id"] = sanitize_automation_id(raw_aid)
    if aria_role:
        info["aria_role"] = aria_role
    if aria_props:
        info["aria_properties"] = aria_props
    if item_status:
        info["item_status"] = item_status
    if is_control is not None and not is_control:
        info["is_control"] = False
    if is_content is not None and not is_content:
        info["is_content"] = False
    if url_pattern:
        info["url_pattern"] = url_pattern
    if legacy_role is not None:
        info["legacy_role"] = legacy_role
    if legacy_state_hex is not None:
        info["legacy_state_hex"] = legacy_state_hex
    if legacy_action:
        info["legacy_default_action"] = legacy_action
    if is_selected is not None:
        info["is_selected"] = is_selected
    if expand_state is not None:
        info["expand_collapse_state"] = expand_state
    if toggle_state is not None:
        info["toggle_state"] = toggle_state
    if scroll_info is not None:
        info["scroll_info"] = scroll_info
    return info


def _com_valid(el: Any) -> bool:
    """In comtypes, a NULL COM pointer is not Python None, so bool(el) must be checked."""
    try:
        return bool(el)
    except Exception:
        return False


def _walk_layer_with_walker(
    walker: Any,
    root_doc: Any,
    *,
    max_nodes: int = 1600,
    max_depth: int = 24,
) -> list[tuple[int, Any]]:
    """DFS walk inside one Document layer, stopping at nested Document boundaries."""
    visited: list[tuple[int, Any]] = []
    stack: list[tuple[int, Any]] = []

    try:
        first = walker.GetFirstChildElement(root_doc)
    except Exception:
        first = None

    def _push_siblings(start_el: Any, depth: int) -> None:
        sibs: list[Any] = []
        cur = start_el
        guard = 0
        while _com_valid(cur) and guard < 400:
            sibs.append(cur)
            guard += 1
            try:
                cur = walker.GetNextSiblingElement(cur)
            except Exception:
                break
        for el in reversed(sibs):
            stack.append((depth, el))

    if _com_valid(first):
        _push_siblings(first, 1)

    while stack and len(visited) < max_nodes:
        depth, el = stack.pop()
        visited.append((depth, el))
        ct_id = int(_prop(el, "CurrentControlType", 0) or 0)
        # Stop descending into nested Document nodes so layers stay strictly isolated
        if ct_id == CT_DOCUMENT or depth >= max_depth:
            continue
        try:
            child = walker.GetFirstChildElement(el)
        except Exception:
            child = None
        if _com_valid(child):
            _push_siblings(child, depth + 1)

    return visited


def probe_workbench_structure(
    uia: Any,
    probe_targets: list[dict[str, Any]],
    doc_reports: list[dict[str, Any]],
) -> dict[str, Any]:
    """Gate 0.5 strictly read-only, zero-PII per-layer semantic tree & card analysis."""
    ctrl_walker = uia.ControlViewWalker
    raw_walker = uia.RawViewWalker

    layer_summaries: list[dict[str, Any]] = []
    shell_and_nav_layers: list[dict[str, Any]] = []
    business_top_controls: list[dict[str, Any]] = []
    business_header_raw_tree: list[dict[str, Any]] = []
    business_lists_and_cards: list[dict[str, Any]] = []
    business_candidate_cards_raw: list[dict[str, Any]] = []
    greet_button_ancestor_chains: list[dict[str, Any]] = []

    for idx, doc_item in enumerate(probe_targets):
        doc_el = doc_item["element"]
        doc_meta = doc_reports[idx] if idx < len(doc_reports) else {}
        doc_url = (doc_meta.get("url") or {}).get("pattern", "")
        doc_bounds = doc_meta.get("bounds") or _bounds(doc_el)

        ctrl_nodes = _walk_layer_with_walker(ctrl_walker, doc_el, max_nodes=1600, max_depth=24)
        raw_nodes = _walk_layer_with_walker(raw_walker, doc_el, max_nodes=2400, max_depth=24)

        ctrl_ct = collections.Counter()
        raw_ct = collections.Counter()
        loc_ct_freq = collections.Counter()
        aria_role_freq = collections.Counter()
        item_status_freq = collections.Counter()
        aid_samples: list[str] = []
        raw_nonempty_class = 0
        scrollable_nodes: list[dict[str, Any]] = []

        # Check ScrollPattern on the Document root itself first
        doc_self_info = _inspect_node_semantic(doc_el, depth=0)
        if "Scroll" in doc_self_info.get("patterns", []):
            scrollable_nodes.append({
                "where": "document_root",
                "control_type": doc_self_info["control_type"],
                "bounds": doc_self_info["bounds"],
                "scroll_info": doc_self_info.get("scroll_info"),
            })

        for _d, el in ctrl_nodes:
            ct_id = int(_prop(el, "CurrentControlType", 0) or 0)
            ctrl_ct[CONTROL_TYPE_NAMES.get(ct_id, f"CT_{ct_id}")] += 1

        # Scan all RawView nodes in this layer for properties + ScrollPattern
        for d, el in raw_nodes:
            ct_id = int(_prop(el, "CurrentControlType", 0) or 0)
            ct_name = CONTROL_TYPE_NAMES.get(ct_id, f"CT_{ct_id}")
            raw_ct[ct_name] += 1

            raw_cls = (_prop(el, "CurrentClassName", "") or "").strip()
            if raw_cls:
                raw_nonempty_class += 1
            raw_aid = (_prop(el, "CurrentAutomationId", "") or "").strip()
            if raw_aid and len(aid_samples) < 12:
                san_aid = sanitize_automation_id(raw_aid)
                if san_aid not in aid_samples:
                    aid_samples.append(san_aid)
            try:
                lct = el.GetCurrentPropertyValue(P_LOCALIZED_CONTROL_TYPE)
                if isinstance(lct, str) and lct.strip():
                    loc_ct_freq[lct.strip()[:32]] += 1
            except Exception:
                pass
            try:
                ar = el.GetCurrentPropertyValue(P_ARIA_ROLE)
                if isinstance(ar, str) and ar.strip():
                    aria_role_freq[ar.strip()[:32]] += 1
            except Exception:
                pass
            try:
                ist = el.GetCurrentPropertyValue(P_ITEM_STATUS)
                if isinstance(ist, str) and ist.strip():
                    item_status_freq[_sanitize_text_slot(ist)] += 1
            except Exception:
                pass

            sp = _pattern(el, PAT_SCROLL, U.IUIAutomationScrollPattern)
            if sp is not None and len(scrollable_nodes) < 25:
                try:
                    s_info = {
                        "vertically_scrollable": bool(sp.CurrentVerticallyScrollable),
                        "horizontally_scrollable": bool(sp.CurrentHorizontallyScrollable),
                        "vertical_percent": round(float(sp.CurrentVerticalScrollPercent), 2),
                        "vertical_view_size": round(float(sp.CurrentVerticalViewSize), 2),
                        "horizontal_percent": round(float(sp.CurrentHorizontalScrollPercent), 2),
                        "horizontal_view_size": round(float(sp.CurrentHorizontalViewSize), 2),
                    }
                except Exception:
                    s_info = {"supported": True}
                scrollable_nodes.append({
                    "where": "raw_descendant",
                    "depth": d,
                    "control_type": ct_name,
                    "is_offscreen": bool(_prop(el, "CurrentIsOffscreen", False)),
                    "bounds": {k: int(round(v)) for k, v in _bounds(el).items()},
                    "scroll_info": s_info,
                })

        layer_summaries.append({
            "doc_index": idx,
            "url_pattern": doc_url,
            "doc_bounds": {k: int(round(v)) for k, v in doc_bounds.items()},
            "doc_root_patterns": doc_self_info.get("patterns", []),
            "doc_root_scroll_info": doc_self_info.get("scroll_info"),
            "control_view_own_nodes": len(ctrl_nodes),
            "raw_view_own_nodes": len(raw_nodes),
            "control_view_types": dict(ctrl_ct.most_common(20)),
            "raw_view_types": dict(raw_ct.most_common(20)),
            "localized_control_types": dict(loc_ct_freq.most_common(20)),
            "aria_roles": dict(aria_role_freq.most_common(20)),
            "item_statuses": dict(item_status_freq.most_common(10)),
            "automation_id_samples": aid_samples,
            "raw_view_nonempty_class_nodes": raw_nonempty_class,
            "scrollable_nodes": scrollable_nodes,
        })

        # For shell & workbench host layers (small trees), emit full sanitized ControlView tree
        is_business_frame = ("/web/frame/" in doc_url) or ("/web/chat/" in doc_url)
        if not is_business_frame and len(ctrl_nodes) <= 120:
            shell_and_nav_layers.append({
                "doc_index": idx,
                "url_pattern": doc_url,
                "nodes": [_inspect_node_semantic(el, depth=d) for d, el in ctrl_nodes],
            })

        # For business iframe layer, analyze top filter/job bar, List/ListItem cards, and Greet button ancestors
        if is_business_frame:
            doc_top = float(doc_bounds.get("top", 0.0))
            for d, el in ctrl_nodes:
                b = _bounds(el)
                offscreen = bool(_prop(el, "CurrentIsOffscreen", False))
                if (not offscreen) and b["height"] > 0 and b["top"] < doc_top + 220:
                    if len(business_top_controls) < 80:
                        business_top_controls.append({
                            "doc_index": idx,
                            **_inspect_node_semantic(el, depth=d),
                        })

            # Inspect RawView subtree of headerWrap (job selector + filter bar) & recommend-list cards
            for d, el in raw_nodes:
                raw_aid = (_prop(el, "CurrentAutomationId", "") or "").strip()
                if raw_aid == "headerWrap" and not business_header_raw_tree:
                    hdr_nodes = _walk_layer_with_walker(raw_walker, el, max_nodes=120, max_depth=12)
                    business_header_raw_tree.append(_inspect_node_semantic(el, depth=0))
                    for hd, hel in hdr_nodes:
                        business_header_raw_tree.append(_inspect_node_semantic(hel, depth=hd))
                elif raw_aid == "recommend-list" and not business_candidate_cards_raw:
                    # Walk recommend-list -> List -> ListItem rows -> direct Group cards
                    try:
                        list_el = raw_walker.GetFirstChildElement(el)
                    except Exception:
                        list_el = None
                    while _com_valid(list_el):
                        if int(_prop(list_el, "CurrentControlType", 0) or 0) == CT_LIST:
                            try:
                                row_el = raw_walker.GetFirstChildElement(list_el)
                            except Exception:
                                row_el = None
                            row_idx = 0
                            while _com_valid(row_el) and row_idx < 30:
                                row_snap = _inspect_node_semantic(row_el, depth=1)
                                row_cards: list[dict[str, Any]] = []
                                try:
                                    card_el = raw_walker.GetFirstChildElement(row_el)
                                except Exception:
                                    card_el = None
                                card_idx = 0
                                while _com_valid(card_el) and card_idx < 6:
                                    card_snap = _inspect_node_semantic(card_el, depth=2)
                                    sub_raw = _walk_layer_with_walker(raw_walker, card_el, max_nodes=120, max_depth=10)
                                    sub_types = collections.Counter()
                                    sub_states = collections.Counter()
                                    safe_lbls: list[str] = []
                                    btn_lbls: list[str] = []
                                    for _sd, sel_el in sub_raw:
                                        sct = CONTROL_TYPE_NAMES.get(
                                            int(_prop(sel_el, "CurrentControlType", 0) or 0), "Unknown"
                                        )
                                        sub_types[sct] += 1
                                        slp = _pattern(sel_el, PAT_LEGACY, U.IUIAutomationLegacyIAccessiblePattern)
                                        if slp is not None:
                                            try:
                                                sub_states[hex(int(slp.CurrentState))] += 1
                                            except Exception:
                                                pass
                                        sl = sanitize_label(_prop(sel_el, "CurrentName", "") or "")
                                        if sl:
                                            if sl not in safe_lbls and len(safe_lbls) < 12:
                                                safe_lbls.append(sl)
                                            if sct == "Button" and sl not in btn_lbls:
                                                btn_lbls.append(sl)
                                    card_snap["card_index_in_row"] = card_idx
                                    card_snap["descendant_raw_types"] = dict(sub_types)
                                    card_snap["descendant_legacy_states"] = dict(sub_states)
                                    card_snap["safe_labels_inside"] = safe_lbls
                                    card_snap["button_labels_inside"] = btn_lbls
                                    row_cards.append(card_snap)
                                    card_idx += 1
                                    try:
                                        card_el = raw_walker.GetNextSiblingElement(card_el)
                                    except Exception:
                                        break
                                business_candidate_cards_raw.append({
                                    "row_index": row_idx,
                                    "row_is_offscreen": row_snap["is_offscreen"],
                                    "row_bounds": row_snap["bounds"],
                                    "row_legacy_state_hex": row_snap.get("legacy_state_hex"),
                                    "cards_in_row": len(row_cards),
                                    "cards": row_cards,
                                })
                                row_idx += 1
                                try:
                                    row_el = raw_walker.GetNextSiblingElement(row_el)
                                except Exception:
                                    break
                        try:
                            list_el = raw_walker.GetNextSiblingElement(list_el)
                        except Exception:
                            break

            # Inspect every List and its direct/descendant ListItems
            for d, el in ctrl_nodes:
                ct_id = int(_prop(el, "CurrentControlType", 0) or 0)
                if ct_id == CT_LIST:
                    list_snap = _inspect_node_semantic(el, depth=d)
                    items_summary: list[dict[str, Any]] = []
                    try:
                        child = ctrl_walker.GetFirstChildElement(el)
                    except Exception:
                        child = None
                    item_guard = 0
                    while _com_valid(child) and item_guard < 30:
                        item_guard += 1
                        item_snap = _inspect_node_semantic(child, depth=d + 1)
                        # Summarize child types & allowlisted labels inside each ListItem (zero PII)
                        sub_nodes = _walk_layer_with_walker(ctrl_walker, child, max_nodes=80, max_depth=6)
                        sub_types = collections.Counter()
                        safe_lbls: list[str] = []
                        btn_lbls: list[str] = []
                        for _sd, sel_el in sub_nodes:
                            sct = CONTROL_TYPE_NAMES.get(
                                int(_prop(sel_el, "CurrentControlType", 0) or 0), "Unknown"
                            )
                            sub_types[sct] += 1
                            sl = sanitize_label(_prop(sel_el, "CurrentName", "") or "")
                            if sl:
                                if sl not in safe_lbls and len(safe_lbls) < 12:
                                    safe_lbls.append(sl)
                                if sct == "Button" and sl not in btn_lbls:
                                    btn_lbls.append(sl)
                        item_snap["descendant_types"] = dict(sub_types)
                        item_snap["safe_labels_inside"] = safe_lbls
                        item_snap["button_labels_inside"] = btn_lbls
                        items_summary.append(item_snap)
                        try:
                            child = ctrl_walker.GetNextSiblingElement(child)
                        except Exception:
                            break
                    list_snap["doc_index"] = idx
                    list_snap["direct_children_count"] = len(items_summary)
                    list_snap["items"] = items_summary
                    business_lists_and_cards.append(list_snap)

            # Trace RawView ancestor chain for first 4 greeting buttons to locate exact card wrappers
            greet_seen = 0
            for d, el in ctrl_nodes:
                if greet_seen >= 4:
                    break
                ct_id = int(_prop(el, "CurrentControlType", 0) or 0)
                if ct_id != CT_BUTTON:
                    continue
                lbl = sanitize_label(_prop(el, "CurrentName", "") or "")
                if lbl not in ("打招呼", "继续沟通", "继续打招呼", "立即沟通"):
                    continue
                greet_seen += 1
                chain: list[dict[str, Any]] = []
                cur = el
                for level in range(12):
                    if not _com_valid(cur):
                        break
                    snap = _inspect_node_semantic(cur, depth=level)
                    # Count immediate RawView children of each ancestor to recognize card vs list container
                    raw_child_types = collections.Counter()
                    safe_desc_labels: list[str] = []
                    try:
                        rc = raw_walker.GetFirstChildElement(cur)
                        cg = 0
                        while _com_valid(rc) and cg < 40:
                            cg += 1
                            rct = CONTROL_TYPE_NAMES.get(
                                int(_prop(rc, "CurrentControlType", 0) or 0), "Unknown"
                            )
                            raw_child_types[rct] += 1
                            rsl = sanitize_label(_prop(rc, "CurrentName", "") or "")
                            if rsl and rsl not in safe_desc_labels:
                                safe_desc_labels.append(rsl)
                            rc = raw_walker.GetNextSiblingElement(rc)
                    except Exception:
                        pass
                    snap["raw_direct_children_types"] = dict(raw_child_types)
                    if safe_desc_labels:
                        snap["raw_direct_child_safe_labels"] = safe_desc_labels
                    chain.append(snap)
                    if int(_prop(cur, "CurrentControlType", 0) or 0) == CT_DOCUMENT:
                        break
                    try:
                        cur = raw_walker.GetParentElement(cur)
                    except Exception:
                        break
                greet_button_ancestor_chains.append({
                    "doc_index": idx,
                    "button_index": greet_seen,
                    "raw_ancestor_chain": chain,
                })

    return {
        "layer_summaries": layer_summaries,
        "shell_and_nav_layers": shell_and_nav_layers,
        "business_top_controls": business_top_controls,
        "business_header_raw_tree": business_header_raw_tree,
        "business_lists_and_cards": business_lists_and_cards,
        "business_candidate_cards_raw": business_candidate_cards_raw,
        "greet_button_ancestor_chains": greet_button_ancestor_chains,
    }


# ------------------------------------------------------------------ In-memory Screenshot probe

def _analyze_bgra_region(
    buf: bytes, width: int, height: int, x0: int, y0: int, x1: int, y1: int, step: int = 2
) -> dict[str, Any]:
    """Compute luma/RGB mean, variance, non-zero & non-white ratios in memory."""
    x0 = max(0, min(width, x0))
    x1 = max(x0, min(width, x1))
    y0 = max(0, min(height, y0))
    y1 = max(y0, min(height, y1))
    stride = width * 4

    n = 0
    sum_luma = 0.0
    sum_luma_sq = 0.0
    sum_r = 0.0
    sum_g = 0.0
    sum_b = 0.0
    nonzero = 0
    nonwhite = 0
    buckets: set[int] = set()

    mv = memoryview(buf)
    for y in range(y0, y1, step):
        row_off = y * stride
        for x in range(x0, x1, step):
            off = row_off + x * 4
            b = mv[off]
            g = mv[off + 1]
            r = mv[off + 2]
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            n += 1
            sum_luma += luma
            sum_luma_sq += luma * luma
            sum_r += r
            sum_g += g
            sum_b += b
            if r or g or b:
                nonzero += 1
            if r != 255 or g != 255 or b != 255:
                nonwhite += 1
            buckets.add(int(luma) >> 2)

    if n == 0:
        return {"sampled_pixels": 0, "is_black_screen": True, "is_uniform_blank": True}

    mean_luma = sum_luma / n
    var_luma = max(0.0, (sum_luma_sq / n) - (mean_luma * mean_luma))
    std_luma = math.sqrt(var_luma)
    nonzero_ratio = nonzero / n
    nonwhite_ratio = nonwhite / n
    is_black = (nonzero_ratio < 0.01) or (mean_luma < 2.0 and var_luma < 4.0)
    is_uniform = (var_luma < 2.0 and len(buckets) <= 2)

    return {
        "sampled_pixels": n,
        "mean_luma": round(mean_luma, 3),
        "var_luma": round(var_luma, 3),
        "std_luma": round(std_luma, 3),
        "mean_rgb": [round(sum_r / n, 2), round(sum_g / n, 2), round(sum_b / n, 2)],
        "nonzero_pixel_ratio": round(nonzero_ratio, 6),
        "nonwhite_pixel_ratio": round(nonwhite_ratio, 6),
        "unique_luma_buckets_of_64": len(buckets),
        "is_black_screen": is_black,
        "is_uniform_blank": is_uniform,
    }


def _capture_and_measure(hwnd: int, mode: str) -> dict[str, Any]:
    """Capture window in memory ONLY (never saved to disk) and return numeric image stats."""
    t0 = time.perf_counter()
    wr = RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(wr)):
        return {"mode": mode, "ok": False, "error": "get_window_rect_failed"}

    dwm = RECT()
    dwm_ok = dwmapi.DwmGetWindowAttribute(
        hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(dwm), ctypes.sizeof(dwm)
    ) == 0

    if mode == "bitblt_screen":
        cap_rect = dwm if dwm_ok else wr
        src_x, src_y = int(cap_rect.left), int(cap_rect.top)
        width = int(cap_rect.right - cap_rect.left)
        height = int(cap_rect.bottom - cap_rect.top)
    else:
        src_x, src_y = 0, 0
        width = int(wr.right - wr.left)
        height = int(wr.bottom - wr.top)

    if width <= 0 or height <= 0:
        return {"mode": mode, "ok": False, "error": "empty_window_rect"}

    screen_dc = user32.GetDC(None)
    if not screen_dc:
        return {"mode": mode, "ok": False, "error": "get_screen_dc_failed"}

    mem_dc = None
    hbmp = None
    old_obj = None
    try:
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        hbmp = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
        if not mem_dc or not hbmp:
            return {"mode": mode, "ok": False, "error": "gdi_alloc_failed"}
        old_obj = gdi32.SelectObject(mem_dc, hbmp)

        if mode == "printwindow_pw2":
            api_ok = bool(user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT))
        elif mode == "printwindow_pw0":
            api_ok = bool(user32.PrintWindow(hwnd, mem_dc, 0))
        elif mode == "bitblt_screen":
            api_ok = bool(
                gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc, src_x, src_y, SRCCOPY | CAPTUREBLT)
            )
        else:
            return {"mode": mode, "ok": False, "error": "unknown_mode"}

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        raw_buf = ctypes.create_string_buffer(width * height * 4)
        lines = gdi32.GetDIBits(
            mem_dc, hbmp, 0, height, raw_buf, ctypes.byref(bmi), DIB_RGB_COLORS
        )
        if lines <= 0:
            return {
                "mode": mode,
                "api_returned_ok": api_ok,
                "ok": False,
                "error": "get_dibits_failed",
            }

        buf_bytes = raw_buf.raw
        step = 4 if (width * height) > 1_200_000 else 2
        full_stats = _analyze_bgra_region(buf_bytes, width, height, 0, 0, width, height, step=step)
        # Interior 60% ROI avoids mistaking a non-black titlebar/border for rendered GPU content
        mx = int(width * 0.2)
        my = int(height * 0.2)
        center_stats = _analyze_bgra_region(
            buf_bytes, width, height, mx, my, width - mx, height - my, step=step
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        return {
            "mode": mode,
            "api_returned_ok": api_ok,
            "ok": True,
            "width": width,
            "height": height,
            "sample_step": step,
            "elapsed_ms": elapsed_ms,
            "full_window": full_stats,
            "client_center_60pct": center_stats,
            "non_black_verified": (
                api_ok
                and not full_stats["is_black_screen"]
                and not center_stats["is_black_screen"]
            ),
        }
    finally:
        if old_obj and mem_dc:
            gdi32.SelectObject(mem_dc, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(None, screen_dc)


def probe_screenshots(hwnd: int) -> dict[str, Any]:
    is_fg = int(user32.GetForegroundWindow() or 0) == int(hwnd)
    is_iconic = bool(user32.IsIconic(hwnd))
    modes = ["printwindow_pw2", "printwindow_pw0", "bitblt_screen"]
    captures = {m: _capture_and_measure(hwnd, m) for m in modes}

    pw2 = captures["printwindow_pw2"]
    pw0 = captures["printwindow_pw0"]
    blt = captures["bitblt_screen"]
    if pw2.get("non_black_verified") and not pw2["client_center_60pct"]["is_uniform_blank"]:
        recommendation = "PrintWindow(PW_RENDERFULLCONTENT=2)"
        rationale = (
            "Non-black, non-blank interior content verified without requiring foreground focus; "
            "safe against occlusion and suitable as Phase 1 default OCR capture backend."
        )
    elif blt.get("non_black_verified") and not blt["client_center_60pct"]["is_uniform_blank"]:
        recommendation = "WGC/DXGI or BitBlt(foreground/unoccluded fallback)"
        rationale = (
            "PrintWindow(PW_RENDERFULLCONTENT) failed or returned blank/black content; "
            "must evaluate Windows.Graphics.Capture (WGC) / DXGI for background capture."
        )
    else:
        recommendation = "BLOCKED_NEEDS_WGC_OR_DXGI"
        rationale = "All GDI capture paths produced black or blank interior frames."

    return {
        "hwnd_hex": hex(int(hwnd)),
        "window_is_foreground": is_fg,
        "window_is_iconic": is_iconic,
        "saved_to_disk": False,
        "captures": captures,
        "recommended_backend": recommendation,
        "rationale": rationale,
    }


# ------------------------------------------------------------------ Silent local build toolchain audit

def _run_version(cmd: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        return out[0].strip() if out else ""
    except Exception:
        return None


def probe_toolchain() -> dict[str, Any]:
    home = Path.home()

    def _find_tool(name: str, extra_paths: list[Path]) -> dict[str, Any]:
        found = shutil.which(name)
        if not found:
            for p in extra_paths:
                if p.is_file():
                    found = str(p)
                    break
        if not found:
            return {"installed": False, "path": None, "version": None}
        ver = _run_version([found, "--version"])
        return {"installed": True, "path": redact_user_path(found), "version": ver}

    rust = {
        "rustc": _find_tool("rustc", [home / ".cargo" / "bin" / "rustc.exe"]),
        "cargo": _find_tool("cargo", [home / ".cargo" / "bin" / "cargo.exe"]),
        "rustup": _find_tool("rustup", [home / ".cargo" / "bin" / "rustup.exe"]),
    }

    node = {
        "node": _find_tool("node", [Path(r"C:\Program Files\nodejs\node.exe")]),
        "npm": _find_tool("npm", [Path(r"C:\Program Files\nodejs\npm.cmd")]),
        "pnpm": _find_tool("pnpm", []),
    }

    gcc_candidates = [
        Path(r"C:\msys64\mingw64\bin\gcc.exe"),
        Path(r"C:\msys64\ucrt64\bin\gcc.exe"),
        Path(r"C:\mingw64\bin\gcc.exe"),
        Path(r"C:\TDM-GCC-64\bin\gcc.exe"),
        Path(r"C:\Strawberry\c\bin\gcc.exe"),
        home / "scoop" / "shims" / "gcc.exe",
    ]
    clang_candidates = [
        Path(r"C:\Program Files\LLVM\bin\clang.exe"),
        Path(r"C:\msys64\clang64\bin\clang.exe"),
        home / "scoop" / "shims" / "clang.exe",
    ]
    compilers = {
        "gcc": _find_tool("gcc", gcc_candidates),
        "g++": _find_tool("g++", [p.with_name("g++.exe") for p in gcc_candidates]),
        "clang": _find_tool("clang", clang_candidates),
        "clang_cl": _find_tool("clang-cl", [Path(r"C:\Program Files\LLVM\bin\clang-cl.exe")]),
        "lld": _find_tool("lld-link", [Path(r"C:\Program Files\LLVM\bin\lld-link.exe")]),
        "cl_on_path": _find_tool("cl", []),
    }

    # Check common MinGW / LLVM / MSYS2 / VS directories
    existing_dirs = []
    for d in (
        r"C:\msys64",
        r"C:\mingw64",
        r"C:\MinGW",
        r"C:\TDM-GCC-64",
        r"C:\Strawberry",
        r"C:\Program Files\LLVM",
        r"C:\Program Files\Microsoft Visual Studio",
        r"C:\Program Files (x86)\Microsoft Visual Studio",
        r"C:\Program Files (x86)\Windows Kits\10",
        r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application",
    ):
        if Path(d).exists():
            existing_dirs.append(d)

    # vswhere check (read-only)
    vswhere = Path(r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe")
    vs_instances: list[dict[str, Any]] = []
    if vswhere.is_file():
        try:
            proc = subprocess.run(
                [str(vswhere), "-all", "-products", "*", "-format", "json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                raw_inst = json.loads(proc.stdout)
                for item in raw_inst:
                    vs_instances.append({
                        "displayName": item.get("displayName"),
                        "installationVersion": item.get("installationVersion"),
                        "installationPath": item.get("installationPath"),
                        "productId": item.get("productId"),
                    })
        except Exception:
            pass

    # Scan for cl.exe / link.exe under Microsoft Visual Studio
    msvc_cl_paths = [
        redact_user_path(p)
        for p in glob.glob(r"C:\Program Files*\Microsoft Visual Studio\*\*\VC\Tools\MSVC\*\bin\Hostx64\x64\cl.exe")
    ]

    # Windows SDK versions & subdirs
    sdk_root = Path(r"C:\Program Files (x86)\Windows Kits\10")
    sdk_subdirs = sorted(p.name for p in sdk_root.iterdir() if p.is_dir()) if sdk_root.is_dir() else []
    sdk_inc_root = sdk_root / "Include"
    sdk_lib_root = sdk_root / "Lib"
    sdk_versions_inc = sorted(p.name for p in sdk_inc_root.iterdir() if p.is_dir()) if sdk_inc_root.is_dir() else []
    sdk_versions_lib = sorted(p.name for p in sdk_lib_root.iterdir() if p.is_dir()) if sdk_lib_root.is_dir() else []

    # WebView2 versions
    wv2_root = Path(r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application")
    wv2_versions = sorted(
        p.name for p in wv2_root.iterdir()
        if p.is_dir() and re.match(r"^\d+\.", p.name)
    ) if wv2_root.is_dir() else []

    can_build_tauri_locally = (
        rust["cargo"]["installed"]
        and node["node"]["installed"]
        and (bool(msvc_cl_paths) or compilers["cl_on_path"]["installed"] or compilers["gcc"]["installed"])
        and bool(sdk_versions_lib)
    )

    return {
        "rust": rust,
        "node": node,
        "compilers": compilers,
        "vswhere_present": vswhere.is_file(),
        "vs_instances": vs_instances,
        "msvc_cl_x64_paths": msvc_cl_paths,
        "windows_sdk_10_subdirs": sdk_subdirs,
        "windows_sdk_10_include_versions": sdk_versions_inc,
        "windows_sdk_10_lib_versions": sdk_versions_lib,
        "webview2_versions": wv2_versions,
        "existing_toolchain_dirs": existing_dirs,
        "can_build_tauri_locally_now": can_build_tauri_locally,
    }


# ------------------------------------------------------------------ Gate 0 evaluation & CLI

def evaluate_gate0(
    wake_res: dict[str, Any],
    uia_res: dict[str, Any] | None,
    shot_res: dict[str, Any] | None,
) -> dict[str, Any]:
    reasons: list[str] = []
    if not wake_res.get("main_window"):
        return {
            "status": "BLOCKED",
            "reasons": ["no_visible_boss_main_window"],
        }

    if not uia_res or uia_res.get("error"):
        return {
            "status": "BLOCKED",
            "reasons": [uia_res.get("error", "uia3_probe_missing") if uia_res else "uia3_probe_missing"],
        }

    docs = uia_res.get("documents") or []
    if not docs:
        return {
            "status": "BLOCKED",
            "reasons": ["no_chromium_document_node_exposed"],
        }

    if not shot_res:
        return {"status": "BLOCKED", "reasons": ["screenshot_probe_missing"]}

    pw2_ok = bool(shot_res["captures"]["printwindow_pw2"].get("non_black_verified"))
    blt_ok = bool(shot_res["captures"]["bitblt_screen"].get("non_black_verified"))
    if not pw2_ok and not blt_ok:
        return {"status": "BLOCKED", "reasons": ["all_capture_backends_black_screen"]}

    page_state = uia_res.get("inferred_page_state", "unknown_or_empty")
    matched_classes = set((uia_res.get("web_contract_matched_classes") or {}).keys())
    wb = uia_res.get("workbench_structure") or {}
    layers = wb.get("layer_summaries") or []
    all_aids = {
        aid for layer in layers for aid in (layer.get("automation_id_samples") or [])
    }
    raw_card_rows = wb.get("business_candidate_cards_raw") or []
    candidate_cards_found = sum(
        1
        for row in raw_card_rows
        for card in (row.get("cards") or [])
        if card.get("button_labels_inside")
    )
    has_semantic_recommend = (
        ("recommend-list" in all_aids)
        and ("headerWrap" in all_aids)
        and (candidate_cards_found > 0)
    )
    has_resume_view = ("lib-standard-resume" in matched_classes) or any(
        "c-resume" in d["url"]["pattern"] for d in docs
    )
    has_chat_view = ("boss-chat-editor-input" in matched_classes) or any(
        "/web/client/index" in d["url"]["pattern"] or "/web/chat/index" in d["url"]["pattern"]
        for d in docs
    )

    if not pw2_ok:
        reasons.append("printwindow_pw2_black_or_blank_fallback_needed")
    if any(d.get("uses_msaa_ia2_proxy") for d in docs) and (
        uia_res.get("class_name_nonempty_nodes", 0) == 0
    ):
        reasons.append("chromium_uses_msaa_ia2_proxy_css_classname_empty")
    if page_state != "logged_in_workbench":
        reasons.append(f"client_not_on_logged_in_workbench:{page_state}")
    else:
        if "card-item" not in matched_classes and not has_semantic_recommend:
            reasons.append("recommend_card_item_not_sampled_on_current_tab")
        if not has_resume_view:
            reasons.append("resume_overlay_not_sampled_on_current_view")
        if not has_chat_view:
            reasons.append("chat_editor_not_sampled_on_current_tab")

    status = "PASS" if not reasons else "PARTIAL"
    return {
        "status": status,
        "reasons": reasons,
        "gate05_semantic_summary": {
            "logged_in_workbench": page_state == "logged_in_workbench",
            "recommend_semantic_verified": has_semantic_recommend,
            "candidate_cards_detected_raw_view": candidate_cards_found,
            "automation_ids_found": sorted(all_aids),
            "resume_overlay_sampled": has_resume_view,
            "chat_view_sampled": has_chat_view,
            "printwindow_pw2_verified": pw2_ok,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Gate 0 read-only UIA3 + screenshot + toolchain probe for BOSS Electron client."
    )
    parser.add_argument(
        "--boss-exe",
        default=r"C:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe",
        help="Path to boss-zhipin.exe for single-instance tray wake-up.",
    )
    parser.add_argument(
        "--no-wake",
        action="store_true",
        help="Do not attempt to wake BOSS from tray if no visible window exists.",
    )
    parser.add_argument(
        "--wake-timeout",
        type=float,
        default=5.0,
        help="Seconds to wait for main window visibility after single-instance wake (default: 5.0).",
    )
    parser.add_argument(
        "--ax-timeout",
        type=float,
        default=2.0,
        help="Seconds to retry Document query for Chromium AXTree lazy loading (default: 2.0).",
    )
    parser.add_argument(
        "--max-nodes",
        type=int,
        default=8000,
        help="Maximum descendant nodes to scan per Document (default: 8000).",
    )
    parser.add_argument(
        "--skip-toolchain",
        action="store_true",
        help="Skip local build toolchain audit.",
    )
    parser.add_argument(
        "--out",
        default="",
        help="Optional path to write sanitized JSON output (never contains PII or images).",
    )
    args = parser.parse_args()

    _enable_dpi_awareness()

    boss_exe = Path(args.boss_exe)
    # If default path missing, auto-detect from currently running boss-zhipin.exe process
    if not boss_exe.is_file():
        for proc in list_boss_processes():
            if proc["exe"].lower() == "boss-zhipin.exe" and proc["path"]:
                boss_exe = Path(proc["path"])
                break

    wake_res = ensure_boss_visible(boss_exe, wake=not args.no_wake, wake_timeout=args.wake_timeout)
    main_win = wake_res.get("main_window")

    uia_res = None
    shot_res = None
    if main_win:
        hwnd = int(main_win["hwnd"])
        uia_res = probe_uia3(
            main_hwnd=hwnd,
            all_top_windows=wake_res.get("all_top_windows") or [],
            ax_timeout=args.ax_timeout,
            max_nodes=args.max_nodes,
        )
        shot_res = probe_screenshots(hwnd)

    toolchain_res = None if args.skip_toolchain else probe_toolchain()
    gate0 = evaluate_gate0(wake_res, uia_res, shot_res)

    report = {
        "probe_version": "1.1.0",
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "python_version": sys.version.split()[0],
        "comtypes_source": redact_user_path(VENDOR_SOURCE),
        "read_only_asserted": True,
        "pii_redacted": True,
        "screenshots_saved_to_disk": False,
        "gate0": gate0,
        "tray_and_window": wake_res,
        "uia3_axtree": uia_res,
        "screenshot_probe": shot_res,
        "toolchain_audit": toolchain_res,
    }

    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(payload + "\n", encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(payload)
    return 0 if gate0["status"] in ("PASS", "PARTIAL") else 2


if __name__ == "__main__":
    raise SystemExit(main())
