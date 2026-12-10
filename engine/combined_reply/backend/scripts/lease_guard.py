"""Read only the coordinator's command and validate its live Windows owner."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path


def read_command(directory):
    try:
        value = json.loads((Path(directory) / 'command.json').read_text(encoding='utf-8-sig'))
    except (FileNotFoundError, PermissionError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def process_birth(pid):
    """Return the Windows FILETIME only for an existing, still running process."""
    if not isinstance(pid, int) or pid <= 0:
        return ''
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
        except OSError:
            return ''
        return str(pid)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(ctypes.c_uint64),) * 4
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x101000, False, pid)
    if not handle:
        return ''
    try:
        if kernel.WaitForSingleObject(handle, 0) != 0x102:
            return ''
        stamps = [ctypes.c_uint64() for _ in range(4)]
        return str(stamps[0].value) if kernel.GetProcessTimes(handle, *map(ctypes.byref, stamps)) else ''
    finally:
        kernel.CloseHandle(handle)


def owners_alive(lease):
    for role in ('owner', 'worker'):
        expected = lease.get(role + '_birth')
        if not expected or expected != process_birth(lease.get(role + '_pid')):
            return False
    return True


def write_allowed(lease):
    if not lease:
        return True
    if not owners_alive(lease):
        return False
    from daily import today
    if lease.get('date') and lease['date'] != today():
        return False
    return read_command(lease['directory']).get('action') not in ('stop', 'pause')
