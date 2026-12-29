"""Startup-only renderer check for a single, attributable BOSS Electron window."""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import subprocess
import time

RENDER_ARGS = (
    "--disable-features=CalculateNativeWinOcclusion",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
)


def has_render_args(args):
    switches = {}
    for arg in args:
        key, _, value = arg.partition("=")
        switches[key] = value
    disabled = switches.get("--disable-features", "").split(",")
    return ("CalculateNativeWinOcclusion" in disabled
            and all(flag in switches for flag in RENDER_ARGS[1:]))


def _arguments(pid):
    # Only query the selected GUI process. Never log or persist its command line.
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = ("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
              f'$p=Get-CimInstance Win32_Process -Filter "ProcessId={int(pid)}"; '
              "if($p.Name -ne 'boss-zhipin.exe' -or !$p.CommandLine -or "
              "$p.SessionId -ne [Diagnostics.Process]::GetCurrentProcess().SessionId){exit 1}; "
              "ConvertTo-Json -Compress -InputObject $p.CommandLine")
    result = subprocess.run([str(ps), "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, timeout=5, check=True,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    cmd = json.loads(result.stdout.decode("utf-8-sig"))
    parse = ctypes.WinDLL("shell32").CommandLineToArgvW
    parse.argtypes = [wt.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    parse.restype = ctypes.POINTER(wt.LPWSTR)
    count = ctypes.c_int()
    argv = parse(cmd, ctypes.byref(count))
    if not argv:
        raise OSError("command_line_unavailable")
    try:
        return argv[:count.value]
    finally:
        ctypes.WinDLL("kernel32").LocalFree(ctypes.cast(argv, ctypes.c_void_p))


class _Instance(ctypes.Structure):
    _fields_ = [("pid", wt.DWORD), ("born", wt.FILETIME)]


def _close_one(pid, birth):
    # Register one exact process (not files, services or a process tree).
    # No RmForceShutdown. A refusal leaves the current client in place.
    rm = ctypes.WinDLL("rstrtmgr")
    handle = wt.DWORD()
    key = ctypes.create_unicode_buffer(33)
    if rm.RmStartSession(ctypes.byref(handle), 0, key):
        return False
    try:
        proc = _Instance(pid, wt.FILETIME(birth & 0xffffffff, birth >> 32))
        if rm.RmRegisterResources(handle, 0, None, 1, ctypes.byref(proc), 0, None):
            return False
        return rm.RmShutdown(handle, 0, None) == 0
    finally:
        rm.RmEndSession(handle)


def _inspect(adapter):
    from adapters.boss_electron import BOSS_MAIN_EXE, _process_birth

    processes = adapter.backend.list_boss_processes(strict=True)
    clients = {p.pid: p for p in processes if p.exe.lower() == BOSS_MAIN_EXE}
    if not clients:
        return "absent", None
    windows = adapter.find_recoverable_boss_windows(processes)
    if len(windows) != 1 or windows[0].pid not in clients:
        return "unknown", None
    win = windows[0]
    process = clients[win.pid]
    path = Path(process.path)
    if not path.is_absolute() or path.name.lower() != BOSS_MAIN_EXE or not path.is_file():
        return "unknown", None
    born = _process_birth(win.pid)
    args = _arguments(win.pid)
    if (not born or not args or any(arg.partition("=")[0] == "--type" for arg in args)
            or _process_birth(win.pid) != born):
        return "unknown", None
    return ("ready" if has_render_args(args[1:]) else "missing"), (win.pid, born, win.hwnd, path)


def ensure_rendering(adapter, allowed, inform, stop, relaunch):
    """At most one normal quit and one launch. Never relaunch over a surviving instance."""
    from adapters.boss_electron import BOSS_MAIN_EXE, _process_birth
    from boss_install import same_session

    state, target = _inspect(adapter)
    if state != "missing":
        return state
    pid, born, hwnd, path = target
    if not allowed():
        return "busy"
    inform("检测到 BOSS 未启用后台渲染，正在重新启动…")
    current = adapter.backend.list_boss_processes(strict=True)
    windows = adapter.find_recoverable_boss_windows(current)
    if (len(windows) != 1 or (windows[0].pid, windows[0].hwnd) != (pid, hwnd)
            or not allowed() or _process_birth(pid) != born):
        return "changed"
    closed = _close_one(pid, born)
    deadline = time.monotonic() + (10 if closed else 2)
    while not stop.is_set():
        procs = adapter.backend.list_boss_processes(strict=True)
        if not any(p.exe.lower() == BOSS_MAIN_EXE and same_session(p.pid) for p in procs):
            adapter.invalidate_operation_session()
            # Launch via the host. Sidecar children would be killed with its Windows job.
            return "launched" if relaunch(path) else "launch_failed"
        if time.monotonic() >= deadline:
            return "exit_pending"
        stop.wait(.2)
    return "busy"
