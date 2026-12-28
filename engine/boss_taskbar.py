"""Keep the hosted BOSS window visible while removing only its Explorer button."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import os
import threading
import uuid

from adapters.boss_electron import ALLOWED_WINDOW_CLASSES, BOSS_MAIN_EXE


class _MonitorInfo(c.Structure):
    _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]


_MONITORINFOF_PRIMARY = 1
_MONITOR_DEFAULTTONULL = 0


class WindowsTabs:
    """ITaskbarList on one worker thread. No window style, focus or visibility writes."""

    def __init__(self):
        self.user = c.WinDLL("user32", use_last_error=True)
        self.user.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
        self.user.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
        self.user.GetAncestor.argtypes = [w.HWND, w.UINT]
        self.user.GetAncestor.restype = w.HWND
        self.user.FindWindowW.argtypes = [w.LPCWSTR, w.LPCWSTR]
        self.user.FindWindowW.restype = w.HWND
        self.user.MonitorFromWindow.argtypes = [w.HWND, w.DWORD]
        self.user.MonitorFromWindow.restype = w.HANDLE
        self.user.GetMonitorInfoW.argtypes = [w.HANDLE, c.POINTER(_MonitorInfo)]
        self.user.GetMonitorInfoW.restype = w.BOOL
        self.user.IsWindowVisible.argtypes = [w.HWND]
        self.ole = c.OleDLL("ole32")
        self.ole.CoInitializeEx(None, 0)
        self.ole.CoUninitialize.restype = None

    def matches(self, target):
        hwnd, pid = target
        actual = w.DWORD()
        self.user.GetWindowThreadProcessId(hwnd, c.byref(actual))
        if not pid or actual.value != pid or self.user.GetAncestor(hwnd, 2) != hwnd:
            return False
        name = c.create_unicode_buffer(128)
        self.user.GetClassNameW(hwnd, name, len(name))
        return name.value in ALLOWED_WINDOW_CLASSES

    def context(self, hwnd):
        # Use the monitor with the largest intersection. An off-screen
        # window or a disappearing display must never qualify by proximity.
        monitor = self.user.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONULL)
        info = _MonitorInfo(cbSize=c.sizeof(_MonitorInfo))
        if (not monitor or not self.user.GetMonitorInfoW(monitor, c.byref(info))
                or info.dwFlags & _MONITORINFOF_PRIMARY):
            return None
        return self.user.FindWindowW("Shell_TrayWnd", None), monitor, bool(self.user.IsWindowVisible(hwnd))

    def change(self, hwnd, *, visible):
        # Acquire a fresh interface on each transition, including after Explorer restarts.
        clsid = uuid.UUID("56FDF344-FD6D-11D0-958A-006097C9A090").bytes_le
        iid = uuid.UUID("56FDF342-FD6D-11D0-958A-006097C9A090").bytes_le
        obj = c.c_void_p()
        self.ole.CoCreateInstance(clsid, None, 1, iid, c.byref(obj))
        table = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p))).contents
        try:
            init = c.WINFUNCTYPE(c.HRESULT, c.c_void_p)(table[3])
            change = c.WINFUNCTYPE(c.HRESULT, c.c_void_p, w.HWND)(table[4 if visible else 5])
            init(obj)
            change(obj, hwnd)
        finally:
            c.WINFUNCTYPE(w.ULONG, c.c_void_p)(table[2])(obj)

    def close(self):
        self.ole.CoUninitialize()


class TaskbarButton:
    """Worker-owned record of the one window for which DeleteTab succeeded."""

    def __init__(self, tabs):
        self.tabs = tabs
        self.hidden = None
        self.context = None

    def restore(self):
        if self.hidden and self.tabs.matches(self.hidden):
            self.tabs.change(self.hidden[0], visible=True)
        self.hidden = self.context = None

    def sync(self, window, *, active):
        if not active:
            self.restore()
            return
        target = None
        if window and window.exe.lower() == BOSS_MAIN_EXE and window.class_name in ALLOWED_WINDOW_CLASSES:
            target = (window.hwnd, window.pid)
        if not target or not self.tabs.matches(target):
            # A page switch may briefly lose the binding. We can still restore
            # our own button if its window moved back, never hide another one.
            if self.hidden and (not self.tabs.matches(self.hidden) or self.tabs.context(self.hidden[0]) is None):
                self.restore()
            return
        if self.hidden and self.hidden != target:
            self.restore()
        context = self.tabs.context(target[0])
        if context is None:
            self.restore()
            return
        if not context[-1]:
            self.context = None
            return
        if self.hidden == target and self.context == context:
            return
        self.tabs.change(target[0], visible=False)
        self.hidden, self.context = target, context


class HostingTaskbar:
    """Serialize Shell calls outside the recruitment, UIA and RPC threads."""

    def __init__(self, snapshot, log):
        self.snapshot = snapshot
        self.log = log
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if os.name == "nt" and self._thread is None:
            self._thread = threading.Thread(target=self._run, name="boss-taskbar", daemon=True)
            self._thread.start()

    def refresh(self):
        self._wake.set()

    def close(self):
        self._stop.set()
        self._wake.set()
        if self._thread and self._thread.is_alive() and threading.current_thread() != self._thread:
            self._thread.join(timeout=0.8)

    def _sync(self, button):
        active, alert, window = self.snapshot()
        button.sync(window, active=active and not (alert or self._stop.is_set()))

    def _run(self):
        try:
            tabs = WindowsTabs()
        except Exception as exc:
            self.log("warn", "boss_taskbar", f"taskbar_init_failed={type(exc).__name__}")
            return
        button = TaskbarButton(tabs)
        failed = False
        try:
            while not self._stop.is_set():
                self._wake.clear()
                try:
                    self._sync(button)
                    failed = False
                except Exception as exc:
                    if not failed:
                        self.log("warn", "boss_taskbar", f"taskbar_sync_failed={type(exc).__name__}")
                    failed = True
                self._wake.wait(1.0 if failed else 0.3)
        finally:
            try:
                for attempt in range(3):
                    try:
                        button.restore()
                        break
                    except Exception as exc:
                        if attempt == 2:
                            self.log("warn", "boss_taskbar", f"taskbar_restore_failed={type(exc).__name__}")
            finally:
                tabs.close()

