"""Manage taskbar visibility and reversible primary-screen background rendering."""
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
    """Serialize taskbar and window appearance changes on the same worker."""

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
        self.user.GetPropW.argtypes = [w.HWND, w.LPCWSTR]
        self.user.GetPropW.restype = w.HANDLE
        self.user.SetPropW.argtypes = [w.HWND, w.LPCWSTR, w.HANDLE]
        self.user.RemovePropW.argtypes = [w.HWND, w.LPCWSTR]
        self.user.RemovePropW.restype = w.HANDLE
        self.user.GetWindowLongW.argtypes = [w.HWND, c.c_int]
        self.user.SetWindowLongW.argtypes = [w.HWND, c.c_int, w.LONG]
        self.user.SetLayeredWindowAttributes.argtypes = [w.HWND, w.DWORD, w.BYTE, w.DWORD]
        self.user.GetLayeredWindowAttributes.argtypes = [
            w.HWND, c.POINTER(w.DWORD), c.POINTER(w.BYTE), c.POINTER(w.DWORD)
        ]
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

    def context(self, hwnd, *, allow_primary=False):
        # Use the monitor with the largest intersection. An off-screen
        # window or a disappearing display must never qualify by proximity.
        monitor = self.user.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONULL)
        info = _MonitorInfo(cbSize=c.sizeof(_MonitorInfo))
        if (not monitor or not self.user.GetMonitorInfoW(monitor, c.byref(info))
                or (not allow_primary and info.dwFlags & _MONITORINFOF_PRIMARY)):
            return None
        return self.user.FindWindowW("Shell_TrayWnd", None), monitor, bool(self.user.IsWindowVisible(hwnd))

    # A process-independent marker lets the dock follow the actual window,
    # and lets the next session unwind an interrupted transition.
    _marker = "BossHostingDesktop.Background.v1"
    _button_marker = "BossHostingDesktop.Taskbar.v1"
    _layered = 0x80000
    _mask = _layered | 0x20 | 0x08000000  # transparent to input, no activation
    _style = -20

    def recover_interrupted(self, target):
        masked = self.user.GetPropW(target[0], self._marker)
        if masked or self.user.GetPropW(target[0], self._button_marker):
            if masked:
                self.reveal(target)
            self.change(target[0], visible=True)

    def is_concealed(self, target):
        hwnd = target[0]
        alpha, flags = w.BYTE(), w.DWORD()
        return bool(self.user.GetPropW(hwnd, self._marker)
                    and (self.user.GetWindowLongW(hwnd, self._style) & self._mask) == self._mask
                    and self.user.GetLayeredWindowAttributes(hwnd, None, c.byref(alpha), c.byref(flags))
                    and flags.value & 2 and alpha.value == 0)

    def conceal(self, target):
        if not self.matches(target):
            raise RuntimeError("background_target_changed")
        hwnd = target[0]
        api = self.user
        if api.IsIconic(hwnd) or not api.IsWindowVisible(hwnd):
            raise RuntimeError("background_window_unavailable")
        old = api.GetWindowLongW(hwnd, self._style)
        saved = api.GetPropW(hwnd, self._marker)
        if not saved:
            if old & self._layered:
                raise RuntimeError("background_existing_layer")
            added = self._mask & ~old
            if not api.SetPropW(hwnd, self._marker, added):
                raise RuntimeError("background_marker_failed")
        try:
            if (old & self._mask) != self._mask:
                api.SetWindowLongW(hwnd, self._style, old | self._mask)
            if (api.GetWindowLongW(hwnd, self._style) & self._mask) != self._mask:
                raise RuntimeError("background_style_failed")
            if not api.SetLayeredWindowAttributes(hwnd, 0, 0, 2):
                raise RuntimeError("background_alpha_failed")
            if not self.is_concealed(target):
                raise RuntimeError("background_verify_failed")
        except Exception:
            self.reveal(target)
            raise

    def reveal(self, target):
        if not self.matches(target):
            return
        hwnd = target[0]
        api = self.user
        added = api.GetPropW(hwnd, self._marker)
        if not added or added & ~self._mask or not (added & self._layered):
            return
        current = api.GetWindowLongW(hwnd, self._style)
        if current & self._layered:
            api.SetLayeredWindowAttributes(hwnd, 0, 255, 2)
        api.SetWindowLongW(hwnd, self._style, current & ~added)
        if api.GetWindowLongW(hwnd, self._style) & added:
            raise RuntimeError("background_restore_failed")
        api.RemovePropW(hwnd, self._marker)
        api.RedrawWindow(hwnd, None, None, 0x485)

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
            # Track secondary-screen buttons too. They do not get the alpha marker.
            if not visible and not self.user.SetPropW(hwnd, self._button_marker, 1):
                raise RuntimeError("taskbar_marker_failed")
            change(obj, hwnd)
            if visible:
                self.user.RemovePropW(hwnd, self._button_marker)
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
        self.concealed = None

    def reveal(self):
        if self.concealed:
            self.tabs.reveal(self.concealed)
            self.concealed = None

    def restore(self):
        self.reveal()
        if self.hidden and self.tabs.matches(self.hidden):
            self.tabs.change(self.hidden[0], visible=True)
        self.hidden = self.context = None

    def sync(self, window, *, active, allow_primary=False):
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
        context = self.tabs.context(target[0], allow_primary=True) if allow_primary else self.tabs.context(target[0])
        if context is None:
            self.restore()
            return
        if not context[-1]:
            self.context = None
            return
        # Automatic secondary hosting only removes the taskbar button.
        # An explicit primary-screen request also hides the rendered surface.
        mask = allow_primary and getattr(window, "is_on_primary_monitor", True)
        if self.concealed and not mask:
            self.reveal()
        if self.hidden != target or self.context != context:
            self.tabs.change(target[0], visible=False)
            self.hidden, self.context = target, context
        if mask and (not self.concealed or not self.tabs.is_concealed(target)):
            self.concealed = target
            try:
                self.tabs.conceal(target)
            except Exception:
                self.restore()
                raise


