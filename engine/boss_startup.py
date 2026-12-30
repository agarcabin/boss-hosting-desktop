"""Process-scoped renderer checks and window-guarded BOSS restart."""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import subprocess
import sys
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


def _arguments(pid, *, daemon=False):
    # Only query a selected BOSS process. Never log or persist its command line.
    expected = "boss-zhipin-daemon.exe" if daemon else "boss-zhipin.exe"
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = ("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
              f'$p=Get-CimInstance Win32_Process -Filter "ProcessId={int(pid)}"; '
              f"if($p.Name -ne '{expected}' -or !$p.CommandLine -or "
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


def _request_exit(pid, birth):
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


def _close_one(pid, birth):
    # Restart Manager may wait indefinitely inside RmShutdown. A Python thread
    # timeout would leave a live shutdown request behind in the sidecar.
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--request-exit"],
            input=f"{pid} {birth}".encode("ascii"), stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=6, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return proc.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def _paired_daemon(adapter, target):
    """The watchdog launches through a helper. Its PPID is not the watched PID."""
    from adapters.boss_electron import BOSS_DAEMON_EXE, _process_birth
    from boss_install import same_session

    pid, birth, _, exe = target
    expected = exe.parent / "resources" / "cell" / "daemon" / BOSS_DAEMON_EXE
    match = None
    for proc in adapter.backend.list_boss_processes(strict=True):
        if proc.exe.lower() != BOSS_DAEMON_EXE or not same_session(proc.pid):
            continue
        if not proc.path:
            raise OSError("daemon_path_unknown")
        if Path(proc.path) != expected:
            continue
        born = _process_birth(proc.pid)
        if not born or born < birth or match is not None:
            raise OSError("daemon_identity_uncertain")
        args = _arguments(proc.pid, daemon=True)
        if (len(args) < 3 or Path(args[0]) != expected or args[1] != str(pid)
                or Path(args[2]) != exe or _process_birth(proc.pid) != born):
            raise OSError("daemon_owner_mismatch")
        match = (proc.pid, born, expected)
    return match


def _force_one(target, *, daemon=None, allowed=lambda: True):
    """Pin the verified client before touching its paired watchdog."""
    from adapters.boss_electron import BOSS_DAEMON_EXE
    from boss_install import EXE, same_session

    pid, born, _, path = target
    if path.name.lower() != EXE or not path.is_absolute():
        return False
    if daemon and daemon[2] != path.parent / "resources" / "cell" / "daemon" / BOSS_DAEMON_EXE:
        return False
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    api.OpenProcess.restype = wt.HANDLE
    api.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(wt.FILETIME)] * 4
    api.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    api.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
    api.CloseHandle.argtypes = [wt.HANDLE]
    api.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    api.WaitForSingleObject.restype = wt.DWORD
    handles = []

    def pin(proc_id, birth, expected):
        if not birth or not same_session(proc_id):
            return None
        # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE
        handle = api.OpenProcess(0x00101001, False, proc_id)
        if not handle:
            return None
        handles.append(handle)
        times = [wt.FILETIME() for _ in range(4)]
        if not api.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        if ((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime) != birth:
            return None
        buf = ctypes.create_unicode_buffer(32768)
        size = wt.DWORD(len(buf))
        if not api.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) or Path(buf.value) != expected:
            return None
        return handle

    try:
        client = pin(pid, born, path)
        if not client:
            return False
        watchdog = pin(*daemon) if daemon else None
        if daemon and not watchdog:
            return False
        if not allowed() or api.WaitForSingleObject(client, 0) != 0x102:
            return False
        if watchdog:
            if not api.TerminateProcess(watchdog, 1) or api.WaitForSingleObject(watchdog, 2000) != 0:
                return False
        return bool(api.TerminateProcess(client, 1) or api.WaitForSingleObject(client, 0) == 0)
    finally:
        for handle in reversed(handles):
            api.CloseHandle(handle)


