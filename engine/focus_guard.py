"""Defer background UIA actions while the user is still typing."""
from __future__ import annotations

import contextlib
import ctypes
import json
import os
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path


DEFAULT_QUIET_SECONDS = 3.0
DEFAULT_TIMEOUT_SECONDS = 20.0
ENABLED = True
RESUME_IME_WAIT = "resume_scroll_ime_wait"
RESUME_IME_QUIET_SECONDS = 0.45
SELF_INPUT_GRACE_MS = 600
PERSISTENT_IME_TOOLBAR_SECONDS = 4.0
PERSISTENT_IME_POLL_GAP_SECONDS = 2.5
COMPANION_PROCESS_NAMES = frozenset({"boss-hosting-desktop.exe"})
SHELL_FOREGROUND_CLASSES = frozenset({
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
})
COMPOSITION_CLASS_HINTS = (
    "composition",
    "msctfime",
    "oime",
    "doubao",
    "wetype",
    "wxime",
    "huayu",
    "sogou",
    "sopy",
    "qqpy",
    "baidu",
    "iflytek",
    "rime",
    "weasel",
)
NON_COMPOSITION_CLASS_EXCLUDES = (
    "crossdeviceclipboard",
    "supertransfer",
    "voicewave",
    "traywindow",
    "messagewindow",
    "tsfnotify",
    "statusbar",
    "floatbar",
    "languagebar",
    "dockbar",
    "toolbar",
    "status",
)
COMPOSITION_TITLE_HINTS = ("candidate", "候选")


class UserTyping(RuntimeError):
    pass


class ResumeScrollDeferred(RuntimeError):
    def __init__(self):
        super().__init__(RESUME_IME_WAIT)


if os.name == "nt":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.SetForegroundWindow.restype = wintypes.BOOL
    _user32.BringWindowToTop.argtypes = [wintypes.HWND]
    _user32.BringWindowToTop.restype = wintypes.BOOL
    _user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    _user32.AllowSetForegroundWindow.restype = wintypes.BOOL
    _user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
    _user32.SwitchToThisWindow.restype = None
    _user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.AttachThreadInput.argtypes = [
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.BOOL,
    ]
    _user32.AttachThreadInput.restype = wintypes.BOOL
    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL
    _user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetAncestor.restype = wintypes.HWND
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    if hasattr(_user32, "IsProcessDPIAware"):
        _user32.IsProcessDPIAware.restype = wintypes.BOOL
    if hasattr(_user32, "GetDpiForWindow"):
        _user32.GetDpiForWindow.argtypes = [wintypes.HWND]
        _user32.GetDpiForWindow.restype = wintypes.UINT
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    _kernel32.GetTickCount.restype = wintypes.DWORD
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
else:
    _user32 = None
    _kernel32 = None


_self_input_lock = threading.Lock()
_self_input_spans: list[tuple[int, int]] = []
_self_input_ticks: list[int] = []
_companion_pids: set[int] = set()
_sticky_ime_windows: dict[tuple[int, int], tuple[tuple[int, int, int, int], float, float]] = {}
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _tick_now() -> int:
    if _kernel32 is None:
        return 0
    return int(_kernel32.GetTickCount()) & 0xFFFFFFFF


def _tick_diff(later: int, earlier: int) -> int:
    return (int(later) - int(earlier)) & 0xFFFFFFFF


def register_companion_pid(pid: int) -> None:
    """Register the desktop host PID (e.g. boss-hosting-desktop.exe) as our own companion window."""
    val = int(pid or 0)
    if val > 0:
        with _self_input_lock:
            _companion_pids.add(val)


def reset_self_input_state() -> None:
    """Reset recorded self-input ticks/spans and companion PIDs (primarily for tests)."""
    with _self_input_lock:
        _self_input_spans.clear()
        _self_input_ticks.clear()
        _companion_pids.clear()
        _sticky_ime_windows.clear()


