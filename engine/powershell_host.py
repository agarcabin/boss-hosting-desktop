"""Choose a Unicode-safe PowerShell host without rewriting scripts or launching UI."""
import codecs
import os
import shutil
from pathlib import Path


def command(script, *args):
    script = Path(script).resolve(strict=True)
    if script.suffix.casefold() != '.ps1':
        raise ValueError('powershell_script_required')
    host = shutil.which('pwsh')
    if not host:
        bundled = Path.home() / '.cache/codex-runtimes/codex-primary-runtime/dependencies/native/powershell/pwsh.exe'
        if bundled.is_file():
            host = str(bundled)
    if not host:
        data = script.read_bytes()
        if not data.startswith(codecs.BOM_UTF8) and not data.isascii():
            raise ValueError('pwsh_required_for_utf8_script: install/use PowerShell 7; no UI action dispatched')
        host = shutil.which('powershell.exe')
    if not host:
        raise ValueError('powershell_host_missing')
    return [host, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-STA', '-File', str(script), *map(str, args)]


def winrt_command(script, *args):
    """Choose Windows PowerShell 5.1 (``powershell.exe``) required for WinRT ContentType=WindowsRuntime types.

    PowerShell 7 (``pwsh.exe`` / .NET Core+) removed ``[Type, ..., ContentType=WindowsRuntime]`` type
    projection, so WinRT OCR scripts MUST run under Windows PowerShell 5.1.
    """
    script = Path(script).resolve(strict=True)
    if script.suffix.casefold() != '.ps1':
        raise ValueError('powershell_script_required')
    system_root = os.environ.get('SystemRoot') or r'C:\Windows'
    winps = Path(system_root) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    host = str(winps) if winps.is_file() else (shutil.which('powershell.exe') or shutil.which('pwsh'))
    if not host:
        raise ValueError('powershell_host_missing')
    return [host, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-STA', '-File', str(script), *map(str, args)]