class HostingTaskbar:
    """Serialize Shell calls outside the recruitment, UIA and RPC threads."""

    def __init__(self, snapshot, log):
        self.snapshot = snapshot
        self.log = log
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._check_orphan = True
        self._thread = None
        self._condition = threading.Condition()
        self._request = self._done = 0
        self._manual = self._confirmed = None
        self._attached = False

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

    @property
    def background(self):
        with self._condition:
            return self._confirmed is not None

    def release(self):
        with self._condition:
            self._request += 1
            self._manual = None
            self._attached = False
            self._condition.notify_all()
        self.refresh()

    def set_background(self, window, timeout=1.5):
        """Pin one explicit user request to the inspected HWND and wait for the Shell result."""
        target = (window.hwnd, window.pid) if window else None
        with self._condition:
            if self._stop.is_set() or not self._thread or not self._thread.is_alive():
                return False
            self._request += 1
            seq = self._request
            self._manual = target
            self._attached = False
            self.refresh()
            self._condition.wait_for(lambda: self._done >= seq or self._request != seq, timeout)
            if self._request != seq:
                return False
            if self._done >= seq and self._confirmed == target:
                return True
            # Late DeleteTab must be undone even if Explorer was slow.
            self.release()
            return False

    def _sync(self, button):
        with self._condition:
            seq, target = self._request, self._manual
        active, alert, window = self.snapshot()
        with self._condition:
            if seq != self._request:
                return
            if target:
                if (alert or not window or (window.hwnd, window.pid) != target
                        or (self._attached and not active)):
                    self._manual = target = None
                    self._attached = False
                elif active:
                    self._attached = True
        if self._check_orphan and window and hasattr(type(button.tabs), "recover_interrupted"):
            key = (window.hwnd, window.pid)
            if button.tabs.matches(key):
                button.tabs.recover_interrupted(key)
                self._check_orphan = False
        enabled = (active or bool(target)) and not (alert or self._stop.is_set())
        button.sync(window, active=enabled, allow_primary=bool(target))
        with self._condition:
            self._confirmed = target if target and button.hidden == target else None
            if seq == self._request:
                if not self._confirmed:
                    self._manual = None
                self._done = seq
                self._condition.notify_all()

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
                with self._condition:
                    self._confirmed = self._manual = None
                    self._request += 1
                    self._condition.notify_all()
                tabs.close()

