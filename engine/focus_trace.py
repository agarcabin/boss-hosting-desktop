"""Record foreground-window transitions without activating or changing windows."""
from __future__ import annotations

import ctypes
import functools
import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from ctypes import wintypes


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_active_lock = threading.Lock()
_active = {"stream": None, "write_lock": None}

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = (
    wintypes.HWND,
    ctypes.POINTER(wintypes.DWORD),
)
user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)

kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
)
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    ]


user32.GetGUIThreadInfo.argtypes = (
    wintypes.DWORD,
    ctypes.POINTER(GUITHREADINFO),
)
user32.GetGUIThreadInfo.restype = wintypes.BOOL


def _window_text(hwnd, kind):
    if kind == "title":
        length = max(0, user32.GetWindowTextLengthW(hwnd))
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        return buffer.value
    buffer = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buffer, len(buffer))
    return buffer.value


def _process_path(pid):
    if not pid:
        return ""
    handle = kernel32.OpenProcess(0x1000, False, int(pid))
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


def _snapshot():
    hwnd = int(user32.GetForegroundWindow() or 0)
    pid = wintypes.DWORD()
    thread_id = 0
    if hwnd:
        thread_id = int(user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)))
    focus_hwnd = active_hwnd = caret_hwnd = 0
    if thread_id:
        info = GUITHREADINFO()
        info.cbSize = ctypes.sizeof(info)
        if user32.GetGUIThreadInfo(thread_id, ctypes.byref(info)):
            focus_hwnd = int(info.hwndFocus or 0)
            active_hwnd = int(info.hwndActive or 0)
            caret_hwnd = int(info.hwndCaret or 0)
    return {
        "at": round(time.time(), 6),
        "hwnd": hwnd,
        "pid": int(pid.value),
        "thread_id": thread_id,
        "title": _window_text(hwnd, "title") if hwnd else "",
        "class": _window_text(hwnd, "class") if hwnd else "",
        "process": _process_path(pid.value),
        "focus_hwnd": focus_hwnd,
        "focus_title": _window_text(focus_hwnd, "title") if focus_hwnd else "",
        "focus_class": _window_text(focus_hwnd, "class") if focus_hwnd else "",
        "active_hwnd": active_hwnd,
        "caret_hwnd": caret_hwnd,
    }


def _binding():
    path = os.environ.get("BOSS_BROWSER_BINDING")
    if not path:
        return {}
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return {
            "hwnd": value.get("hwnd"),
            "pid": value.get("process_id"),
            "chat_title": value.get("chat_title"),
        }
    except (OSError, ValueError):
        return {}


@contextmanager
def select_step(step, **details):
    with _active_lock:
        enabled = _active.get("stage") == "select"
    if not enabled:
        yield
        return
    checkpoint("select_step_start", step=step, **details, foreground=_snapshot())
    outcome = "ok"
    try:
        yield
    except Exception as exc:
        outcome = type(exc).__name__
        raise
    finally:
        checkpoint("select_step_end", step=step, outcome=outcome, **details, foreground=_snapshot())


def checkpoint(label, **details):
    with _active_lock:
        stream = _active["stream"]
        lock = _active["write_lock"]
    if stream is None or lock is None:
        return
    event = {
        "event": "checkpoint",
        "at": round(time.time(), 6),
        "label": str(label),
        **details,
    }
    with lock:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        stream.flush()


@contextmanager
def record(folder, stage, run_id):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"focus-{stage}-{uuid.uuid4().hex}.jsonl"
    stop = threading.Event()
    binding = _binding()

    def write(stream, event):
        with _active["write_lock"]:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
            stream.flush()

    stream = path.open("w", encoding="utf-8")
    with _active_lock:
        _active["stage"] = stage
        _active["stream"] = stream
        _active["write_lock"] = threading.Lock()

    def monitor():
        previous = None
        last_sample = 0.0
        write(stream, {
            "event": "start",
            "stage": stage,
            "run_id": run_id,
            "binding": binding,
        })
        while not stop.is_set():
            sample = _snapshot()
            comparable = (
                sample["hwnd"],
                sample["pid"],
                sample["thread_id"],
                sample["title"],
                sample["class"],
                sample["focus_hwnd"],
                sample["active_hwnd"],
                sample["caret_hwnd"],
            )
            now = time.monotonic()
            if comparable != previous or now - last_sample >= 0.5:
                write(stream, {
                    "event": "foreground",
                    **sample,
                    "bound": bool(binding.get("hwnd") == sample["hwnd"]),
                })
                previous = comparable
                last_sample = now
            stop.wait(0.01)
        write(stream, {"event": "stop", "at": round(time.time(), 6)})

    thread = threading.Thread(target=monitor, name="focus-trace", daemon=True)
    thread.start()
    try:
        yield path
    finally:
        stop.set()
        thread.join(timeout=2.0)
        with _active_lock:
            _active["stage"] = None
            _active["stream"] = None
            _active["write_lock"] = None
        stream.close()


def traced(stage):
    def decorate(function):
        @functools.wraps(function)
        def wrapper(self, *args, **kwargs):
            with record(self.folder, stage, self.run):
                return function(self, *args, **kwargs)
        return wrapper
    return decorate
