"""Thread-owned Windows execution state, automatically released when the owner exits."""
import ctypes
import os


class KeepAwake:
    def __init__(self,apply=None):
        self.apply=apply or (ctypes.windll.kernel32.SetThreadExecutionState if os.name=='nt' else lambda flags:1)
        self.active=False

    def set_running(self,running):
        running=bool(running)
        if running==self.active: return
        flags=0x80000000 | (0x00000003 if running else 0)
        if not self.apply(flags): raise OSError('SetThreadExecutionState failed')
        self.active=running

    def close(self): self.set_running(False)


class _LastInput(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("tick", ctypes.c_uint32)]


class _MouseInput(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_int32), ("dy", ctypes.c_int32),
                ("data", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("time", ctypes.c_uint32), ("extra", ctypes.c_size_t)]


class _Input(ctypes.Structure):
    # MOUSEINPUT is the largest member of the Win32 INPUT union.
    _fields_ = [("kind", ctypes.c_uint32), ("mouse", _MouseInput)]


def _policy_allows_idle_reset(user):
    import winreg
    blocked = ctypes.c_int()
    if not user.SystemParametersInfoW(0x1026, 0, ctypes.byref(blocked), 0) or blocked.value:
        return False  # SPI_GETBLOCKSENDINPUTRESETS
    for hive, key, name in (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System", "InactivityTimeoutSecs"),
        (winreg.HKEY_CURRENT_USER, r"Software\Policies\Microsoft\Windows\Control Panel\Desktop", "ScreenSaverIsSecure"),
        (winreg.HKEY_CURRENT_USER, r"Software\Policies\Microsoft\Windows\Control Panel\Desktop", "ScreenSaveTimeOut"),
    ):
        try:
            with winreg.OpenKey(hive, key) as h:
                if winreg.QueryValueEx(h, name)[0] not in (0, "0"):
                    return False
        except FileNotFoundError:
            continue
    return True


def _interactive_desktop(user):
    # Skip secure desktops, including lock and UAC. Never open them for input.
    user.OpenInputDesktop.restype = ctypes.c_void_p
    desktop = user.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
    if not desktop:
        return False
    handle = ctypes.c_void_p(desktop)
    try:
        name = ctypes.create_unicode_buffer(128)
        needed = ctypes.c_uint32()
        return bool(user.GetUserObjectInformationW(handle, 2, name, ctypes.sizeof(name),
                                                    ctypes.byref(needed))) and name.value.lower() == "default"
    finally:
        user.CloseDesktop(handle)


class IdleLockGuard:
    """Opt-in idle reset on an ordinary unlocked desktop, with no persistent OS changes."""
    def __init__(self, user=None, kernel=None, allowed=None, interactive=None):
        self.user = user
        self.kernel = kernel
        self.allowed = allowed or _policy_allows_idle_reset
        self.interactive = interactive or _interactive_desktop
        self.last_attempt = None

    def tick(self, running):
        if not running:
            self.last_attempt = None
            return
        if self.user is None:
            if os.name != "nt":
                return
            self.user = ctypes.WinDLL("user32", use_last_error=True)
            self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        now = self.kernel.GetTickCount() & 0xffffffff
        if self.last_attempt is not None and ((now - self.last_attempt) & 0xffffffff) < 20000:
            return
        info = _LastInput(ctypes.sizeof(_LastInput), 0)
        if not self.user.GetLastInputInfo(ctypes.byref(info)):
            raise OSError("GetLastInputInfo failed")
        idle = (now - info.tick) & 0xffffffff
        if idle < 20000 or idle > 0x7fffffff:  # An input may have arrived after GetTickCount.
            return
        self.last_attempt = now
        if not self.interactive(self.user):
            return
        if not self.allowed(self.user):
            raise OSError("Idle reset restricted by policy")
        # Relative MOVE only. No cursor displacement, buttons, keys or window activation.
        event = _Input(0, _MouseInput(flags=0x0001))
        if self.user.SendInput(1, ctypes.byref(event), ctypes.sizeof(event)) != 1:
            raise OSError("Idle reset unavailable")
