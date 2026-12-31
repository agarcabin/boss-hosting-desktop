"""Read-only startup probe from the main HWND, excluding Chromium parking windows."""

import ctypes
import _ctypes
from ctypes import wintypes
import os
import re
from pathlib import Path
import subprocess
import sys
import time


UNKNOWN_REASONS = frozenset({
    "root_owner", "process_changed", "window_unverified", "documents_unverified", "document_changed",
    "document_missing", "document_route", "links_unverified", "link_missing", "link_route",
    "link_bounds", "disabled",
})


def probe(pid: int, hwnd: int, timeout_s: float = 1.3) -> str:
    """Return only a fixed status. A blocked provider is not evidence of a stale window."""
    if os.name != "nt" or type(pid) is not int or type(hwnd) is not int or min(pid, hwnd) <= 0:
        return "unknown"
    root = str(Path(__file__).resolve().parent)
    worker = ("import sys; sys.path.insert(0,sys.argv[1]); "
              "from workbench_probe import _run; print(_run(int(sys.argv[2]),int(sys.argv[3])))")
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-c", worker, root, str(pid), str(hwnd)],
            cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=timeout_s, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    status = result.stdout.strip()
    if result.returncode == 0 and status in (b"ready", b"stale", b"protected"):
        return status.decode("ascii")
    if result.returncode == 0 and status.startswith(b"unknown:"):
        code = status[8:].decode("ascii", errors="replace")
        if code in UNKNOWN_REASONS:
            return "unknown:" + code
    return "unknown"


def _window(api, pid, hwnd):
    owner = wintypes.DWORD()
    h = wintypes.HWND(hwnd)
    api.GetWindowThreadProcessId(h, ctypes.byref(owner))
    if owner.value != pid or not api.IsWindowVisible(h) or api.IsIconic(h):
        return "unknown"
    if not api.IsWindowEnabled(h):
        return "protected"  # A modal window may be awaiting user action.
    result = ctypes.c_size_t()
    if not api.SendMessageTimeoutW(h, 0, 0, 0, 2, 120, ctypes.byref(result)):  # WM_NULL
        return "hung" if api.IsHungAppWindow(h) else "unknown"
    return "visible"


def _visible(uia, root, kind):
    # Control view only. Cache URL and geometry in one provider call, without
    # reading chat text. A disabled verification document must still veto ready.
    cond = uia.CreatePropertyCondition(30003, kind)
    cond = uia.CreateAndCondition(cond, uia.CreatePropertyCondition(30022, False))
    request = uia.CreateCacheRequest()
    request.TreeFilter = uia.ControlViewCondition
    for prop in (30001, 30045, 30010):  # bounds, Value.Value, IsEnabled
        request.AddProperty(prop)
    if kind == 50005:  # Hyperlink. Only compare known left navigation captions in memory.
        request.AddProperty(30005)
    nodes = root.FindAllBuildCache(4, uia.CreateAndCondition(cond, uia.ControlViewCondition), request)
    if nodes is None or nodes.Length > 256:
        # Never accept a partial view with unchecked documents or challenges.
        return None
    return [nodes.GetElement(i) for i in range(nodes.Length)]


def _route(node):
    url = node.GetCachedPropertyValue(30045)
    return url if isinstance(url, str) else ""


def _challenge(url):
    return any(key in url.lower() for key in ("/safe/verify", "captcha", "geetest",
                                             "security-check", "security_check", "securitycheck"))


def _protected(be, url):
    return be.LOGIN_ROUTE_RE.search(url) or be.WEB_LOGIN_ROUTE_RE.search(url) or _challenge(url)


def _empty_shell(uia, root):
    # The old tray restore sometimes leaves only a native title bar. Require an
    # explicit, successful read of this shape, not merely a failed document query.
    request = uia.CreateCacheRequest()
    request.TreeFilter = uia.ControlViewCondition
    request.AddProperty(30003)
    nodes = root.FindAllBuildCache(4, uia.ControlViewCondition, request)
    if not nodes or not 0 < nodes.Length <= 16:
        return False
    kinds = {nodes.GetElement(i).CachedControlType for i in range(nodes.Length)}
    return 50037 in kinds and kinds <= {50037, 50033}  # TitleBar and Pane


