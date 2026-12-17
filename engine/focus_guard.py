"""Defer background UIA actions while the user is still typing."""
from __future__ import annotations

import ctypes
import json
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path


DEFAULT_QUIET_SECONDS = 3.0
DEFAULT_TIMEOUT_SECONDS = 20.0
ENABLED = True
RESUME_IME_WAIT = "resume_scroll_ime_wait"
RESUME_IME_QUIET_SECONDS = 0.45
COMPOSITION_CLASS_HINTS = (
    "composition",
    "msctfime",
    "sogou",
    "sopy",
    "qqpy",
    "baidu",
    "iflytek",
    "rime",
    "weasel",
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
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    _kernel32.GetTickCount.restype = wintypes.DWORD
else:
    _user32 = None
    _kernel32 = None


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
        if _foreground_window() == previous:
            return True
        attached = False
        _user32.AllowSetForegroundWindow(0xFFFFFFFF)
        if target_thread and target_thread != current_thread:
            attached = _user32.AttachThreadInput(current_thread, target_thread, True)
        try:
            _user32.SetForegroundWindow(previous)
        finally:
            if attached:
                _user32.AttachThreadInput(current_thread, target_thread, False)
        time.sleep(0.08)
    _user32.SwitchToThisWindow(previous, True)
    time.sleep(0.1)
    return _foreground_window() == previous


def _composition_visible(*, strict: bool = False) -> bool:
    if _user32 is None:
        return False
    found = False
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def inspect(hwnd, _lparam):
        nonlocal found
        if not _user32.IsWindowVisible(hwnd):
            return True
        class_name = ctypes.create_unicode_buffer(256)
        title = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(hwnd, class_name, len(class_name))
        _user32.GetWindowTextW(hwnd, title, len(title))
        class_text = class_name.value.casefold()
        title_text = title.value.casefold()
        if any(hint in class_text for hint in COMPOSITION_CLASS_HINTS) or any(
            hint in title_text for hint in COMPOSITION_TITLE_HINTS
        ):
            found = True
            return False
        return True

    callback = callback_type(inspect)
    completed = _user32.EnumWindows(callback, 0)
    if strict and not completed and not found:
        raise UserTyping("foreground_ime_state_unknown")
    return found


def composition_visible(*, strict: bool = False) -> bool:
    return _composition_visible(strict=strict)


def foreground_input_ready(hwnd: int, user32, *, focused_editor: bool = False) -> bool:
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
    return bool(
        age >= DEFAULT_QUIET_SECONDS * 1000
        and gui.active == hwnd and gui.focus and not gui.capture
        and not (gui.flags & ~1)
        and (focused_editor or not gui.caret)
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
