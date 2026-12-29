"""On-demand virtual secondary display for single-monitor Windows hosts.

Windows has no user-mode API that creates a monitor. This module drives the
signed Parsec IddCx driver: it plugs a virtual display, extends the desktop to
the right of the primary monitor, and keeps the driver alive with a 50ms ping.
Physical secondary monitors always win; the virtual display is never created
when a real second screen is active.
"""
from __future__ import annotations

import ctypes
import contextlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
import uuid
import xml.etree.ElementTree as ET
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
VIRTUAL_DRIVER_SIGNATURES = (
    "parsec virtual display",
    "parsec",
    "iddsampledriver",
    "virtual display driver",
    "mttvdd",
    "sudomaker",
    "indirect display",
    "spacedesk",
    "gameviewer",
    "amyuni",
    "usbmmidd",
    "virtual display",
)
VIRTUAL_DEVICE_ID_SIGNATURES = (
    "root\\parsec",
    "root\\mttvdd",
    "root\\iddsampledriver",
    "root\\sudomaker",
    "monitor\\pscd",
    "monitor\\mtt",
)
DISPLAY_DEVICE_ATTACHED_TO_DESKTOP = 0x00000001
DISPLAY_DEVICE_PRIMARY_DEVICE = 0x00000004
QDC_ONLY_ACTIVE_PATHS = 0x00000002
DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
DISPLAYCONFIG_DEVICE_INFO_GET_DPI_SCALE = -3
DISPLAYCONFIG_DEVICE_INFO_SET_DPI_SCALE = -4
WINDOWS_DPI_SCALE_VALS = (100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 450, 500)
MIN_VIRTUAL_WORK_WIDTH = 1024
MIN_VIRTUAL_WORK_HEIGHT = 720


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


class LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class DISPLAYCONFIG_RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", ctypes.c_uint32), ("Denominator", ctypes.c_uint32)]


class DISPLAYCONFIG_PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", LUID),
        ("id", ctypes.c_uint32),
        ("modeInfoIdx", ctypes.c_uint32),
        ("statusFlags", ctypes.c_uint32),
    ]


class DISPLAYCONFIG_PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", LUID),
        ("id", ctypes.c_uint32),
        ("modeInfoIdx", ctypes.c_uint32),
        ("outputTechnology", ctypes.c_uint32),
        ("rotation", ctypes.c_uint32),
        ("scaling", ctypes.c_uint32),
        ("refreshRate", DISPLAYCONFIG_RATIONAL),
        ("scanLineOrdering", ctypes.c_uint32),
        ("targetAvailable", wintypes.BOOL),
        ("statusFlags", ctypes.c_uint32),
    ]


class DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
    _fields_ = [
        ("sourceInfo", DISPLAYCONFIG_PATH_SOURCE_INFO),
        ("targetInfo", DISPLAYCONFIG_PATH_TARGET_INFO),
        ("flags", ctypes.c_uint32),
    ]


class DISPLAYCONFIG_MODE_INFO(ctypes.Structure):
    _fields_ = [
        ("infoType", ctypes.c_uint32),
        ("id", ctypes.c_uint32),
        ("adapterId", LUID),
        ("pad", ctypes.c_ubyte * 48),
    ]


class DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int32),
        ("size", ctypes.c_uint32),
        ("adapterId", LUID),
        ("id", ctypes.c_uint32),
    ]