def _named_navigation(link, area):
    """Some Electron builds expose the menu caption without a ValuePattern URL."""
    box = link.CachedBoundingRectangle
    width, height = area.right - area.left, area.bottom - area.top
    if not (width >= 360 and height >= 240 and area.left <= box.left < box.right <= area.left + width * .30
            and area.top <= box.top < box.bottom <= area.bottom and box.bottom - box.top >= 8):
        return None
    name = link.GetCachedPropertyValue(30005)
    if not isinstance(name, str):
        return None
    name = name.strip()
    if name in ("职位", "职位管理"):
        return "jobs", box
    if name in ("推荐", "推荐牛人") or re.fullmatch(r"(?:消息|沟通)(?:\s*\d+\+?)?", name):
        return "peer", box
    return None


def _same_sidebar(items):
    jobs = [r for kind, r in items if kind == "jobs"]
    if len(jobs) != 1:
        return False
    job = jobs[0]
    return any(kind == "peer" and r.bottom <= job.top
               and min(r.right, job.right) > max(r.left, job.left)
               for kind, r in items)


def _surface(be, backend, pid, hwnd, reasons=None):
    def unknown(code):
        if reasons is not None:
            reasons.append(code)
        return "unknown"

    uia = backend._get_uia()
    root = uia.ElementFromHandle(hwnd)
    if not root or root.CurrentProcessId != pid:
        return unknown("root_owner")
    # Descendant scope includes both the outer Electron shell and nested
    # Chromium documents. No assumption about document or navigation order.
    docs = _visible(uia, root, be.CT_DOCUMENT)
    if docs is None:
        return unknown("documents_unverified")
    if not docs:
        # The adapter can still read old documents under an invisible parking
        # window. Require independent evidence before concluding the shell is stale.
        if _empty_shell(uia, root):
            return "empty_shell"
        return "parked" if backend.renderer_parked(hwnd) else unknown("document_missing")
    routes = [(doc, _route(doc)) for doc in docs]
    if any(_protected(be, url) for _, url in routes):
        return "protected"
    usable = False
    reason = "document_route"
    for doc, url in routes:
        if not be._is_workbench_host(url):
            continue
        links = _visible(uia, doc, be.CT_HYPERLINK)
        if links is None:
            return unknown("links_unverified")
        reason = "link_missing"
        named = []
        for link in links:
            href = _route(link)
            if _protected(be, href):
                return "protected"
            if not (doc.CachedIsEnabled and link.CachedIsEnabled):
                reason = "disabled"
                continue
            if not href:
                entry = _named_navigation(link, doc.CachedBoundingRectangle)
                if entry:
                    named.append(entry)
                reason = "link_route"
                continue
            if not (be.BOSS_CHAT_URL_RE.match(href) or be.BOSS_RECOMMEND_HOST_URL_RE.match(href)
                    or be.BOSS_JOB_LIST_URL_RE.match(href) or be.BOSS_CLIENT_HOST_URL_RE.match(href)):
                reason = "link_route"
                continue
            rect, area = link.CachedBoundingRectangle, doc.CachedBoundingRectangle
            if (min(rect.right, area.right) <= max(rect.left, area.left)
                    or min(rect.bottom, area.bottom) <= max(rect.top, area.top)):
                reason = "link_bounds"
                continue
            usable = True
        # Never mix documents, interpret foreign URLs by name, or return early
        # before checking the remaining documents for login and challenge pages.
        usable = usable or _same_sidebar(named)
    return "ready" if usable else unknown(reason)


def _confirm(observe):
    status = observe()
    if status not in ("hung", "parked", "empty_shell"):
        return status
    time.sleep(.16)
    again = observe()
    if again == status:
        return "stale"
    return again if again in ("ready", "protected") else "unknown"


def _run(pid, hwnd):
    from adapters import boss_electron as be
    backend = be.Win32BossBackend()
    backend._enable_dpi()
    api = ctypes.WinDLL("user32", use_last_error=True)
    birth = be._process_birth(pid)
    if not birth:
        return "unknown"

    reasons = []

    def observe():
        status = _window(api, pid, hwnd)
        if status != "visible":
            return status
        try:
            state = _surface(be, backend, pid, hwnd, reasons)
        except (OSError, getattr(_ctypes, "COMError", OSError)):
            # A Chromium remount can invalidate a cached element halfway through
            # a read. Let the bounded same-window review take a fresh snapshot.
            reasons.append("document_changed")
            state = "unknown"
        current = _window(api, pid, hwnd)
        return state if current == "visible" else current

    status = _confirm(observe)
    if birth != be._process_birth(pid):
        return "unknown:process_changed"
    if status == "unknown":
        return "unknown:" + (reasons[-1] if reasons else "window_unverified")
    return status
