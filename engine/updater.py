"""Stdlib-only Desktop Auto-Updater for Boss Hosting Desktop (v0.0.1+ dual-channel).

Features:
- Queries cloud ``GET /platform/api/v1/desktop/updates/latest?channel=<stable|beta>&current_version=<ver>``
  with automatic fallback to GitHub Releases API when the cloud platform is unreachable.
- Strict channel rules:
  * ``stable`` channel (default, ``check_beta_updates=False``) accepts only stable releases.
  * ``beta`` channel (``check_beta_updates=True``) accepts both stable and beta/prerelease builds.
- **Anti-Rollback Guard against legacy pre-reset v0.1.0**:
  The repository previously published an archived pre-reset ``v0.1.0`` tag (``2026-12-10T10:09:08Z``).
  This updater explicitly rejects legacy pre-reset ``0.1.0`` builds (by version/epoch/cutoff/hash)
  so ``v0.0.1+`` clients NEVER roll back to the old ``v0.1.0`` archive.
- Streaming download with progress callback, mandatory SHA-256 checksum verification,
  Zip-Slip-safe portable extraction, Windows safe replace-and-restart script generation
  (waiting for running EXE exit to avoid file-lock failures while preserving bundled ``runtime/``),
  and NSIS installer upgrade staging.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from collections import deque
import math
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, BinaryIO, Callable
import urllib.error
import urllib.parse
import http.client
import urllib.request
from zipfile import ZipFile

import state_paths

APP_VERSION = "1.6.133"
DEFAULT_RELEASE_CHANNEL = "stable"
DEFAULT_GITHUB_REPO = "agarcabin/boss-hosting-desktop"
INSTALLER_MIRRORS = ("gh-proxy.com", "gh-proxy.org", "ghproxy.net", "v4.gh-proxy.org")
DEFAULT_UPDATE_TIMEOUT_SECONDS = 8.0
DEFAULT_DOWNLOAD_TIMEOUT_SECONDS = 120.0
PAIR_PREFLIGHT_MIN_VERSION = "0.0.2-beta.21"
PAIR_PREFLIGHT_TIMEOUT_MS = 15000

# Legacy pre-reset archived v0.1.0 guards
LEGACY_PRE_RESET_VERSIONS = frozenset({"0.1.0"})
LEGACY_PRE_RESET_SHA256 = frozenset({
    "a78303fe2ade772d4c70b908d2e8fc888a6db82aff44284511793f62282062c5",
})
NEW_EPOCH_CUTOFF_ISO = "2026-12-11T04:00:00Z"

_SEMVER_RE = re.compile(
    r"^\s*v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?\s*$"
)
_SHA256_RE = re.compile(r"\b([a-fA-F0-9]{64})\b")


class UpdateError(RuntimeError):
    """Structured updater error carrying a machine-readable code."""

    def __init__(self, message: str, *, code: str = "update_error") -> None:
        super().__init__(message)
        self.code = code


_PROBE_BYTES = 1024 * 1024
_SLOW_RATE = 1024 * 1024
_SLOW_WINDOW = 6.
_RECHECK_INTERVAL = 30.


@dataclass
class _InstallerStream:
    url: str
    response: Any
    prefix: bytes
    total: int
    rate: float


class _InstallerRace:
    """Transfer ownership of one open GET to the writer. Losing workers never touch disk."""

    def __init__(self, urls, context, timeout):
        self.ready = threading.Event()
        self._lock = threading.Lock()
        self._winner = None
        self._remaining = len(urls)
        self._start = time.monotonic()
        self._deadline = self._start + timeout
        for url in urls:
            threading.Thread(target=self._probe, args=(url, context, timeout, _PROBE_BYTES),
                             daemon=True, name="update-route").start()

    def _probe(self, url, context, timeout, sample):
        response = None
        try:
            if self.ready.is_set():
                return
            req = urllib.request.Request(url, headers={
                "Accept": "application/octet-stream", "Accept-Encoding": "identity",
                "User-Agent": "BossHostingDesktop"})
            response = urllib.request.urlopen(req, timeout=timeout, context=context)
            if response.status != 200 or not response.geturl().startswith("https://"):
                return
            total = int(response.headers.get("Content-Length") or 0)
            if total and total < sample:
                return
            data = bytearray()
            while len(data) < sample:
                if self.ready.is_set() or time.monotonic() >= self._deadline:
                    return
                chunk = response.read1(min(65536, sample - len(data)))
                if not chunk:
                    return
                data.extend(chunk)
                if len(data) >= 2 and not data.startswith(b"MZ"):
                    return
            with self._lock:
                now = time.monotonic()
                if not self.ready.is_set() and now < self._deadline:
                    rate = len(data) / max(.001, now - self._start)
                    self._winner = _InstallerStream(url, response, bytes(data), total, rate)
                    response = None
                    self.ready.set()
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            with self._lock:
                self._remaining -= 1
                if not self._remaining:
                    self.ready.set()
            if response is not None:
                response.close()

    def finished(self):
        return self.ready.is_set() or time.monotonic() >= self._deadline

    def take(self):
        self.ready.wait(max(0., self._deadline - time.monotonic()))
        with self._lock:
            self.ready.set()
            winner, self._winner = self._winner, None
            return winner

    def cancel(self):
        with self._lock:
            self.ready.set()
            if self._winner:
                self._winner.response.close()
                self._winner = None


def _worth_switching(rate, candidate_rate, downloaded, total):
    # Across hosts the next file must start from zero. Include that cost and
    # require a material gain even if the current connection briefly dips.
    if candidate_rate < 1.5 * rate:
        return False
    if not total:
        return downloaded < 8 * 1024 * 1024 and candidate_rate > 2 * rate
    return total / candidate_rate + 3 < (total - downloaded) / max(1., rate)


@dataclass(frozen=True)
class ParsedVersion:
    major: int
    minor: int
    patch: int
    prerelease: str = ""
    raw: str = ""

    @property
    def core(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)

    @property
    def is_prerelease(self) -> bool:
        return bool(self.prerelease)

    @property
    def normalized(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        return f"{base}-{self.prerelease}" if self.prerelease else base


def parse_version(raw: str) -> ParsedVersion | None:
    """Parse ``v?major.minor.patch[-prerelease]`` into a comparable structure."""
    text = str(raw or "").strip()
    m = _SEMVER_RE.match(text)
    if not m:
        return None
    return ParsedVersion(
        major=int(m.group(1)),
        minor=int(m.group(2)),
        patch=int(m.group(3)),
        prerelease=(m.group(4) or "").strip(),
        raw=text,
    )


def _prerelease_sort_key(pre: str) -> tuple[tuple[int, Any], ...]:
    parts: list[tuple[int, Any]] = []
    for token in pre.split("."):
        if token.isdigit():
            parts.append((0, int(token)))
        else:
            parts.append((1, token.lower()))
    return tuple(parts)


def compare_versions(a: str, b: str) -> int:
    """Compare two semver strings: returns -1 if a < b, 0 if equal, +1 if a > b."""
    pa = parse_version(a)
    pb = parse_version(b)
    if pa is None or pb is None:
        raise ValueError(f"invalid_semver:{a!r}:{b!r}")
    if pa.core != pb.core:
        return -1 if pa.core < pb.core else 1
    if pa.is_prerelease == pb.is_prerelease:
        if not pa.is_prerelease:
            return 0
        ka = _prerelease_sort_key(pa.prerelease)
        kb = _prerelease_sort_key(pb.prerelease)
        if ka == kb:
            return 0
        return -1 if ka < kb else 1
    # Stable release outranks prerelease of the same core tuple (0.0.2 > 0.0.2-beta.1)
    return -1 if pa.is_prerelease else 1


def _parse_iso_timestamp(raw: str) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _parse_epoch(value: Any) -> int:
    if isinstance(value, int):
        return value
    text = str(value or "").strip().lower()
    if text.startswith("v"):
        text = text[1:]
    try:
        return int(text)
    except ValueError:
        return 0


def is_legacy_archived_release(
    candidate_version: str,
    *,
    published_at: str = "",
    sha256: str = "",
    manifest_epoch: Any = None,
    download_url: str = "",
    portable_url: str = "",
) -> bool:
    """Return True iff the release candidate is a pre-reset archived v0.1.0 release.

    Guards against accidental rollback when a v0.0.1+ client queries an endpoint or
    GitHub Releases feed that still lists the archived pre-reset v0.1.0 tag.
    """
    clean_hash = str(sha256 or "").strip().lower()
    if clean_hash and clean_hash in LEGACY_PRE_RESET_SHA256:
        return True

    epoch = _parse_epoch(manifest_epoch)
    if epoch >= 2:
        return False

    cutoff = _parse_iso_timestamp(NEW_EPOCH_CUTOFF_ISO)
    pub_dt = _parse_iso_timestamp(published_at)
    if pub_dt is not None and cutoff is not None and pub_dt <= cutoff:
        return True

    parsed = parse_version(candidate_version)
    if parsed is not None:
        core_str = f"{parsed.major}.{parsed.minor}.{parsed.patch}"
        if core_str in LEGACY_PRE_RESET_VERSIONS:
            # Without an explicit epoch >= 2 marker, v0.1.0 is always treated as the legacy archive.
            return True

    combined_urls = f"{download_url} {portable_url}".lower()
    if "/releases/download/v0.1.0/" in combined_urls:
        return True

    return False


def infer_release_channel(version: str, explicit_channel: str = "", prerelease: bool = False) -> str:
    """Resolve canonical release channel ('stable' or 'beta')."""
    exp = str(explicit_channel or "").strip().lower()
    if exp == "beta" or prerelease:
        return "beta"
    parsed = parse_version(version)
    if parsed and parsed.is_prerelease:
        return "beta"
    return "stable"


def _has_valid_http_url(raw: Any) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    parsed = urllib.parse.urlparse(text)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def is_candidate_eligible(
    *,
    current_version: str,
    candidate_version: str,
    requested_channel: str = "stable",
    candidate_channel: str = "",
    prerelease: bool = False,
    published_at: str = "",
    sha256: str = "",
    manifest_epoch: Any = None,
    download_url: str = "",
    portable_url: str = "",
    require_installable_asset: bool = False,
) -> tuple[bool, str]:
    """Evaluate whether a candidate release should be offered to ``current_version``.

    Returns ``(eligible, reason)``.
    """
    cur = parse_version(current_version)
    cand = parse_version(candidate_version)
    if cur is None or cand is None:
        return False, "invalid_version"

    if is_legacy_archived_release(
        candidate_version,
        published_at=published_at,
        sha256=sha256,
        manifest_epoch=manifest_epoch,
        download_url=download_url,
        portable_url=portable_url,
    ):
        return False, "ignored_legacy_v010"

    resolved_channel = infer_release_channel(
        candidate_version,
        explicit_channel=candidate_channel,
        prerelease=prerelease,
    )
    req_ch = "beta" if str(requested_channel or "").strip().lower() == "beta" else "stable"
    if req_ch == "stable" and resolved_channel != "stable":
        return False, "channel_mismatch_beta_disabled"

    if compare_versions(cur.normalized, cand.normalized) >= 0:
        return False, "up_to_date"

    if require_installable_asset:
        if not (_has_valid_http_url(download_url) or _has_valid_http_url(portable_url)):
            return False, "no_installable_asset"
    elif cur.is_prerelease and (not cand.is_prerelease) and cur.core == cand.core:
        # Never treat a same-core stable placeholder (e.g. 0.0.1 with empty URL) as newer than 0.0.1-beta.N
        if not (_has_valid_http_url(download_url) or _has_valid_http_url(portable_url)):
            return False, "no_installable_asset"

    return True, "update_available"


def load_installed_version_info() -> dict[str, Any]:
    """Load current app version and release channel from ``engine/version.json`` + env."""
    version_file = state_paths.engine_root() / "version.json"
    info: dict[str, Any] = {
        "name": "boss-hosting-desktop",
        "version": APP_VERSION,
        "channel": DEFAULT_RELEASE_CHANNEL,
        "epoch": 2,
        "updated_at": "",
    }
    if version_file.is_file():
        try:
            data = json.loads(version_file.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                info["name"] = str(data.get("name") or info["name"])
                info["version"] = str(data.get("version") or info["version"])
                info["channel"] = infer_release_channel(
                    info["version"],
                    explicit_channel=str(data.get("channel") or ""),
                )
                info["epoch"] = _parse_epoch(data.get("epoch")) or 2
                info["updated_at"] = str(data.get("updated_at") or "")
        except (OSError, ValueError):
            pass

    env_channel = (os.environ.get("BOSS_HOSTING_RELEASE_CHANNEL") or "").strip().lower()
    if env_channel in ("stable", "beta"):
        info["channel"] = env_channel
    return info


def detect_install_layout(install_dir: Path | str | None = None) -> dict[str, Any]:
    """Determine whether the desktop host is running as portable or installed NSIS."""
    if install_dir is not None:
        root = Path(install_dir).resolve()
    else:
        # Engine lives at <install_root>/engine -> check parent for boss-hosting-desktop.exe
        root = state_paths.engine_root().parent.resolve()

    exe_path = root / "boss-hosting-desktop.exe"
    has_engine = (root / "engine" / "hosting_sidecar" / "server.py").is_file()
    has_uninstaller = (root / "uninstall.exe").is_file() or (root / "Uninstall.exe").is_file()
    has_runtime = (root / "runtime" / "python" / "python.exe").is_file()

    if exe_path.is_file() and has_engine and not has_uninstaller:
        mode = "portable"
    elif has_uninstaller:
        mode = "installed"
    elif has_engine:
        mode = "portable"
    else:
        mode = "installed"

    return {
        "install_mode": mode,
        "install_dir": str(root),
        "exe_path": str(exe_path),
        "has_bundled_runtime": has_runtime,
    }


def compute_file_sha256(file_path: Path | str) -> str:
    with Path(file_path).open("rb") as fh:
        return _stream_sha256(fh)


def _stream_sha256(stream: BinaryIO) -> str:
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(65536), b""):
        h.update(chunk)
    return h.hexdigest()


def verify_file_sha256(file_path: Path | str, expected_sha256: str) -> str:
    """Verify downloaded file SHA-256; raises ``UpdateError`` on mismatch."""
    expected = str(expected_sha256 or "").strip().lower()
    m = _SHA256_RE.search(expected)
    if not m:
        raise UpdateError("更新包缺少有效的 SHA-256 校验值", code="missing_sha256")
    expected_hex = m.group(1).lower()
    actual_hex = compute_file_sha256(file_path)
    if actual_hex != expected_hex:
        raise UpdateError(
            f"更新包 SHA-256 校验失败（预期 {expected_hex[:12]}…，实际 {actual_hex[:12]}…）",
            code="sha256_mismatch",
        )
    return actual_hex


def safe_extract_zip(zip_path: Path | str | BinaryIO, target_dir: Path | str) -> list[str]:
    """Extract ZIP archive into ``target_dir`` with strict Zip-Slip path traversal protection."""
    dest_root = Path(target_dir).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    with ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            name = member.filename.replace("\\", "/")
            if not name or name.startswith("/") or ".." in Path(name).parts:
                raise UpdateError(f"更新包包含非法路径：{member.filename}", code="unsafe_zip_entry")
            dest_path = (dest_root / name).resolve()
            if not dest_path.is_relative_to(dest_root):
                raise UpdateError(f"更新包路径越界：{member.filename}", code="unsafe_zip_entry")
            if member.is_dir():
                dest_path.mkdir(parents=True, exist_ok=True)
            else:
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src, dest_path.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                extracted.append(name)
    return extracted


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def requires_pair_preflight(version: str) -> bool:
    return parse_version(version) is not None and compare_versions(version, PAIR_PREFLIGHT_MIN_VERSION) >= 0


def generate_portable_apply_scripts(
    *,
    staged_dir: Path | str,
    install_dir: Path | str,
    target_version: str,
    wait_pids: list[int] | None = None,
    relaunch_exe_name: str = "boss-hosting-desktop.exe",
    script_dir: Path | str | None = None,
    archive: Path | str | None = None,
    trusted_sha256: str = "",
    previous_host_sha256: str = "",
    previous_engine_hashes: dict[str, str] | None = None,
) -> dict[str, str]:
    """Generate safe Windows PowerShell + CMD updater scripts for portable hot-swap.

    Why an external script: Windows locks running ``boss-hosting-desktop.exe``.
    The script waits for the host & sidecar processes to exit cleanly, replaces
    ``boss-hosting-desktop.exe`` and ``engine/`` from the verified staged directory
    while **preserving ``runtime/``** (bundled Python runtime) and user data, then
    relaunches the updated executable.
    """
    staged = Path(staged_dir).resolve()
    install = Path(install_dir).resolve()
    target_version = target_version.strip().removeprefix("v")
    if parse_version(target_version) is None:
        raise UpdateError("便携更新目标版本无效", code="invalid_target_version")
    preflight = requires_pair_preflight(target_version)
    if preflight:
        if archive is None or not _SHA256_RE.fullmatch(trusted_sha256):
            raise UpdateError("便携更新缺少可信发行包及摘要", code="untrusted_portable_release")
        if staged.is_relative_to(install) or install.is_relative_to(staged):
            raise UpdateError("预检暂存目录须与安装目录隔离", code="unsafe_portable_staging")
        with Path(archive).open("rb") as stream:
            if _stream_sha256(stream) != trusted_sha256.lower():
                raise UpdateError("便携更新包与可信发行摘要不符", code="sha256_mismatch")
            stream.seek(0)
            staged.mkdir()
            safe_extract_zip(stream, staged)
    staged_exe = staged / relaunch_exe_name
    staged_engine = staged / "engine"
    if (
        not staged_exe.is_file()
        or staged_exe.stat().st_size == 0
        or not (staged_engine / "hosting_sidecar" / "server.py").is_file()
    ):
        raise UpdateError("便携更新包缺少完整宿主或引擎", code="incomplete_portable_payload")
    hash_root = staged if preflight else staged_engine
    file_hashes = {
        path.relative_to(staged).as_posix(): compute_file_sha256(path)
        for path in sorted(hash_root.rglob("*")) if path.is_file()
    }
    engine_hashes = [
        {"path": path.removeprefix("engine/"), "sha256": digest}
        for path, digest in file_hashes.items() if path.startswith("engine/")
    ]
    stage_hashes = [
        {"path": path, "sha256": digest} for path, digest in file_hashes.items()
    ] if preflight else []
    host_hash = file_hashes[relaunch_exe_name] if preflight else compute_file_sha256(staged_exe)
    previous_files = [{"path": path, "sha256": digest} for path, digest in (previous_engine_hashes or {}).items()]
    # Older hosts do not understand the verify-only switch. Grant that exemption
    # only to the exact legacy version found at prepare time and matched at apply.
    prepared_source_version = ""
    try:
        installed = json.loads((install / "engine/version.json").read_text(encoding="utf-8-sig"))
        version = installed["version"]
        if parse_version(version) and version not in LEGACY_PRE_RESET_VERSIONS:
            prepared_source_version = version
    except (OSError, KeyError, ValueError, TypeError):
        # The deployed engine can still identify its own build while version.json
        # is locked. At apply time both the PE and engine must match this value.
        prepared_source_version = APP_VERSION
    legacy_host = prepared_source_version if not requires_pair_preflight(prepared_source_version) else ""
    out_dir = Path(script_dir).resolve() if script_dir is not None else staged.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    ps1_path = out_dir / "apply-portable-update.ps1"
    cmd_path = out_dir / "apply-portable-update.cmd"
    log_path = out_dir / "apply-portable-update.log"

    pid_literals = ",".join(str(int(p)) for p in (wait_pids or []) if int(p) > 0)
    ps1_content = f"""# Boss Hosting Desktop Portable Updater