def record_self_input(
    *,
    start_tick: int | None = None,
    end_tick: int | None = None,
    observed_input_tick: int | None = None,
) -> None:
    """Record a Win32 GetTickCount window produced by our own automation or companion handoff."""
    now = _tick_now()
    s_tick = now if start_tick is None else (int(start_tick) & 0xFFFFFFFF)
    e_tick = now if end_tick is None else (int(end_tick) & 0xFFFFFFFF)
    with _self_input_lock:
        _self_input_spans.append((s_tick, e_tick))
        if len(_self_input_spans) > 16:
            del _self_input_spans[:-16]
        if observed_input_tick is not None:
            _self_input_ticks.append(int(observed_input_tick) & 0xFFFFFFFF)
            if len(_self_input_ticks) > 16:
                del _self_input_ticks[:-16]


@contextlib.contextmanager
def self_input_scope():
    """Wrap automation-injected clicks/focus/key events so GetLastInputInfo() is not misclassified as user input."""
    start = _tick_now()
    try:
        yield
    finally:
        record_self_input(start_tick=start, end_tick=_tick_now())


def is_self_input_tick(input_tick: int, *, grace_ms: int = SELF_INPUT_GRACE_MS) -> bool:
    """Return True if ``input_tick`` matches a recent automation-injected action or companion handoff."""
    tick = int(input_tick) & 0xFFFFFFFF
    grace = max(0, int(grace_ms))
    with _self_input_lock:
        if tick in _self_input_ticks:
            return True
        for start, end in reversed(_self_input_spans):
            # Allow slight timer granularity before start and async delivery after end.
            before_start = _tick_diff(start, tick)
            after_start = _tick_diff(tick, start)
            span = _tick_diff(end, start)
            if before_start <= 60:
                return True
            if after_start <= span + grace:
                return True
    return False


def _process_image_basename(pid: int) -> str:
    if _kernel32 is None or int(pid or 0) <= 0:
        return ""
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return Path(buf.value).name.casefold()
    except Exception:
        return ""
    finally:
        _kernel32.CloseHandle(handle)


def _window_pid(hwnd: int, user32=None) -> int:
    api = user32 or _user32
    if api is None or not int(hwnd or 0):
        return 0
    pid = wintypes.DWORD()
    try:
        api.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        return int(pid.value or 0)
    except Exception:
        return 0


def is_own_companion_window(hwnd: int, user32=None) -> bool:
    """Return True if ``hwnd`` belongs to our own desktop host (sidebar/HUD/WebView2)."""
    target = int(hwnd or 0)
    if not target:
        return False
    api = user32 or _user32
    candidates = [target]
    if api is not None and hasattr(api, "GetAncestor"):
        with contextlib.suppress(Exception):
            root_owner = int(api.GetAncestor(target, 3) or 0)  # GA_ROOTOWNER
            if root_owner and root_owner != target:
                candidates.append(root_owner)
    with _self_input_lock:
        known_pids = set(_companion_pids)
    known_pids.add(os.getpid())
    for win_hwnd in candidates:
        pid = _window_pid(win_hwnd, api)
        if not pid:
            continue
        if pid in known_pids:
            return True
        if _process_image_basename(pid) in COMPANION_PROCESS_NAMES:
            return True
    return False


def _is_shell_foreground_window(hwnd: int, user32=None) -> bool:
    api = user32 or _user32
    if api is None or not int(hwnd or 0) or not hasattr(api, "GetClassNameW"):
        return False
    try:
        buf = ctypes.create_unicode_buffer(128)
        if not api.GetClassNameW(int(hwnd), buf, len(buf)):
            return False
        return buf.value.casefold() in SHELL_FOREGROUND_CLASSES
    except Exception:
        return False


