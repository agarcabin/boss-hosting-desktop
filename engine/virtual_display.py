"""On-demand virtual secondary display for single-monitor Windows hosts.

Windows has no user-mode API that creates a monitor. This module drives the
signed Parsec IddCx driver: it plugs a virtual display, extends the desktop to
the right of the primary monitor, and keeps the driver alive with a 50ms ping.
Physical secondary monitors always win; the virtual display is never created
when a real second screen is active.
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
import time
import urllib.request
import uuid
from ctypes import wintypes
from pathlib import Path

import ledger
import powershell_host
import vdd_installer
from windows_process import hidden_options

VDD_GUID_TEXT = "00b41627-04c4-429e-a26e-0265cf50c8fa"
IOCTL_ADD, IOCTL_REMOVE, IOCTL_UPDATE, IOCTL_VERSION = 0x0022E004, 0x0022A008, 0x0022A00C, 0x0022E010
INSTALLER_NAME = vdd_installer.INSTALLER_NAME
INSTALLER_URLS = (
    "https://github.com/HaliComing/parsec-vdd-cli/releases/download/v1.0/" + INSTALLER_NAME,
    "https://gh-proxy.com/https://github.com/HaliComing/parsec-vdd-cli/releases/download/v1.0/" + INSTALLER_NAME,
)
FAST_MS = 1000
PERSISTENT_MS = 10000
SESSION_IDLE_SECONDS = 300
PERSISTENT_IDLE_SECONDS = 1800
VIRTUAL_NAMES = ("parsec", "gameviewer", "virtual", "idd", "remote", "spacedesk")


class VirtualDisplayError(RuntimeError):
    pass


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", GUID),
                ("Flags", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                ("hEvent", wintypes.HANDLE)]


class DISPLAY_DEVICE(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32),
                ("DeviceString", wintypes.WCHAR * 128), ("StateFlags", wintypes.DWORD),
                ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128)]


class DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
        ("dmPositionX", wintypes.LONG), ("dmPositionY", wintypes.LONG),
        ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", wintypes.SHORT), ("dmDuplex", wintypes.SHORT),
        ("dmYResolution", wintypes.SHORT), ("dmTTOption", wintypes.SHORT),
        ("dmCollate", wintypes.SHORT), ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD), ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD), ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD),
    ]


ENUM_CURRENT_SETTINGS = 0xFFFFFFFF
DM_PELSWIDTH, DM_PELSHEIGHT, DM_DISPLAYFREQUENCY = 0x00080000, 0x00100000, 0x00400000
CDS_UPDATEREGISTRY = 0x00000001


VDD_GUID = GUID.from_buffer_copy(uuid.UUID(VDD_GUID_TEXT).bytes_le)
_setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)

_setupapi.SetupDiGetClassDevsW.argtypes = (ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD)
_setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
_setupapi.SetupDiEnumDeviceInterfaces.argtypes = (wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(GUID),
                                                 wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA))
_setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
_setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = (wintypes.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
                                                       ctypes.c_void_p, wintypes.DWORD,
                                                       ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p)
_setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
_setupapi.SetupDiDestroyDeviceInfoList.argtypes = (wintypes.HANDLE,)
_setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

_kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.DeviceIoControl.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                      ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                      ctypes.POINTER(OVERLAPPED))
_kernel32.DeviceIoControl.restype = wintypes.BOOL
_kernel32.GetOverlappedResult.argtypes = (wintypes.HANDLE, ctypes.POINTER(OVERLAPPED),
                                          ctypes.POINTER(wintypes.DWORD), wintypes.BOOL)
_kernel32.GetOverlappedResult.restype = wintypes.BOOL
_kernel32.CreateEventW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
_kernel32.CreateEventW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

_user32.EnumDisplayDevicesW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD,
                                        ctypes.POINTER(DISPLAY_DEVICE), wintypes.DWORD)
_user32.EnumDisplayDevicesW.restype = wintypes.BOOL
_user32.EnumDisplaySettingsW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DEVMODEW))
_user32.EnumDisplaySettingsW.restype = wintypes.BOOL
_user32.ChangeDisplaySettingsExW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(DEVMODEW),
                                             wintypes.HWND, wintypes.DWORD, ctypes.c_void_p)
_user32.ChangeDisplaySettingsExW.restype = wintypes.LONG

_session = None
_session_lock = threading.Lock()


def _open_device():
    info = _setupapi.SetupDiGetClassDevsW(ctypes.byref(VDD_GUID), None, None, 0x12)
    if info in (None, -1):
        raise VirtualDisplayError("virtual_display_driver_missing")
    try:
        index = 0
        while True:
            interface = SP_DEVICE_INTERFACE_DATA()
            interface.cbSize = ctypes.sizeof(interface)
            if not _setupapi.SetupDiEnumDeviceInterfaces(info, None, ctypes.byref(VDD_GUID), index,
                                                        ctypes.byref(interface)):
                raise VirtualDisplayError("virtual_display_driver_unavailable")
            index += 1
            size = wintypes.DWORD()
            _setupapi.SetupDiGetDeviceInterfaceDetailW(info, ctypes.byref(interface), None, 0,
                                                       ctypes.byref(size), None)
            buffer = ctypes.create_string_buffer(size.value)
            ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD))[0] = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            if not _setupapi.SetupDiGetDeviceInterfaceDetailW(info, ctypes.byref(interface), buffer, size.value,
                                                              ctypes.byref(size), None):
                continue
            path = ctypes.wstring_at(ctypes.addressof(buffer) + 4)
            handle = _kernel32.CreateFileW(path, 0xC0000000, 3, None, 3, 0xE0000080, None)
            if handle not in (None, -1, wintypes.HANDLE(-1).value):
                return handle, path
    finally:
        _setupapi.SetupDiDestroyDeviceInfoList(info)
    raise VirtualDisplayError("virtual_display_driver_inaccessible")


def _ioctl(handle, code, data=b""):
    in_buffer = ctypes.create_string_buffer(32)
    if data:
        ctypes.memmove(in_buffer, data, min(len(data), 32))
    out = wintypes.DWORD()
    overlapped = OVERLAPPED()
    event = _kernel32.CreateEventW(None, False, False, None)
    overlapped.hEvent = event
    try:
        ok = _kernel32.DeviceIoControl(handle, code, in_buffer, 32, ctypes.byref(out), 4, None,
                                       ctypes.byref(overlapped))
        if not ok:
            error = ctypes.get_last_error()
            if error != 997:
                raise VirtualDisplayError(f"virtual_display_ioctl_failed:{error}")
        transferred = wintypes.DWORD()
        _kernel32.GetOverlappedResult(handle, ctypes.byref(overlapped), ctypes.byref(transferred), True)
        return out.value
    finally:
        _kernel32.CloseHandle(event)


def driver_status():
    try:
        handle, _ = _open_device()
    except (OSError, VirtualDisplayError):
        return dict(installed=False)
    try:
        return dict(installed=True, version=_ioctl(handle, IOCTL_VERSION))
    finally:
        _kernel32.CloseHandle(handle)


def adapter_names():
    result = {}
    index = 0
    while True:
        device = DISPLAY_DEVICE()
        device.cb = ctypes.sizeof(device)
        if not _user32.EnumDisplayDevicesW(None, index, ctypes.byref(device), 0):
            break
        index += 1
        if device.StateFlags & 0x1:
            result[device.DeviceName] = device.DeviceString
    return result


def is_virtual_device(device):
    name = str(adapter_names().get(device, "")).lower()
    return any(word in name for word in VIRTUAL_NAMES)


def physical_monitors(monitors):
    names = adapter_names()
    return [item for item in monitors
            if not any(word in str(names.get(item["device"], "")).lower() for word in VIRTUAL_NAMES)]


def _wait_monitor(native, predicate, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        monitors = native.monitors()
        match = [item for item in monitors if predicate(item)]
        if match:
            return match[0], monitors
        time.sleep(0.02)
    return None, native.monitors()


def _wait_no_virtual(native, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(is_virtual_device(item["device"]) for item in native.monitors()):
            return True
        time.sleep(0.05)
    return False


def _primary(monitors):
    primary = [item for item in monitors if item["primary"]]
    if len(primary) != 1:
        raise VirtualDisplayError("virtual_display_primary_not_unique")
    return primary[0]


def _right_of_primary(primary, monitor):
    left, top, _right, _bottom = monitor["bounds"]
    pleft, ptop, pright, _pbottom = primary["bounds"]
    return abs(top - ptop) <= 2 and left >= pright - 4 and left > pleft


def _devmode(device, index):
    value = DEVMODEW()
    value.dmSize = ctypes.sizeof(value)
    if not _user32.EnumDisplaySettingsW(device, index, ctypes.byref(value)):
        return None
    return value


def _best_mode(device, width, height):
    exact = []
    same_ratio = []
    index = 0
    while True:
        mode = _devmode(device, index)
        if mode is None:
            break
        index += 1
        if mode.dmPelsWidth == width and mode.dmPelsHeight == height:
            exact.append((mode.dmDisplayFrequency, mode.dmPelsWidth, mode.dmPelsHeight))
        elif abs((mode.dmPelsWidth / max(1, mode.dmPelsHeight)) - (width / max(1, height))) < 0.02:
            same_ratio.append((mode.dmPelsWidth * mode.dmPelsHeight,
                               mode.dmDisplayFrequency, mode.dmPelsWidth, mode.dmPelsHeight))
    if exact:
        frequency, w, h = max(exact)
        return w, h, frequency
    if same_ratio:
        _area, frequency, w, h = max(same_ratio)
        return w, h, frequency
    return None


def _match_primary_mode(device, primary):
    width = primary["bounds"][2] - primary["bounds"][0]
    height = primary["bounds"][3] - primary["bounds"][1]
    current = _devmode(device, ENUM_CURRENT_SETTINGS)
    if current is None:
        return dict(changed=False, reason="mode_unreadable")
    if current.dmPelsWidth == width and current.dmPelsHeight == height:
        return dict(changed=False, width=width, height=height, frequency=current.dmDisplayFrequency)
    best = _best_mode(device, width, height)
    if best is None:
        return dict(changed=False, reason="mode_unsupported", width=current.dmPelsWidth,
                    height=current.dmPelsHeight)
    target_width, target_height, frequency = best
    mode = _devmode(device, ENUM_CURRENT_SETTINGS)
    mode.dmPelsWidth = target_width
    mode.dmPelsHeight = target_height
    mode.dmDisplayFrequency = frequency
    mode.dmFields |= DM_PELSWIDTH | DM_PELSHEIGHT | DM_DISPLAYFREQUENCY
    result = _user32.ChangeDisplaySettingsExW(device, ctypes.byref(mode), None, CDS_UPDATEREGISTRY, None)
    return dict(changed=result == 0, result=result, width=target_width, height=target_height,
                frequency=frequency)


class _Session:
    def __init__(self, native, hwnd):
        self.native = native
        self.hwnd = hwnd
        self.handle, self.path = _open_device()
        self.index = None
        self.device = ""
        self.mode = "fast"
        self.startup_ms = None
        self.last_used = time.monotonic()
        self.stop = threading.Event()
        self.pinger = threading.Thread(target=self._ping, daemon=True)
        self.pinger.start()
        self.watchdog = threading.Thread(target=self._watch, daemon=True)
        self.watchdog.start()

    def _ping(self):
        while not self.stop.is_set():
            try:
                _ioctl(self.handle, IOCTL_UPDATE)
            except (OSError, VirtualDisplayError):
                pass
            self.stop.wait(0.05)

    def _watch(self):
        while not self.stop.is_set():
            self.stop.wait(5)
            if self.stop.is_set() or self.index is None or self.mode == "fast":
                continue
            idle = SESSION_IDLE_SECONDS if self.mode == "session" else PERSISTENT_IDLE_SECONDS
            if time.monotonic() - self.last_used < idle:
                continue
            try:
                primary = _primary(self.native.monitors())
                if self.native.monitor_for_window(self.hwnd) == primary["handle"]:
                    self.release()
            except (OSError, ValueError):
                continue
            return

    def touch(self):
        self.last_used = time.monotonic()

    def start(self):
        if self.index is not None:
            self.touch()
            return dict(state="reused", device=self.device, startup_ms=self.startup_ms, mode=self.mode)
        primary = _primary(self.native.monitors())
        first_start = time.perf_counter()
        self.index = _ioctl(self.handle, IOCTL_ADD)
        subprocess.run(["DisplaySwitch.exe", "/extend"], capture_output=True, timeout=15,
                       **hidden_options())
        monitor, monitors = _wait_monitor(self.native,
                                          lambda item: not item["primary"] and is_virtual_device(item["device"]),
                                          20)
        elapsed = (time.perf_counter() - first_start) * 1000
        if monitor is None:
            self.release()
            raise VirtualDisplayError("virtual_display_monitor_not_detected")
        mode = _match_primary_mode(monitor["device"], primary)
        if mode.get("changed"):
            time.sleep(0.4)
            monitors = self.native.monitors()
            monitor = next((item for item in monitors if item["device"] == monitor["device"]), monitor)
        after_primary = _primary(monitors)
        if (after_primary["device"] != primary["device"] or
                after_primary["bounds"] != primary["bounds"]):
            self.release()
            raise VirtualDisplayError(
                "virtual_display_primary_changed:" +
                json.dumps(dict(before=primary, after=after_primary), ensure_ascii=False))
        if not _right_of_primary(primary, monitor):
            self.release()
            raise VirtualDisplayError("virtual_display_not_right_of_primary")
        self.device = monitor["device"]
        self.startup_ms = elapsed
        return dict(state="started", device=self.device, startup_ms=elapsed, mode=self.mode,
                    monitor=monitor, primary=primary, display_mode=mode)

    def release(self):
        if self.stop.is_set():
            return
        self.stop.set()
        try:
            if self.index is not None:
                _ioctl(self.handle, IOCTL_REMOVE, int(self.index).to_bytes(2, "big"))
        except (OSError, VirtualDisplayError):
            pass
        try:
            _kernel32.CloseHandle(self.handle)
        except OSError:
            pass
        self.index = None
        self.device = ""
        _wait_no_virtual(self.native, 6)


def _mode_for(startup_ms):
    if startup_ms < FAST_MS:
        return "fast"
    if startup_ms >= PERSISTENT_MS:
        return "persistent"
    return "session"


def _stored_startup(db):
    row = db.execute("SELECT value FROM settings WHERE key='virtual_display/startup_ms'").fetchone()
    try:
        return float(row[0]) if row and row[0] is not None else None
    except (TypeError, ValueError):
        return None


def _remember_startup(db, value):
    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",
               ("virtual_display/startup_ms", str(round(value))))
    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",
               ("virtual_display/mode", _mode_for(value)))
    db.commit()


def _ensure_driver():
    status = driver_status()
    if status["installed"]:
        return status
    import state_paths
    target_dir = state_paths.state_dir() / "vdd"
    target = target_dir / INSTALLER_NAME
    bundled = Path(__file__).resolve().parents[1] / vdd_installer.INSTALLER_PATH
    downloaded = False
    if bundled.is_file():
        target = bundled
    else:
        target_dir.mkdir(parents=True, exist_ok=True)
        last_error = None
        for url in INSTALLER_URLS:
            try:
                urllib.request.urlretrieve(url, target)
                downloaded = True
                last_error = None
                break
            except (OSError, ValueError) as exc:
                last_error = exc
        if last_error is not None:
            raise VirtualDisplayError("virtual_display_driver_download_failed") from last_error
    try:
        vdd_installer.verify_checksum(target.read_bytes())
    except ValueError as exc:
        if downloaded:
            target.unlink(missing_ok=True)
        raise VirtualDisplayError(str(exc)) from exc
    try:
        vdd_installer.verify_signature(target)
    except ValueError as exc:
        raise VirtualDisplayError(str(exc)) from exc
    install = (
        "Start-Process -FilePath '" + str(target).replace("'", "''") + "' "
        "-ArgumentList '/S' -Verb RunAs -Wait"
    )
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-Command", install], timeout=240,
                       capture_output=True, **hidden_options())
    except (OSError, subprocess.SubprocessError) as exc:
        raise VirtualDisplayError("virtual_display_driver_install_cancelled") from exc
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        status = driver_status()
        if status["installed"]:
            return status
        time.sleep(0.5)
    raise VirtualDisplayError("virtual_display_driver_not_ready")

def ensure(db, run_id, hwnd, native=None):
    """Start or reuse the virtual display after a secondary-screen click."""
    global _session
    native = native or __import__("display_switch").NativeDisplays()
    monitors = native.monitors()
    if len(physical_monitors(monitors)) >= 2:
        return dict(state="physical")
    if any(is_virtual_device(item["device"]) for item in monitors):
        _wait_no_virtual(native, 2.5)
    with _session_lock:
        if _session is not None and _session.index is None:
            _session = None
        if _session is None:
            _ensure_driver()
            _session = _Session(native, hwnd)
        stored = _stored_startup(db)
        if stored is None:
            _session.start()
            _session.release()
            _session = _Session(native, hwnd)
            second = _session.start()
            stored = float(second["startup_ms"])
            _remember_startup(db, stored)
        else:
            _session.startup_ms = stored
        _session.mode = _mode_for(stored)
        _session.touch()
        result = _session.start()
        result["mode"] = _session.mode
        result["startup_ms"] = stored
        if "monitor" not in result:
            current = native.monitors()
            result["monitor"] = next(item for item in current if item["device"] == _session.device)
            result["primary"] = _primary(current)
        return result


def after_return(db, run_id, hwnd, native=None):
    """Called after the window moved back to the primary monitor."""
    global _session
    with _session_lock:
        if _session is None:
            return dict(state="stopped")
        _session.touch()
        if _session.mode == "fast":
            _session.release()
            _session = None
            return dict(state="stopped")
        return dict(state="kept", mode=_session.mode)


def describe_error(code: str) -> str:
    """Translate Parsec VDD / virtual display error codes to clear Chinese operator guidance."""
    raw = str(code or "").strip()
    base = raw.split(":", 1)[0]
    mapping = {
        "virtual_display_driver_missing": "尚未安装 Parsec VDD 虚拟副屏驱动，请点击安装并允许 UAC 管理员授权",
        "virtual_display_driver_unavailable": "虚拟副屏驱动已安装但设备暂未就绪，请稍候重试或重启电脑后复检",
        "virtual_display_driver_inaccessible": "无法打开虚拟副屏驱动句柄，请检查驱动状态或重新安装",
        "virtual_display_driver_download_failed": "虚拟副屏驱动安装包下载失败，请检查网络连接或手动放入离线安装包",
        "virtual_display_driver_checksum_mismatch": "虚拟副屏安装包 SHA-256 校验失败，已拒绝安装以保障安全",
        "virtual_display_driver_signature_invalid": "虚拟副屏安装包数字签名无效（非 Parsec Cloud 签名），已拒绝安装",
        "virtual_display_driver_signature_check_failed": "无法完成虚拟副屏安装包数字签名校验，请检查 PowerShell 环境",
        "virtual_display_driver_install_cancelled": "已取消 UAC 管理员授权，未完成虚拟副屏驱动安装，请重新点击并允许安装",
        "virtual_display_driver_not_ready": "驱动安装已执行但设备仍未就绪，请等待数秒后再次点击复检",
        "virtual_display_monitor_not_detected": "已请求添加虚拟副屏但 Windows 未点亮扩展屏，请检查显示设置是否为「扩展」模式",
        "virtual_display_primary_changed": "创建虚拟副屏后主屏发生变更，已自动回滚保护桌面布局",
        "virtual_display_not_right_of_primary": "虚拟副屏未扩展在主屏右侧，已自动回滚，请在系统显示设置中设为扩展屏",
        "virtual_display_ioctl_failed": "虚拟副屏驱动 IOCTL 通信失败，请尝试重新安装驱动",
        "virtual_display_primary_not_unique": "无法确定唯一主显示器，请检查 Windows 显示设置",
        "virtual_display_windows_only": "虚拟副屏仅支持 Windows 系统",
    }
    return mapping.get(base, f"虚拟副屏安装或启用失败（{raw or 'unknown_error'}）")


def is_virtual_active() -> bool:
    """Return True if an active virtual display session managed by this process is running."""
    with _session_lock:
        return bool(_session is not None and _session.index is not None and not _session.stop.is_set())


def install_and_activate_virtual_display(
    *,
    db=None,
    hwnd: int = 0,
    native=None,
    keep_persistent: bool = True,
) -> dict:
    """Install Parsec VDD driver if missing and activate a verified right-side virtual secondary display.

    Designed for Boss Hosting Desktop self-check & one-click setup:
    - Physical secondary monitor always wins (no virtual screen created when >= 2 physical monitors exist).
    - Reuses the exact verified Parsec VDD 0.41 installer (SHA-256 + Authenticode Parsec Cloud + UAC /S).
    - Keeps the virtual screen alive with 50ms IOCTL heartbeat in persistent mode until shutdown.
    """
    global _session
    if os.name != "nt" and native is None:
        raise VirtualDisplayError("virtual_display_windows_only")

    native = native or __import__("display_switch").NativeDisplays()
    monitors = native.monitors()
    if len(physical_monitors(monitors)) >= 2:
        return {
            "ok": True,
            "state": "physical",
            "virtual_display_active": False,
            "driver_installed": bool(driver_status().get("installed")),
            "monitor_count": len(monitors),
            "message": "已检测到真实物理副屏，无需安装虚拟副屏",
        }

    with _session_lock:
        if _session is not None and (_session.index is None or _session.stop.is_set()):
            _session = None

        driver_before = driver_status()
        installed_now = False
        if not driver_before.get("installed"):
            driver_after = _ensure_driver()
            installed_now = bool(driver_after.get("installed"))
        else:
            driver_after = driver_before

        if _session is None:
            _session = _Session(native, hwnd)

        if keep_persistent:
            _session.mode = "persistent"
        elif db is not None:
            stored = _stored_startup(db)
            if stored is not None:
                _session.startup_ms = stored
                _session.mode = _mode_for(stored)
        _session.touch()
        started = _session.start()
        if db is not None and started.get("startup_ms") is not None:
            try:
                _remember_startup(db, float(started["startup_ms"]))
            except Exception:
                pass
        if keep_persistent:
            _session.mode = "persistent"
        current_monitors = native.monitors()
        monitor_info = started.get("monitor") or next(
            (item for item in current_monitors if item["device"] == _session.device),
            None,
        )
        return {
            "ok": True,
            "state": started.get("state", "started"),
            "device": _session.device,
            "mode": _session.mode,
            "startup_ms": started.get("startup_ms"),
            "driver_installed": bool(driver_after.get("installed", True)),
            "driver_installed_now": installed_now,
            "driver_version": driver_after.get("version"),
            "virtual_display_active": True,
            "monitor": monitor_info,
            "monitor_count": len(current_monitors),
            "message": (
                "已安装 Parsec VDD 驱动并启用虚拟副屏"
                if installed_now
                else "已启用虚拟副屏"
            ),
        }


def close_virtual_display_only(*, native=None) -> dict:
    """Safely close/disable ONLY an active virtual secondary display on app exit.

    Guarantees:
    - Never touches physical secondary monitors.
    - Safe no-op when no virtual display is active on this machine.
    - Releases the in-process Parsec VDD session cleanly; if no session is tracked
      but a stray Parsec VDD virtual output exists, removes only that Parsec VDD output.
    """
    global _session
    with _session_lock:
        if _session is not None:
            device = _session.device
            try:
                _session.release()
            finally:
                _session = None
            return {
                "ok": True,
                "action": "released_session",
                "device": device,
                "virtual_display_closed": True,
                "physical_monitors_untouched": True,
            }

    if os.name != "nt" and native is None:
        return {
            "ok": True,
            "action": "noop",
            "virtual_display_closed": False,
            "physical_monitors_untouched": True,
        }

    try:
        disp_native = native or __import__("display_switch").NativeDisplays()
        monitors = list(disp_native.monitors())
    except Exception:
        return {
            "ok": True,
            "action": "noop",
            "virtual_display_closed": False,
            "physical_monitors_untouched": True,
        }

    names = adapter_names()
    parsec_virtuals = [
        item
        for item in monitors
        if not bool(item.get("primary"))
        and "parsec" in str(names.get(item.get("device", ""), "")).lower()
    ]
    if not parsec_virtuals:
        return {
            "ok": True,
            "action": "noop",
            "virtual_display_closed": False,
            "physical_monitors_untouched": True,
        }

    # Only Parsec VDD virtual outputs are ever targeted via Parsec IOCTL_REMOVE.
    try:
        handle, _ = _open_device()
    except (OSError, VirtualDisplayError):
        return {
            "ok": True,
            "action": "noop_driver_unavailable",
            "virtual_display_closed": False,
            "physical_monitors_untouched": True,
        }
    try:
        for idx in range(min(len(parsec_virtuals), 2)):
            try:
                _ioctl(handle, IOCTL_REMOVE, int(idx).to_bytes(2, "big"))
            except (OSError, VirtualDisplayError):
                pass
    finally:
        try:
            _kernel32.CloseHandle(handle)
        except OSError:
            pass
    cleared = _wait_no_virtual(disp_native, 3.0)
    return {
        "ok": True,
        "action": "removed_stray_parsec_vdd",
        "virtual_display_closed": bool(cleared),
        "physical_monitors_untouched": True,
    }


def release_all():
    global _session
    with _session_lock:
        if _session is not None:
            _session.release()
            _session = None
