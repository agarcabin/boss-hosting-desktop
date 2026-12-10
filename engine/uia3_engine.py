"""UIA3-only automation engine for the BOSS recruiting workflow.

Every element lookup, pattern read and pattern action goes through the
UI Automation COM API (IUIAutomation, "UIA3"). No System.Windows.Automation
and no oleacc/MSAA calls are used here.

The command line mirrors the JSON contracts of the former PowerShell scripts
so callers can switch backends through BOSS_UIA_BACKEND.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import sys
import time
import uuid
from ctypes import wintypes
from pathlib import Path

VENDOR = Path(__file__).resolve().parent / "_vendor"
if VENDOR.is_dir():
    sys.path.insert(0, str(VENDOR))

import comtypes.client  # noqa: E402
import comtypes.gen.UIAutomationClient as U  # noqa: E402


# ---------------------------------------------------------------- constants

SCOPE_CHILDREN = 2
SCOPE_DESCENDANTS = 4

P_RUNTIME_ID = 30000
P_CONTROL_TYPE = 30003
P_NAME = 30005
P_IS_ENABLED = 30010
P_AUTOMATION_ID = 30011
P_CLASS_NAME = 30012
P_IS_OFFSCREEN = 30022
P_ITEM_STATUS = 30026

CT_BUTTON = 50000
CT_EDIT = 50004
CT_TEXT = 50020
CT_DOCUMENT = 50030
CT_WINDOW = 50032
CT_LIST_ITEM = 50007

PAT_INVOKE = 10000
PAT_VALUE = 10002
PAT_SCROLL = 10004
PAT_EXPAND_COLLAPSE = 10005
PAT_SELECTION_ITEM = 10010
PAT_TEXT = 10014
PAT_SCROLL_ITEM = 10017
PAT_LEGACY = 10018

SCROLL_NO_AMOUNT = 2
SCROLL_LARGE_INCREMENT = 4

MAX_NODES = 8000

DOC_URL_RE = re.compile(r"^https://www\.zhipin\.com/web/((?:client|chat)/recommend|frame/(recommend|c-resume)/)")
RECOMMENDATION_URL_RE = re.compile(r"^https://www\.zhipin\.com/web/(?:client|chat)/recommend(?:[/?#]|$)")
ANY_BOSS_RE = re.compile(r"^https://www\.zhipin\.com(?:/|$)")
RECOMMENDATION_END_LABELS = (
    "没有更多推荐牛人了", "没有更多候选人了", "没有更多牛人了",
    "暂无推荐牛人", "暂无符合条件的牛人", "没有符合条件的牛人",
)

CONTROL_NAMES = {
    CT_BUTTON: "Button",
    CT_EDIT: "Edit",
    CT_TEXT: "Text",
    CT_DOCUMENT: "Document",
    CT_WINDOW: "Window",
    CT_LIST_ITEM: "ListItem",
}

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
ctypes.windll.shcore.SetProcessDpiAwareness(2)
user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))


class EngineError(Exception):
    pass


def fail(code):
    raise EngineError(code)


# ---------------------------------------------------------------- primitives

def prop(element, name, default=None):
    try:
        return getattr(element, name)
    except Exception:
        return default


def runtime_id(element):
    try:
        return [int(value) for value in element.GetRuntimeId()]
    except Exception:
        return []


def rid_key(element):
    return ",".join(str(value) for value in runtime_id(element))


def element_name(element):
    value = prop(element, "CurrentName", "")
    return value or ""


def element_class(element):
    value = prop(element, "CurrentClassName", "")
    return value or ""


def class_tokens(element):
    return re.split(r"\s+", element_class(element).strip()) if element_class(element) else []


def control_type(element):
    value = prop(element, "CurrentControlType", 0)
    try:
        return int(value)
    except Exception:
        return 0


def is_offscreen(element):
    return bool(prop(element, "CurrentIsOffscreen", False))


def bounds(element):
    try:
        rect = element.CurrentBoundingRectangle
        return {
            "x": float(rect.left),
            "y": float(rect.top),
            "width": float(rect.right - rect.left),
            "height": float(rect.bottom - rect.top),
        }
    except Exception:
        return {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0}


def pattern(element, pattern_id, interface):
    try:
        pointer = element.GetCurrentPattern(pattern_id)
        if not pointer:
            return None
        return pointer.QueryInterface(interface)
    except Exception:
        return None


def value_pattern(element):
    return pattern(element, PAT_VALUE, U.IUIAutomationValuePattern)


def element_value(element):
    found = value_pattern(element)
    if not found:
        return ""
    try:
        return found.CurrentValue or ""
    except Exception:
        return ""


def scroll_pattern(element):
    return pattern(element, PAT_SCROLL, U.IUIAutomationScrollPattern)


def invoke_pattern(element):
    return pattern(element, PAT_INVOKE, U.IUIAutomationInvokePattern)


def text_pattern(element):
    return pattern(element, PAT_TEXT, U.IUIAutomationTextPattern)


def legacy_pattern(element):
    return pattern(element, PAT_LEGACY, U.IUIAutomationLegacyIAccessiblePattern)


def selection_item_pattern(element):
    return pattern(element, PAT_SELECTION_ITEM, U.IUIAutomationSelectionItemPattern)


def expand_collapse_pattern(element):
    return pattern(element, PAT_EXPAND_COLLAPSE, U.IUIAutomationExpandCollapsePattern)


def scroll_item_pattern(element):
    return pattern(element, PAT_SCROLL_ITEM, U.IUIAutomationScrollItemPattern)


def has_invoke(element):
    return invoke_pattern(element) is not None


# ---------------------------------------------------------------- process info

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
FILETIME_EPOCH_OFFSET = 504911232000000000


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


def process_image_name(pid):
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
        return ""
    finally:
        kernel32.CloseHandle(handle)


def process_started_ticks(pid):
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        creation = FILETIME()
        exit_time = FILETIME()
        kernel = FILETIME()
        user = FILETIME()
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            return ""
        value = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
        return str(value + FILETIME_EPOCH_OFFSET)
    finally:
        kernel32.CloseHandle(handle)


def foreground_hwnd():
    return int(user32.GetForegroundWindow())


# ---------------------------------------------------------------- session

class Session:
    def __init__(self, binding_path=None, hwnd=0, unbound=False, dismiss_notice=True):
        self.uia = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
        self.binding_path = binding_path or os.environ.get("BOSS_BROWSER_BINDING", "")
        self.binding = {}
        self.hwnd = int(hwnd or 0)
        if unbound:
            try:
                self.root = (
                    self.uia.ElementFromHandle(self.hwnd)
                    if self.hwnd
                    else self.uia.GetRootElement()
                )
            except Exception:
                fail("window_unavailable")
            self.bound = self.root
            return
        self._load_binding()
        self.root = self._window_root()
        self.bound = self._bound_document()
        if dismiss_notice:
            dismiss_login_notice(self)

    # -- binding -----------------------------------------------------
    def _load_binding(self):
        if not self.binding_path or not Path(self.binding_path).exists():
            fail("boss_window_binding_required")
        try:
            self.binding = json.loads(Path(self.binding_path).read_text(encoding="utf-8-sig"))
        except Exception:
            fail("invalid_boss_window_binding")
        target = self.binding.get("browser_target")
        if target not in ("boss_electron", "codex_iab"):
            fail("invalid_boss_window_binding")
        if target == "codex_iab" and not self.binding.get("chat_title"):
            fail("invalid_boss_window_binding")
        bound_hwnd = int(self.binding.get("hwnd") or 0)
        if self.hwnd and self.hwnd != bound_hwnd:
            fail("external_browser_window_forbidden")
        self.hwnd = self.hwnd or bound_hwnd
        if not self.hwnd:
            fail("invalid_boss_window_binding")
        pid = int(self.binding.get("process_id") or 0)
        exe = Path(process_image_name(pid)).name.lower()
        allowed_hosts = ("boss-zhipin.exe",) if target == "boss_electron" else ("boss-zhipin.exe", "codex.exe", "chatgpt.exe")
        if exe not in allowed_hosts:
            fail("boss_host_changed")
        expected = str(self.binding.get("process_started_ticks") or "")
        if expected and process_started_ticks(pid) != expected:
            fail("boss_host_changed")

    def _window_root(self):
        try:
            root = self.uia.ElementFromHandle(self.hwnd)
        except Exception:
            fail("codex_iab_window_changed")
        if prop(root, "CurrentProcessId", 0) != int(self.binding.get("process_id") or 0):
            fail("codex_iab_window_changed")
        return root

    def _bound_document(self):
        target = [int(value) for value in self.binding.get("document_runtime_id") or []]
        if not target:
            fail("codex_iab_document_lost_rebind_required")
        for node in self.all_documents(self.root):
            if runtime_id(node) == target:
                if is_offscreen(node):
                    fail("codex_iab_document_lost_rebind_required")
                if not ANY_BOSS_RE.match(element_value(node)):
                    fail("codex_iab_not_boss")
                return node
        fail("codex_iab_document_lost_rebind_required")

    def value(self):
        return str(self.binding.get("binding_id") or "")

    # -- element access ----------------------------------------------
    def find_all(self, element, condition):
        try:
            found = element.FindAll(SCOPE_DESCENDANTS, condition)
        except Exception:
            return []
        count = int(found.Length)
        if count > MAX_NODES:
            fail("uia3_tree_exceeds_bound")
        return [found.GetElement(index) for index in range(count)]

    def find_first(self, element, condition):
        try:
            return element.FindFirst(SCOPE_DESCENDANTS, condition)
        except Exception:
            return None

    def all_elements(self, element):
        return self.find_all(element, self.uia.CreateTrueCondition())

    def _render_child_handles(self):
        if not self.hwnd or os.name != "nt":
            return []
        handles = []
        cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _collect(child, _lparam):
            if len(handles) >= 64:
                return False
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(child, buf, len(buf))
            if buf.value == "Chrome_RenderWidgetHostHWND":
                handles.append(int(child))
            return True

        cb = cb_type(_collect)
        try:
            user32.EnumChildWindows(int(self.hwnd), cb, 0)
        except Exception:
            return []
        return handles

    def all_documents(self, element):
        found = [element] + self.find_all(
            element, self.uia.CreatePropertyCondition(P_CONTROL_TYPE, CT_DOCUMENT)
        )
        if element is self.root:
            seen = {rid_key(node) for node in found}
            for child_hwnd in self._render_child_handles():
                try:
                    child_root = self.uia.ElementFromHandle(child_hwnd)
                except Exception:
                    continue
                for node in [child_root] + self.find_all(
                    child_root, self.uia.CreatePropertyCondition(P_CONTROL_TYPE, CT_DOCUMENT)
                ):
                    key = rid_key(node)
                    if key not in seen:
                        seen.add(key)
                        found.append(node)
        return found

    def by_class(self, element, class_name):
        return self.find_all(
            element, self.uia.CreatePropertyCondition(P_CLASS_NAME, class_name)
        )

    def by_name(self, element, name):
        return self.find_all(element, self.uia.CreatePropertyCondition(P_NAME, name))

    def by_control_type(self, element, kind):
        return self.find_all(
            element, self.uia.CreatePropertyCondition(P_CONTROL_TYPE, kind)
        )

    def parent(self, element):
        try:
            return self.uia.RawViewWalker.GetParentElement(element)
        except Exception:
            return None

    def children(self, element):
        result = []
        try:
            child = self.uia.RawViewWalker.GetFirstChildElement(element)
        except Exception:
            return result
        while child:
            result.append(child)
            try:
                child = self.uia.RawViewWalker.GetNextSiblingElement(child)
            except Exception:
                break
        return result

    def next_sibling(self, element):
        try:
            return self.uia.RawViewWalker.GetNextSiblingElement(element)
        except Exception:
            return None

    def find_by_runtime(self, element, target):
        wanted = [int(value) for value in target]
        for node in self.all_elements(element):
            if runtime_id(node) == wanted:
                return node
        return None

    def assert_target(self, element):
        cursor = element
        for _ in range(100):
            if cursor is None:
                break
            if rid_key(cursor) == rid_key(self.bound):
                return
            if control_type(cursor) == CT_DOCUMENT:
                if ANY_BOSS_RE.match(element_value(cursor)):
                    return
            cursor = self.parent(cursor)
        fail("target_outside_bound_codex_iab")

    def documents(self):
        result = []
        for node in self.all_documents(self.bound):
            if is_offscreen(node):
                continue
            url = element_value(node)
            if DOC_URL_RE.match(url):
                result.append({"element": node, "url": url})
        return result

    def target(self, element, url):
        return {
            "browser_binding_id": self.value(),
            "hwnd": self.hwnd,
            "runtime_id": runtime_id(element),
            "name": element_name(element),
            "class_name": element_class(element),
            "document_url": url,
        }


# ---------------------------------------------------------------- login notice

CONFIRM_NAMES = {"确定", "确认", "OK"}


def login_notice_candidates(session, root):
    result = []
    for window in session.by_control_type(root, CT_WINDOW):
        name = element_name(window)
        if not name or "zhipin.com" not in name.lower():
            continue
        texts = [
            element_name(node)
            for node in session.by_control_type(window, CT_TEXT)
            if re.search(r"登录过|请勿重复登录", element_name(node))
        ]
        if not texts:
            continue
        buttons = []
        for node in session.by_control_type(window, CT_BUTTON):
            label = element_name(node).strip()
            if label in CONFIRM_NAMES and not is_offscreen(node):
                buttons.append({"name": label, "element": node})
        result.append({
            "name": name,
            "offscreen": is_offscreen(window),
            "texts": texts,
            "buttons": buttons,
        })
    return result


def dismiss_login_notice(session, timeout_ms=2000):
    candidates = [
        item for item in login_notice_candidates(session, session.root)
        if not item["offscreen"]
    ]
    if not candidates:
        return {"state": "not_found"}
    if len(candidates) != 1:
        fail("boss_login_notice_dialog_not_unique")
    target = candidates[0]
    if len(target["buttons"]) != 1:
        fail("boss_login_notice_confirm_not_unique:%d" % len(target["buttons"]))
    button = target["buttons"][0]["element"]
    route = dispatch_default(button)
    deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
    while True:
        try:
            fresh = session.uia.ElementFromHandle(session.hwnd)
            remaining = [
                item for item in login_notice_candidates(session, fresh)
                if not item["offscreen"]
            ]
        except Exception:
            remaining = []
        if not remaining:
            return {"state": "dismissed", "route": route, "dialog": target["name"]}
        if time.monotonic() >= deadline:
            break
        time.sleep(0.15)
    fail("boss_login_notice_dismiss_unconfirmed")


# ---------------------------------------------------------------- dispatch

def dispatch_default(element):
    """Use the MSAA default action exposed through UIA3 when available."""
    legacy = legacy_pattern(element)
    if legacy is not None:
        try:
            action = legacy.CurrentDefaultAction or ""
        except Exception:
            action = ""
        if action:
            legacy.DoDefaultAction()
            return "uia3_legacy"
    invoke = invoke_pattern(element)
    if invoke is None:
        fail("native_action_pattern_unavailable")
    invoke.Invoke()
    return "uia3_invoke"


def safe_dispatch(element):
    name = element_name(element)
    if re.search(r"举报|不合适|删除", name) or element_class(element) in ("btn-report", "btn-quxiao"):
        fail("forbidden_target")
    return dispatch_default(element)


# ---------------------------------------------------------------- keyboard

VK = {"Right": 0x27, "Left": 0x25, "Escape": 0x1B, "R": 0x52, "V": 0x56, "Enter": 0x0D}
KEYEVENTF_KEYUP = 0x0002


def key_down(vk):
    user32.keybd_event(vk, 0, 0, 0)


def key_up(vk):
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)


def press(vk):
    key_down(vk)
    key_up(vk)


def copy_to_clipboard(text):
    GMEM_MOVEABLE = 0x0002
    CF_UNICODETEXT = 13
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    encoded = text.encode("utf-16-le") + b"\x00\x00"
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
    if not handle:
        fail("clipboard_alloc_failed")
    pointer = kernel32.GlobalLock(handle)
    ctypes.memmove(pointer, encoded, len(encoded))
    kernel32.GlobalUnlock(handle)
    if not user32.OpenClipboard(None):
        fail("clipboard_unavailable")
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            fail("clipboard_set_failed")
    finally:
        user32.CloseClipboard()


def send_text(text):
    copy_to_clipboard(text)
    key_down(0x11)
    press(VK["V"])
    key_up(0x11)
    press(VK["Enter"])


def focus_inside_document(session, document_url):
    try:
        focused = session.uia.GetFocusedElement()
    except Exception:
        return False
    cursor = focused
    for _ in range(35):
        if cursor is None:
            return False
        if control_type(cursor) == CT_DOCUMENT and element_value(cursor) == document_url:
            return True
        cursor = session.parent(cursor)
    return False


# ---------------------------------------------------------------- query actions

def next_list_reveal_target(session, scroller, url):
    """Find the nearest accessible card completely below the list viewport."""
    viewport = bounds(scroller)
    if viewport["width"] <= 0 or viewport["height"] <= 0:
        return None
    bottom = viewport["y"] + viewport["height"]
    right = viewport["x"] + viewport["width"]
    nearest = None
    nearest_position = (float("inf"), float("inf"))
    for card in session.by_class(scroller, "card-item"):
        if not is_offscreen(card):
            continue
        rect = bounds(card)
        if (rect["height"] <= 0 or rect["width"] <= 0 or rect["y"] < bottom
                or rect["x"] >= right or rect["x"] + rect["width"] <= viewport["x"]):
            continue
        position = (rect["y"], rect["x"])
        if position < nearest_position and scroll_item_pattern(card) is not None:
            nearest = card
            nearest_position = position
    return session.target(nearest, url) if nearest is not None else None


def cmd_select(session, card_runtime=None, skip_file=None):
    skip = []
    if skip_file and Path(skip_file).exists():
        try:
            data = json.loads(Path(skip_file).read_text(encoding="utf-8"))
            skip = [item for item in data if isinstance(item, str)]
        except Exception:
            skip = []
    seen = set()
    cards = []
    ordered = []
    scroll_scope = None
    documents = session.documents()
    for doc in documents:
        if "c-resume" in doc["url"]:
            continue
        for card in session.by_class(doc["element"], "card-item"):
            if is_offscreen(card):
                continue
            card_name = element_name(card)
            if re.search(r"当前职位可升级曝光效果|您的职位更新未满24小时|去升级|热搜牛人推荐|广告牛人推荐|广告.*牛人推荐|广告推荐|查看更多", card_name):
                continue
            ancestor = card
            scroll_percent = -1
            for _ in range(10):
                if ancestor is None:
                    break
                found = scroll_pattern(ancestor)
                if found is not None:
                    try:
                        if found.CurrentVerticallyScrollable:
                            scroll_percent = found.CurrentVerticalScrollPercent
                            if scroll_percent < 100 and scroll_scope is None:
                                scroll_scope = (ancestor, doc["url"])
                            break
                    except Exception:
                        pass
                ancestor = session.parent(ancestor)
            units = [child for child in session.children(card) if "candidate-card-wrap" in class_tokens(child)]
            if not units:
                units = [card]
            viewport = bounds(doc["element"])
            for unit in units:
                key = rid_key(unit)
                if key in seen:
                    continue
                seen.add(key)
                if "anonymous-geek-guide-card" in class_tokens(unit):
                    continue
                if element_name(unit) == "广告":
                    continue
                wrapped = session.all_elements(unit)
                if any(element_name(node) == "广告" for node in wrapped):
                    continue
                ordered.append(key)
                if key in skip:
                    continue
                viewed = any(
                    re.search(r"\b(candidate-card-wrap|card-inner)\b.*\bhas-viewed\b", element_class(node))
                    for node in wrapped
                ) or re.search(r"\bhas-viewed\b", element_class(unit))
                if viewed:
                    continue
                name_node = next(
                    (
                        node for node in wrapped
                        if re.search(r"(^|[- ])name($|[- ])", element_class(node))
                        and element_name(node)
                        and len(element_name(node)) < 35
                    ),
                    None,
                )
                avatar_node = next(
                    (
                        node for node in wrapped
                        if element_class(node) == "avatar"
                        and element_name(node)
                        and len(element_name(node)) < 35
                        and not re.search(r"(?i)头像|图片|说明|avatar|profile", element_name(node))
                    ),
                    None,
                )
                action_button = next(
                    (
                        node for node in wrapped
                        if control_type(node) == CT_BUTTON
                        and element_name(node) in ("打招呼", "继续沟通", "继续打招呼")
                    ),
                    None,
                )
                fallback_name = ""
                for node in wrapped:
                    if control_type(node) != CT_TEXT or not element_name(node):
                        continue
                    candidate_name = re.sub(r"\s*[.。]\s*要获取缺失的图片说明.*$", "", element_name(node)).strip()
                    if (
                        candidate_name
                        and not re.search(
                            r"^(面议|\d.*K|\d+岁|\d+年|.*活跃$|初中及以下|高中|中专/中技|大专|本科|离职-|在职-|温州|普工|组装|操作工|打招呼)$",
                            candidate_name,
                        )
                        and len(candidate_name) < 30
                    ):
                        fallback_name = candidate_name
                        break
                if name_node is None and avatar_node is None and action_button is None:
                    continue
                if name_node is not None:
                    candidate_name = element_name(name_node)
                elif avatar_node is not None:
                    candidate_name = element_name(avatar_node)
                elif fallback_name:
                    candidate_name = fallback_name
                else:
                    candidate_name = "姓名未暴露·卡片%d" % (len(cards) + 1)
                open_node = invoker(session, unit)
                rect = bounds(unit)
                business = ""
                automation_id = prop(unit, "CurrentAutomationId", "") or ""
                match = re.match(r"^(?:geek|candidate|resume)[-_]([A-Za-z0-9_-]{12,})$", automation_id)
                if match:
                    business = match.group(1)
                visible_width = max(0.0, min(rect["x"] + rect["width"], viewport["x"] + viewport["width"]) - max(rect["x"], viewport["x"]))
                visible_height = max(0.0, min(rect["y"] + rect["height"], viewport["y"] + viewport["height"]) - max(rect["y"], viewport["y"]))
                summary = "\n".join(element_name(node) for node in wrapped if element_name(node))
                if not summary:
                    summary = element_name(card)
                cards.append({
                    "candidate_id": ("boss-geek:" + business) if business else ("uia-card:" + key),
                    "business_id": business,
                    "candidate_name": candidate_name,
                    "card_runtime": key,
                    "card_target": session.target(unit, doc["url"]),
                    "open_target": session.target(open_node, doc["url"]) if open_node is not None else None,
                    "hwnd": session.hwnd,
                    "summary": summary,
                    "readable_text": summary,
                    "scroll_percent": scroll_percent,
                    "bounds": rect,
                    "fully_visible": visible_width > 0 and visible_height > 0,
                })
    if not cards and scroll_scope is None:
        for doc in documents:
            if "c-resume" in doc["url"]:
                continue
            found = scroll_pattern(doc["element"])
            if found is not None:
                try:
                    if found.CurrentVerticallyScrollable and found.CurrentVerticalScrollPercent < 100:
                        scroll_scope = (doc["element"], doc["url"])
                        break
                except Exception:
                    pass
    navigation = {
        "scroll_target": session.target(*scroll_scope) if scroll_scope else None,
        "reveal_target": next_list_reveal_target(session, *scroll_scope) if scroll_scope else None,
    }
    if scroll_scope is None:
        navigation["end_of_list"] = any(
            not is_offscreen(node)
            for doc in documents
            if "frame/recommend/" in doc["url"]
            for label in RECOMMENDATION_END_LABELS
            for node in session.by_name(doc["element"], label)
        )
    if cards:
        cards.sort(key=lambda item: (round(item["bounds"]["y"] / 18), item["bounds"]["x"]))
        return {
            "state": "candidate",
            "candidate": cards[0],
            "candidates": cards,
            "ordered_runtime_ids": ordered,
            "resume_open": any("c-resume" in doc["url"] for doc in documents),
            **navigation,
        }
    return {"state": "no_visible_candidate", **navigation}


def invoker(session, node):
    if has_invoke(node):
        return node
    queue = [(node, 0)]
    count = 0
    while queue and count < 100:
        current, depth = queue.pop(0)
        count += 1
        if has_invoke(current) and not re.search(r"打招呼|继续沟通|举报|不合适|删除|收藏", element_name(current)):
            return current
        if depth >= 4:
            continue
        for child in session.children(current):
            queue.append((child, depth + 1))
    return None


def cmd_card_open(session, card_runtime):
    hits = []
    seen = set()
    for doc in session.documents():
        if "c-resume" in doc["url"]:
            continue
        for card in session.all_elements(doc["element"]):
            tokens = class_tokens(card)
            if "card-item" not in tokens and "candidate-card-wrap" not in tokens:
                continue
            key = rid_key(card)
            if key != card_runtime or is_offscreen(card) or key in seen:
                continue
            seen.add(key)
            open_node = invoker(session, card)
            if open_node is not None:
                hits.append({"target": session.target(open_node, doc["url"])})
    if len(hits) == 1:
        return {"state": "found", "match": hits[0]}
    return {"state": "unavailable", "count": len(hits)}


def cmd_resume_presence(session):
    resume_docs = [doc for doc in session.documents() if "c-resume" in doc["url"]]
    signal = set()
    for doc in session.documents():
        if "c-resume" in doc["url"]:
            continue
        for header in session.by_name(doc["element"], "经历概览"):
            if is_offscreen(header):
                continue
            panel = session.parent(header)
            if panel is None or element_class(panel) != "resume-item-detail":
                continue
            for node in session.by_control_type(panel, CT_TEXT)[:120]:
                if not is_offscreen(node):
                    signal.add(rid_key(node))
    return {
        "state": "present" if resume_docs else "absent",
        "hwnd": session.hwnd,
        "view_signature": ";".join(sorted(signal)),
        "document_target": session.target(resume_docs[-1]["element"], resume_docs[-1]["url"]) if resume_docs else None,
    }


def cmd_resume(session, full=False):
    import focus_guard

    parts = []
    seen = set()
    for doc in session.documents():
        if "c-resume" not in doc["url"]:
            continue
        for text in session.by_control_type(doc["element"], CT_TEXT):
            if not is_offscreen(text) and element_name(text) and rid_key(text) not in seen:
                seen.add(rid_key(text))
                parts.append(element_name(text))
    resume_text = "\n".join(parts)
    complete = False
    for doc in session.documents():
        if "c-resume" not in doc["url"]:
            continue
        found = text_pattern(doc["element"])
        if found is not None:
            try:
                whole = found.DocumentRange.GetText(-1)
            except Exception:
                whole = ""
            if whole:
                resume_text = "\n".join(item for item in (resume_text, whole) if item)
                complete = True
    if full and not complete:
        collected = set(parts)
        for doc in session.documents():
            if "c-resume" not in doc["url"]:
                continue
            nodes = [doc["element"]] + [
                node for node in session.find_all(
                    doc["element"],
                    session.uia.CreatePropertyCondition(30032, True),
                )
            ]
            ancestor = session.parent(doc["element"])
            for _ in range(12):
                if ancestor is None:
                    break
                try:
                    session.assert_target(ancestor)
                except Exception:
                    break
                nodes.append(ancestor)
                ancestor = session.parent(ancestor)
            scrollers = []
            for node in nodes:
                if is_offscreen(node):
                    continue
                found = scroll_pattern(node)
                if found is None:
                    continue
                try:
                    if found.CurrentVerticallyScrollable:
                        scrollers.append(node)
                except Exception:
                    pass
            preferred = [
                node for node in scrollers
                if element_class(node) == "resume-detail-wrap"
                or (prop(node, "CurrentAutomationId", "") or "") == "resume"
            ]
            if len(preferred) == 1:
                scrollers = preferred
            if len(scrollers) > 1:
                fail("resume_scroll_scope_ambiguous")
            if not scrollers:
                texts = session.by_control_type(doc["element"], CT_TEXT)
                if texts and not any(is_offscreen(node) and element_name(node) for node in texts):
                    complete = True
                continue
            scroller = scrollers[0]
            found = scroll_pattern(scroller)
            try:
                original = found.CurrentVerticalScrollPercent
            except Exception:
                original = 0
            deferred = False
            try:
                focus_guard.require_resume_scroll_ready()
                found.SetScrollPercent(-1, 0)
                for _ in range(40):
                    time.sleep(0.1)
                    try:
                        session.assert_target(scroller)
                    except Exception:
                        pass
                    for node in session.by_control_type(doc["element"], CT_TEXT):
                        if not is_offscreen(node) and element_name(node):
                            collected.add(element_name(node))
                    try:
                        if found.CurrentVerticalScrollPercent >= 99.9:
                            complete = True
                            break
                    except Exception:
                        break
                    focus_guard.require_resume_scroll_ready()
                    try:
                        found.Scroll(SCROLL_NO_AMOUNT, SCROLL_LARGE_INCREMENT)
                    except Exception:
                        break
            except focus_guard.ResumeScrollDeferred:
                deferred = True
                raise
            finally:
                if not deferred:
                    focus_guard.require_resume_scroll_ready()
                    try:
                        found.SetScrollPercent(-1, original)
                    except Exception:
                        pass
        if collected:
            resume_text = "\n".join(sorted(collected))
    overview_parts = []
    for doc in session.documents():
        if "c-resume" in doc["url"]:
            continue
        for header_name in (
            "经历概览", "期望职位", "期望岗位", "求职期望", "个人优势", "工作经历",
            "教育经历", "项目经历", "实习经历", "自我评价", "专业技能", "资格证书",
        ):
            for header in session.by_name(doc["element"], header_name):
                if is_offscreen(header):
                    continue
                panel = header
                doc_width = bounds(doc["element"])["width"]
                for _ in range(5):
                    panel = session.parent(panel)
                    if panel is None or control_type(panel) == CT_DOCUMENT:
                        break
                    if bounds(panel)["width"] > doc_width * 0.65:
                        break
                    texts = [
                        node for node in session.by_control_type(panel, CT_TEXT)
                        if not is_offscreen(node) and element_name(node)
                    ]
                    if len(texts) > 120:
                        break
                    if len(texts) > 2:
                        for text in texts:
                            if rid_key(text) not in seen:
                                seen.add(rid_key(text))
                                overview_parts.append(element_name(text))
                        break
    resume_docs = [doc for doc in session.documents() if "c-resume" in doc["url"]]
    detail_name = ""
    identity = ""
    for item in resume_docs:
        for node in session.all_elements(item["element"]):
            if element_class(node) in ("geek-name", "name") and not is_offscreen(node) and element_name(node):
                detail_name = element_name(node)
                break
        match = re.search(r"(?:encryptId|encryptGeekId|geekId|resumeId)=([^&]+)", item["url"])
        if match:
            identity = "resume:" + match.group(1)
    if not identity and len(resume_text) >= 80:
        digest = hashlib.sha256((detail_name + "\n" + resume_text).encode("utf-8")).hexdigest().upper()
        identity = "resume:" + digest
    overview_text = "\n".join(overview_parts)
    return {
        "state": "read",
        "read_complete": complete,
        "candidate_id": identity,
        "candidate_name": detail_name,
        "keyword_text": "\n".join(item for item in (resume_text, overview_text) if item),
        "resume_text": resume_text,
        "overview_text": overview_text,
        "source": "directed_resume_and_overview_uia3",
        "hwnd": session.hwnd,
        "document_target": session.target(resume_docs[0]["element"], resume_docs[0]["url"]) if resume_docs else None,
    }


def cmd_find(session, action, card_runtime=None):
    hits = []
    seen = set()
    for doc in session.documents():
        scope = doc["element"]
        if card_runtime:
            matches = [
                card for card in session.by_class(scope, "card-item")
                if rid_key(card) == card_runtime
            ]
            if not matches:
                continue
            scope = matches[0]
        names = {
            "Greeting": ("打招呼", "继续沟通", "继续打招呼"),
            "Close": ("关闭",),
            "CoworkerTab": ("同事沟通进度",),
        }.get(action, ())
        for name in names:
            for node in session.by_name(scope, name):
                key = rid_key(node)
                if is_offscreen(node) or key in seen:
                    continue
                seen.add(key)
                if action == "Greeting" and not card_runtime and any("c-resume" in item["url"] for item in session.documents()):
                    cursor = node
                    floating = False
                    for _ in range(10):
                        if cursor is None:
                            break
                        if re.search(r"resumeGreet|lib-standard-resume|dialog-footer", element_class(cursor)):
                            floating = True
                            break
                        cursor = session.parent(cursor)
                    if not floating:
                        continue
                if action == "CoworkerTab":
                    item = node
                    selected = False
                    tab_target = None
                    for _ in range(3):
                        if item is None:
                            break
                        pattern_selected = False
                        selection = selection_item_pattern(item)
                        if selection is not None:
                            try:
                                pattern_selected = bool(selection.CurrentIsSelected)
                            except Exception:
                                pattern_selected = False
                        selected = selected or pattern_selected or bool(
                            re.search(r"(^|\s)(active|selected|is-active|is-selected)(\s|$)", element_class(item))
                        )
                        if tab_target is None and has_invoke(item):
                            tab_target = session.target(item, doc["url"])
                        item = session.parent(item)
                    hits.append({"selected": selected, "target": tab_target, "label": name})
                    continue
                cursor = node
                for _ in range(3):
                    if cursor is None:
                        break
                    if has_invoke(cursor):
                        hits.append({"label": name, "target": session.target(cursor, doc["url"])})
                        break
                    cursor = session.parent(cursor)
        if action == "Next":
            condition = session.uia.CreatePropertyCondition(P_CLASS_NAME, "turn-btn next")
            for node in session.find_all(scope, condition):
                key = rid_key(node)
                if not is_offscreen(node) and key not in seen:
                    seen.add(key)
                    hits.append({"target": session.target(node, doc["url"])})
        if action == "Close":
            last_close = None
            if any("c-resume" in item["url"] for item in session.documents()):
                condition = session.uia.CreatePropertyCondition(P_CLASS_NAME, "close-btn")
                for close_doc in session.documents():
                    for node in session.find_all(close_doc["element"], condition):
                        if is_offscreen(node):
                            continue
                        parent = session.parent(node)
                        if parent is not None and re.search(
                            r"boss-layer__lock-scroll|lib-standard-resume", element_class(parent)
                        ):
                            last_close = {
                                "label": "关闭",
                                "target": session.target(node, close_doc["url"]),
                            }
            if last_close:
                hits = [last_close]
    if len(hits) == 1:
        return {"state": "found", "match": hits[0]}
    return {"state": "unavailable", "reason": "current_control_not_unique", "count": len(hits)}


def cmd_related_close(session, scope=None):
    hits = []
    condition = session.uia.CreatePropertyCondition(P_CLASS_NAME, "boss-popup__close")
    for node in session.find_all(session.root if scope is None else scope, condition):
        if is_offscreen(node):
            continue
        wrapper = session.parent(node)
        dialog = session.parent(wrapper) if wrapper is not None else None
        if wrapper is None or dialog is None:
            continue
        if (
            re.search(r"\banonymous-geek-guide-list-wrapper\b", element_class(wrapper))
            and re.search(r"(^| )active($| )", element_class(dialog))
            and "deactive" not in element_class(dialog)
        ):
            hits.append({
                "label": "Close related recommendations",
                "target": session.target(node, "https://www.zhipin.com/web/chat/recommend"),
            })
    if len(hits) == 1:
        return {"state": "found", "match": hits[0]}
    return {"state": "unavailable", "count": len(hits)}


def cmd_handoff_state(session):
    """Observe the bound recommendation page without activating a control."""
    if not RECOMMENDATION_URL_RE.match(element_value(session.bound)):
        return {"state": "not_recommendation"}
    documents = session.documents()
    resumes = [doc for doc in documents if "frame/c-resume/" in doc["url"]]
    resume_layer = any(
        not is_offscreen(node)
        for css_class in ("lib-standard-resume", "boss-layer__lock-scroll")
        for node in session.by_class(session.bound, css_class)
    )
    related = cmd_related_close(session, scope=session.bound)
    related_open = any(
        not is_offscreen(wrapper)
        and re.search(r"(^| )active($| )", element_class(session.parent(wrapper)))
        for wrapper in session.by_class(session.bound, "anonymous-geek-guide-list-wrapper")
    )
    return {"state": "recommendation",
            "resume_count": len(resumes), "resume_layer": resume_layer,
            "resume_document": (session.target(resumes[0]["element"], resumes[0]["url"])
                                if len(resumes) == 1 else None),
            "related": related, "related_open": related_open}


def cmd_page_job(session):
    labels = set()
    for class_name in ("job-select", "job-name", "position-select", "selected-job"):
        for node in session.by_class(session.root, class_name):
            if not is_offscreen(node) and element_name(node):
                labels.add(element_name(node))
    return {
        "state": "read" if len(labels) == 1 else "unknown",
        "display_name": next(iter(labels)) if len(labels) == 1 else None,
        "source": "directed_job_selector_uia3",
    }


def boss_filter_label(label):
    return bool(re.match(r"^筛选(?:条件)?(?:\s*(?:[·•:：]\s*\d+|[（(]\s*\d+\s*[)）]|\d+))?\s*$", label))


def cmd_filter_state(session, layout=False):
    buttons = []
    seen = set()
    docs = [doc for doc in session.documents() if "c-resume" not in doc["url"]]
    for doc in docs:
        for node in session.by_class(doc["element"], "filter-label-wrap"):
            key = rid_key(node)
            if not is_offscreen(node) and key not in seen:
                seen.add(key)
                buttons.append(node)
    if not buttons:
        for kind in (CT_BUTTON, CT_TEXT):
            for doc in docs:
                for node in session.by_control_type(doc["element"], kind):
                    key = rid_key(node)
                    if not is_offscreen(node) and boss_filter_label(element_name(node)) and key not in seen:
                        seen.add(key)
                        buttons.append(node)
            if buttons:
                break
    if len(buttons) != 1:
        return {
            "state": "unknown",
            "reason": "filter_control_not_unique" if buttons else "filter_control_not_found",
            "match_count": len(buttons),
        }
    button = buttons[0]
    rect = bounds(button)
    view = bounds(session.root)
    if layout:
        header_fits = (
            not is_offscreen(button)
            and rect["x"] >= view["x"]
            and rect["x"] + rect["width"] <= view["x"] + view["width"]
            and rect["y"] + rect["height"] <= view["y"] + view["height"]
            and rect["y"] >= view["y"]
        )
        cards_fit = True
        for doc in docs:
            for card in session.by_class(doc["element"], "card-item"):
                if is_offscreen(card):
                    continue
                card_rect = bounds(card)
                if card_rect["x"] < view["x"] - 2 or card_rect["x"] + card_rect["width"] > view["x"] + view["width"] + 2:
                    cards_fit = False
        return {
            "state": "read",
            "fits": header_fits and cards_fit,
            "header_fits": header_fits,
            "cards_fit_horizontally": cards_fit,
        }
    labels = [element_name(button)]
    for node in session.by_control_type(button, CT_TEXT):
        if not is_offscreen(node):
            labels.append(element_name(node))
    counts = set()
    for label in labels:
        for value in re.findall(r"\d+", label):
            counts.add(int(value))
    if len(counts) > 1:
        return {"state": "unknown", "reason": "filter_count_ambiguous"}
    return {
        "state": "read",
        "count": next(iter(counts)) if counts else 0,
        "has_number": bool(counts),
    }


def cmd_preferred_location(session):
    headers = []
    seen = set()
    for doc in session.documents():
        if "c-resume" in doc["url"]:
            continue
        for name in ("牛人分析器", "BOSS牛人分析器"):
            for node in session.by_name(doc["element"], name):
                key = rid_key(node)
                if not is_offscreen(node) and key not in seen:
                    seen.add(key)
                    headers.append(node)
    if len(headers) != 1:
        return {"state": "unknown", "reason": "unique_analyzer_panel_unavailable"}
    cursor = headers[0]
    panel = None
    inside_card = False
    for level in range(12):
        if cursor is None:
            break
        if re.search(r"card-item|resume-item|resume-text", element_class(cursor)):
            inside_card = True
            break
        if control_type(cursor) == CT_DOCUMENT:
            break
        if level > 0 and not is_offscreen(cursor) and bounds(cursor)["width"] <= bounds(session.root)["width"] * 0.65:
            panel = cursor
        cursor = session.parent(cursor)
    if inside_card or panel is None:
        return {"state": "unknown", "reason": "analyzer_scope_unconfirmed"}
    labels = []
    hidden_label = False
    seen_labels = set()
    panel_texts = [
        node for node in session.by_control_type(panel, CT_TEXT)
        if element_name(node)
    ]
    if len(panel_texts) > 120:
        return {"state": "unknown", "reason": "analyzer_scope_too_broad"}
    for node in panel_texts:
        if re.match(r"^偏好地点(?:\s|[：:]|$)", element_name(node)):
            if is_offscreen(node):
                hidden_label = True
            elif rid_key(node) not in seen_labels:
                seen_labels.add(rid_key(node))
                labels.append(node)
    if not labels:
        complete = (prop(panel, "CurrentItemStatus", "") in ("ready", "complete", "loaded")) or any(
            not is_offscreen(node) and element_name(node) in ("分析完成", "解析完成")
            for node in panel_texts
        )
        unread = any(element_name(node) and is_offscreen(node) for node in panel_texts)
        loading = any(re.search(r"加载中|分析中|正在解析|展开更多", element_name(node)) for node in panel_texts)
        can_scroll = False
        found = scroll_pattern(panel)
        if found is not None:
            try:
                can_scroll = bool(found.CurrentVerticallyScrollable)
            except Exception:
                can_scroll = False
        expanders = session.find_all(
            panel, session.uia.CreatePropertyCondition(30036, True)
        )
        for node in expanders:
            expander = expand_collapse_pattern(node)
            if expander is not None:
                try:
                    if expander.CurrentExpandCollapseState in (0, 1):
                        unread = True
                except Exception:
                    pass
        absent = complete and not hidden_label and not unread and not loading and not can_scroll
        return {
            "state": "absent" if absent else "unknown",
            "source": "directed_analyzer_preference",
            "reason": "completed_analyzer_has_no_preference_field" if absent else "analyzer_not_completely_inspected",
        }
    if len(labels) != 1:
        return {"state": "unknown", "reason": "preference_label_not_unique"}
    label = labels[0]
    text = re.sub(r"^偏好地点[：:\s]*", "", element_name(label)).strip()
    if not text:
        parent = session.parent(label)
        if (
            parent is not None
            and control_type(parent) != CT_DOCUMENT
            and bounds(parent)["width"] <= bounds(session.root)["width"] * 0.65
        ):
            row_texts = [
                node for node in session.by_control_type(parent, CT_TEXT)
                if not is_offscreen(node) and element_name(node)
            ]
            following = session.next_sibling(label)
            if (
                len(row_texts) == 2
                and following is not None
                and not is_offscreen(following)
                and control_type(following) == CT_TEXT
                and rid_key(following) == rid_key(row_texts[1])
            ):
                text = element_name(following)
    if re.search(r"(?:现居|年龄|性别|薪资|期望职位|工作地点|任职|籍贯)\s*[：:]", text):
        text = ""
    return {
        "state": "present" if text else "unknown",
        "text": text,
        "source": "directed_analyzer_preference",
        "label_runtime_id": runtime_id(label),
    }


# ---------------------------------------------------------------- act

def cmd_act(session, target_file, action="Invoke", key=None, text_file=None):
    data = json.loads(Path(target_file).read_text(encoding="utf-8"))
    if session.value() and data.get("browser_binding_id") != session.value():
        fail("stale_boss_browser_target_rebind_required")
    if data.get("document_url"):
        matches = [
            doc for doc in session.all_documents(session.root)
            if not is_offscreen(doc) and element_value(doc) == data["document_url"]
        ]
        if not matches:
            fail("bound_boss_document_not_unique")
        if len(matches) == 1:
            scope = matches[0]
        else:
            containing = [
                doc for doc in matches
                if runtime_id(doc) == [int(v) for v in data.get("runtime_id") or []]
                or session.find_by_runtime(doc, data.get("runtime_id") or []) is not None
            ]
            if len(containing) != 1:
                fail("bound_boss_document_not_unique")
            scope = containing[0]
    else:
        fail("boss_document_identity_required")
    element = None
    if runtime_id(scope) == [int(v) for v in data.get("runtime_id") or []]:
        element = scope
    else:
        element = session.find_by_runtime(scope, data.get("runtime_id") or [])
    if element is None:
        fail("uia_target_not_found")
    session.assert_target(element)
    started = time.time()
    if action == "Key":
        if not key:
            fail("key_required")
        if foreground_hwnd() != session.hwnd:
            fail("bound_codex_iab_not_foreground")
        if not focus_inside_document(session, data["document_url"]):
            fail("keyboard_focus_outside_target_document")
        if key == "Refresh":
            key_down(0x11)
            press(VK["R"])
            key_up(0x11)
        else:
            press(VK[key])
        transport = "uia3_key"
    elif action == "SendText":
        if foreground_hwnd() != session.hwnd:
            fail("bound_codex_iab_not_foreground")
        if not focus_inside_document(session, data["document_url"]):
            fail("keyboard_focus_outside_target_document")
        send_text(Path(text_file).read_text(encoding="utf-8"))
        transport = "uia3_send_text"
    elif action == "Scroll":
        found = scroll_pattern(element)
        if found is None:
            fail("scroll_not_supported")
        found.Scroll(SCROLL_NO_AMOUNT, SCROLL_LARGE_INCREMENT)
        transport = "uia3_scroll"
    elif action == "Reveal":
        found = scroll_item_pattern(element)
        if found is None:
            fail("card_reveal_not_supported")
        found.ScrollIntoView()
        transport = "uia3_reveal"
    elif action == "Probe":
        transport = "uia3_probe"
    else:
        transport = safe_dispatch(element)
    return {
        "state": "dispatched",
        "transport": transport,
        "verified_sent": False,
        "foreground_restored": False,
        "clickStartedAt": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(started)),
        "clickEndedAt": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time())),
    }


# ---------------------------------------------------------------- generic query

def cmd_uia_query(session, args):
    if not args.name and not args.name_like and not args.class_name and args.control_type == "Any":
        fail("至少提供 -Name、-NameLike、-ClassName 或 -ControlType 之一，避免全树扫描。")
    scope = session.root
    scope_value = ""
    if args.document_url_like:
        matches = []
        for document in session.all_documents(session.root):
            try:
                if args.document_name and element_name(document) != args.document_name:
                    continue
                value = element_value(document)
                if fnmatch_like(value, args.document_url_like):
                    matches.append((document, value))
            except Exception:
                continue
        if len(matches) != 1:
            fail("Expected one document matching URL pattern '%s'; found %d." % (args.document_url_like, len(matches)))
        scope, scope_value = matches[0]
    elif args.document_name:
        found = None
        for document in session.all_documents(session.root):
            if element_name(document) == args.document_name and control_type(document) == CT_DOCUMENT:
                found = document
                break
        if found is None:
            fail("未找到页面文档：%s" % args.document_name)
        scope = found
        scope_value = element_value(found)
    kind = {
        "Any": 0, "Button": CT_BUTTON, "Hyperlink": 50005, "Text": CT_TEXT,
        "Document": CT_DOCUMENT, "ListItem": CT_LIST_ITEM, "Group": 50026,
        "Edit": CT_EDIT, "ComboBox": 50003, "Image": 50006, "Pane": 50033,
        "Custom": 50025,
    }.get(args.control_type, 0)
    condition = session.uia.CreatePropertyCondition(P_CONTROL_TYPE, kind) if kind else session.uia.CreateTrueCondition()
    items = []
    for element in session.find_all(scope, condition):
        if len(items) >= args.limit:
            break
        try:
            if args.name_like and not fnmatch_like(element_name(element), args.name_like):
                continue
            if args.name and element_name(element) != args.name:
                continue
            if args.class_name and element_class(element) != args.class_name:
                continue
            if args.visible_only and is_offscreen(element):
                continue
            rect = bounds(element)
            label = element_name(element)
            item = {
                "index": len(items),
                "name": label[: args.name_chars] if args.compact else label,
                "controlType": CONTROL_NAMES.get(control_type(element), str(control_type(element))),
                "left": round(rect["x"]),
                "top": round(rect["y"]),
                "width": round(rect["width"]),
                "height": round(rect["height"]),
                "isOffscreen": is_offscreen(element),
            }
            if args.compact:
                item["nameTruncated"] = len(label) > args.name_chars
                item["isEnabled"] = bool(prop(element, "CurrentIsEnabled", False))
            else:
                item["className"] = element_class(element)
                item["automationId"] = prop(element, "CurrentAutomationId", "") or ""
                item["value"] = element_value(element)
                item["isEnabled"] = bool(prop(element, "CurrentIsEnabled", False))
            items.append(item)
        except Exception:
            continue
    return {
        "state": "ok",
        "windowHandle": session.hwnd,
        "document": args.document_name,
        "documentUrl": scope_value,
        "count": len(items),
        "items": items,
    }


def fnmatch_like(value, pattern):
    expression = re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
    return bool(re.match(expression + "$", value or "", re.IGNORECASE | re.DOTALL))


# ---------------------------------------------------------------- capture card

def cmd_capture_card(session, args):
    documents = []
    for doc in session.all_documents(session.root):
        value = element_value(doc)
        if fnmatch_like(value, "https://www.zhipin.com/web/chat/recommend*") or "frame/recommend" in value:
            documents.append((doc, value))
    if not documents:
        fail("recommend_document_not_found")
    elements = []
    url = documents[0][1]
    for document, value in documents:
        for node in session.all_elements(document):
            if "card-item" in class_tokens(node) or "candidate-card-wrap" in class_tokens(node):
                elements.append(node)
                url = value
    seen_cards = set()
    cards = []
    for node in elements:
        if "card-item" in class_tokens(node):
            key = rid_key(node)
            if key not in seen_cards:
                seen_cards.add(key)
                cards.append(node)
    if not cards:
        for node in elements:
            key = rid_key(node)
            if key not in seen_cards:
                seen_cards.add(key)
                cards.append(node)
    units = []
    for card in cards:
        wrapped = [
            child for child in session.children(card)
            if "candidate-card-wrap" in class_tokens(child)
        ]
        units.extend(wrapped or [card])
    if args.card_runtime:
        matches = [node for node in units if rid_key(node) == args.card_runtime]
    else:
        matches = [node for node in units if args.candidate_name in element_name(node)]
    if not matches:
        matches = []
        for node in units:
            names = [element_name(node)]
            names += [element_name(child) for child in session.all_elements(node)]
            if args.candidate_name in names or any(args.candidate_name in name for name in names if name):
                matches.append(node)
    unique = {}
    for node in matches:
        unique[rid_key(node)] = node
    matches = list(unique.values())
    if len(matches) != 1:
        fail("candidate_card_ambiguous_or_missing")
    card = matches[0]
    rect = bounds(card)
    if rect["width"] < 20 or rect["height"] < 20:
        fail("card_bounds_invalid")
    if not args.no_image:
        center_x = int(rect["x"] + rect["width"] / 2)
        center_y = int(rect["y"] + rect["height"] / 2)
        hit = None
        try:
            hit = session.uia.ElementFromPoint(ctypes.wintypes.POINT(center_x, center_y))
        except Exception:
            hit = None
        belongs = False
        cursor = hit
        for _ in range(15):
            if cursor is None:
                break
            if rid_key(cursor) == rid_key(card):
                belongs = True
                break
            cursor = session.parent(cursor)
        if not belongs:
            fail("card_occluded_or_target_mismatch")
    nodes = 0
    contact_evidence = []
    lookup_complete = True
    opaque_icons = 0
    readable_names = []
    queue = [(card, 0)]
    while queue and nodes < 300:
        node, depth = queue.pop(0)
        nodes += 1
        label = element_name(node)
        class_name = element_class(node)
        if label and not is_offscreen(node):
            readable_names.append(label)
        if (
            not label
            and (re.search(r"(?i)icon|colleague|coworker", class_name) or control_type(node) == 50006)
            and not re.search(r"(?i)avatar|photo|head", class_name)
        ):
            opaque_icons += 1
        if (
            re.search(r"已有同事.*(沟通|招呼)|同事已.*(沟通|招呼)|同事沟通过|同事打过招呼", label)
            or re.search(r"(?i)(coworker|colleague).*(contact|greet)|(?:contact|greet).*(coworker|colleague)", class_name)
            or ("tooltip-wrap" in class_tokens(node) and "chat-history" in class_tokens(node))
        ):
            contact_evidence.append({"name": label, "class_name": class_name})
        if depth >= 8:
            if session.children(node):
                lookup_complete = False
            continue
        for child in session.children(node):
            queue.append((child, depth + 1))
    if queue:
        lookup_complete = False
    contact_state = "present" if contact_evidence else ("absent" if lookup_complete and not opaque_icons else "unknown")
    coworker = {
        "state": contact_state,
        "lookup_completed": lookup_complete,
        "evidence": "当前卡片UIA子树检查%d 个节点" % nodes,
        "icons": contact_evidence,
        "opaque_icons": opaque_icons,
        "visual_review_required": contact_state == "unknown",
    }
    text = element_name(card)
    readable_text = text
    for part in readable_names:
        if part not in readable_text:
            readable_text += "\n" + part
    advantage = ""
    expectation = ""
    if contact_state == "absent":
        match = re.search(r"(?s)优势[：:\s]*(.*?)(?=期望[：:\s]|$)", text)
        if match:
            advantage = match.group(1).strip()
        match = re.search(r"(?s)期望[：:\s]*(.*?)(?=优势[：:\s]|打招呼|继续沟通|$)", text)
        if match:
            expectation = match.group(1).strip()
    fields = {
        "readable_text": readable_text,
        "coworker_contact": coworker,
        "advantage": advantage,
        "expectation": expectation,
        "already_contacted": bool(re.search(r"已沟通|已打招呼|继续沟通", text)),
    }
    observation = {
        "name": args.candidate_name,
        "card": fields,
        "raw_text": text,
        "observed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "document_url": url,
        "window_handle": session.hwnd,
        "runtime_id": runtime_id(card),
        "bounds": rect,
    }
    directory = Path(args.output_directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    if not args.no_image:
        from PIL import ImageGrab

        check_capture_area(session, rect)
        image = ImageGrab.grab(bbox=(int(rect["x"]), int(rect["y"]), int(rect["x"] + rect["width"]), int(rect["y"] + rect["height"])))
        image.save(directory / "card.png")
    observation["image_saved"] = not args.no_image
    (directory / "card.uia.json").write_text(
        json.dumps(observation, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return observation


# ---------------------------------------------------------------- capture guard

class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def dwm_int(hwnd, attribute):
    value = ctypes.c_int()
    result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
        ctypes.c_void_p(hwnd), attribute, ctypes.byref(value), ctypes.sizeof(value)
    )
    return value.value if result == 0 else None


def dwm_rect(hwnd):
    rect = RECT()
    result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
        ctypes.c_void_p(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect)
    )
    if result == 0:
        return rect
    if user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
        return rect
    return None


def monitor_contains(rect):
    monitors = []

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(RECT), ctypes.c_void_p)
    def callback(handle, hdc, area, data):
        monitors.append(RECT(area.contents.left, area.contents.top, area.contents.right, area.contents.bottom))
        return 1

    user32.EnumDisplayMonitors(None, None, callback, 0)
    return any(
        rect.left >= item.left and rect.top >= item.top and rect.right <= item.right and rect.bottom <= item.bottom
        for item in monitors
    )


def check_capture_area(session, rect):
    hwnd = session.hwnd
    area = RECT(int(rect["x"]), int(rect["y"]), int(rect["x"] + rect["width"]), int(rect["y"] + rect["height"]))
    if not monitor_contains(area):
        fail("capture_region_outside_monitor")
    if not user32.IsWindowVisible(ctypes.c_void_p(hwnd)) or user32.IsIconic(ctypes.c_void_p(hwnd)) or dwm_int(hwnd, 14):
        fail("capture_window_not_visible")
    host = dwm_rect(hwnd)
    if host is None or area.left < host.left or area.top < host.top or area.right > host.right or area.bottom > host.bottom:
        fail("capture_region_outside_window")
    state = {"found": False, "occluded": False}

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    def callback(window, data):
        if window == hwnd:
            state["found"] = True
            return 0
        if not user32.IsWindowVisible(window) or user32.IsIconic(window) or dwm_int(window, 14):
            return 1
        other = dwm_rect(window)
        if other is None:
            return 1
        if other.left < area.right and other.right > area.left and other.top < area.bottom and other.bottom > area.top:
            state["occluded"] = True
            return 0
        return 1

    user32.EnumWindows(callback, 0)
    if state["occluded"]:
        fail("capture_region_occluded")
    if not state["found"]:
        fail("capture_window_not_in_visible_zorder")


# ---------------------------------------------------------------- coworker

DATE_RE = re.compile(
    r"(?<!\d)(?:\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}(?::\d{2})?)?|(?:今天|昨天)(?:\s*\d{1,2}:\d{2})?|\d{1,2}月\d{1,2}日|\d{2}-\d{2})(?!\d)"
)


def cmd_coworker(session, url_like="*zhipin.com/web/chat/recommend*", confirmed=False):
    matching = []
    for document in session.all_documents(session.root):
        if element_name(document) in ("BOSS直聘", "推荐牛人") and fnmatch_like(element_value(document), url_like) and not is_offscreen(document):
            matching.append(document)
    if len(matching) != 1:
        fail("coworker_document_not_unique")
    scope = matching[0]
    headers = [node for node in session.by_name(scope, "同事沟通进度") if not is_offscreen(node)]
    if not headers:
        fallback = []
        seen = set()
        for other in session.all_documents(session.root):
            if element_name(other) not in ("BOSS直聘", "推荐牛人") or is_offscreen(other):
                continue
            if not re.match(r"^https://www\.zhipin\.com/web/(chat/recommend(?:[?]|$)|frame/(recommend|c-resume)/)", element_value(other)):
                continue
            for found in session.by_name(other, "同事沟通进度"):
                key = rid_key(found)
                if not is_offscreen(found) and key not in seen:
                    seen.add(key)
                    fallback.append((found, other))
        if not fallback:
            return {"state": "unavailable", "first_greeting_at": "", "evidence": "coworker_header_not_found",
                    "lookup_completed": True, "records": [], "records_complete": False,
                    "observed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        if len(fallback) != 1:
            fail("coworker_header_not_unique")
        scope, headers = fallback[0][1], [fallback[0][0]]
    if len(headers) != 1:
        fail("coworker_header_not_unique")
    if not confirmed:
        fail("coworker_tab_not_confirmed")
    header = headers[0]
    header_rect = bounds(header)
    document_rect = bounds(scope)
    panel = header
    texts = []
    records = []
    found_panel = False
    history_complete = True
    nodes = []
    for _ in range(6):
        panel = session.parent(panel)
        if panel is None or control_type(panel) == CT_DOCUMENT:
            break
        rect = bounds(panel)
        if rect["width"] > document_rect["width"] * 0.65 or rect["height"] > document_rect["height"] * 0.65:
            break
        found = scroll_pattern(panel)
        if found is not None:
            try:
                if found.CurrentVerticallyScrollable:
                    history_complete = False
            except Exception:
                pass
        nodes = session.by_control_type(panel, CT_TEXT)
        if len(nodes) > 120:
            fail("coworker_panel_scope_too_large")
        texts = [
            {"name": element_name(node), "rect": bounds(node)}
            for node in nodes
            if not is_offscreen(node) and bounds(node)["y"] >= header_rect["y"] - header_rect["height"]
        ]
        records = sorted(
            [item for item in texts if re.search(r"向\s*Ta\s*发起沟通", item["name"])],
            key=lambda item: (item["rect"]["y"], item["rect"]["x"]),
        )
        if records:
            found_panel = True
            break
        if any(re.match(r"^(暂无(同事)?沟通(记录|进度)?|还没有同事.*沟通|暂无记录)$", item["name"]) for item in texts):
            return {
                "state": "empty", "first_greeting_at": "",
                "evidence": "UIA:已选同事沟通进度，限定面板内明确显示无记录",
                "lookup_completed": False, "records": [], "records_complete": False,
                "observed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            }
    if not found_panel:
        items = [
            node for node in session.by_control_type(scope, CT_LIST_ITEM)
            if not is_offscreen(node)
            and re.search(r"\bmate-log-item\b", element_class(node))
            and bounds(node)["x"] >= header_rect["x"] - 24
            and bounds(node)["y"] >= header_rect["y"] + header_rect["height"] - 8
        ]
        lists = {}
        for item in items:
            parent = session.parent(item)
            if parent is not None:
                lists[rid_key(parent)] = parent
        if len(lists) != 1:
            fail("coworker_record_list_not_unique")
        panel = next(iter(lists.values()))
        nodes = session.by_control_type(panel, CT_TEXT)
        if len(nodes) > 120:
            fail("coworker_panel_scope_too_large")
        texts = [{"name": element_name(node), "rect": bounds(node)} for node in nodes if not is_offscreen(node)]
        records = [
            {"name": element_name(item), "rect": bounds(item)}
            for item in sorted(items, key=lambda node: bounds(node)["y"])
        ]
        texts += records
        found = scroll_pattern(panel)
        if found is not None:
            try:
                if found.CurrentVerticallyScrollable:
                    history_complete = False
            except Exception:
                pass
        if not records:
            fail("coworker_first_record_not_readable")
    entries = []
    for index, entry in enumerate(records):
        bottom = records[index + 1]["rect"]["y"] if index + 1 < len(records) else bounds(panel)["y"] + bounds(panel)["height"]
        entry_texts = [
            item for item in texts
            if entry["rect"]["y"] <= item["rect"]["y"] < bottom
        ]
        dates = []
        for item in entry_texts:
            for value in DATE_RE.findall(item["name"]):
                if value not in dates:
                    dates.append(value)
        timestamp = dates[0] if len(dates) == 1 else ""
        if not timestamp:
            history_complete = False
        entries.append({
            "greeting_at": timestamp,
            "evidence": "；".join(item["name"] for item in entry_texts),
        })
    if any(is_offscreen(node) and re.search(r"向\s*Ta\s*发起沟通", element_name(node)) for node in nodes):
        history_complete = False
    if any(re.search(r"加载更多|查看更多|展开更多", item["name"]) for item in texts):
        history_complete = False
    return {
        "state": "records",
        "first_greeting_at": entries[0]["greeting_at"],
        "evidence": "UIA:同事沟通进度逐条检查，共%d条；%s" % (len(entries), "；".join(item["evidence"] for item in entries)),
        "lookup_completed": False,
        "records": entries,
        "records_complete": history_complete,
        "observed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


# ---------------------------------------------------------------- sidebar

SIDEBAR_HIDE_RE = re.compile(r"^(Hide sidebar|Close sidebar|隐藏侧边栏|隐藏边栏|收起侧边栏|关闭侧边栏|收起聊天列表)$")
SIDEBAR_SHOW_RE = re.compile(r"^(Show sidebar|Open sidebar|显示侧边栏|展开侧边栏|打开侧边栏)$")


def cmd_collapse_sidebar(session, chat_title):
    def read_sidebar():
        controls = [
            node for node in session.by_control_type(session.root, CT_BUTTON)
            if not is_offscreen(node)
            and (SIDEBAR_HIDE_RE.match(element_name(node)) or SIDEBAR_SHOW_RE.match(element_name(node)))
        ]
        if len(controls) != 1:
            fail("sidebar_control_not_unique")
        control = controls[0]
        cursor = control
        while cursor is not None and rid_key(cursor) != rid_key(session.root):
            if control_type(cursor) == CT_DOCUMENT:
                if element_name(cursor) != chat_title or not fnmatch_like(element_value(cursor), "app://*/index.html*"):
                    fail("sidebar_outside_current_chat")
                break
            cursor = session.parent(cursor)
        return control

    button = read_sidebar()
    changed = False
    if SIDEBAR_HIDE_RE.match(element_name(button)):
        expander = expand_collapse_pattern(button)
        if expander is not None:
            expander.Collapse()
        else:
            invoke = invoke_pattern(button)
            if invoke is None:
                fail("sidebar_control_action_not_supported")
            invoke.Invoke()
        changed = True
        for _ in range(8):
            time.sleep(0.15)
            button = read_sidebar()
            if SIDEBAR_SHOW_RE.match(element_name(button)):
                break
    if not SIDEBAR_SHOW_RE.match(element_name(button)):
        fail("sidebar_collapse_unconfirmed")
    return {"state": "collapsed", "changed": changed, "chat_title": chat_title}


def cmd_bind(session, chat_title, tab_id, output_file):
    pid = int(prop(session.root, "CurrentProcessId", 0) or 0)
    exe = Path(process_image_name(pid)).name.lower()
    if exe not in ("codex.exe", "chatgpt.exe"):
        fail("external_browser_window_forbidden")
    dismiss_login_notice(session)
    documents = session.all_documents(session.root)
    chats = [
        doc for doc in documents
        if not is_offscreen(doc)
        and element_name(doc) == chat_title
        and fnmatch_like(element_value(doc), "app://*/index.html*")
    ]
    if len(chats) != 1:
        fail("current_codex_chat_not_unique")
    boss = [
        doc for doc in documents
        if not is_offscreen(doc) and ANY_BOSS_RE.match(element_value(doc))
    ]
    top = []
    for doc in boss:
        nested = False
        cursor = session.parent(doc)
        while cursor is not None and rid_key(cursor) != rid_key(session.root):
            if any(rid_key(cursor) == rid_key(other) for other in boss):
                nested = True
                break
            cursor = session.parent(cursor)
        if not nested:
            top.append(doc)
    if len(top) != 1:
        fail("unique_current_chat_boss_tab_required")
    binding = {
        "browser_target": "codex_iab",
        "binding_id": str(uuid.uuid4()),
        "tab_id": tab_id or "",
        "chat_title": chat_title,
        "hwnd": session.hwnd,
        "process_id": pid,
        "process_started_ticks": process_started_ticks(pid),
        "document_runtime_id": runtime_id(top[0]),
    }
    target = Path(output_file).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(binding, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"state": "bound", "binding_file": str(target), "browser_target": "codex_iab"}


def cmd_ensure_recommendation(binding_path, hwnd=0):
    session = Session(binding_path, hwnd)
    if RECOMMENDATION_URL_RE.match(element_value(session.bound)):
        return {"state": "ready", "navigated": False}
    links = [
        node for node in session.by_name(session.bound, "推荐牛人")
        if not is_offscreen(node)
        and bool(prop(node, "CurrentIsEnabled", False))
        and control_type(node) in (50005, CT_BUTTON)
    ]
    if len(links) != 1:
        fail("recommendation_navigation_not_unique")
    session.assert_target(links[0])
    invoke = invoke_pattern(links[0])
    if invoke is None:
        fail("recommendation_navigation_not_invokable")
    invoke.Invoke()
    for _ in range(20):
        time.sleep(0.25)
        fresh = Session(binding_path, hwnd)
        if RECOMMENDATION_URL_RE.match(element_value(fresh.bound)):
            return {"state": "ready", "navigated": True}
    fail("recommendation_navigation_not_confirmed")


def cmd_message_badge(session):
    menu_parents = [
        node for node in session.by_class(session.bound, "menu-chat")
        if not is_offscreen(node)
    ]
    entry_parents = [
        node for node in session.by_class(session.bound, "chat-global-entry")
        if not is_offscreen(node)
    ]
    if len(menu_parents) != 1 or len(entry_parents) != 1:
        fail("message_badge_containers_not_unique")
    menu = [
        node for node in session.by_control_type(menu_parents[0], CT_LIST_ITEM)
        if not is_offscreen(node) and re.match(r"^消息(?:\s+\d+)?$", element_name(node))
    ]
    entry = [
        node for node in session.by_control_type(entry_parents[0], CT_TEXT)
        if not is_offscreen(node) and re.match(r"^\d{1,4}$", element_name(node))
    ]
    if len(menu) != 1 or len(entry) > 1:
        fail("message_badge_not_unique")
    match = re.match(r"^消息\s+(\d+)$", element_name(menu[0]))
    menu_count = int(match.group(1)) if match else 0
    entry_count = int(element_name(entry[0])) if len(entry) == 1 else 0
    if menu_count != entry_count:
        fail("message_badge_counts_disagree")
    return {"state": "read", "count": menu_count, "menu_count": menu_count, "entry_count": entry_count}


def cmd_resolve_window(session, chat_title):
    windows = []
    try:
        children = session.root.FindAll(SCOPE_CHILDREN, session.uia.CreateTrueCondition())
        windows = [children.GetElement(index) for index in range(children.Length)]
    except Exception:
        windows = []
    hits = []
    for window in windows:
        try:
            if is_offscreen(window) or not prop(window, "CurrentNativeWindowHandle", 0):
                continue
            pid = int(prop(window, "CurrentProcessId", 0) or 0)
            exe = Path(process_image_name(pid)).name.lower()
            if exe not in ("codex.exe", "chatgpt.exe"):
                continue
            documents = [
                node for node in session.all_documents(window)
                if element_name(node) == chat_title and not is_offscreen(node)
                and fnmatch_like(element_value(node), "app://*/index.html*")
            ]
            if len(documents) == 1:
                hits.append({
                    "hwnd": int(prop(window, "CurrentNativeWindowHandle", 0)),
                    "process_id": pid,
                    "process": Path(exe).stem,
                    "chat_title": chat_title,
                    "document_runtime_id": runtime_id(documents[0]),
                })
        except Exception:
            continue
    if len(hits) != 1:
        return {"state": "unavailable", "reason": "unique_visible_chat_window_required", "count": len(hits)}
    return {"state": "resolved", "window": hits[0]}


def make_invoke_target(session, element, url, levels=4):
    cursor = element
    for _ in range(levels):
        if cursor is None:
            break
        if has_invoke(cursor):
            return session.target(cursor, url)
        cursor = session.parent(cursor)
    return None


def cmd_features(session, action):
    documents = []
    for doc in session.all_documents(session.bound):
        if is_offscreen(doc):
            continue
        url = element_value(doc)
        if DOC_URL_RE.match(url):
            documents.append(("boss", doc, url))
        elif fnmatch_like(url, "app://*/index.html*"):
            documents.append(("app", doc, url))
    boss = [(doc, url) for kind, doc, url in documents if kind == "boss"]
    app = [(doc, url) for kind, doc, url in documents if kind == "app"]

    if action == "Inspect":
        buttons = []
        for doc, _url in app:
            for button in session.by_control_type(doc, CT_BUTTON):
                if not is_offscreen(button) and re.search(r"(?i)sidebar|side panel|边栏|侧栏|聊天列表", element_name(button)):
                    buttons.append({"name": element_name(button), "runtime_id": runtime_id(button)})
        return {"state": "inspected", "hwnd": session.hwnd,
                "boss_documents": [url for _doc, url in boss], "sidebar_buttons": buttons}

    if action == "Sidebar":
        hits = []
        for doc, url in app:
            for button in session.by_control_type(doc, CT_BUTTON):
                if is_offscreen(button):
                    continue
                if SIDEBAR_HIDE_RE.match(element_name(button)):
                    hits.append({"target": make_invoke_target(session, button, url), "state": "expanded"})
                elif SIDEBAR_SHOW_RE.match(element_name(button)):
                    hits.append({"state": "collapsed"})
        if len(hits) == 1:
            return hits[0]
        return {"state": "unavailable", "reason": "sidebar_state_not_exposed", "count": len(hits)}

    if action == "Favorite":
        hits = []
        seen = set()
        for doc, url in boss:
            doc_rect = bounds(doc)
            for label in ("已收藏", "收藏", "取消收藏"):
                for node in session.by_name(doc, label):
                    if is_offscreen(node):
                        continue
                    parent = session.parent(node)
                    rect = bounds(node)
                    right = rect["x"] > doc_rect["x"] + doc_rect["width"] * 0.5
                    parent_class = element_class(parent) if parent is not None else ""
                    if not right and "like-icon-and-text" not in element_class(node) and "like-icon-and-text" not in parent_class:
                        continue
                    target = make_invoke_target(session, node, url)
                    if target is None and label in ("已收藏", "取消收藏"):
                        target = session.target(node, url)
                    if target is None:
                        continue
                    key = ",".join(str(value) for value in target["runtime_id"])
                    if key in seen:
                        continue
                    seen.add(key)
                    hits.append({
                        "state": "saved" if label in ("已收藏", "取消收藏") else "unsaved",
                        "target": target,
                        "label": label,
                    })
        if len(hits) == 1:
            return hits[0]
        return {"state": "unavailable", "reason": "favorite_control_not_unique", "count": len(hits)}

    dialogs = []
    login_seen = set()
    for doc, url in boss:
        doc_rect = bounds(doc)
        for message_node in session.by_control_type(doc, CT_TEXT):
            message = element_name(message_node)
            if (
                is_offscreen(message_node)
                or len(message) > 200
                or not re.match(r"^(提示[：:]?\s*)?(你|您|当前账号)?已(经)?登[录陆]", message)
                or re.search(r"异地|其他设备|验证码|风险|安全验证", message)
            ):
                continue
            panel = message_node
            for _ in range(6):
                panel = session.parent(panel)
                if panel is None or control_type(panel) == CT_DOCUMENT:
                    break
                rect = bounds(panel)
                if rect["width"] >= doc_rect["width"] * 0.96 and rect["height"] >= doc_rect["height"] * 0.8:
                    break
                buttons = []
                seen_buttons = set()
                for label in ("确定", "确认", "我知道了"):
                    for node in session.by_name(panel, label):
                        if is_offscreen(node):
                            continue
                        target = make_invoke_target(session, node, url)
                        if target is None:
                            continue
                        key = ",".join(str(value) for value in target["runtime_id"])
                        if key not in seen_buttons:
                            seen_buttons.add(key)
                            buttons.append(target)
                if len(buttons) == 1:
                    key = ",".join(str(value) for value in buttons[0]["runtime_id"])
                    if key not in login_seen:
                        login_seen.add(key)
                        dialogs.append({"state": "present", "target": buttons[0], "message": message})
                    break
                if len(buttons) > 1:
                    break
    if len(dialogs) == 1:
        return dialogs[0]
    return {"state": "absent" if not dialogs else "unavailable", "count": len(dialogs)}


# ---------------------------------------------------------------- CLI

def emit(value):
    sys.stdout.write(json.dumps(value, ensure_ascii=False, default=str))
    sys.stdout.write("\n")


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = argparse.ArgumentParser()
    parser.add_argument("command")
    parser.add_argument("--binding")
    parser.add_argument("--hwnd", type=int, default=0)
    parser.add_argument("--action", default="")
    parser.add_argument("--card-runtime", default="")
    parser.add_argument("--skip-file", default="")
    parser.add_argument("--target", default="")
    parser.add_argument("--key", default="")
    parser.add_argument("--text-file", default="")
    parser.add_argument("--timeout", type=int, default=2000)
    parser.add_argument("--document-name", default="BOSS直聘")
    parser.add_argument("--document-url-like", default="")
    parser.add_argument("--control-type", default="Any")
    parser.add_argument("--name", default="")
    parser.add_argument("--name-like", default="")
    parser.add_argument("--class-name", default="")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--visible-only", action="store_true")
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--name-chars", type=int, default=96)
    parser.add_argument("--candidate-name", default="")
    parser.add_argument("--output-directory", default="")
    parser.add_argument("--no-image", action="store_true")
    parser.add_argument("--url-like", default="*zhipin.com/web/chat/recommend*")
    parser.add_argument("--confirmed", action="store_true")
    parser.add_argument("--chat-title", default="")
    parser.add_argument("--tab-id", default="")
    parser.add_argument("--output-file", default="")
    args = parser.parse_args()

    command = args.command
    if command == "ensure-recommendation":
        emit(cmd_ensure_recommendation(args.binding or os.environ.get("BOSS_BROWSER_BINDING", ""), args.hwnd))
        return
    read_only = command == "message-badge" or (
        command == "query" and args.action in ("HandoffState", "GreetingReceipt")
    )
    session = Session(args.binding, args.hwnd, unbound=command in ("bind", "resolve-window"),
                      dismiss_notice=not read_only)

    if command == "query":
        action = args.action
        if action == "Select":
            emit(cmd_select(session, args.card_runtime or None, args.skip_file or None))
        elif action == "CardOpen":
            emit(cmd_card_open(session, args.card_runtime))
        elif action == "ResumePresence":
            emit(cmd_resume_presence(session))
        elif action in ("Resume", "ResumeFull"):
            emit(cmd_resume(session, full=action == "ResumeFull"))
        elif action in ("Greeting", "Next", "Close", "CoworkerTab"):
            emit(cmd_find(session, action, args.card_runtime or None))
        elif action == "GreetingReceipt":
            emit(cmd_find(session, "Greeting", args.card_runtime or None))
        elif action == "RelatedClose":
            emit(cmd_related_close(session))
        elif action == "HandoffState":
            emit(cmd_handoff_state(session))
        elif action == "PageJob":
            emit(cmd_page_job(session))
        elif action == "FilterState":
            emit(cmd_filter_state(session, layout=False))
        elif action == "LayoutState":
            emit(cmd_filter_state(session, layout=True))
        elif action == "PreferredLocation":
            emit(cmd_preferred_location(session))
        else:
            fail("unsupported_action:" + action)
    elif command == "act":
        emit(cmd_act(session, args.target, args.action or "Invoke", args.key or None, args.text_file or None))
    elif command == "login-notice":
        emit(dismiss_login_notice(session, args.timeout))
    elif command == "uia-query":
        emit(cmd_uia_query(session, args))
    elif command == "capture-card":
        emit(cmd_capture_card(session, args))
    elif command == "coworker":
        emit(cmd_coworker(session, args.url_like, args.confirmed))
    elif command == "collapse-sidebar":
        emit(cmd_collapse_sidebar(session, args.chat_title))
    elif command == "bind":
        emit(cmd_bind(session, args.chat_title, args.tab_id, args.output_file))
    elif command == "message-badge":
        emit(cmd_message_badge(session))
    elif command == "resolve-window":
        emit(cmd_resolve_window(session, args.chat_title))
    elif command == "features":
        emit(cmd_features(session, args.action or "Inspect"))
    else:
        fail("unsupported_command:" + command)


if __name__ == "__main__":
    try:
        main()
    except EngineError as exc:
        sys.stderr.write(str(exc) + "\n")
        sys.exit(2)
    except Exception as exc:
        sys.stderr.write("%s: %s\n" % (type(exc).__name__, str(exc)[:500]))
        sys.exit(3)