def ensure_foreground_for_input(hwnd: int, user32=None) -> bool:
    """Safely bring BOSS ``hwnd`` to foreground when our own companion or Windows shell holds focus.

    Never steals focus from an active third-party application or while IME/drag/menu is active.
    """
    target = int(hwnd or 0)
    if not target or composition_visible(strict=True):
        return False
    fg = foreground_window()
    if fg == target:
        return True
    api = user32 or _user32
    if fg and not is_own_companion_window(fg, api) and not _is_shell_foreground_window(fg, api):
        # A third-party application currently holds foreground: defer politely.
        return False
    if api is not None and hasattr(api, "GetGUIThreadInfo"):
        class GuiThreadInfo(ctypes.Structure):
            _fields_ = [
                ("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("active", wintypes.HWND), ("focus", wintypes.HWND),
                ("capture", wintypes.HWND), ("menu", wintypes.HWND),
                ("move_size", wintypes.HWND), ("caret", wintypes.HWND),
                ("caret_rect", wintypes.RECT),
            ]

        gui = GuiThreadInfo(ctypes.sizeof(GuiThreadInfo))
        if not api.GetGUIThreadInfo(0, ctypes.byref(gui)):
            return False
        if gui.capture or (gui.flags & ~1):
            return False
    observed_tick: int | None = None
    if fg and is_own_companion_window(fg, api) and api is not None and hasattr(api, "GetLastInputInfo"):
        class LastInputInfo(ctypes.Structure):
            _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]

        li = LastInputInfo(ctypes.sizeof(LastInputInfo))
        if api.GetLastInputInfo(ctypes.byref(li)):
            observed_tick = int(li.tick) & 0xFFFFFFFF
    with self_input_scope():
        restored = restore_foreground(target, timeout_seconds=0.35)
    if restored:
        if observed_tick is not None:
            # Clicking a button on our own companion sidebar should not make the
            # immediately handed-off BOSS action wait 3 seconds as "human typing".
            record_self_input(observed_input_tick=observed_tick)
        if api is not None and hasattr(api, "GetLastInputInfo"):
            class _PostLastInputInfo(ctypes.Structure):
                _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]

            post_li = _PostLastInputInfo(ctypes.sizeof(_PostLastInputInfo))
            if api.GetLastInputInfo(ctypes.byref(post_li)):
                post_tick = int(post_li.tick) & 0xFFFFFFFF
                if is_self_input_tick(post_tick):
                    record_self_input(observed_input_tick=post_tick)
    return bool(restored and foreground_window() == target)


def _bound_window() -> int:
    path = os.environ.get("BOSS_BROWSER_BINDING")
    if not path:
        return 0
    try:
        binding = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return int(binding.get("hwnd") or 0)
    except (OSError, TypeError, ValueError):
        return 0


def _foreground_window() -> int:
    if _user32 is None:
        return 0
    return int(_user32.GetForegroundWindow() or 0)


def foreground_is_bound() -> bool:
    bound = _bound_window()
    return bool(bound and _foreground_window() == bound)


def foreground_window() -> int:
    return _foreground_window()


def restore_foreground(hwnd, timeout_seconds=0.5) -> bool:
    previous = int(hwnd or 0)
    if _user32 is None or not previous or not _user32.IsWindow(previous):
        return False
    process_id = wintypes.DWORD()
    target_thread = _user32.GetWindowThreadProcessId(
        previous, ctypes.byref(process_id)
    )
    current_thread = _kernel32.GetCurrentThreadId()
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    while time.monotonic() < deadline:
        fg = _foreground_window()
        if fg == previous:
            return True
        fg_pid = wintypes.DWORD()
        fg_thread = (
            _user32.GetWindowThreadProcessId(fg, ctypes.byref(fg_pid))
            if fg
            else 0
        )
        attached_fg = False
        attached_target = False
        allow_pid = int(process_id.value) if int(process_id.value) > 0 else 0xFFFFFFFF
        _user32.AllowSetForegroundWindow(allow_pid)
        if fg_thread and fg_thread != current_thread:
            attached_fg = bool(_user32.AttachThreadInput(current_thread, fg_thread, True))
        if target_thread and target_thread != current_thread and target_thread != fg_thread:
            attached_target = bool(_user32.AttachThreadInput(current_thread, target_thread, True))
        try:
            if hasattr(_user32, "BringWindowToTop"):
                _user32.BringWindowToTop(previous)
            _user32.SetForegroundWindow(previous)
        finally:
            if attached_target:
                _user32.AttachThreadInput(current_thread, target_thread, False)
            if attached_fg:
                _user32.AttachThreadInput(current_thread, fg_thread, False)
        if _foreground_window() == previous:
            return True
        time.sleep(0.08)
    _user32.SwitchToThisWindow(previous, True)
    time.sleep(0.1)
    return _foreground_window() == previous