$ErrorActionPreference = 'Stop'
$StagedDir = {_ps_quote(str(staged))}
$InstallDir = {_ps_quote(str(install))}
$ExeName = {_ps_quote(relaunch_exe_name)}
$TargetVersion = {_ps_quote(target_version)}
$TargetChannel = {_ps_quote(infer_release_channel(target_version))}
$LogPath = {_ps_quote(str(log_path))}
$WaitPids = @({pid_literals})
$HostHash = '{host_hash}'
$PreviousHostHash = {_ps_quote(previous_host_sha256)}
$PreviousFiles = ConvertFrom-Json -InputObject {_ps_quote(json.dumps(previous_files))}
$EngineHashes = ConvertFrom-Json -InputObject {_ps_quote(json.dumps(engine_hashes, ensure_ascii=False))}
$StageHashes = ConvertFrom-Json -InputObject {_ps_quote(json.dumps(stage_hashes, ensure_ascii=False))}
$RunPairPreflight = {'$true' if preflight else '$false'}

function Write-Log($msg) {{
    $ts = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    Add-Content -LiteralPath $LogPath -Value "[$ts] $msg" -Encoding UTF8 -ErrorAction Continue
}}

Write-Log "Starting portable update to v$TargetVersion"
foreach ($procId in $WaitPids) {{
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {{
        $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if (-not $p) {{ break }}
        Start-Sleep -Milliseconds 300
    }}
    if (Get-Process -Id $procId -ErrorAction SilentlyContinue) {{
        $message = "Portable update aborted: process $procId is still running. Close it before retrying."
        Write-Log $message
        throw $message
    }}
}}
# Also wait for any remaining host EXE in InstallDir to release file lock
$targetExe = Join-Path $InstallDir $ExeName
$lockDeadline = (Get-Date).AddSeconds(20)
while ((Get-Date) -lt $lockDeadline) {{
    $running = Get-Process -Name ([System.IO.Path]::GetFileNameWithoutExtension($ExeName)) -ErrorAction SilentlyContinue | Where-Object {{
        try {{ $_.Path -eq $targetExe }} catch {{ $false }}
    }}
    if (-not $running) {{ break }}
    Start-Sleep -Milliseconds 350
}}
if ($running) {{
    $message = 'Portable update aborted: host is still running. Close it before retrying.'
    Write-Log $message
    throw $message
}}

