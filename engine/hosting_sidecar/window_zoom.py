"""Observe the bound workbench on the existing hosting heartbeat, without UIA."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import os
import time

from adapters.boss_electron import BossElectronAdapter, Win32BossBackend


class _GuiThreadInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD)] + [
        (name, w.HWND) for name in ("active", "focus", "capture", "menu", "move_size", "caret")
    ] + [("caret_rect", w.RECT)]


@dataclass(frozen=True)
class Frame:
    hwnd: int
    pid: int
    zoomed: bool
    rect: tuple[int, int, int, int]
    monitor: int
    dpi: int

    def describe(self):
        return (f"hwnd={self.hwnd} pid={self.pid} zoom={int(self.zoomed)} "
                f"rect={self.rect} monitor={self.monitor} dpi={self.dpi}")


class NativeZoom:
    def __init__(self):
        self.api = api = c.WinDLL("user32", use_last_error=True)
        api.GetAncestor.restype = api.GetForegroundWindow.restype = w.HWND
        api.MonitorFromWindow.restype = w.HANDLE
        api.SendMessageTimeoutW.argtypes = (
            w.HWND, w.UINT, w.WPARAM, w.LPARAM, w.UINT, w.UINT, c.POINTER(c.c_size_t),
        )

    def sample(self, win):
        api = self.api
        h = w.HWND(win.hwnd)
        owner, rect = w.DWORD(), w.RECT()
        tid = api.GetWindowThreadProcessId(h, c.byref(owner))
        if (not tid or owner.value != win.pid or not api.IsWindowVisible(h) or api.IsIconic(h)
                or api.GetAncestor(h, 2) != win.hwnd or not api.IsWindowEnabled(h)
                or not api.GetWindowRect(h, c.byref(rect))):
            return None
        monitor = api.MonitorFromWindow(h, 0)
        if not monitor:
            return None
        return Frame(win.hwnd, win.pid, bool(api.IsZoomed(h)),
                     (rect.left, rect.top, rect.right, rect.bottom), monitor, api.GetDpiForWindow(h))

    def _interactive(self, h):
        api = self.api
        thread = api.GetWindowThreadProcessId(h, None)
        gui = _GuiThreadInfo(c.sizeof(_GuiThreadInfo))
        arranged = getattr(api, "IsWindowArranged", None)
        return (not thread or not api.GetGUIThreadInfo(thread, c.byref(gui))
                or gui.move_size or gui.capture or gui.menu or (gui.flags & ~1)
                or (arranged and arranged(h)) or api.IsHungAppWindow(h))

    def restore(self, boss, expected, permitted):
        """Do not use SW_RESTORE or an activating ShowWindow on a background app."""
        api, backend = self.api, boss.backend
        h = w.HWND(expected.hwnd)
        if self._interactive(h):
            return "interactive"
        if backend._display_owner_pid(api, expected.hwnd) != expected.pid:
            return "changed"
        windows = [win for win in backend.list_top_windows({expected.pid})
                   if BossElectronAdapter.is_eligible_main_window(win)]
        if len(windows) != 1 or windows[0].hwnd != expected.hwnd:
            return "ambiguous"
        win = windows[0]
        if not win.monitor_work or not api.GetWindowLongW(h, -16) & 0x10000:  # WS_MAXIMIZEBOX
            return "unavailable"
        with backend.noactivate_window_scope(expected.hwnd, user32=api):
            if (not permitted() or not (api.GetWindowLongW(h, -20) & 0x08000000)
                    or self._interactive(h) or self.sample(win) != expected):
                return "changed"
            # Keep the activation guard until the owner has handled SC_MAXIMIZE.
            result = c.c_size_t()
            sent = api.SendMessageTimeoutW(h, 0x0112, 0xF030, 0, 0x22, 180, c.byref(result))
            return "requested" if sent else "unconfirmed"


def watch_resume_close(boss, *, native=None, clock=time.monotonic):
    """Return a one-shot check for a foreground Escape restoring a maximized window."""
    if native is None:
        if os.name != "nt" or not isinstance(getattr(boss, "backend", None), Win32BossBackend):
            return None
        native = NativeZoom()
    win = boss.bound_window
    before = native.sample(win) if win else None
    if not before or not before.zoomed or native.api.GetForegroundWindow() != before.hwnd:
        return None

    def input_tick():
        info = (w.DWORD * 2)(8, 0)
        return info[1] if native.api.GetLastInputInfo(c.byref(info)) else None

    started, tick = clock(), input_tick()

    def recover(permitted):
        def unchanged():
            current = boss.bound_window
            return (current and (current.hwnd, current.pid) == (before.hwnd, before.pid)
                    and boss.bound_state == "workbench_ready" and clock() - started <= 6
                    and native.api.GetForegroundWindow() == before.hwnd
                    and tick is not None and input_tick() == tick and permitted())

        after = native.sample(win)
        if (after and not after.zoomed and (after.monitor, after.dpi) == (before.monitor, before.dpi)
                and unchanged()):
            return native.restore(boss, after, unchanged)
        return None

    return recover


class HostingZoomGuard:
    def __init__(self, log, *, native=None, clock=time.monotonic):
        self.log, self.native, self.clock = log, native, clock
        self.previous = None
        self.since = 0.0
        self.attempts = []

    def tick(self, boss, phase, generation, permitted):
        win = getattr(boss, "bound_window", None)
        if (phase not in ("self_check", "start", "combined", "greeting_only", "reply_only")
                or not win or boss.bound_state != "workbench_ready"
                or not BossElectronAdapter.is_eligible_main_window(win)):
            self.previous = None
            return
        if self.native is None:
            if os.name != "nt" or not isinstance(boss.backend, Win32BossBackend):
                return
            self.native = NativeZoom()
        if isinstance(self.native, NativeZoom):
            # Startup and heartbeats use different threads. Each must read physical pixels.
            self.native.api.SetThreadDpiAwarenessContext(c.c_void_p(-4))
        frame = self.native.sample(win)
        if not frame:
            self.previous = None
            return
        now = self.clock()
        key = (frame, generation, phase)
        if self.previous != key:
            old = self.previous[0] if self.previous else None
            self.previous, self.since = key, now
            # Ordinary drawer resizes should not generate a stream of messages.
            if not old or (frame.hwnd, frame.zoomed, frame.monitor, frame.dpi) != (
                    old.hwnd, old.zoomed, old.monitor, old.dpi):
                self.log("info", "window_zoom", f"sample phase={phase} {frame.describe()}")
        if frame.zoomed or phase == "self_check" or (phase != "start" and now - self.since < 0.7):
            return
        # Bound retries even if an external program keeps resizing this HWND.
        self.attempts = [at for at in self.attempts if now - at < 60]
        if len(self.attempts) >= 3 or (self.attempts and now - self.attempts[-1] < 4):
            return

        def unchanged():
            current = boss.bound_window
            return (current and (current.hwnd, current.pid) == (frame.hwnd, frame.pid)
                    and boss.bound_state == "workbench_ready" and permitted())

        if not unchanged():
            return
        outcome = self.native.restore(boss, frame, unchanged)
        if outcome in ("requested", "unconfirmed"):
            self.attempts.append(now)
            after = self.native.sample(win)
            confirmed = bool(after and after.zoomed and after.monitor == frame.monitor)
            self.log("info" if confirmed else "warn", "window_zoom",
                     f"maximize phase={phase} result={outcome} confirmed={confirmed} "
                     f"{frame.describe()} after={after.rect if after else None}")