class DISPLAYCONFIG_SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [
        ("header", DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("viewGdiDeviceName", wintypes.WCHAR * 32),
    ]


class DISPLAYCONFIG_SOURCE_DPI_SCALE_GET(ctypes.Structure):
    _fields_ = [
        ("header", DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("minScaleRel", ctypes.c_int32),
        ("curScaleRel", ctypes.c_int32),
        ("maxScaleRel", ctypes.c_int32),
    ]


class DISPLAYCONFIG_SOURCE_DPI_SCALE_SET(ctypes.Structure):
    _fields_ = [
        ("header", DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("scaleRel", ctypes.c_int32),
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
_session_lock = threading.RLock()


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
        if not _kernel32.GetOverlappedResult(handle, ctypes.byref(overlapped), ctypes.byref(transferred), True):
            raise VirtualDisplayError(f"virtual_display_ioctl_failed:{ctypes.get_last_error()}")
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


def display_device_metadata() -> dict[str, dict]:
    """Enumerate attached display adapters and child monitor metadata via EnumDisplayDevicesW."""
    result: dict[str, dict] = {}
    if os.name != "nt":
        return result
    index = 0
    while True:
        adapter = DISPLAY_DEVICE()
        adapter.cb = ctypes.sizeof(adapter)
        if not _user32.EnumDisplayDevicesW(None, index, ctypes.byref(adapter), 0):
            break
        index += 1
        if not (adapter.StateFlags & DISPLAY_DEVICE_ATTACHED_TO_DESKTOP):
            continue
        mon_string = ""
        mon_id = ""
        monitor_dev = DISPLAY_DEVICE()
        monitor_dev.cb = ctypes.sizeof(monitor_dev)
        if _user32.EnumDisplayDevicesW(adapter.DeviceName, 0, ctypes.byref(monitor_dev), 0):
            mon_string = str(monitor_dev.DeviceString or "")
            mon_id = str(monitor_dev.DeviceID or "")
        result[str(adapter.DeviceName)] = {
            "device": str(adapter.DeviceName),
            "adapter_string": str(adapter.DeviceString or ""),
            "adapter_id": str(adapter.DeviceID or ""),
            "adapter_key": str(adapter.DeviceKey or ""),
            "state_flags": int(adapter.StateFlags),
            "is_primary_flag": bool(adapter.StateFlags & DISPLAY_DEVICE_PRIMARY_DEVICE),
            "monitor_string": mon_string,
            "monitor_id": mon_id,
        }
    return result


def adapter_names():
    result = {}
    index = 0
    while True:
        device = DISPLAY_DEVICE()
        device.cb = ctypes.sizeof(device)
        if not _user32.EnumDisplayDevicesW(None, index, ctypes.byref(device), 0):
            break
        index += 1
        if device.StateFlags & DISPLAY_DEVICE_ATTACHED_TO_DESKTOP:
            result[device.DeviceName] = device.DeviceString
    return result


def _managed_virtual_devices() -> set[str]:
    with _session_lock:
        if _session is not None and _session.index is not None and not _session.stop.is_set() and _session.device:
            return {str(_session.device)}
    return set()


def classify_display_device(
    device: str,
    *,
    metadata: dict[str, dict] | None = None,
    managed_devices: set[str] | None = None,
    is_primary: bool | None = None,
) -> dict:
    """Strictly classify whether `device` is a confirmed virtual secondary display.

    Iron law:
    - Primary display (`is_primary=True` or `DISPLAY_DEVICE_PRIMARY_DEVICE`) is NEVER virtual/modifiable.
    - Only a desktop-managed virtual output or an adapter/monitor explicitly matching known virtual
      display driver signatures is classified as virtual.
    - All physical or unknown devices return `is_virtual=False` (100% read-only, zero touch).
    """
    dev_name = str(device or "")
    meta_map = metadata if metadata is not None else display_device_metadata()
    info = dict(meta_map.get(dev_name) or {})
    state_flags = int(info.get("state_flags") or 0)
    primary_flag = bool(info.get("is_primary_flag")) or bool(state_flags & DISPLAY_DEVICE_PRIMARY_DEVICE)
    if is_primary is True or primary_flag:
        return {
            "device": dev_name,
            "is_virtual": False,
            "is_primary": True,
            "managed": False,
            "matched_signature": "",
            "reason": "primary_display_protected",
        }

    managed = set(managed_devices) if managed_devices is not None else _managed_virtual_devices()
    if dev_name and dev_name in managed:
        return {
            "device": dev_name,
            "is_virtual": True,
            "is_primary": False,
            "managed": True,
            "matched_signature": "managed_parsec_vdd",
            "reason": "confirmed_managed_virtual",
        }

    text_haystack = " ".join(
        str(info.get(k) or "") for k in ("adapter_string", "monitor_string")
    ).lower()
    id_haystack = " ".join(
        str(info.get(k) or "") for k in ("adapter_id", "monitor_id", "adapter_key")
    ).lower()

    for sig in VIRTUAL_DRIVER_SIGNATURES:
        if sig in text_haystack:
            return {
                "device": dev_name,
                "is_virtual": True,
                "is_primary": False,
                "managed": False,
                "matched_signature": sig,
                "reason": "confirmed_virtual_driver",
            }
    for sig in VIRTUAL_DEVICE_ID_SIGNATURES:
        if sig in id_haystack:
            return {
                "device": dev_name,
                "is_virtual": True,
                "is_primary": False,
                "managed": False,
                "matched_signature": sig,
                "reason": "confirmed_virtual_device_id",
            }
    return {
        "device": dev_name,
        "is_virtual": False,
        "is_primary": False,
        "managed": False,
        "matched_signature": "",
        "reason": "physical_or_unknown",
    }


def is_confirmed_virtual_display(
    device: str,
    *,
    metadata: dict[str, dict] | None = None,
    managed_devices: set[str] | None = None,
    is_primary: bool | None = None,
) -> bool:
    return bool(
        classify_display_device(
            device,
            metadata=metadata,
            managed_devices=managed_devices,
            is_primary=is_primary,
        )["is_virtual"]
    )


def is_virtual_device(device):
    if is_confirmed_virtual_display(device):
        return True
    name = str(adapter_names().get(device, "")).lower()
    return any(word in name for word in VIRTUAL_NAMES)


def physical_monitors(monitors):
    meta = display_device_metadata()
    names = adapter_names()
    managed = _managed_virtual_devices()
    result = []
    for item in monitors:
        dev = item.get("device")
        is_pri = bool(item.get("primary") or item.get("is_primary"))
        if is_pri:
            result.append(item)
            continue
        if is_confirmed_virtual_display(dev, metadata=meta, managed_devices=managed, is_primary=False):
            continue
        if any(word in str(names.get(dev, "")).lower() for word in VIRTUAL_NAMES):
            continue
        result.append(item)
    return result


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


def _usable_secondary_monitor(primary, monitor):
    """Accept any non-overlapping secondary monitor with usable dimensions.

    On 16:10 high-DPI laptops (e.g. 2560x1600), Windows sometimes extends a new
    virtual display with a vertical offset or on the left edge. Rejecting those
    would trigger a slow 6s rollback and fail display switching unnecessarily.
    """
    left, top, right, bottom = monitor["bounds"]
    pleft, ptop, pright, pbottom = primary["bounds"]
    width = int(right) - int(left)
    height = int(bottom) - int(top)
    if width < 800 or height < 600:
        return False
    non_overlapping = (
        left >= pright - 4
        or right <= pleft + 4
        or top >= pbottom - 4
        or bottom <= ptop + 4
    )
    return bool(non_overlapping)


def _devmode(device, index):
    value = DEVMODEW()
    value.dmSize = ctypes.sizeof(value)
    if not _user32.EnumDisplaySettingsW(device, index, ctypes.byref(value)):
        return None
    return value


def _supported_modes(device) -> list[tuple[int, int, int]]:
    modes: list[tuple[int, int, int]] = []
    index = 0
    while True:
        mode = _devmode(device, index)
        if mode is None:
            break
        index += 1
        if mode.dmPelsWidth > 0 and mode.dmPelsHeight > 0:
            modes.append((int(mode.dmPelsWidth), int(mode.dmPelsHeight), int(mode.dmDisplayFrequency or 60)))
    return modes


def select_best_display_mode(
    supported_modes: list[tuple[int, int, int]],
    target_width: int,
    target_height: int,
    *,
    min_width: int = MIN_VIRTUAL_WORK_WIDTH,
    min_height: int = MIN_VIRTUAL_WORK_HEIGHT,
) -> dict | None:
    """Select exact matching resolution if supported, else closest working-size fallback mode."""
    tw = int(target_width)
    th = int(target_height)
    if tw <= 0 or th <= 0 or not supported_modes:
        return None
    exact = [(freq, w, h) for (w, h, freq) in supported_modes if w == tw and h == th]
    if exact:
        # The virtual desktop is a capture surface. Avoid rendering at e.g. 240 Hz.
        freq, w, h = min(exact, key=lambda item: (item[0] < 60, abs(item[0]-60)))
        return {"width": w, "height": h, "frequency": freq, "exact": True}

    target_ratio = tw / max(1, th)
    target_area = tw * th
    candidates = [
        (w, h, freq)
        for (w, h, freq) in supported_modes
        if w >= min_width and h >= min_height
    ]
    if not candidates:
        return None

    best_w, best_h, best_freq = min(
        candidates,
        key=lambda item: (
            abs(item[0] - tw) + abs(item[1] - th),
            round(abs((item[0] / max(1, item[1])) - target_ratio), 4),
            abs(item[0] * item[1] - target_area),
            0 if item[2] >= 60 else 1,
            abs(item[2] - 60),
        ),
    )
    return {"width": best_w, "height": best_h, "frequency": best_freq, "exact": False}


def _best_mode(device, width, height):
    picked = select_best_display_mode(_supported_modes(device), width, height)
    if picked is None:
        return None
    return picked["width"], picked["height"], picked["frequency"]


def compute_dpi_scale_plan(
    target_percent: int,
    min_rel: int,
    cur_rel: int,
    max_rel: int,
) -> dict:
    """Compute relative Windows DisplayConfig DPI step clamped strictly to [min_rel, max_rel]."""
    vals = WINDOWS_DPI_SCALE_VALS
    lo_rel = int(min_rel)
    hi_rel = int(max_rel)
    if hi_rel < lo_rel:
        lo_rel, hi_rel = hi_rel, lo_rel
    cur = int(cur_rel)
    rec_idx = max(0, min(len(vals) - 1, -lo_rel))
    cur_idx = max(0, min(len(vals) - 1, rec_idx + cur))
    current_percent = vals[cur_idx]
    target_pct = int(target_percent)
    target_idx = min(range(len(vals)), key=lambda idx: (abs(vals[idx] - target_pct), idx))
    desired_rel = target_idx - rec_idx
    clamped_rel = max(lo_rel, min(hi_rel, desired_rel))
    eff_idx = max(0, min(len(vals) - 1, rec_idx + clamped_rel))
    effective_percent = vals[eff_idx]
    return {
        "current_percent": current_percent,
        "target_percent": target_pct,
        "recommended_percent": vals[rec_idx],
        "desired_rel": desired_rel,
        "target_rel": clamped_rel,
        "effective_percent": effective_percent,
        "needs_change": clamped_rel != cur,
        "exact_match": effective_percent == target_pct,
        "min_rel": lo_rel,
        "cur_rel": cur,
        "max_rel": hi_rel,
    }


def _query_displayconfig_sources() -> dict[str, dict]:
    """Query active DisplayConfig sources and their current/min/max DPI scale ranges."""
    sources: dict[str, dict] = {}
    if os.name != "nt":
        return sources
    try:
        num_paths = ctypes.c_uint32(0)
        num_modes = ctypes.c_uint32(0)
        rc = _user32.GetDisplayConfigBufferSizes(
            QDC_ONLY_ACTIVE_PATHS, ctypes.byref(num_paths), ctypes.byref(num_modes)
        )
        if rc != 0 or num_paths.value == 0:
            return sources
        paths = (DISPLAYCONFIG_PATH_INFO * num_paths.value)()
        modes = (DISPLAYCONFIG_MODE_INFO * max(1, num_modes.value))()
        rc2 = _user32.QueryDisplayConfig(
            QDC_ONLY_ACTIVE_PATHS,
            ctypes.byref(num_paths),
            paths,
            ctypes.byref(num_modes),
            modes,
            None,
        )
        if rc2 != 0:
            return sources
        for idx in range(num_paths.value):
            src = paths[idx].sourceInfo
            name_req = DISPLAYCONFIG_SOURCE_DEVICE_NAME()
            name_req.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
            name_req.header.size = ctypes.sizeof(name_req)
            name_req.header.adapterId = src.adapterId
            name_req.header.id = src.id
            if _user32.DisplayConfigGetDeviceInfo(ctypes.byref(name_req)) != 0:
                continue
            gdi_name = str(name_req.viewGdiDeviceName or "")
            if not gdi_name or gdi_name in sources:
                continue
            dpi_req = DISPLAYCONFIG_SOURCE_DPI_SCALE_GET()
            dpi_req.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_DPI_SCALE
            dpi_req.header.size = ctypes.sizeof(dpi_req)
            dpi_req.header.adapterId = src.adapterId
            dpi_req.header.id = src.id
            if _user32.DisplayConfigGetDeviceInfo(ctypes.byref(dpi_req)) != 0:
                continue
            plan = compute_dpi_scale_plan(
                100, dpi_req.minScaleRel, dpi_req.curScaleRel, dpi_req.maxScaleRel
            )
            sources[gdi_name] = {
                "device": gdi_name,
                "adapter_id": src.adapterId,
                "source_id": int(src.id),
                "min_rel": int(dpi_req.minScaleRel),
                "cur_rel": int(dpi_req.curScaleRel),
                "max_rel": int(dpi_req.maxScaleRel),
                "current_percent": int(plan["current_percent"]),
                "recommended_percent": int(plan["recommended_percent"]),
            }
    except Exception:
        return sources
    return sources


def _set_displayconfig_dpi_scale(source_info: dict, scale_rel: int) -> tuple[bool, int]:
    """Apply relative DPI scale to a confirmed virtual DisplayConfig source."""
    if os.name != "nt":
        return False, -1
    try:
        req = DISPLAYCONFIG_SOURCE_DPI_SCALE_SET()
        req.header.type = DISPLAYCONFIG_DEVICE_INFO_SET_DPI_SCALE
        req.header.size = ctypes.sizeof(req)
        req.header.adapterId = source_info["adapter_id"]
        req.header.id = int(source_info["source_id"])
        req.scaleRel = int(scale_rel)
        rc = int(_user32.DisplayConfigSetDeviceInfo(ctypes.byref(req)))
        return rc == 0, rc
    except Exception:
        return False, -1


def _read_monitor_dpi_fallback(monitor: dict) -> int | None:
    explicit = monitor.get("dpi_percent")
    if isinstance(explicit, (int, float)) and int(explicit) >= 100:
        return int(explicit)
    handle = monitor.get("handle")
    if os.name != "nt" or not handle:
        return None
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        dx = ctypes.c_uint(96)
        dy = ctypes.c_uint(96)
        if shcore.GetDpiForMonitor(wintypes.HANDLE(int(handle)), 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
            if dx.value >= 96:
                return int(round(dx.value * 100.0 / 96.0))
    except Exception:
        return None
    return None


def ensure_vdd_config_resolution(
    config_path: Path,
    width: int,
    height: int,
    refresh_rate: int = 60,
) -> dict:
    """Ensure a managed VDD config file (`vdd_settings.xml` or `option.txt`) includes (width, height)
    while preserving all existing fallback resolutions. Never raises on I/O or permission errors.
    """
    path = Path(config_path)
    w, h, hz = int(width), int(height), int(refresh_rate or 60)
    if w <= 0 or h <= 0:
        return {"ok": False, "changed": False, "status": "invalid_resolution", "path": str(path)}
    if not path.is_file():
        return {"ok": False, "changed": False, "status": "not_found", "path": str(path)}
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        return {"ok": False, "changed": False, "status": "read_error", "error": str(exc), "path": str(path)}

    suffix = path.suffix.lower()
    if suffix == ".xml":
        try:
            root = ET.fromstring(raw)
            resolutions = root.find("resolutions")
            if resolutions is None:
                resolutions = ET.SubElement(root, "resolutions")
            for node in resolutions.findall("resolution"):
                nw = (node.findtext("width") or "").strip()
                nh = (node.findtext("height") or "").strip()
                if nw.isdigit() and nh.isdigit() and int(nw) == w and int(nh) == h:
                    return {"ok": True, "changed": False, "status": "already_present", "path": str(path)}
            entry = ET.SubElement(resolutions, "resolution")
            ET.SubElement(entry, "width").text = str(w)
            ET.SubElement(entry, "height").text = str(h)
            ET.SubElement(entry, "refresh_rate").text = str(hz)
            if hasattr(ET, "indent"):
                ET.indent(root, space="  ")
            updated = ET.tostring(root, encoding="unicode")
            path.write_text(updated + "\n", encoding="utf-8")
            return {"ok": True, "changed": True, "status": "updated_xml", "path": str(path)}
        except (ET.ParseError, OSError) as exc:
            return {"ok": False, "changed": False, "status": "xml_error", "error": str(exc), "path": str(path)}

    # option.txt format: comma-separated "width, height, refresh" lines (first line often monitor count)
    lines = raw.splitlines()
    for line in lines:
        m = re.match(r"^\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*(\d+))?\s*$", line)
        if m and int(m.group(1)) == w and int(m.group(2)) == h:
            return {"ok": True, "changed": False, "status": "already_present", "path": str(path)}
    new_line = f"{w}, {h}, {hz}"
    new_content = "\n".join([*lines, new_line]).rstrip("\n") + "\n"
    try:
        path.write_text(new_content, encoding="utf-8")
        return {"ok": True, "changed": True, "status": "updated_option_txt", "path": str(path)}
    except OSError as exc:
        return {"ok": False, "changed": False, "status": "write_error", "error": str(exc), "path": str(path)}


def _monitor_physical_resolution(monitor: dict, get_current_mode) -> tuple[int, int] | None:
    dev = str(monitor.get("device") or "")
    if dev and callable(get_current_mode):
        try:
            cur = get_current_mode(dev)
            if cur is not None:
                w = int(getattr(cur, "dmPelsWidth", 0) or (cur.get("width") if isinstance(cur, dict) else 0))
                h = int(getattr(cur, "dmPelsHeight", 0) or (cur.get("height") if isinstance(cur, dict) else 0))
                if w > 0 and h > 0:
                    return w, h
        except Exception:
            pass
    bounds = monitor.get("bounds") or monitor.get("rect")
    if bounds and len(bounds) == 4:
        w = int(bounds[2]) - int(bounds[0])
        h = int(bounds[3]) - int(bounds[1])
        if w > 0 and h > 0:
            return w, h
    w = int(monitor.get("width") or 0)
    h = int(monitor.get("height") or 0)
    if w > 0 and h > 0:
        return w, h
    return None


def _apply_virtual_resolution_mode(device: str, width: int, height: int, frequency: int) -> tuple[bool, int]:
    mode = _devmode(device, ENUM_CURRENT_SETTINGS)
    if mode is None:
        return False, -1
    mode.dmPelsWidth = int(width)
    mode.dmPelsHeight = int(height)
    mode.dmDisplayFrequency = int(frequency or 60)
    mode.dmFields |= DM_PELSWIDTH | DM_PELSHEIGHT | DM_DISPLAYFREQUENCY
    rc = int(_user32.ChangeDisplaySettingsExW(device, ctypes.byref(mode), None, CDS_UPDATEREGISTRY, None))
    return rc == 0, rc


def _match_primary_mode(device, primary):
    width = primary["bounds"][2] - primary["bounds"][0]
    height = primary["bounds"][3] - primary["bounds"][1]
    current = _devmode(device, ENUM_CURRENT_SETTINGS)
    if current is None:
        return dict(changed=False, reason="mode_unreadable")
    if current.dmPelsWidth == width and current.dmPelsHeight == height and current.dmDisplayFrequency <= 60:
        return dict(changed=False, width=width, height=height, frequency=current.dmDisplayFrequency, exact=True)
    picked = select_best_display_mode(_supported_modes(device), width, height)
    if picked is None:
        return dict(changed=False, reason="mode_unsupported", width=current.dmPelsWidth,
                    height=current.dmPelsHeight, exact=False)
    ok, result = _apply_virtual_resolution_mode(
        device, picked["width"], picked["height"], picked["frequency"]
    )
    return dict(changed=ok, result=result, width=picked["width"], height=picked["height"],
                frequency=picked["frequency"], exact=picked["exact"])


def sync_virtual_display_to_primary(
    monitors: list[dict] | None = None,
    *,
    target_device: str | None = None,
    managed_devices: set[str] | None = None,
    device_metadata: dict[str, dict] | None = None,
    native=None,
    vdd_config_paths: list[Path] | None = None,
    ops: dict | None = None,
    logger=None,
) -> dict:
    """Align ONLY confirmed virtual secondary display(s) to primary's physical resolution & DPI scale.

    Strict guarantees:
    - Primary monitor is NEVER modified (`primary_display_protected`).
    - Physical secondary monitors and unconfirmed/unknown devices are NEVER modified (`physical_monitor_untouched`).
    - Idempotent: if resolution and DPI scale already match primary, performs zero OS display writes.
    - Safe degradation: API/driver errors never raise; returns `virtual_display_align_fallback`.
    """
    op_map = ops or {}
    get_current_mode = op_map.get("get_current_mode", lambda dev: _devmode(dev, ENUM_CURRENT_SETTINGS))
    get_supported_modes = op_map.get("get_supported_modes", _supported_modes)
    apply_resolution = op_map.get("apply_resolution", _apply_virtual_resolution_mode)
    query_dpi_sources = op_map.get("query_dpi_sources", _query_displayconfig_sources)
    set_dpi_scale = op_map.get("set_dpi_scale", _set_displayconfig_dpi_scale)
    sleep_fn = op_map.get("sleep", time.sleep)

    def _emit_log(level: str, msg: str) -> None:
        if callable(logger):
            try:
                logger(level, "virtual_display", msg)
            except Exception:
                pass

    try:
        if monitors is None:
            disp_native = native or __import__("display_switch").NativeDisplays()
            mon_list = list(disp_native.monitors())
        else:
            mon_list = list(monitors)
    except Exception as exc:
        _emit_log("warn", f"virtual_display_align_fallback monitors_read_error={exc}")
        return {
            "ok": False,
            "status": "virtual_display_align_fallback",
            "changed": False,
            "physical_monitors_untouched": True,
            "virtual_targets": [],
            "physical_skipped": [],
            "message": f"无法读取显示器列表，已安全跳过虚拟副屏对齐（{exc}）",
        }

    primaries = [m for m in mon_list if bool(m.get("primary") or m.get("is_primary"))]
    if len(primaries) != 1:
        return {
            "ok": False,
            "status": "virtual_display_align_fallback",
            "changed": False,
            "physical_monitors_untouched": True,
            "virtual_targets": [],
            "physical_skipped": [],
            "message": "无法确定唯一主屏，已安全跳过虚拟副屏对齐",
        }
    primary = primaries[0]
    primary_device = str(primary.get("device") or "")
    secondaries = [m for m in mon_list if not bool(m.get("primary") or m.get("is_primary"))]
    if not secondaries:
        return {
            "ok": True,
            "status": "no_secondary_display",
            "changed": False,
            "physical_monitors_untouched": True,
            "virtual_targets": [],
            "physical_skipped": [],
            "message": "当前仅检测到主屏，无需对齐副屏",
        }

    meta = device_metadata if device_metadata is not None else display_device_metadata()
    managed = set(managed_devices) if managed_devices is not None else _managed_virtual_devices()

    # A real secondary takes precedence even if an old virtual output remains connected.
    if len(secondaries) > 1 and any(
        not classify_display_device(str(m.get("device") or ""), metadata=meta,
                                    managed_devices=managed, is_primary=False)["is_virtual"]
        for m in secondaries
    ):
        return {"ok": True, "status": "physical_monitor_untouched", "changed": False,
                "physical_monitors_untouched": True, "virtual_targets": [],
                "physical_skipped": [m.get("device") for m in secondaries],
                "message": "优先使用实体副屏，保持所有显示器原有分辨率"}

    if target_device is not None:
        if target_device == primary_device or bool((meta.get(target_device) or {}).get("is_primary_flag")):
            _emit_log("info", f"primary_display_protected device={target_device}")
            return {
                "ok": True,
                "status": "primary_display_protected",
                "changed": False,
                "physical_monitors_untouched": True,
                "virtual_targets": [],
                "physical_skipped": [target_device],
                "message": "主屏受保护，禁止修改主屏参数",
            }
        cls = classify_display_device(target_device, metadata=meta, managed_devices=managed, is_primary=False)
        if not cls["is_virtual"]:
            _emit_log("info", f"physical_monitor_untouched device={target_device} reason={cls['reason']}")
            return {
                "ok": True,
                "status": "physical_monitor_untouched",
                "changed": False,
                "physical_monitors_untouched": True,
                "virtual_targets": [],
                "physical_skipped": [target_device],
                "message": "检测到实体副屏，保持原样不干涉",
            }
        target_monitors = [m for m in secondaries if str(m.get("device") or "") == target_device]
        physical_skipped = [str(m.get("device") or "") for m in secondaries if str(m.get("device") or "") != target_device]
    else:
        target_monitors = []
        physical_skipped = []
        for mon in secondaries:
            dev = str(mon.get("device") or "")
            cls = classify_display_device(dev, metadata=meta, managed_devices=managed, is_primary=False)
            if cls["is_virtual"]:
                target_monitors.append(mon)
            else:
                physical_skipped.append(dev)

    if not target_monitors:
        _emit_log("info", f"physical_monitor_untouched skipped={physical_skipped}")
        return {
            "ok": True,
            "status": "physical_monitor_untouched",
            "changed": False,
            "physical_monitors_untouched": True,
            "virtual_targets": [],
            "physical_skipped": physical_skipped,
            "message": "检测到实体副屏，保持原样不干涉",
        }

    primary_res = _monitor_physical_resolution(primary, get_current_mode)
    if primary_res is None:
        _emit_log("warn", "virtual_display_align_fallback primary_resolution_unreadable")
        return {
            "ok": False,
            "status": "virtual_display_align_fallback",
            "changed": False,
            "physical_monitors_untouched": True,
            "virtual_targets": [],
            "physical_skipped": physical_skipped,
            "message": "无法读取主屏物理分辨率，已安全降级跳过虚拟副屏对齐",
        }
    p_w, p_h = primary_res

    dpi_sources = {}
    try:
        dpi_sources = dict(query_dpi_sources() or {})
    except Exception:
        dpi_sources = {}

    primary_dpi = None
    if primary_device in dpi_sources:
        primary_dpi = int(dpi_sources[primary_device].get("current_percent") or 0) or None
    if primary_dpi is None:
        primary_dpi = _read_monitor_dpi_fallback(primary)

    config_updates = []
    for cfg_path in (vdd_config_paths or ()):
        config_updates.append(ensure_vdd_config_resolution(Path(cfg_path), p_w, p_h))

    results = []
    any_changed = False
    any_fallback = False

    for mon in target_monitors:
        dev = str(mon.get("device") or "")
        # Double-check iron law immediately before any write
        cls = classify_display_device(dev, metadata=meta, managed_devices=managed, is_primary=False)
        if not cls["is_virtual"] or dev == primary_device:
            physical_skipped.append(dev)
            continue

        cur_res = _monitor_physical_resolution(mon, get_current_mode)
        v_w, v_h = cur_res if cur_res else (0, 0)
        res_changed = False
        res_exact = (v_w == p_w and v_h == p_h)
        res_fallback = False
        applied_w, applied_h = v_w, v_h
        res_error = ""

        current_hz = 0
        if res_exact:
            with contextlib.suppress(Exception):
                current_hz = int(get_current_mode(dev).dmDisplayFrequency)
        if not res_exact or current_hz > 60:
            try:
                modes = list(get_supported_modes(dev) or [])
                picked = select_best_display_mode(modes, p_w, p_h)
                if res_exact and (not picked or not picked["exact"] or picked["frequency"] != 60):
                    pass  # Never change resolution just to adjust refresh rate.
                elif picked is None:
                    res_fallback = True
                    res_error = "no_supported_resolution_mode"
                elif picked["width"] == v_w and picked["height"] == v_h and not res_exact:
                    res_exact = bool(picked["exact"])
                    res_fallback = not res_exact
                else:
                    ok_res, rc_res = apply_resolution(
                        dev, picked["width"], picked["height"], picked["frequency"]
                    )
                    if ok_res:
                        res_changed = True
                        any_changed = True
                        applied_w = picked["width"]
                        applied_h = picked["height"]
                        res_exact = bool(picked["exact"])
                        res_fallback = not res_exact
                        sleep_fn(0.3)
                        try:
                            dpi_sources = dict(query_dpi_sources() or {})
                        except Exception:
                            pass
                    else:
                        res_fallback = True
                        res_error = f"change_display_settings_failed:{rc_res}"
            except Exception as exc:
                res_fallback = True
                res_error = str(exc)

        dpi_changed = False
        dpi_fallback = False
        dpi_error = ""
        applied_dpi = None
        dpi_plan = None

        if primary_dpi is not None:
            src_info = dpi_sources.get(dev)
            if src_info is None:
                dpi_fallback = True
                dpi_error = "displayconfig_source_unavailable"
            else:
                dpi_plan = compute_dpi_scale_plan(
                    primary_dpi,
                    int(src_info["min_rel"]),
                    int(src_info["cur_rel"]),
                    int(src_info["max_rel"]),
                )
                applied_dpi = dpi_plan["current_percent"]
                if dpi_plan["needs_change"]:
                    try:
                        ok_dpi, rc_dpi = set_dpi_scale(src_info, dpi_plan["target_rel"])
                        if ok_dpi:
                            dpi_changed = True
                            any_changed = True
                            applied_dpi = dpi_plan["effective_percent"]
                            sleep_fn(0.25)
                            if not dpi_plan["exact_match"]:
                                dpi_fallback = True
                        else:
                            dpi_fallback = True
                            dpi_error = f"set_dpi_scale_failed:{rc_dpi}"
                    except Exception as exc:
                        dpi_fallback = True
                        dpi_error = str(exc)
                elif not dpi_plan["exact_match"]:
                    dpi_fallback = True

        item_fallback = res_fallback or dpi_fallback
        if item_fallback:
            any_fallback = True
        item_changed = res_changed or dpi_changed
        if item_fallback:
            item_status = "virtual_display_align_fallback"
        elif item_changed:
            item_status = "virtual_display_aligned"
        else:
            item_status = "virtual_display_already_aligned"

        results.append(
            {
                "device": dev,
                "matched_signature": cls["matched_signature"],
                "status": item_status,
                "changed": item_changed,
                "resolution_changed": res_changed,
                "resolution_exact": res_exact,
                "width": applied_w,
                "height": applied_h,
                "target_width": p_w,
                "target_height": p_h,
                "dpi_changed": dpi_changed,
                "dpi_percent": applied_dpi,
                "target_dpi_percent": primary_dpi,
                "dpi_plan": dpi_plan,
                "resolution_error": res_error,
                "dpi_error": dpi_error,
            }
        )

    if any_fallback:
        overall_status = "virtual_display_align_fallback"
    elif any_changed:
        overall_status = "virtual_display_aligned"
    else:
        overall_status = "virtual_display_already_aligned"

    first = results[0] if results else {}
    dpi_part = f" @ {first.get('dpi_percent')}%" if first.get("dpi_percent") else ""
    res_part = f"{first.get('width', p_w)}x{first.get('height', p_h)}{dpi_part}"
    if overall_status == "virtual_display_aligned":
        message = f"虚拟副屏已对齐主屏（{res_part}）"
    elif overall_status == "virtual_display_already_aligned":
        message = f"虚拟副屏已与主屏一致（{res_part}）"
    else:
        message = f"虚拟副屏已按兼容模式对齐（{res_part}，未阻塞运行）"

    _emit_log(
        "warn" if overall_status == "virtual_display_align_fallback" else "info",
        f"{overall_status} targets={[r['device'] for r in results]} skipped_physical={physical_skipped} primary={p_w}x{p_h}@{primary_dpi}%",
    )

    return {
        "ok": True,
        "status": overall_status,
        "changed": any_changed,
        "primary_width": p_w,
        "primary_height": p_h,
        "primary_dpi_percent": primary_dpi,
        "physical_monitors_untouched": True,
        "physical_skipped": physical_skipped,
        "virtual_targets": results,
        "config_updates": config_updates,
        "message": message,
    }


class _Session:
    def __init__(self, native, hwnd):
        self.native = native
        self.hwnd = hwnd
        self.handle, self.path = _open_device()
        self.index = None
        self.device = ""
        self.mode = "fast"
        # A desktop display spans runs, including gaps between scheduled slots.
        self.desktop_owned = False
        self.startup_ms = None
        self.last_used = time.monotonic()
        self.stop = threading.Event()
        self.display_logger = None
        self.output_missing = False
        self.output_lost = None
        self.helper = None
        self.helper_report = 0.
        self.last_ping = time.monotonic()
        self.ping_errors = 0
        self.max_ping_gap_ms = 0
        self.pinger = threading.Thread(target=self._ping, daemon=True)
        self.pinger.start()
        self.watchdog = threading.Thread(target=self._watch, daemon=True)
        self.watchdog.start()

    def _start_helper(self):
        import vdd_keepalive
        try:
            child = self.helper = vdd_keepalive.start(self.handle)
        except (OSError, ValueError, subprocess.SubprocessError, ImportError, AttributeError):
            self.display_logger("warn", "boss_electron", "vdd_keepalive=local")
            return

        def monitor():
            try:
                for report in child.stdout:
                    self.max_ping_gap_ms = max(self.max_ping_gap_ms, int(report))
                    if not self.helper_report:
                        self.display_logger("info", "boss_electron", "vdd_keepalive=independent")
                    self.helper_report = self.last_ping = time.monotonic()
            except (ValueError, OSError):
                pass
            finally:
                self.helper_report = 0.
                child.stdout.close()
                if not self.stop.is_set():
                    self.display_logger("warn", "boss_electron", "vdd_keepalive=fallback")

        threading.Thread(target=monitor, daemon=True, name="vdd-heartbeat-status").start()

    def _ping(self):
        previous = time.monotonic()
        while not self.stop.is_set():
            if self.helper_report and time.monotonic() - self.helper_report < 2:
                previous = time.monotonic()
                self.stop.wait(.05)
                continue
            try:
                _ioctl(self.handle, IOCTL_UPDATE)
                now = time.monotonic()
                self.max_ping_gap_ms = max(self.max_ping_gap_ms, int((now - previous) * 1000))
                previous = self.last_ping = now
            except (OSError, VirtualDisplayError):
                self.ping_errors += 1
            self.stop.wait(0.05)

    def _check_output(self):
        # Report transitions to the owner. Only it knows whether a recall was requested.
        logger = self.display_logger
        if not logger or not self.device:
            return
        try:
            monitors = self.native.monitors()
        except OSError:
            return
        missing = _attached_output(self, monitors) is None
        if missing == self.output_missing or self.stop.is_set():
            return
        self.output_missing = missing
        elapsed = max(0, int((time.monotonic() - self.last_ping) * 1000))
        logger("warn" if missing else "info", "boss_electron",
               f"vdd_output={'missing' if missing else 'restored'} monitors={len(monitors)} "
               f"ping_errors={self.ping_errors} last_ping_ms={elapsed} max_ping_gap_ms={self.max_ping_gap_ms}")

        if missing and self.output_lost:
            self.output_lost(self)

    def _watch(self):
        while not self.stop.is_set():
            self.stop.wait(.5 if self.desktop_owned else 5)
            if self.stop.is_set() or self.index is None or self.mode == "fast":
                continue
            if self.desktop_owned:
                self._check_output()
                continue
            idle = SESSION_IDLE_SECONDS if self.mode == "session" else PERSISTENT_IDLE_SECONDS
            if time.monotonic() - self.last_used < idle:
                continue
            try:
                primary = _primary(self.native.monitors())
                if self.native.monitor_for_window(self.hwnd) == primary["handle"]:
                    with _session_lock:
                        if self.desktop_owned or self.stop.is_set():
                            return
                        self.release()
            except (OSError, ValueError):
                continue
            return

    def touch(self):
        self.last_used = time.monotonic()

    def start(self, *, timeout_s=35):
        if self.index is not None:
            self.touch()
            alignment = sync_virtual_display_to_primary(
                target_device=self.device or None,
                managed_devices={self.device} if self.device else set(),
                native=self.native,
            )
            return dict(
                state="reused",
                device=self.device,
                startup_ms=self.startup_ms,
                mode=self.mode,
                alignment=alignment,
            )
        primary = _primary(self.native.monitors())
        first_start = time.perf_counter()
        self.index = _ioctl(self.handle, IOCTL_ADD)
        subprocess.run(["DisplaySwitch.exe", "/extend"], capture_output=True,
                       timeout=min(15, timeout_s), **hidden_options())
        remaining = max(0.0, timeout_s - (time.perf_counter() - first_start))
        monitor, monitors = _wait_monitor(self.native,
                                          lambda item: not item["primary"] and is_virtual_device(item["device"]),
                                          min(20, remaining))
        elapsed = (time.perf_counter() - first_start) * 1000
        if monitor is None:
            self.release()
            raise VirtualDisplayError("virtual_display_monitor_not_detected")
        alignment = sync_virtual_display_to_primary(
            monitors=monitors,
            target_device=monitor["device"],
            managed_devices={monitor["device"]},
            native=self.native,
        )
        mode = (alignment.get("virtual_targets") or [{}])[0]
        if alignment.get("changed"):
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
        if not (_right_of_primary(primary, monitor) or _usable_secondary_monitor(primary, monitor)):
            self.release()
            raise VirtualDisplayError("virtual_display_not_right_of_primary")
        self.device = monitor["device"]
        self.startup_ms = elapsed
        return dict(state="started", device=self.device, startup_ms=elapsed, mode=self.mode,
                    monitor=monitor, primary=primary, display_mode=mode, alignment=alignment)

    def release(self):
        if self.stop.is_set():
            return
        self.stop.set()
        self.pinger.join(timeout=0.3)
        if self.helper is not None:
            child = self.helper
            try:
                child.stdin.close()
                child.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=1)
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
        if _session.desktop_owned:
            # Legacy callers must not benchmark (remove/recreate) an active desktop screen.
            result = _session.start()
            current = native.monitors()
            result["monitor"] = next(item for item in current if item["device"] == _session.device)
            result["primary"] = _primary(current)
            return result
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
        "virtual_display_driver_missing": "尚未安装虚拟副屏组件，请点击安装并允许系统管理员授权",
        "virtual_display_driver_unavailable": "虚拟副屏已安装但暂未就绪，请稍候重试或重启电脑后再试",
        "virtual_display_driver_inaccessible": "无法连接虚拟副屏，请检查安装状态或重新安装",
        "virtual_display_driver_download_failed": "虚拟副屏安装包下载失败，请检查网络连接后重试",
        "virtual_display_driver_checksum_mismatch": "虚拟副屏安装包完整性校验（SHA-256）未通过，已拒绝安装以保障安全",
        "virtual_display_driver_signature_invalid": "虚拟副屏安装包安全签名无效，已拒绝安装",
        "virtual_display_driver_signature_check_failed": "无法完成虚拟副屏安装包安全签名校验，请检查系统环境",
        "virtual_display_driver_install_cancelled": "已取消系统管理员授权（UAC），未完成虚拟副屏安装，请重新点击并允许安装",
        "virtual_display_driver_not_ready": "虚拟副屏安装已执行但暂未就绪，请等待数秒后再次点击复检",
        "virtual_display_monitor_not_detected": "已请求开启虚拟副屏，但系统未点亮扩展屏，请检查系统显示设置是否为「扩展」模式",
        "virtual_display_primary_changed": "开启虚拟副屏后主屏位置发生变化，已自动恢复保护原桌面布局",
        "virtual_display_not_right_of_primary": "虚拟副屏未能作为独立扩展屏显示，已自动恢复，请在系统显示设置中设为「扩展」",
        "virtual_display_ioctl_failed": "虚拟副屏连接通信失败，请尝试重新安装虚拟副屏",
        "virtual_display_topology_changed": "显示器连接发生变化，请等待系统稳定后再切换副屏",
        "virtual_display_primary_not_unique": "无法确定唯一主显示器，请检查系统显示设置",
        "virtual_display_windows_only": "虚拟副屏仅支持 Windows 电脑",
    }
    return mapping.get(base, "虚拟副屏安装或开启未成功，请稍后重试")


def _attached_output(session, monitors):
    return next((m for m in monitors if session.device and m.get("device") == session.device
                 and not m.get("primary", m.get("is_primary", True))), None)


def observe_desktop_output(logger, on_loss=None):
    with _session_lock:
        if _session is not None and _session.desktop_owned and not _session.stop.is_set():
            _session.display_logger = logger
            _session.output_lost = on_loss
            if on_loss and os.name == "nt" and _session.helper is None:
                _session._start_helper()


def is_virtual_active() -> bool:
    """An allocated driver index alone does not prove Windows still has the output."""
    with _session_lock:
        if _session is None or _session.index is None or _session.stop.is_set():
            return False
        try:
            return _attached_output(_session, _session.native.monitors()) is not None
        except OSError:
            return False


def install_virtual_display_driver() -> dict:
    """Install the verified Parsec VDD driver without creating a monitor."""
    if os.name != "nt":
        raise VirtualDisplayError("virtual_display_windows_only")
    with _session_lock:
        status = _ensure_driver()
    return {
        "ok": True,
        "driver_installed": bool(status["installed"]),
        "driver_version": status.get("version"),
        "message": "虚拟副屏驱动已安装，切到副屏时自动启用",
    }


def activate_virtual_display(*, hwnd: int = 0, native=None) -> dict:
    """Create a secondary monitor using an already installed driver."""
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
            "monitor_count": len(monitors),
            "message": "已检测到真实物理副屏，无需安装虚拟副屏",
        }

    with _session_lock:
        if _session is not None and (_session.index is None or _session.stop.is_set()):
            _session = None

        recovery = None
        if _session is not None and _attached_output(_session, native.monitors()) is None:
            # A display change can briefly hide all secondaries. Wait before discarding the lease.
            _, current = _wait_monitor(native, lambda m: not m["primary"], 0.8)
            if _attached_output(_session, current) is None:
                if len(current) != 1 or not current[0].get("primary"):
                    raise VirtualDisplayError("virtual_display_topology_changed")
                recovery = dict(ping_errors=_session.ping_errors, max_ping_gap_ms=_session.max_ping_gap_ms)
                _session.release()
                _session = None
                remaining = native.monitors()
                if len(remaining) != 1 or not remaining[0].get("primary"):
                    raise VirtualDisplayError("virtual_display_topology_changed")

        if not driver_status().get("installed"):
            raise VirtualDisplayError("virtual_display_driver_missing")

        if _session is None:
            _session = _Session(native, hwnd)

        _session.desktop_owned = True
        _session.mode = "persistent"
        _session.touch()
        # Leave time for the adapter move and response within the switch RPC deadline.
        try:
            started = _session.start(timeout_s=22)
            current_monitors = native.monitors()
            monitor_info = _attached_output(_session, current_monitors)
            if monitor_info is None:
                raise VirtualDisplayError("virtual_display_monitor_not_detected")
        except (OSError, subprocess.SubprocessError) as exc:
            _session.release()
            _session = None
            raise VirtualDisplayError("virtual_display_monitor_not_detected") from exc
        except VirtualDisplayError:
            _session.release()
            _session = None
            raise
        return {
            "ok": True,
            "recovery": recovery,
            "state": started.get("state", "started"),
            "device": _session.device,
            "mode": _session.mode,
            "startup_ms": started.get("startup_ms"),
            "driver_installed": True,
            "virtual_display_active": True,
            "monitor": monitor_info,
            "monitor_count": len(current_monitors),
            "message": "已启用虚拟副屏",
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
    """Release run-owned displays. Only close_virtual_display_only ends desktop ownership."""
    global _session
    with _session_lock:
        if _session is not None and not _session.desktop_owned:
            _session.release()
            _session = None