def _wait_for_exit(adapter, stop, path, relaunch, timeout):
    from adapters.boss_electron import BOSS_MAIN_EXE
    from boss_install import EXIT_CONFIRM_SECONDS, same_session

    deadline = time.monotonic() + timeout
    was_empty = False
    while not stop.is_set():
        try:
            procs = adapter.backend.list_boss_processes(strict=True)
            empty = not any(p.exe.lower() == BOSS_MAIN_EXE and same_session(p.pid) for p in procs)
        except OSError:
            # An Electron child may exit between process enumeration and session lookup.
            # Neither an unstable snapshot nor a single empty one proves the client is gone.
            empty = False
        if empty and was_empty:
            if stop.is_set():
                return "busy"
            adapter.invalidate_operation_session()
            return "launched" if relaunch(path) else "launch_failed"
        if time.monotonic() >= deadline:
            return "exit_pending"
        was_empty = empty
        stop.wait(EXIT_CONFIRM_SECONDS if empty else .5)
    return "busy"


def _stale_window_matches(adapter, instance, stale_window, *, final=False):
    """A visible workbench may be restarted only for this exact failed tray wake."""
    import startup_uia
    reader = startup_uia.current()
    if reader:
        try:
            return reader.read("stale", instance=[*instance[:2], str(instance[2])],
                               window=stale_window, final=final) is True
        except startup_uia.Unverified:
            return False
    from adapters import boss_electron as be
    from anomaly_monitor import (HUMAN_VERIFICATION_TEXT_RE, HUMAN_VERIFICATION_URL_RE,
                                 LOGIN_EXPIRED_TEXT_RE, LOGIN_EXPIRED_URL_RE)

    try:
        pid, hwnd = stale_window
        if not hwnd or pid != instance[0]:
            return False
        if final:
            # Recheck responsiveness after watchdog inspection and process pinning.
            # A late successful wake or an unavailable probe must veto termination.
            from workbench_probe import probe
            if probe(pid, hwnd) != "stale":
                return False
        # Re-read documents rather than relying on the original startup snapshot.
        docs = adapter.discover_documents(hwnd, timeout_s=.2)
        if be.BossElectronAdapter._visible_document_state(docs) != "workbench_ready":
            return False
        if any(LOGIN_EXPIRED_URL_RE.search(d.url or "") or HUMAN_VERIFICATION_URL_RE.search(d.url or "")
               or HUMAN_VERIFICATION_TEXT_RE.search(d.name or "") or LOGIN_EXPIRED_TEXT_RE.search(d.name or "")
               for d in docs):
            return False
        if be._detect_state_chat_abort_reason({"documents": docs}):
            return False
        # The BOSS shell alone cannot establish that the user is still signed in.
        if not any(not d.is_offscreen and (
                be.BOSS_CLIENT_HOST_URL_RE.match(d.url or "") or be.BOSS_CHAT_URL_RE.match(d.url or "")
                or be.BOSS_RECOMMEND_HOST_URL_RE.match(d.url or "")) for d in docs):
            return False
        processes = adapter.backend.list_boss_processes(strict=True)
        if _client_identity(processes)[1] != instance:
            return False
        windows = adapter.find_recoverable_boss_windows(processes)
        if len(windows) != 1 or (windows[0].pid, windows[0].hwnd) != stale_window:
            return False
        # Include even small login / verification dialogs and daemon popups.
        pids = {p.pid for p in processes if p.exe.lower() in be.BOSS_PROCESS_NAMES}
        visible = [w for w in adapter.backend.list_top_windows(pids)
                   if w.is_visible and not w.is_iconic and w.width > 0 and w.height > 0]
        return (len(visible) == 1 and (visible[0].pid, visible[0].hwnd) == stale_window
                and be.BossElectronAdapter.is_eligible_main_window(visible[0])
                and not HUMAN_VERIFICATION_TEXT_RE.search(visible[0].title or "")
                and not LOGIN_EXPIRED_TEXT_RE.search(visible[0].title or ""))
    except Exception:
        # Never turn a failed native, accessibility or identity check into consent.
        return False