def _window_logical_size(user32: Any, hwnd: int, rc: wintypes.RECT) -> tuple[float, float]:
    w = max(0, int(rc.right) - int(rc.left))
    h = max(0, int(rc.bottom) - int(rc.top))
    scale = 1.0
    try:
        is_aware_fn = getattr(user32, "IsProcessDPIAware", None)
        dpi_fn = getattr(user32, "GetDpiForWindow", None)
        if callable(is_aware_fn) and callable(dpi_fn) and bool(is_aware_fn()):
            dpi = int(dpi_fn(hwnd) or 96)
            if dpi > 0:
                scale = dpi / 96.0
    except Exception:
        scale = 1.0
    return (w / scale, h / scale)


def _is_compact_oime_status_bar(class_text: str, title_text: str, w_dip: float, h_dip: float) -> bool:
    """Exclude DoubaoIME (OimeDirectUIWindow) compact floating status/toolbar pills."""
    if not ("oime" in class_text or "doubao" in class_text):
        return False
    if "candidate" in class_text or "composition" in class_text:
        return False
    if any(hint in title_text for hint in COMPOSITION_TITLE_HINTS):
        return False
    return w_dip <= 260.0 and h_dip <= 64.0


def _is_persistent_idle_ime_window(
    user32: Any,
    hwnd: int,
    rect_tuple: tuple[int, int, int, int],
    now: float,
) -> bool:
    """Return True once an unchanged IME window stays visible continuously past PERSISTENT_IME_TOOLBAR_SECONDS."""
    key = (id(user32), int(hwnd))
    with _self_input_lock:
        entry = _sticky_ime_windows.get(key)
        if entry is None:
            _sticky_ime_windows[key] = (rect_tuple, now, now)
            return False
        prev_rect, first_seen, last_seen = entry
        if prev_rect != rect_tuple or (now - last_seen) > PERSISTENT_IME_POLL_GAP_SECONDS:
            _sticky_ime_windows[key] = (rect_tuple, now, now)
            return False
        _sticky_ime_windows[key] = (rect_tuple, first_seen, now)
        return (now - first_seen) >= PERSISTENT_IME_TOOLBAR_SECONDS


def _prune_sticky_ime_windows(user32: Any, seen_hwnds: set[int], *, completed: bool) -> None:
    uid = id(user32)
    with _self_input_lock:
        stale = []
        for key in _sticky_ime_windows:
            if key[0] != uid:
                continue
            hwnd = key[1]
            if completed and hwnd not in seen_hwnds:
                stale.append(key)
            elif not completed and hwnd not in seen_hwnds:
                try:
                    if not user32.IsWindowVisible(hwnd):
                        stale.append(key)
                except Exception:
                    stale.append(key)
        for key in stale:
            _sticky_ime_windows.pop(key, None)


def _composition_visible(*, strict: bool = False) -> bool:
    user32 = _user32
    if user32 is None:
        return False
    found = False
    now = time.monotonic()
    seen_hwnds: set[int] = set()
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def inspect(hwnd, _lparam):
        nonlocal found
        if not user32.IsWindowVisible(hwnd):
            return True
        class_name = ctypes.create_unicode_buffer(256)
        title = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, class_name, len(class_name))
        user32.GetWindowTextW(hwnd, title, len(title))
        class_text = class_name.value.casefold()
        title_text = title.value.casefold()
        if any(excl in class_text for excl in NON_COMPOSITION_CLASS_EXCLUDES):
            return True
        if any(hint in class_text for hint in COMPOSITION_CLASS_HINTS) or any(
            hint in title_text for hint in COMPOSITION_TITLE_HINTS
        ):
            rect_tuple: tuple[int, int, int, int] | None = None
            if hasattr(user32, "GetWindowRect"):
                rc = wintypes.RECT()
                with contextlib.suppress(Exception):
                    rect_ok = user32.GetWindowRect(hwnd, ctypes.byref(rc))
                    if isinstance(rect_ok, (bool, int)) and rect_ok and (rc.left or rc.top or rc.right or rc.bottom):
                        if (rc.right - rc.left) <= 2 or (rc.bottom - rc.top) <= 2:
                            return True
                        w_dip, h_dip = _window_logical_size(user32, hwnd, rc)
                        if _is_compact_oime_status_bar(class_text, title_text, w_dip, h_dip):
                            return True
                        rect_tuple = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
            if rect_tuple is not None:
                seen_hwnds.add(int(hwnd))
                if _is_persistent_idle_ime_window(user32, int(hwnd), rect_tuple, now):
                    return True
            found = True
            return False
        return True

    callback = callback_type(inspect)
    completed = user32.EnumWindows(callback, 0)
    _prune_sticky_ime_windows(user32, seen_hwnds, completed=bool(completed))
    if strict and not completed and not found:
        raise UserTyping("foreground_ime_state_unknown")
    return found