$targetEngine = Join-Path $InstallDir 'engine'
$work = Join-Path $InstallDir '.portable-update'
$pending = Join-Path $work 'pending'
$recovery = Join-Path $work 'RECOVERY.txt'
$nextExe = Join-Path $work 'next.exe'
$nextEngine = Join-Path $work 'next-engine'
$backupExe = Join-Path $work 'previous.exe'
$backupEngine = Join-Path $work 'previous-engine'
$saved = $null
$recoveredJournal = $false

function Get-Digest($path) {{
    if ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {{ throw "Unexpected file reparse point." }}
    # A Windows PowerShell child can inherit pwsh's incompatible Utility module.
    $stream = [IO.File]::OpenRead($path)
    try {{
        $sha256 = [Security.Cryptography.SHA256]::Create()
        try {{
            $actual = [BitConverter]::ToString($sha256.ComputeHash($stream)).Replace('-', '')
        }} finally {{
            $sha256.Dispose()
        }}
    }} finally {{
        $stream.Dispose()
    }}
    return $actual
}}

function Assert-Hash($path, $expected) {{
    if ((Get-Digest $path) -ne $expected) {{
        throw "Portable update payload hash mismatch: $path"
    }}
}}

function Assert-TargetVersion($exe, $engine) {{
    $hostVersion = [Diagnostics.FileVersionInfo]::GetVersionInfo($exe).ProductVersion
    $engineVersion = Get-Content -LiteralPath (Join-Path $engine 'version.json') -Raw | ConvertFrom-Json
    $engineUpdater = Get-Content -LiteralPath (Join-Path $engine 'updater.py') -Raw
    $appVersion = [regex]::Match($engineUpdater, '(?m)^APP_VERSION = "([^"]+)"\\r?$').Groups[1].Value
    if ($hostVersion -cne $TargetVersion -or $engineVersion.version -cne $TargetVersion -or
        $appVersion -cne $TargetVersion -or $engineVersion.name -cne 'boss-hosting-desktop' -or
        $engineVersion.channel -cne $TargetChannel -or $engineVersion.epoch -ne 2) {{
        throw "Portable update component version mismatch for $TargetChannel v${{TargetVersion}}: host='$hostVersion', engine='$($engineVersion.version)', updater='$appVersion'."
    }}
}}

function Invoke-PairPreflight {{
    $entries = @(Get-Item -LiteralPath $StagedDir -Force) + @(Get-ChildItem -LiteralPath $StagedDir -Recurse -Force)
    if ($entries | Where-Object {{ $_.Attributes -band [IO.FileAttributes]::ReparsePoint }}) {{
        throw 'Portable preflight payload contains a reparse point.'
    }}
    if (@($entries | Where-Object {{ -not $_.PSIsContainer }}).Count -ne @($StageHashes).Count) {{
        throw 'Portable preflight payload file count mismatch.'
    }}
    foreach ($entry in $StageHashes) {{
        Assert-Hash (Join-Path $StagedDir $entry.path) $entry.sha256
    }}
    Assert-TargetVersion (Join-Path $StagedDir $ExeName) (Join-Path $StagedDir 'engine')
    Invoke-HostCheck $StagedDir 'staged payload'
}}

function Invoke-HostCheck($directory, $description) {{
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = Join-Path $directory $ExeName
    $start.WorkingDirectory = $directory
    $start.Arguments = '--verify-installed-pair'
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $process = [Diagnostics.Process]::Start($start)
    try {{
        if (-not $process.WaitForExit({PAIR_PREFLIGHT_TIMEOUT_MS})) {{
            if (-not $process.HasExited) {{ $process.Kill() }}
            throw 'Portable host pair preflight timed out.'
        }}
        if ($process.ExitCode -ne 0) {{
            throw "Portable host pair preflight rejected the $description (exit $($process.ExitCode))."
        }}
    }} finally {{
        $process.Dispose()
    }}
}}

# The filesystem provider's Move-Item falls back to moving children individually on
# Windows sharing violations. These same-volume renames either move one name or fail.
function Move-PortableComponent($LiteralPath, $Destination) {{
    if ([IO.Directory]::Exists($LiteralPath)) {{
        [IO.Directory]::Move($LiteralPath, $Destination)
    }} else {{
        [IO.File]::Move($LiteralPath, $Destination)
    }}
}}

function Save-Workspace {{
    $destination = Join-Path $InstallDir ('.portable-backup-' + [guid]::NewGuid().ToString('N'))
    Move-PortableComponent $work $destination
    Write-Log "Retained portable transaction at $destination"
    return $destination
}}