def recover_rendering(adapter, target, allowed, stop, relaunch, *, tray_instance=None, stale_window=None):
    from adapters.boss_electron import _process_birth

    pid, birth, hwnd, path = target
    # A process-only target is valid solely within its original tray attempt.
    if stale_window is not None and (not tray_instance or not hwnd or stale_window != (pid, hwnd)):
        return "changed"
    if (not hwnd and tray_instance is None) or (
            tray_instance is not None and tray_instance != (pid, birth, path)):
        return "changed"
    if not allowed() or stop.is_set():
        return "busy"
    if _process_birth(pid) != birth:
        return "changed"
    try:
        daemon = _paired_daemon(adapter, target)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "daemon_unverified"
    if _process_birth(pid) != birth:
        return "changed"
    if not allowed() or stop.is_set():
        return "busy"
    if not hwnd and not daemon:
        # No window to establish ownership. Require an independently verified
        # watchdog whose command line names this exact main PID and image.
        return "daemon_unverified"

    def still_allowed(*, final=True):
        if not allowed() or stop.is_set():
            return False
        if tray_instance is None:
            return True
        # Check again after the watchdog lookup and again with the process
        # handles pinned. A late login window or another instance vetoes exit.
        if stale_window is not None:
            matches = _stale_window_matches(adapter, tray_instance, stale_window, final=final)
        else:
            matches = _tray_hwnd(adapter, tray_instance) == hwnd
        return matches and allowed() and not stop.is_set()

    if tray_instance is not None and not still_allowed(final=False):
        return "changed"
    vetoed = False

    def pinned_check():
        nonlocal vetoed
        vetoed = not still_allowed()
        return not vetoed

    if not _force_one(target, daemon=daemon, allowed=pinned_check):
        return "changed" if stale_window is not None and vetoed else "exit_denied"
    return _wait_for_exit(adapter, stop, path, relaunch, 5)


def _client_identity(processes, pid=None):
    from adapters.boss_electron import BOSS_MAIN_EXE, _process_birth
    from boss_install import same_session

    clients = {p.pid: p for p in processes
               if p.exe.lower() == BOSS_MAIN_EXE}
    if not clients:
        return "absent", None
    if pid is None:
        # Electron children also use boss-zhipin.exe. Never pick a root by window
        # size or enumeration order. The command line independently rejects --type.
        roots = [p.pid for p in clients.values()
                 if getattr(p, "ppid", 0) not in clients and same_session(p.pid)]
        if len(roots) != 1:
            return "unknown", None
        pid = roots[0]
    elif pid not in clients or not same_session(pid):
        return "unknown", None
    path = Path(clients[pid].path)
    if not path.is_absolute() or path.name.lower() != BOSS_MAIN_EXE or not path.is_file():
        return "unknown", None
    born = _process_birth(pid)
    if not born:
        return "unknown", None
    return "present", (pid, born, path)


def tray_identity(adapter):
    """Latch the unique main process before waking, without a command-line probe."""
    try:
        return _client_identity(adapter.backend.list_boss_processes(strict=True))[1]
    except (OSError, ValueError):
        return None


def tray_visibility(adapter, instance):
    """Native visibility only. A visible HWND does not prove login or a usable page."""
    processes = adapter.backend.list_boss_processes(strict=True)
    status, current = _client_identity(processes)
    if current != instance:
        # Electron's second-instance notification creates a short-lived second
        # root. Wait for uniqueness without authorizing any action on either.
        if (status == "unknown" and _client_identity(processes, instance[0])[1] == instance):
            return {"state": "native_pending", "reason": "multiple_roots"}
        return {"state": "changed"}
    windows = adapter.find_main_windows(processes)
    if len(windows) == 1 and windows[0].pid == instance[0] and windows[0].hwnd:
        return {"state": "native_visible", "hwnd": windows[0].hwnd}
    if not windows:
        if _tray_hwnd(adapter, instance) is not None:
            return {"state": "tray_hidden"}
        # The HWND can become visible between the two enumerations.
        return {"state": "native_pending", "reason": "window_transition"}
    return {"state": "changed"}


