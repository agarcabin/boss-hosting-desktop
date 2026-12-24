"""Windows BOSS Desktop discovery and process lifetime tracking."""
import ctypes
import os
from pathlib import Path
import re

EXE = "boss-zhipin.exe"


def installed_paths():
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            access = winreg.KEY_READ | view
            base = r"Software\Microsoft\Windows\CurrentVersion"
            try:
                with winreg.OpenKey(hive, base + "\\App Paths\\" + EXE, 0, access) as key:
                    yield winreg.QueryValueEx(key, "")[0]
            except OSError:
                pass
            try:
                with winreg.OpenKey(hive, base + r"\Uninstall", 0, access) as root:
                    for i in range(winreg.QueryInfoKey(root)[0]):
                        try:
                            with winreg.OpenKey(root, winreg.EnumKey(root, i), 0, access) as key:
                                name = str(winreg.QueryValueEx(key, "DisplayName")[0])
                                if not re.search(r"boss[\s-]*(直聘|zhipin)", name, re.I):
                                    continue
                                for value in ("InstallLocation", "DisplayIcon", "UninstallString"):
                                    try:
                                        yield winreg.QueryValueEx(key, value)[0]
                                    except OSError:
                                        pass
                        except OSError:
                            continue
            except OSError:
                continue


def shortcuts():
    import comtypes
    import comtypes.client
    comtypes.CoInitialize()
    try:
        shell = comtypes.client.CreateObject("WScript.Shell", dynamic=True)
        for folder in ("Desktop", "AllUsersDesktop", "Programs", "AllUsersPrograms"):
            try:
                root = Path(shell.SpecialFolders.Item(folder))
                for pattern in ("*boss*.lnk", "*/*boss*.lnk", "*/*/*boss*.lnk"):
                    for link in root.glob(pattern):
                        target = shell.CreateShortcut(str(link)).TargetPath
                        if target and Path(target).name.lower() == EXE:
                            yield target
            except (OSError, AttributeError, comtypes.COMError):
                continue
    finally:
        comtypes.CoUninitialize()


def executable_at(raw):
    if not isinstance(raw, str) or not raw:
        return None
    text = os.path.expandvars(raw.strip())
    match = re.match(r'^"?(.+?\.exe)(?="|,|\s|$)', text, re.I)
    path = Path(match.group(1) if match else text.strip('"'))
    if not path.is_absolute() or str(path).startswith("\\\\"):
        return None
    folder = path.parent if match or path.suffix.lower() == ".ico" else path
    for candidate in (folder / EXE, folder / "boss-zhipin" / EXE):
        if candidate.is_file():
            return candidate
    return None


def discover():
    if os.name != "nt":
        return None
    for source in (installed_paths, shortcuts):
        try:
            for raw in source():
                path = executable_at(raw)
                if path:
                    return path
        except Exception:
            continue
    for drive in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        root = Path(drive + ":\\")
        if ctypes.windll.kernel32.GetDriveTypeW(str(root)) != 3:
            continue
        for parent in ("", "APP", "Program Files", "Program Files (x86)", "Applications"):
            for name in ("BOSS直聘", "boss-zhipin"):
                path = executable_at(str(root / parent / name))
                if path:
                    return path
    return None


def same_session(pid):
    def session(process_id):
        value = ctypes.c_ulong()
        if not ctypes.windll.kernel32.ProcessIdToSessionId(process_id, ctypes.byref(value)):
            raise OSError("process session unavailable")
        return value.value
    return session(pid) == session(os.getpid())


# Let a relaunch replace a process without treating a transient empty snapshot as exit.
EXIT_CONFIRM_SECONDS = 0.20


def wait_for_processes(pids, timeout_ms=1500):
    """Sleep until all observed Electron processes end or it is time to rescan.

    Return False on a handle race or access failure so the caller falls back to
    polling. A signalled handle is a wakeup, never proof of an empty session.
    """
    if os.name != "nt" or not 1 <= len(pids) <= 64:
        return False
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    wait = kernel.WaitForMultipleObjects
    wait.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD]
    wait.restype = wintypes.DWORD
    handles = []
    try:
        for pid in pids:
            handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only
            if not handle:
                return False
            handles.append(handle)
        array = (wintypes.HANDLE * len(handles))(*handles)
        return wait(len(handles), array, True, timeout_ms) in (0, 0x102)  # signalled or timeout
    finally:
        for handle in handles:
            kernel.CloseHandle(handle)


class ExitWatch:
    def __init__(self):
        self.seen = False
        self.missing_since = None

    def poll(self, running, enabled, now):
        if not enabled or running is True:
            self.seen = bool(enabled and running)
            self.missing_since = None
        elif running is None:
            self.missing_since = None
        elif self.seen:
            if self.missing_since is None:
                self.missing_since = now
            return now >= self.missing_since + EXIT_CONFIRM_SECONDS
        return False