function Get-TreeManifest($root) {{
    $rootItem = Get-Item -LiteralPath $root -Force
    if (-not $rootItem.PSIsContainer -or ($rootItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {{
        throw 'Expected an ordinary engine directory.'
    }}
    foreach ($item in Get-ChildItem -LiteralPath $root -Recurse -Force) {{
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {{ throw 'Unexpected engine reparse point.' }}
        if (-not $item.PSIsContainer) {{
            [pscustomobject]@{{path=$item.FullName.Substring($rootItem.FullName.Length + 1); sha256=(Get-Digest $item.FullName)}}
        }}
    }}
}}

function Assert-Tree($root, $manifest) {{
    $entries = @(Get-TreeManifest $root)
    if ($entries.Count -ne @($manifest).Count) {{ throw 'Engine file set mismatch.' }}
    $expected = @{{}}
    foreach ($entry in $manifest) {{ $expected.Add($entry.path.Replace('/', '\\'), $entry.sha256) }}
    foreach ($entry in $entries) {{
        if ($expected[$entry.path] -ne $entry.sha256) {{ throw 'Engine file set or hash mismatch.' }}
    }}
}}

function Restore-Previous {{
    try {{
        $directories = @('previous-engine','next-engine','failed-engine')
        $files = @('pending','RECOVERY.txt','atomic-v1.json','previous.exe','next.exe','failed.exe')
        foreach ($item in Get-ChildItem -LiteralPath $work -Force) {{
            $allowed = if ($item.PSIsContainer) {{ $directories }} else {{ $files }}
            if ($item.Name -notin $allowed -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {{
                throw 'Unknown or ambiguous recovery material.'
            }}
        }}
        $journal = Get-Content -LiteralPath (Join-Path $work 'atomic-v1.json') -Encoding UTF8 -Raw | ConvertFrom-Json
        if ($journal.install -ne $InstallDir -or -not $journal.hostHash -or -not $journal.files) {{
            throw 'Unknown portable transaction.'
        }}
        # Authenticate both old components before displacing anything. Atomic rename
        # makes each original component indivisible, including during a second recovery.
        $oldExe = if ([IO.File]::Exists($backupExe)) {{ $backupExe }} else {{ $targetExe }}
        $oldEngine = if ([IO.Directory]::Exists($backupEngine)) {{ $backupEngine }} else {{ $targetEngine }}
        Assert-Hash $oldExe $journal.hostHash
        Assert-Tree $oldEngine $journal.files
        if ($oldExe -eq $backupExe -and [IO.File]::Exists($targetExe)) {{
            Assert-Hash $targetExe $journal.nextHostHash
        }}
        if ($oldEngine -eq $backupEngine -and [IO.Directory]::Exists($targetEngine)) {{
            Assert-Tree $targetEngine $journal.nextFiles
        }}
        if ($oldExe -eq $backupExe -and [IO.File]::Exists($targetExe)) {{
            Move-PortableComponent $targetExe (Join-Path $work 'failed.exe')
        }}
        if ($oldEngine -eq $backupEngine) {{
            if ([IO.Directory]::Exists($targetEngine)) {{
                Move-PortableComponent $targetEngine (Join-Path $work 'failed-engine')
            }}
            Move-PortableComponent $backupEngine $targetEngine
        }}
        if ($oldExe -eq $backupExe) {{ Move-PortableComponent $backupExe $targetExe }}
        Assert-InstalledPair
        if (Test-Path -LiteralPath $recovery) {{ Write-Log (Get-Content -LiteralPath $recovery -Raw) }}
        $null = Save-Workspace
    }} catch {{
        $message = "Portable update recovery failed: $_. Do not start the app. Keep $work and both packages. Release file locks and retry this script."
        Write-Log $message
        Set-Content -LiteralPath $recovery -Value $message -Encoding UTF8 -ErrorAction SilentlyContinue
        throw $message
    }}
    Write-Log 'Restored the previous executable and engine.'
}}

function Assert-InstalledEngine {{
    $sidecar = Join-Path $targetEngine 'hosting_sidecar/server.py'
    if (-not (Test-Path -LiteralPath $sidecar -PathType Leaf)) {{
        throw 'The existing portable engine is missing.'
    }}
}}

function Assert-InstalledPair {{
    Assert-InstalledEngine
    if (-not (Test-Path -LiteralPath $targetExe -PathType Leaf)) {{
        throw 'The existing portable executable is missing.'
    }}
}}

$lockPath = Join-Path $InstallDir '.portable-update.lock'
if ($RunPairPreflight) {{
    try {{
        Invoke-PairPreflight
        Write-Log 'Portable host pair preflight passed.'
        if (-not $PreviousHostHash -and -not (Test-Path -LiteralPath $pending) -and -not (Test-Path -LiteralPath $recovery)) {{
            $installedVersion = (Get-Content -LiteralPath (Join-Path $targetEngine 'version.json') -Raw | ConvertFrom-Json).version
            $productVersion = [Diagnostics.FileVersionInfo]::GetVersionInfo($targetExe).ProductVersion
            if (-not $installedVersion -or $productVersion -cne $installedVersion) {{ throw 'Installed portable pair version mismatch.' }}
            $PreviousHostHash = Get-Digest $targetExe
            $PreviousFiles = @(Get-TreeManifest $targetEngine)
            if ($productVersion -cne {_ps_quote(prepared_source_version)} -and
                -not ($productVersion -ceq $TargetVersion -and $PreviousHostHash -eq $HostHash)) {{
                throw 'Cannot establish the installed host version for a verify-only launch. Prepare the update again.'
            }}
            if ($productVersion -cne {_ps_quote(legacy_host)}) {{ Invoke-HostCheck $InstallDir 'installed pair' }}
        }}
    }} catch {{
        Write-Log "Portable update failed: $_"
        throw
    }}
}}
if ((Test-Path -LiteralPath $lockPath) -and
    ((Get-Item -LiteralPath $lockPath -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {{
    throw 'Portable update lock is a reparse point.'
}}
$updateLock = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None')
try {{
    if ($RunPairPreflight -and -not (Test-Path -LiteralPath (Join-Path $InstallDir 'runtime/python/python.exe') -PathType Leaf)) {{
        throw 'The bundled runtime is missing from the existing portable installation.'
    }}
    if (Test-Path -LiteralPath $work) {{
        if ((Get-Item -LiteralPath $work -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {{
            throw "Portable update workspace is a reparse point: $work"
        }}
        if (Test-Path -LiteralPath $pending) {{
            if (-not [IO.File]::Exists((Join-Path $work 'atomic-v1.json'))) {{ throw 'Legacy portable transaction. Keep all files and use the external beta.22 recovery tool.' }}
            Restore-Previous
            $recoveredJournal = $true
        }} elseif ((Test-Path -LiteralPath $recovery) -or (Test-Path -LiteralPath $backupExe) -or
                  (Test-Path -LiteralPath $backupEngine)) {{
            throw "Portable update recovery materials are present without a pending marker. Keep $work for recovery."
        }}
        if ([IO.Directory]::Exists($work)) {{
            if (Get-ChildItem -LiteralPath $work -Force | Where-Object {{ $_.Name -notin 'next.exe','next-engine','atomic-v1.json' }}) {{
                throw 'Unknown files in an incomplete portable transaction. Keep all materials for review.'
            }}
            $null = Save-Workspace
        }}
    }}
    Assert-InstalledPair

    if ($RunPairPreflight -and -not $PreviousHostHash -and -not $recoveredJournal) {{
        throw 'Portable transaction changed while acquiring the update lock. Retry the script.'
    }}
    if ($PreviousHostHash) {{
        if ((Get-Digest $targetExe) -eq $HostHash) {{
            Assert-Tree $targetEngine $EngineHashes
            Write-Log 'Verified target is already installed.'
            return
        }}
        Assert-Hash $targetExe $PreviousHostHash
        Assert-Tree $targetEngine $PreviousFiles
    }}
    $journal = @{{install=$InstallDir; hostHash=(Get-Digest $targetExe); files=@(Get-TreeManifest $targetEngine);
                 nextHostHash=$HostHash; nextFiles=@(foreach ($entry in $EngineHashes) {{ $entry }})}}

    # Stage and check both components on the install volume before moving the installed pair.
    New-Item -Path $work -ItemType Directory | Out-Null
    Copy-Item -LiteralPath (Join-Path $StagedDir $ExeName) -Destination $nextExe
    Copy-Item -LiteralPath (Join-Path $StagedDir 'engine') -Destination $nextEngine -Recurse -Force
    Assert-Hash $nextExe $HostHash
    if (@(Get-ChildItem -LiteralPath $nextEngine -Recurse -File -Force).Count -ne @($EngineHashes).Count) {{
        throw 'Portable update engine file count mismatch.'
    }}
    foreach ($entry in $EngineHashes) {{
        Assert-Hash (Join-Path $nextEngine $entry.path) $entry.sha256
    }}
    Assert-TargetVersion $nextExe $nextEngine

    $journal | ConvertTo-Json -Depth 4 -Compress | Set-Content -LiteralPath (Join-Path $work 'atomic-v1.json') -Encoding UTF8
    New-Item -Path $pending -ItemType File | Out-Null
    try {{
        Move-PortableComponent -LiteralPath $targetExe -Destination $backupExe
        Move-PortableComponent -LiteralPath $targetEngine -Destination $backupEngine
        Move-PortableComponent -LiteralPath $nextEngine -Destination $targetEngine
        Move-PortableComponent -LiteralPath $nextExe -Destination $targetExe
        Write-Log 'Replaced the executable and engine (runtime/ preserved).'
        # Startup checks the install directory for recovery markers. Publish the
        # verified pair before launching, but keep both backups until launch returns.
        $saved = Save-Workspace
        Write-Log "Relaunching $targetExe"
        Start-Process -FilePath $targetExe -WorkingDirectory $InstallDir
    }} catch {{
        Write-Log "Failed to install or launch the portable update: $_"
        if ($saved) {{ Move-PortableComponent $saved $work }}
        Restore-Previous
        throw
    }}
    Write-Log "Portable update to v$TargetVersion finished"
}} catch {{
    Write-Log "Portable update failed: $_"
    throw
}} finally {{
    $updateLock.Dispose()
}}
"""
    ps1_path.write_text(ps1_content, encoding="utf-8-sig")

    cmd_content = (
        "@echo off\r\n"
        "setlocal\r\n"
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0apply-portable-update.ps1"\r\n'
        "exit /b %errorlevel%\r\n"
    )
    cmd_path.write_text(cmd_content, encoding="utf-8")

    return {
        "ps1_path": str(ps1_path),
        "cmd_path": str(cmd_path),
        "log_path": str(log_path),
    }


def _extract_sha256_from_text(text: str) -> str:
    m = _SHA256_RE.search(str(text or ""))
    return m.group(1).lower() if m else ""


class DesktopUpdater:
    """Thread-safe dual-channel desktop updater (cloud /platform + GitHub Releases fallback)."""

    def __init__(
        self,
        *,
        platform_base_url_getter: Callable[[], str] | None = None,
        platform_token_getter: Callable[[], str] | None = None,
        github_repo: str = DEFAULT_GITHUB_REPO,
        github_api_base: str = "https://api.github.com",
        updates_dir: Path | str | None = None,
        install_dir: Path | str | None = None,
        current_version: str | None = None,
        current_channel: str | None = None,
        timeout_seconds: float = DEFAULT_UPDATE_TIMEOUT_SECONDS,
        download_timeout_seconds: float = DEFAULT_DOWNLOAD_TIMEOUT_SECONDS,
        ssl_context: ssl.SSLContext | None = None,
        http_get_json: Callable[[str, dict[str, str], float], Any] | None = None,
        http_get_text: Callable[[str, dict[str, str], float], str] | None = None,
        http_download: Callable[[str, Path, dict[str, str], float, Callable[[int, int], None] | None], None] | None = None,
        process_launcher: Callable[[list[str]], Any] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._download_lock = threading.Lock()
        self._platform_base_url_getter = platform_base_url_getter
        self._platform_token_getter = platform_token_getter
        self.github_repo = github_repo
        self.github_api_base = github_api_base.rstrip("/")
        self._updates_dir = Path(updates_dir) if updates_dir is not None else None
        self._install_dir = Path(install_dir) if install_dir is not None else None
        ver_info = load_installed_version_info()
        self.current_version = str(current_version or ver_info["version"])
        self.current_channel = infer_release_channel(
            self.current_version,
            explicit_channel=str(current_channel or ver_info["channel"]),
        )
        self.timeout_seconds = max(1.0, float(timeout_seconds))
        self.download_timeout_seconds = max(5.0, float(download_timeout_seconds))
        self._ssl_context = ssl_context
        self._http_get_json = http_get_json or self._default_http_get_json
        self._http_get_text = http_get_text or self._default_http_get_text
        self._http_download = http_download or self._default_http_download
        self._use_stream_race = http_download is None
        self._process_launcher = process_launcher or self._default_launch_detached

        self._last_check: dict[str, Any] | None = None
        self._prepared_update: dict[str, Any] | None = None
        self._download_progress: dict[str, Any] = {
            "stage": "idle",
            "percent": 0,
            "downloaded_bytes": 0,
            "total_bytes": 0,
        }

    @property
    def updates_dir(self) -> Path:
        return self._updates_dir if self._updates_dir is not None else state_paths.updates_dir()

    def _default_headers(self, *, auth: bool = False) -> dict[str, str]:
        headers = {
            "User-Agent": f"BossHostingDesktop/{self.current_version}",
            "Accept": "application/json",
        }
        if auth and self._platform_token_getter:
            tok = str(self._platform_token_getter() or "").strip()
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
        return headers

    def _default_http_get_json(self, url: str, headers: dict[str, str], timeout: float) -> Any:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout, context=self._ssl_context) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)

    def _default_http_get_text(self, url: str, headers: dict[str, str], timeout: float) -> str:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout, context=self._ssl_context) as resp:
            if url.startswith("https://") and not resp.geturl().startswith("https://"):
                raise UpdateError("发行摘要必须通过 HTTPS 获取", code="untrusted_portable_release")
            return resp.read().decode("utf-8", errors="replace")

    def _default_http_download(
        self,
        url: str,
        dest: Path,
        headers: dict[str, str],
        timeout: float,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest.with_suffix(dest.suffix + ".part")
        # Resume only this in-flight download. Never append a different response
        # or carry bytes across routes. SHA-256 remains mandatory before staging.
        total = downloaded = 0
        etag = ""
        try:
            attempts = 1 if urllib.parse.urlsplit(url).hostname in INSTALLER_MIRRORS else 3
            for attempt in range(attempts):
                request_headers = {**headers, "Accept-Encoding": "identity"}
                if downloaded and total:
                    request_headers["Range"] = f"bytes={downloaded}-"
                    if etag:
                        request_headers["If-Range"] = etag
                req = urllib.request.Request(url, headers=request_headers, method="GET")
                try:
                    with urllib.request.urlopen(req, timeout=min(45., timeout), context=self._ssl_context) as resp:
                        if url.startswith("https://") and not resp.geturl().startswith("https://"):
                            raise UpdateError("下载地址未保持 HTTPS", code="untrusted_download")
                        length = int(resp.headers.get("Content-Length") or 0)
                        received_tag = resp.headers.get("ETag", "")
                        if resp.status == 206:
                            expected_range = f"bytes {downloaded}-{total - 1}/{total}"
                            if (not downloaded or not total or resp.headers.get("Content-Range") != expected_range
                                    or (length and downloaded + length != total)
                                    or (etag and received_tag and received_tag != etag)):
                                raise UpdateError("续传范围或文件版本不匹配", code="invalid_content_range")
                        elif resp.status == 200:
                            total, downloaded = length, 0
                            etag = received_tag if not received_tag.startswith("W/") else ""
                        else:
                            raise UpdateError("下载响应状态异常", code="download_failed")
                        with tmp_path.open("ab" if downloaded else "wb") as fh:
                            while True:
                                chunk = resp.read(65536)
                                if not chunk:
                                    break
                                fh.write(chunk)
                                downloaded += len(chunk)
                                if total and downloaded > total:
                                    raise UpdateError("下载长度超出清单", code="invalid_content_range")
                                if on_progress is not None:
                                    on_progress(downloaded, total)
                        if total and downloaded != total:
                            raise http.client.IncompleteRead(b"", total - downloaded)
                    break
                except urllib.error.HTTPError as exc:
                    if attempt + 1 == attempts or exc.code not in (408, 502, 503, 504):
                        raise
                except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead):
                    if attempt + 1 == attempts:
                        raise
                time.sleep(.4 * (attempt + 1))
            os.replace(tmp_path, dest)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    @staticmethod
    def _default_launch_detached(cmd: list[str]) -> Any:
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        if os.name == "nt":
            # A detached console alone does not escape the sidecar's kill-on-close job.
            # If Windows refuses breakaway, surface the launch error and keep the host open.
            flags = subprocess.CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NEW_PROCESS_GROUP
            if Path(cmd[0]).name.lower() == "cmd.exe":
                flags |= subprocess.CREATE_NO_WINDOW
            else:
                startup = subprocess.STARTUPINFO()
                startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startup.wShowWindow = 1  # SW_SHOWNORMAL for the NSIS progress window
                kwargs["startupinfo"] = startup
            kwargs["creationflags"] = flags
        return subprocess.Popen(cmd, **kwargs)

    # ------------------------------------------------------------------ Query Sources

    def _query_platform_latest(self, requested_channel: str) -> dict[str, Any]:
        base = (self._platform_base_url_getter() if self._platform_base_url_getter else "").strip().rstrip("/")
        if not base:
            raise UpdateError("platform_base_url_missing", code="platform_unreachable")
        query = urllib.parse.urlencode({
            "channel": requested_channel,
            "current_version": self.current_version,
        })
        url = f"{base}/api/v1/desktop/updates/latest?{query}"
        data = self._http_get_json(url, self._default_headers(auth=True), self.timeout_seconds)
        if not isinstance(data, dict):
            raise UpdateError("invalid_platform_update_response", code="invalid_response")
        return data

    def _query_github_releases_fallback(self, requested_channel: str) -> dict[str, Any]:
        stable = requested_channel == "stable"
        url = f"{self.github_api_base}/repos/{self.github_repo}/releases" + ("/latest" if stable else "?per_page=15")
        headers = self._default_headers(auth=False)
        headers["Accept"] = "application/vnd.github+json"
        raw_list = self._http_get_json(url, headers, self.timeout_seconds)
        if stable and isinstance(raw_list, dict) and raw_list.get("tag_name"):
            raw_list = [raw_list]
        if not isinstance(raw_list, list):
            raise UpdateError("invalid_github_releases_response", code="invalid_response")

        best_candidate: dict[str, Any] | None = None
        best_version = ""
        ignored_legacy = ""

        for rel in raw_list:
            if not isinstance(rel, dict) or rel.get("draft"):
                continue
            tag = str(rel.get("tag_name") or "").strip()
            parsed = parse_version(tag)
            if parsed is None:
                continue
            prerelease = bool(rel.get("prerelease")) or parsed.is_prerelease
            rel_channel = "beta" if prerelease else "stable"
            published_at = str(rel.get("published_at") or "").strip()

            if requested_channel == "stable" and prerelease:
                continue
            assets = rel.get("assets") if isinstance(rel.get("assets"), list) else []
            installer_digest = ""
            installer_size = portable_size = 0
            installer_url = ""
            portable_url = ""
            installer_sha_url = ""
            portable_sha_url = ""
            manifest_epoch: Any = None
            manifest_sha = ""
            for asset in assets:
                if not isinstance(asset, dict):
                    continue
                aname = str(asset.get("name") or "")
                aurl = str(asset.get("browser_download_url") or "")
                low = aname.lower()
                if low.endswith(".exe") and "setup" in low:
                    installer_url = aurl
                    installer_size = asset.get("size")
                    installer_digest = _extract_sha256_from_text(str(asset.get("digest") or "").removeprefix("sha256:"))
                elif low.endswith(".exe.sha256") and "setup" in low:
                    installer_sha_url = aurl
                elif low.endswith("portable.zip"):
                    portable_url = aurl
                    portable_size = asset.get("size")
                elif low.endswith("portable.zip.sha256"):
                    portable_sha_url = aurl
                elif low == "release-manifest.json" and aurl and not installer_digest and compare_versions(parsed.normalized, self.current_version) > 0:
                    try:
                        mdata = self._http_get_json(aurl, self._default_headers(auth=False), min(self.timeout_seconds, 4.0))
                        if isinstance(mdata, dict):
                            manifest_epoch = mdata.get("epoch")
                            manifest_sha = str(mdata.get("installer_sha256") or "")
                    except Exception:
                        pass

            eligible, reason = is_candidate_eligible(
                current_version=self.current_version,
                candidate_version=parsed.normalized,
                requested_channel=requested_channel,
                candidate_channel=rel_channel,
                prerelease=prerelease,
                published_at=published_at,
                sha256=manifest_sha,
                manifest_epoch=manifest_epoch,
                download_url=installer_url,
                portable_url=portable_url,
            )
            if reason == "ignored_legacy_v010":
                ignored_legacy = parsed.normalized
                continue
            if not eligible:
                continue

            if not best_version or compare_versions(best_version, parsed.normalized) < 0:
                best_version = parsed.normalized
                best_candidate = {
                    "latest_version": parsed.normalized,
                    "channel": rel_channel,
                    "download_url": installer_url,
                    "installer_size": installer_size,
                    "portable_size": portable_size,
                    "portable_url": portable_url,
                    "installer_sha256_url": installer_sha_url,
                    "portable_sha256_url": portable_sha_url,
                    "sha256": installer_digest or manifest_sha,
                    "release_notes": str(rel.get("body") or ""),
                    "published_at": published_at,
                    "epoch": manifest_epoch,
                    "source": "github_releases",
                }

        if best_candidate is None:
            return {
                "has_update": False,
                "latest_version": self.current_version,
                "channel": requested_channel,
                "ignored_legacy_version": ignored_legacy,
                "source": "github_releases",
            }
        return {"has_update": True, **best_candidate}

    # ------------------------------------------------------------------ Public API

    def status(self) -> dict[str, Any]:
        layout = detect_install_layout(self._install_dir)
        with self._lock:
            return {
                "ok": True,
                "current_version": self.current_version,
                "current_channel": self.current_channel,
                "install_mode": layout["install_mode"],
                "install_dir": layout["install_dir"],
                "last_check": dict(self._last_check) if self._last_check else None,
                "prepared_update": dict(self._prepared_update) if self._prepared_update else None,
                "download_progress": dict(self._download_progress),
            }

    def check_for_updates(self, *, check_beta_updates: bool = False) -> dict[str, Any]:
        """Check the platform. Only beta users may query GitHub directly."""
        requested_channel = "beta" if bool(check_beta_updates) else "stable"
        layout = detect_install_layout(self._install_dir)
        raw: dict[str, Any] | None = None
        source = "platform_api"
        platform_err = ""

        try:
            raw = self._query_platform_latest(requested_channel)
            source = str(raw.get("source") or "platform_api")
            if source == "github_releases":
                source = "platform_api"
        except Exception as exc:
            platform_err = str(exc)
            message = "检查更新失败（云端平台暂不可达）"
            if check_beta_updates:
                try:
                    raw = self._query_github_releases_fallback(requested_channel)
                    source = "github_releases"
                except Exception as gh_exc:
                    platform_err += f"; github={gh_exc}"
                    message = "检查更新失败（云端平台与 GitHub 均暂不可达）"
            if raw is None:
                err_result = {
                    "ok": False,
                    "checked": True,
                    "current_version": self.current_version,
                    "current_channel": self.current_channel,
                    "requested_channel": requested_channel,
                    "check_beta_updates": bool(check_beta_updates),
                    "has_update": False,
                    "ignored_legacy_version": "",
                    "latest_version": self.current_version,
                    "target_channel": requested_channel,
                    "download_url": "",
                    "portable_url": "",
                    "sha256": "",
                    "release_notes": "",
                    "published_at": "",
                    "source": "none",
                    "install_mode": layout["install_mode"],
                    "status": "error",
                    "error": f"platform={platform_err}",
                    "message": message,
                    "checked_at": time.strftime("%H:%M:%S"),
                }
                with self._lock:
                    self._last_check = err_result
                return err_result

        cand_ver = str(raw.get("latest_version") or raw.get("version") or "").strip()
        cand_channel = str(raw.get("channel") or "").strip().lower()
        download_url = str(raw.get("download_url") or "").strip()
        portable_url = str(raw.get("portable_url") or "").strip()
        sha256 = str(raw.get("sha256") or raw.get("portable_sha256") or raw.get("installer_sha256") or "").strip().lower()
        published_at = str(raw.get("published_at") or "").strip()
        release_notes = str(raw.get("release_notes") or "").strip()
        manifest_epoch = raw.get("epoch") or raw.get("manifest_epoch")
        ignored_legacy = str(raw.get("ignored_legacy_version") or "")

        eligible = False
        reason = "up_to_date"
        if cand_ver:
            eligible, reason = is_candidate_eligible(
                current_version=self.current_version,
                candidate_version=cand_ver,
                requested_channel=requested_channel,
                candidate_channel=cand_channel,
                prerelease=(cand_channel == "beta"),
                published_at=published_at,
                sha256=sha256,
                manifest_epoch=manifest_epoch,
                download_url=download_url,
                portable_url=portable_url,
                require_installable_asset=True,
            )
            if reason == "ignored_legacy_v010":
                ignored_legacy = cand_ver

        # If platform API returned the legacy v0.1.0 archive or an empty-asset placeholder,
        # try GitHub Releases fallback in case a real installable build already exists.
        if check_beta_updates and source == "platform_api" and reason in ("ignored_legacy_v010", "no_installable_asset"):
            try:
                gh_raw = self._query_github_releases_fallback(requested_channel)
                gh_dl = str(gh_raw.get("download_url") or "")
                gh_port = str(gh_raw.get("portable_url") or "")
                if (
                    gh_raw.get("has_update")
                    and gh_raw.get("latest_version")
                    and (not eligible or compare_versions(cand_ver, gh_raw["latest_version"]) < 0)
                    and (_has_valid_http_url(gh_dl) or _has_valid_http_url(gh_port))
                ):
                    raw = gh_raw
                    source = "github_releases"
                    cand_ver = str(raw.get("latest_version") or "")
                    cand_channel = str(raw.get("channel") or requested_channel)
                    download_url = gh_dl
                    portable_url = gh_port
                    sha256 = str(raw.get("sha256") or "")
                    published_at = str(raw.get("published_at") or "")
                    release_notes = str(raw.get("release_notes") or "")
                    eligible = True
                    reason = "update_available"
            except Exception:
                pass

        resolved_target_channel = infer_release_channel(
            cand_ver or self.current_version,
            explicit_channel=cand_channel or requested_channel,
        )
        if eligible:
            ch_label = "测试版 Beta" if resolved_target_channel == "beta" else "正式版"
            msg = f"发现新版本 v{cand_ver}（{ch_label}），可自动下载校验并热更新"
            status_str = "update_available"
        elif ignored_legacy:
            msg = f"当前已是最新版本 v{self.current_version}（已自动忽略历史归档版本 v{ignored_legacy}）"
            status_str = "up_to_date"
        else:
            ch_label = "正式版 + Beta" if requested_channel == "beta" else "正式版"
            msg = f"当前已是最新{ch_label} v{self.current_version}"
            status_str = "up_to_date"

        use_zip = bool(portable_url and (layout["install_mode"] == "portable" or not download_url))
        size = raw.get("portable_size" if use_zip else "installer_size")
        result: dict[str, Any] = {
            "ok": True,
            "checked": True,
            "package_bytes": size if eligible and type(size) is int and size > 0 else 0,
            "current_version": self.current_version,
            "current_channel": self.current_channel,
            "requested_channel": requested_channel,
            "check_beta_updates": bool(check_beta_updates),
            "has_update": bool(eligible),
            "reason": reason,
            "ignored_legacy_version": ignored_legacy,
            "latest_version": cand_ver if eligible else self.current_version,
            "target_channel": resolved_target_channel if eligible else self.current_channel,
            "download_url": download_url if eligible else "",
            "portable_url": portable_url if eligible else "",
            "sha256": sha256 if eligible else "",
            "installer_sha256_url": str(raw.get("installer_sha256_url") or "") if eligible else "",
            "portable_sha256_url": str(raw.get("portable_sha256_url") or "") if eligible else "",
            "release_notes": release_notes if eligible else "",
            "published_at": published_at if eligible else "",
            "source": source,
            "install_mode": layout["install_mode"],
            "status": status_str,
            "message": msg,
            "checked_at": time.strftime("%H:%M:%S"),
        }
        result["alternate_download_available"] = bool(self._alternate_installer_url(result))
        with self._lock:
            self._last_check = dict(result)
        return result

    def _resolve_expected_sha256(self, update_info: dict[str, Any], artifact_url: str, *, is_portable: bool) -> str:
        if not is_portable and update_info.get("source") in ("github_releases", "database", "platform_api"):
            digest = _extract_sha256_from_text(str(update_info.get("sha256") or ""))
            if digest:
                return digest
        # 1) Try sidecar .sha256 URL matching the exact chosen artifact first
        sidecar_url = (
            str(update_info.get("portable_sha256_url") or "")
            if is_portable
            else str(update_info.get("installer_sha256_url") or "")
        ).strip()
        if not sidecar_url and artifact_url:
            sidecar_url = f"{artifact_url}.sha256"
        if sidecar_url:
            try:
                text = self._http_get_text(sidecar_url, self._default_headers(auth=False), min(self.timeout_seconds, 6.0))
                parsed_hash = _extract_sha256_from_text(text)
                if parsed_hash:
                    return parsed_hash
            except Exception:
                pass
        # 2) Fall back to explicit sha256 field in manifest/API response
        return _extract_sha256_from_text(str(update_info.get("sha256") or ""))

    def official_portable_sha256(self, version: str) -> str:
        """Get the exact portable ZIP digest from the project's GitHub release."""
        version = version.strip().removeprefix("v")
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?", version):
            raise UpdateError("便携更新目标版本无效", code="invalid_target_version")
        name = f"BossHostingDesktop-{version}-win64-portable.zip"
        url = f"https://github.com/{DEFAULT_GITHUB_REPO}/releases/download/v{version}/{name}.sha256"
        try:
            text = self._http_get_text(url, self._default_headers(), min(self.timeout_seconds, 6.0))
        except Exception as exc:
            raise UpdateError("无法获取官方便携发行摘要", code="untrusted_portable_release") from exc
        match = re.fullmatch(r"([a-fA-F0-9]{64})[ \t]+" + re.escape(name), text.strip())
        if match is None:
            raise UpdateError("官方发行摘要与便携包文件名不符", code="untrusted_portable_release")
        return match.group(1).lower()

    def _alternate_installer_url(self, info: dict[str, Any]) -> str:
        """Only the public, versioned installer. No arbitrary URLs, tokens or portable substitutions."""
        version = str(info.get("latest_version") or "")
        if (not info.get("has_update") or info.get("target_channel") != "stable"
                or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
                or compare_versions(version, self.current_version) <= 0
                or not re.fullmatch(r"[0-9a-fA-F]{64}", str(info.get("sha256") or ""))
                or (info.get("install_mode") == "portable" and info.get("portable_url"))):
            return ""
        name = f"BossHostingDesktop-Setup-{version}-x64.exe"
        url = urllib.parse.urlsplit(str(info.get("download_url") or ""))
        if url.scheme != "https" or url.path.rsplit("/", 1)[-1] != name:
            return ""
        return f"https://gh-proxy.com/https://github.com/{DEFAULT_GITHUB_REPO}/releases/download/v{version}/{name}"

    def _read_mirror(self):
        # Never use a cached URL. Only choose among this release's public URLs.
        path = self.updates_dir / "preferred-mirror.json"
        try:
            with path.open("rb") as f:
                data = json.loads(f.read(512))
            host, rate = data["host"], data["bytes_per_second"]
            if host in INSTALLER_MIRRORS and type(rate) is int and 0 < rate < 2**40:
                return host, rate
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            pass
        return None, 0

    def _save_mirror(self, host, rate=0):
        path = self.updates_dir / "preferred-mirror.json"
        tmp = None
        try:
            if host is None:
                path.unlink(missing_ok=True)
            elif host in INSTALLER_MIRRORS:
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                    tmp = Path(f.name)
                    f.write(json.dumps({"host": host, "bytes_per_second": max(1, int(rate))}).encode())
                os.replace(tmp, path)
        except OSError:
            # Preference storage is optional, even on read-only or locked state.
            if tmp:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _download_installer(self, urls, dest, expected_sha, progress):
        """Race trusted public asset paths. Only the selected stream writes to .part."""
        timeout = min(8., self.download_timeout_seconds)
        remaining = list(urls)
        part = dest.with_suffix(dest.suffix + ".part")
        preferred, previous_rate = self._read_mirror()
        first = next((u for u in remaining if urllib.parse.urlsplit(u).hostname == preferred), None)
        active = None
        if first:
            active = _InstallerRace([first], self._ssl_context, timeout).take()
            if not active:
                self._save_mirror(None)
                remaining.remove(first)
        while remaining or active:
            if not active:
                mirrors = [u for u in remaining if urllib.parse.urlsplit(u).hostname in INSTALLER_MIRRORS]
                batch = mirrors or remaining
                active = _InstallerRace(batch, self._ssl_context, timeout).take()
                if not active:
                    remaining = [u for u in remaining if u not in batch]
                    continue
            stream, active = active, None
            remaining.remove(stream.url)
            host = urllib.parse.urlsplit(stream.url).hostname
            slow_rate = max(_SLOW_RATE, previous_rate / 3) if host == preferred else _SLOW_RATE
            challenge = None
            completed = False
            try:
                with stream.response as response, part.open("wb") as fh:
                    total = stream.total
                    progress(stream.url, "downloading", 0, total)
                    fh.write(stream.prefix)
                    downloaded = checkpoint = len(stream.prefix)
                    since = retry_after = transfer_start = time.monotonic()
                    while True:
                        chunk = response.read1(65536)
                        if not chunk:
                            break
                        fh.write(chunk)
                        downloaded += len(chunk)
                        if total and downloaded > total:
                            raise http.client.IncompleteRead(b"")
                        progress(stream.url, "downloading", downloaded, total)
                        now = time.monotonic()
                        if challenge and challenge.finished():
                            candidate = challenge.take()
                            challenge = None
                            rate = (downloaded - checkpoint) / max(.001, now - since)
                            if candidate:
                                if (_worth_switching(rate, candidate.rate, downloaded, total)
                                        and rate < slow_rate):
                                    active = candidate
                                    break
                                candidate.response.close()
                            retry_after = now + _RECHECK_INTERVAL
                            since, checkpoint = now, downloaded
                        elif not challenge and now - since >= _SLOW_WINDOW:
                            rate = (downloaded - checkpoint) / (now - since)
                            if (remaining and now >= retry_after and rate < slow_rate
                                    and (not total or total - downloaded > 3 * rate)):
                                challenge = _InstallerRace(remaining, self._ssl_context, timeout)
                            else:
                                since, checkpoint = now, downloaded
                if active:
                    continue
                if total and downloaded != total:
                    continue
                duration = time.monotonic() - transfer_start + len(stream.prefix) / max(1., stream.rate)
                progress(stream.url, "verifying", downloaded, downloaded)
                verified = verify_file_sha256(part, expected_sha)
                os.replace(part, dest)
                completed = True
                self._save_mirror(host, downloaded / max(.001, duration))
                return verified
            except (urllib.error.URLError, ConnectionError, TimeoutError, ssl.SSLError,
                    http.client.HTTPException):
                continue
            except UpdateError as exc:
                if exc.code != "sha256_mismatch":
                    raise
            finally:
                if not completed and host == preferred:
                    self._save_mirror(None)
                if challenge:
                    challenge.cancel()
                part.unlink(missing_ok=True)
        # Preserve same-origin Range resume and retries on the original source
        # when all ordinary GETs failed or finished with invalid content.
        return None

    def download_and_prepare_update(
        self,
        update_info: dict[str, Any] | None = None,
        *,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        wait_pids: list[int] | None = None,
        use_alternate: bool = False,
    ) -> dict[str, Any]:
        # Settings and the independent update window can be open at the same time.
        if not self._download_lock.acquire(blocking=False):
            raise UpdateError("更新包正在下载，请稍候", code="download_in_progress")
        try:
            if use_alternate:
                with self._lock:
                    checked = dict(self._last_check or {})
                if (not self._alternate_installer_url(checked) or
                        (update_info is not None and update_info.get("latest_version") != checked.get("latest_version"))):
                    raise UpdateError("备用下载不可用，请重新检查更新", code="alternate_unavailable")
                # Use only the trusted cached feed, including its SHA-256, never client-provided metadata.
                update_info = checked
            return self._prepare_download(update_info, on_progress=on_progress, wait_pids=wait_pids,
                                          use_alternate=use_alternate)
        finally:
            self._download_lock.release()

    def _prepare_download(
        self,
        update_info: dict[str, Any] | None = None,
        *,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        wait_pids: list[int] | None = None,
        use_alternate: bool = False,
    ) -> dict[str, Any]:
        """Download the update package, verify SHA-256, and stage safe hot-update files."""
        info = dict(update_info) if update_info is not None else (dict(self._last_check) if self._last_check else {})
        if not info.get("has_update"):
            raise UpdateError("当前没有可下载的新版本", code="no_update_available")

        target_version = str(info.get("latest_version") or "").strip()
        if is_legacy_archived_release(
            target_version,
            published_at=str(info.get("published_at") or ""),
            sha256=str(info.get("sha256") or ""),
            download_url=str(info.get("download_url") or ""),
            portable_url=str(info.get("portable_url") or ""),
        ):
            raise UpdateError("已阻止回退到历史归档版本 v0.1.0", code="blocked_legacy_rollback")

        layout = detect_install_layout(self._install_dir)
        install_mode = layout["install_mode"]
        portable_url = str(info.get("portable_url") or "").strip()
        installer_url = str(info.get("download_url") or "").strip()

        if install_mode == "portable" and portable_url:
            artifact_url = portable_url
            is_portable_pkg = True
        elif installer_url:
            artifact_url = installer_url
            is_portable_pkg = installer_url.lower().endswith(".zip")
        elif portable_url:
            artifact_url = portable_url
            is_portable_pkg = True
        else:
            raise UpdateError("更新清单中缺少有效下载地址", code="missing_download_url")

        if use_alternate:
            alternate = self._alternate_installer_url(info)
            if is_portable_pkg or not alternate:
                raise UpdateError("此版本不提供备用下载，请使用原下载按钮", code="alternate_unavailable")
            artifact_url = alternate

        pair_preflight = is_portable_pkg and requires_pair_preflight(target_version)
        if is_portable_pkg and parse_version(target_version) is None:
            raise UpdateError("便携更新目标版本无效", code="invalid_target_version")
        if pair_preflight and urllib.parse.urlsplit(artifact_url).scheme != "https":
            raise UpdateError("便携发行包必须通过 HTTPS 下载", code="untrusted_portable_release")
        official_sha = self.official_portable_sha256(target_version) if pair_preflight else ""
        safe_ver = re.sub(r"[^0-9A-Za-z._-]", "_", target_version or "unknown")
        version_dir = self.updates_dir / safe_ver
        if pair_preflight:
            resolved_version_dir = version_dir.resolve()
            install_dir = Path(layout["install_dir"]).resolve()
            if resolved_version_dir.is_relative_to(install_dir):
                raise UpdateError("预检暂存目录须与安装目录隔离", code="unsafe_portable_staging")
        version_dir.mkdir(parents=True, exist_ok=True)
        if pair_preflight:
            version_dir = Path(tempfile.mkdtemp(prefix="portable-", dir=version_dir))
        parsed_url = urllib.parse.urlparse(artifact_url)
        filename = f"招呼托管平台-Setup-{safe_ver}-x64.exe"
        if is_portable_pkg:
            filename = f"BossHostingDesktop-{safe_ver}-win64-portable.zip"
        if not pair_preflight:
            filename = Path(urllib.parse.unquote(parsed_url.path)).name or filename
        dest_file = version_dir / filename

        route = "platform"
        route_history = []
        samples: deque[tuple[float, int]] = deque()
        package_size = info.get("package_bytes")
        if type(package_size) is not int or package_size < 0:
            package_size = 0
        last_event = 0.
        started = time.monotonic()
        def _emit_prog(stage: str, downloaded: int, total: int) -> None:
            nonlocal last_event
            now = time.monotonic()
            if stage == "downloading" and now - started > 1500:
                raise UpdateError("更新下载超过 25 分钟，请检查网络后重试", code="download_timeout")
            if stage == "downloading" and samples and downloaded < samples[-1][1]:
                samples.clear()  # Reconnect returned HTTP 200 instead of resuming.
            if stage == "downloading" and samples and downloaded and downloaded != total and now - last_event < .25:
                return
            last_event = now
            total = total or package_size
            speed = 0
            eta = None
            if stage == "downloading" and route_history:
                samples.append((now, downloaded))
                # Smooth short bursts without including time spent probing other routes.
                while len(samples) > 2 and now - samples[1][0] >= 2:
                    samples.popleft()
                elapsed = now - samples[0][0]
                if elapsed >= .25:
                    speed = max(0, round((downloaded - samples[0][1]) / elapsed))
                    if total > downloaded and speed:
                        eta = math.ceil((total - downloaded) / speed)
            pct = int(round((downloaded / total) * 100)) if total > 0 else 0
            prog = {
                "stage": stage,
                "version": target_version,
                "percent": max(0, min(100, pct)),
                "downloaded_bytes": downloaded,
                "use_alternate": route == "mirror",
                "switch_count": max(0, len(route_history) - 1),
                "selecting_route": not route_history,
                "route": route,
                "mirror_host": route_history[-1] if route == "mirror" and route_history else "",
                "bytes_per_second": speed,
                "eta_seconds": eta,
                "total_bytes": total,
            }
            with self._lock:
                self._download_progress = prog
            if on_progress is not None:
                try:
                    on_progress(prog)
                except Exception:
                    pass

        # Only route public project assets through mirrors. The expected digest
        # must come from the original feed, never from the mirror itself.
        expected_sha = (str(info["sha256"]).lower() if use_alternate else
                        official_sha or self._resolve_expected_sha256(info, artifact_url, is_portable=is_portable_pkg))
        if not expected_sha:
            raise UpdateError("缺少官方 SHA-256 校验值", code="missing_sha256")
        def route_name(url):
            host = urllib.parse.urlsplit(url).hostname
            return ("mirror" if host in (*INSTALLER_MIRRORS, "ghfast.top") else
                    "github" if host == "github.com" else "platform")

        def record(url, stage, downloaded, total):
            nonlocal route
            if stage == "downloading" and not downloaded:
                route = route_name(url)
                host = urllib.parse.urlsplit(url).hostname
                route_history.append(host if route == "mirror" else route)
                samples.clear()
            _emit_prog(stage, downloaded, total)

        urls = [artifact_url]
        alternate = "" if is_portable_pkg else self._alternate_installer_url(info)
        public = alternate.removeprefix("https://gh-proxy.com/")
        from platform_client import DEFAULT_PLATFORM_BASE_URL
        official = (f"{DEFAULT_PLATFORM_BASE_URL}/api/v1/desktop/updates/files/"
                    f"BossHostingDesktop-Setup-{target_version}-x64.exe")
        if (alternate and self._use_stream_race and (use_alternate or artifact_url == public or
                (artifact_url == official and info.get("source") in ("database", "platform_api")))):
            candidates = [f"https://{host}/{public}" for host in INSTALLER_MIRRORS]
            if not use_alternate:
                candidates.extend(dict.fromkeys([public, artifact_url]))
            _emit_prog("downloading", 0, 0)
            try:
                verified_sha = self._download_installer(candidates, dest_file, expected_sha, record)
            except Exception as exc:
                _emit_prog("error", 0, 0)
                if isinstance(exc, UpdateError):
                    raise
                raise UpdateError(f"下载或保存安装包失败（{type(exc).__name__}）", code="download_failed") from exc
            if verified_sha:
                urls = []
            elif use_alternate:
                _emit_prog("error", 0, 0)
                raise UpdateError("备用镜像均不可用，请使用原下载按钮", code="download_failed")
        elif artifact_url.startswith(f"https://github.com/{DEFAULT_GITHUB_REPO}/releases/download/") and not parsed_url.query:
            urls.extend(prefix + artifact_url for prefix in ("https://gh-proxy.com/", "https://ghfast.top/"))
        elif alternate and not use_alternate and info.get("source") in ("database", "platform_api"):
            urls.append(alternate)
        for index, url in enumerate(urls):
            record(url, "downloading", 0, 0)
            try:
                self._http_download(
                    url, dest_file, ({"Accept": "application/octet-stream", "User-Agent": "BossHostingDesktop"}
                                     if route == "mirror" else self._default_headers(auth=False)),
                    min(self.download_timeout_seconds, 6.0 if route == "mirror" else 20.0)
                    if len(urls) > 1 else self.download_timeout_seconds,
                    lambda dl, tot: _emit_prog("downloading", dl, tot),
                )
                _emit_prog("verifying", dest_file.stat().st_size, dest_file.stat().st_size)
                verified_sha = verify_file_sha256(dest_file, expected_sha)
                break
            except Exception as exc:
                dest_file.unlink(missing_ok=True)
                if index + 1 < len(urls) and (route == "mirror" or not isinstance(exc, UpdateError)):
                    continue
                _emit_prog("error", 0, 0)
                if isinstance(exc, UpdateError):
                    raise
                if use_alternate:
                    raise UpdateError("备用下载失败，请重试或使用原下载按钮", code="download_failed") from exc
                raise UpdateError(f"更新包下载失败（{route}，{type(exc).__name__}），请重试或前往应用中心下载", code="download_failed") from exc

        staged_dir = ""
        apply_scripts: dict[str, str] = {}
        if is_portable_pkg:
            staged_path = version_dir / "staged"
            if not pair_preflight:
                if staged_path.exists():
                    shutil.rmtree(staged_path, ignore_errors=True)
                safe_extract_zip(dest_file, staged_path)
            staged_dir = str(staged_path)
            pids = list(wait_pids) if wait_pids is not None else [os.getpid()]
            apply_scripts = generate_portable_apply_scripts(
                staged_dir=staged_path,
                install_dir=layout["install_dir"],
                target_version=target_version,
                wait_pids=pids,
                script_dir=version_dir,
                archive=dest_file if pair_preflight else None,
                trusted_sha256=official_sha,
            )

        prepared = {
            "ok": True,
            "status": "ready_to_restart",
            "version": target_version,
            "channel": str(info.get("target_channel") or info.get("channel") or "stable"),
            "install_mode": "portable" if is_portable_pkg else "installed",
            "download_route": route,
            "route_history": route_history,
            "artifact_path": str(dest_file),
            "sha256": verified_sha,
            "staged_dir": staged_dir,
            "apply_cmd_path": apply_scripts.get("cmd_path", ""),
            "apply_ps1_path": apply_scripts.get("ps1_path", ""),
            "apply_log_path": apply_scripts.get("log_path", ""),
            "install_dir": layout["install_dir"],
            "release_notes": str(info.get("release_notes") or ""),
            "ready_to_restart": True,
            "message": (
                f"v{target_version} 更新包已下载并通过 SHA-256 校验，点击「立即重启并更新」即可安全替换重启"
                if is_portable_pkg
                else f"v{target_version} 安装包已下载并通过 SHA-256 校验，点击「立即重启并安装」开始升级"
            ),
        }
        _emit_prog("ready_to_restart", dest_file.stat().st_size, dest_file.stat().st_size)
        with self._lock:
            prepared["progress"] = dict(self._download_progress)
            prepared["package_bytes"] = dest_file.stat().st_size
            self._prepared_update = prepared
        return prepared

    def apply_prepared_update(self, *, launch: bool = True) -> dict[str, Any]:
        """Launch the staged portable hot-swap script or NSIS installer and request host exit."""
        with self._lock:
            prepared = dict(self._prepared_update) if self._prepared_update else None
        if not prepared or not prepared.get("ready_to_restart"):
            raise UpdateError("尚未准备好可应用的更新包，请先检查并下载更新", code="no_prepared_update")

        mode = str(prepared.get("install_mode") or "installed")
        if mode == "portable":
            cmd_path = str(prepared.get("apply_cmd_path") or "")
            if not cmd_path or not Path(cmd_path).is_file():
                raise UpdateError("便携版更新替换脚本缺失，请重新下载更新", code="missing_apply_script")
            cmd = ["cmd.exe", "/c", cmd_path]
        else:
            installer_path = str(prepared.get("artifact_path") or "")
            if not installer_path or not Path(installer_path).is_file():
                raise UpdateError("安装包文件缺失，请重新下载更新", code="missing_installer")
            if launch:
                verify_file_sha256(Path(installer_path), prepared.get("sha256", ""))
            cmd = [installer_path, "/UPDATE", "/P", "/R"]

        launched = False
        if launch:
            try:
                self._process_launcher(cmd)
                launched = True
            except Exception as exc:
                raise UpdateError(f"启动更新程序失败：{exc}", code="launch_update_failed") from exc

        return {
            "ok": True,
            "launched": launched,
            "restart_required": True,
            "version": prepared.get("version", ""),
            "install_mode": mode,
            "command": cmd,
            "message": (
                f"已启动 v{prepared.get('version', '')} 安全热更新脚本，应用即将退出并自动重启"
                if mode == "portable"
                else f"已启动 v{prepared.get('version', '')} 安装升级向导，应用即将退出"
            ),
        }