def _tray_hwnd(adapter, instance):
    """Return the one hidden HWND, 0 for a windowless tray, None on any doubt."""
    from adapters.boss_electron import BOSS_MAIN_EXE

    try:
        processes = adapter.backend.list_boss_processes(strict=True)
        if _client_identity(processes)[1] != instance:
            return None
        windows = adapter.find_recoverable_boss_windows(processes)
        if len(windows) > 1:
            return None
        # Even a small visible login, challenge or error popup is a veto,
        # including ones below the normal main-window size threshold.
        pids = {p.pid for p in processes if p.exe.lower() == BOSS_MAIN_EXE}
        if any(w.is_visible and not w.is_iconic and w.width > 0 and w.height > 0
               for w in adapter.backend.list_top_windows(pids)):
            return None
        if not windows:
            return 0
        win = windows[0]
        if win.pid != instance[0] or not win.hwnd or (win.is_visible and not win.is_iconic):
            return None
        return win.hwnd
    except (OSError, ValueError):
        return None


class RenderProbeTimeout(TimeoutError):
    """Only the read timed out. Keep its identity but never the command line."""
    def __init__(self, instance):
        super().__init__("render_flags_timeout")
        self.instance = instance


def _inspect(adapter, *, pid=None, require_image=False):
    """Read launch flags without relying on the visibility, count or lifetime of HWNDs."""
    from adapters.boss_electron import _process_birth

    state, instance = _client_identity(adapter.backend.list_boss_processes(strict=True), pid)
    if not instance:
        return state, None
    pid, born, path = instance
    try:
        args = _arguments(pid)
    except (subprocess.TimeoutExpired, TimeoutError):
        raise RenderProbeTimeout(instance) from None
    if (not args or (require_image and Path(args[0]) != path)
            or any(arg.partition("=")[0] == "--type" for arg in args)
            or _process_birth(pid) != born):
        return "unknown", None
    return ("ready" if has_render_args(args[1:]) else "missing"), (pid, born, path)


def recheck_render_flags(adapter, instance):
    """Read flags once for the original unique instance, with no restart path."""
    if not instance or tray_identity(adapter) != instance:
        return "changed"
    status, current = _inspect(adapter, require_image=True)
    if current != instance or tray_identity(adapter) != instance:
        return "changed"
    return status


def restore_render_window(adapter, expected_path, allowed):
    """A late Electron window can remain hidden after the host saw a splash screen.

    Restore only one verified BOSS window. Never spawn from the sidecar or wait
    on the message pump of an unresponsive client.
    """
    if not expected_path or not allowed():
        return False
    processes = adapter.backend.list_boss_processes(strict=True)
    windows = adapter.find_recoverable_boss_windows(processes)
    if len(windows) != 1:
        return False
    win = windows[0]
    if (win.is_visible and not win.is_iconic) or "BOSS直聘" not in (win.title or ""):
        return False
    status, instance = _inspect(adapter)
    if status != "ready" or not instance:
        return False
    pid, birth, path = instance
    if win.pid != pid or path != expected_path or not allowed():
        return False
    return _show_existing_window(win.hwnd, pid, birth, allowed, iconic=win.is_iconic)


def wake_tray_window(adapter, instance, allowed):
    """Show one already verified tray window asynchronously, never start a client."""
    if not instance or not allowed():
        return False
    hwnd = _tray_hwnd(adapter, instance)
    if not hwnd:
        return False
    return _show_existing_window(hwnd, instance[0], instance[1], allowed)


