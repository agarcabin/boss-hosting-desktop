"""Identity and signature checks for the optional Parsec VDD installer."""
import hashlib
import os
import subprocess
from pathlib import Path

from windows_process import hidden_options


INSTALLER_NAME = "parsec-vdd-0.41.0.0.exe"
INSTALLER_PATH = "runtime/vdd/" + INSTALLER_NAME
INSTALLER_SHA256 = "317977c5abd58f1c3f7b27ef7f96947efd07e6d35b27e415cea5daa6007629b1"


def verify_checksum(data: bytes) -> None:
    if hashlib.sha256(data).hexdigest() != INSTALLER_SHA256:
        raise ValueError("virtual_display_driver_checksum_mismatch")


def verify_signature(path: Path) -> None:
    escaped = str(path.resolve()).replace("'", "''")
    command = (
        f"try{{$s=Get-AuthenticodeSignature -LiteralPath '{escaped}' -ErrorAction Stop}}catch{{exit 2}};"
        "if($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch 'Parsec Cloud')"
        "{exit 1}"
    )
    # Windows PowerShell must use its own module path when launched from PowerShell 7.
    env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", command],
            capture_output=True, timeout=30, env=env, **hidden_options()
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("virtual_display_driver_signature_check_failed") from exc
    if result.returncode == 1:
        raise ValueError("virtual_display_driver_signature_invalid")
    if result.returncode:
        raise ValueError("virtual_display_driver_signature_check_failed")