def composition_visible(*, strict: bool = False) -> bool:
    return _composition_visible(strict=strict)


def foreground_input_ready(
    hwnd: int,
    user32,
    *,
    focused_editor: bool = False,
    allow_caret: bool = False,
    allow_self_input: bool = True,
) -> bool:
    """Check the shared desktop input queue before a foreground-only fallback."""
    class LastInputInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]

    class GuiThreadInfo(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("flags", wintypes.DWORD),
            ("active", wintypes.HWND), ("focus", wintypes.HWND),
            ("capture", wintypes.HWND), ("menu", wintypes.HWND),
            ("move_size", wintypes.HWND), ("caret", wintypes.HWND),
            ("caret_rect", wintypes.RECT),
        ]

    if not hwnd or foreground_window() != hwnd or composition_visible(strict=True):
        return False
    activity = LastInputInfo(ctypes.sizeof(LastInputInfo))
    gui = GuiThreadInfo(ctypes.sizeof(GuiThreadInfo))
    if not user32.GetLastInputInfo(ctypes.byref(activity)) or not user32.GetGUIThreadInfo(0, ctypes.byref(gui)):
        return False
    age = (_kernel32.GetTickCount() - activity.tick) & 0xFFFFFFFF
    quiet_ok = age >= DEFAULT_QUIET_SECONDS * 1000 or (
        allow_self_input and is_self_input_tick(activity.tick)
    )
    return bool(
        quiet_ok
        and gui.active == hwnd and gui.focus and not gui.capture
        and not (gui.flags & ~1)
        and (focused_editor or allow_caret or not gui.caret)
        and foreground_window() == hwnd
    )


def require_resume_scroll_ready():
    if composition_visible():
        raise ResumeScrollDeferred()


def raise_if_resume_scroll_deferred(message):
    if RESUME_IME_WAIT in message:
        raise ResumeScrollDeferred()


def wait_for_safe(
    *,
    quiet_seconds: float | None = None,
    timeout_seconds: float | None = None,
    foreground=None,
    last_input_age=None,
    composition_visible=None,
    clock=None,
    sleep=None,
) -> dict:
    """Only defer while an input-method candidate window is visible."""
    if not ENABLED:
        return dict(state="disabled", waited_seconds=0.0)
    bound = _bound_window()
    if not bound:
        return dict(state="unbound")
    foreground = foreground or _foreground_window
    composition_visible = composition_visible or _composition_visible
    sleep = sleep or time.sleep
    quiet = DEFAULT_QUIET_SECONDS if quiet_seconds is None else max(0, float(quiet_seconds))
    waited = 0.0
    while composition_visible() and waited < quiet:
        pause = 0.1
        pause = min(pause, max(0.01, quiet - waited))
        sleep(pause)
        waited += pause
    if int(foreground() or 0) == bound:
        return dict(state="boss_foreground", waited_seconds=round(waited, 3))
    return dict(state="idle", waited_seconds=round(waited, 3))


def requires_guard(command) -> bool:
    names = {Path(str(arg)).name.lower() for arg in command}
    if "guarded-uia-action.ps1" not in names:
        return False
    args = [str(arg).lower() for arg in command]
    if "-action" not in args:
        return True
    index = args.index("-action") + 1
    action = args[index] if index < len(args) else ""
    return action in {"invoke", "scroll", "reveal"}


if __name__ == "__main__":
    if sys.argv[1:] != ["--resume-scroll-state"]:
        raise SystemExit("expected --resume-scroll-state")
    print(json.dumps({"state": RESUME_IME_WAIT if composition_visible() else "ready"}))