def _show_existing_window(hwnd, pid, birth, allowed, *, iconic=None):
    from adapters.boss_electron import _process_birth

    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user.ShowWindowAsync.argtypes = [wt.HWND, ctypes.c_int]
    owner = wt.DWORD()
    user.IsIconic.argtypes = [wt.HWND]
    user.IsWindowVisible.argtypes = [wt.HWND]
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    if owner.value != pid or _process_birth(pid) != birth or not allowed():
        return False
    if iconic is None:
        iconic = user.IsIconic(hwnd)
        if not iconic and user.IsWindowVisible(hwnd):
            return False
    return bool(user.ShowWindowAsync(hwnd, 9 if iconic else 5))  # SW_RESTORE / SW_SHOW


def ensure_rendering(adapter, allowed, inform, stop, relaunch, before_exit=None, *, force=False,
                     tray_stuck=False, tray_instance=None, stale_window=None):
    """Allow many windows for a flag check, but never infer a restart target from them."""
    from adapters.boss_electron import _process_birth

    if stale_window is not None and not tray_stuck:
        return "changed"
    if tray_stuck or tray_instance is not None:
        if not force or not tray_instance:
            return "changed"
        if stop.is_set() or not allowed():
            return "busy"
        state, instance = _inspect(adapter, require_image=True)
        if instance != tray_instance or state not in ("ready", "missing"):
            return "changed"
        if not tray_stuck and state != "missing":
            return state
        if stale_window is not None:
            if not _stale_window_matches(adapter, instance, stale_window):
                return "changed"
            hwnd = stale_window[1]
        else:
            hwnd = _tray_hwnd(adapter, instance)
        if hwnd is None:
            return "changed"
        if not hwnd and not tray_stuck:
            return "missing"
        if stop.is_set() or not allowed():
            return "busy"
        pid, born, path = instance
        target = (pid, born, hwnd, path)
        if before_exit:
            before_exit(target)
        if stale_window is not None:
            inform("BOSS 窗口已显示，但工作台未响应，正在核对进程并重启…")
            return recover_rendering(adapter, target, allowed, stop, relaunch,
                                     tray_instance=instance, stale_window=stale_window)
        inform("BOSS 托盘唤醒超时，正在核对进程并强制重启…" if tray_stuck else
               "检测到 BOSS 启动参数不完整，正在核对进程并强制重启…")
        return recover_rendering(adapter, target, allowed, stop, relaunch, tray_instance=instance)

    state, instance = _inspect(adapter)
    if state != "missing":
        return state
    pid, born, path = instance
    if not allowed() or stop.is_set():
        return "busy"
    current = adapter.backend.list_boss_processes(strict=True)
    windows = adapter.find_recoverable_boss_windows(current)
    if len(windows) != 1 or windows[0].pid != pid:
        return "missing"
    hwnd = windows[0].hwnd
    inform("检测到 BOSS 未启用后台渲染，正在重新启动…")
    current = adapter.backend.list_boss_processes(strict=True)
    windows = adapter.find_recoverable_boss_windows(current)
    if (len(windows) != 1 or (windows[0].pid, windows[0].hwnd) != (pid, hwnd)
            or not allowed() or stop.is_set() or _process_birth(pid) != born):
        return "changed"
    target = (pid, born, hwnd, path)
    if before_exit:
        before_exit(target)
    if force:
        inform("检测到 BOSS 启动参数不完整，正在核对进程并强制重启…")
        return recover_rendering(adapter, target, allowed, stop, relaunch)
    closed = _close_one(pid, born)
    return _wait_for_exit(adapter, stop, path, relaunch, 4 if closed else 2)


if __name__ == "__main__" and sys.argv[1:] == ["--request-exit"]:
    pid, birth = map(int, sys.stdin.buffer.readline(64).split())
    sys.exit(0 if _request_exit(pid, birth) else 1)
