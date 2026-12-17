"""External Windows maintenance entry for the already shipped beta.22 portable release."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager

if __name__ == "__main__":
    # Support an independent Python running with -I, including embedded Python.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import updater

HOST = "boss-hosting-desktop.exe"
OLD_SHA256 = "870ca414ffb98ceaf08cc6b655938f29d67dbd0d8a6265fc94ee9b0780ba511f"
TARGET = "0.0.2-beta.23"


def display_path(path: Path) -> Path:
    """Use ordinary Windows spelling at the CLI and PowerShell boundary."""
    value = str(path)
    if value.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + value[8:])
    if value.startswith("\\\\?\\"):
        return Path(value[4:])
    return path


def filesystem_path(path: Path) -> Path:
    """Normalize before adding the prefix that disables Win32 path parsing."""
    original = str(path)
    path = display_path(path)
    if original.startswith("\\\\?\\") and not path.is_absolute():
        raise ValueError("Unsupported Windows device path")
    path = Path(os.path.abspath(path))
    value = str(path)
    if (not path.is_absolute() or value.startswith(("\\\\.\\", "\\\\?\\")) or
            any(":" in part or part.endswith((".", " ")) for part in path.parts[1:])):
        raise ValueError("Requires an ordinary absolute Windows file path")
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


def ordinary(path: Path) -> None:
    if path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Reparse point in portable installation or backup path")


def files(root: Path):
    ordinary(root)
    for path in root.iterdir():
        ordinary(path)
        if path.is_dir():
            yield from files(path)
        else:
            yield path


def manifest(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): updater.compute_file_sha256(p) for p in files(root)}


@contextmanager
def update_lock(install: Path):
    import _winapi

    path = install / ".portable-update.lock"
    if os.path.lexists(path):
        ordinary(path)
    handle = _winapi.CreateFile(str(path), 0xC0000000, 0, 0, 4, 0x80, 0)
    try:
        yield
    finally:
        _winapi.CloseHandle(handle)


def verify_pair(root: Path):
    host = filesystem_path(root / HOST)
    # Supply lpApplicationName explicitly. The preflight finds its bundle from
    # its own executable, so it need not set a potentially overlong process cwd.
    subprocess.run([str(host), "--verify-installed-pair"], executable=str(host),
                   check=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)


def require_idle_binary(path: Path) -> None:
    # An executable image mapped into a running process denies write access.
    # Opening an existing file this way does not write or truncate its contents.
    import _winapi

    handle = _winapi.CreateFile(str(path), 0xC0000000, 0, 0, 3, 0x80, 0)
    _winapi.CloseHandle(handle)


def verify_fragments(install: Path, old: Path, expected: dict[str, str]) -> set[str]:
    work = install / ".portable-update"
    live = install / "engine"
    roots = [live] if live.exists() else []
    host_hash = updater.compute_file_sha256(old / HOST)
    if work.exists():
        names = {p.name for p in work.iterdir()}
        directory_names = {"previous-engine", "failed-engine", "next-engine"}
        if (not {"pending", "previous.exe"} <= names or
                names - directory_names - {"pending", "RECOVERY.txt", "previous.exe", "next.exe"} or
                any(p.is_dir() != (p.name in directory_names) for p in work.iterdir())):
            raise ValueError("Unrecognized legacy transaction. Preserve it for manual review")
        if not (work / "pending").is_file() or updater.compute_file_sha256(work / "previous.exe") != host_hash:
            raise ValueError("Legacy backup does not identify the official beta.22 host")
        for name in ("previous-engine", "failed-engine"):
            fragment = work / name
            if fragment.exists():
                # PS5 Move-Item into an existing directory can add one 'engine' level.
                if (fragment / "engine").is_dir():
                    if {p.name for p in fragment.iterdir()} != {"engine"}:
                        raise ValueError("Ambiguous nested engine fragments")
                    fragment = fragment / "engine"
                roots.append(fragment)
    elif not (install / HOST).is_file():
        raise ValueError("Missing installed host without a legacy transaction")
    if (install / HOST).exists() and updater.compute_file_sha256(install / HOST) != host_hash:
        raise ValueError("Installed host does not match the official beta.22 package")
    observed = set()
    installed = set()
    for fragment in roots:
        for name, digest in manifest(fragment).items():
            if expected.get(name) != digest:
                raise ValueError("Unrecognized or conflicting beta.22 engine fragment")
            observed.add(name)
            if fragment == live:
                installed.add(name)
    if observed != expected.keys():
        raise ValueError("Incomplete beta.22 engine evidence")
    return installed


def backup_install(install: Path, session: Path) -> None:
    # Copy user files as opaque bytes. The exclusive lock itself is the sole omission.
    dest = session / "original-install"
    dest.mkdir()
    for source in install.iterdir():
        if source.name == ".portable-update.lock":
            continue
        if source.is_dir():
            shutil.copytree(source, dest / source.name)
        else:
            shutil.copy2(source, dest / source.name)
    copied = manifest(dest)
    original = {p.relative_to(install).as_posix(): updater.compute_file_sha256(p)
                for p in files(install) if p != install / ".portable-update.lock"}
    if original != copied:
        raise ValueError("Backup verification failed. Close writers and retry")


def recover(install: Path, old: Path, session: Path, *, before_upgrade: bool):
    expected = manifest(old / "engine")
    with update_lock(install):
        # Check before copytree or any write through an installation-relative name.
        for _ in files(install):
            pass
        if not (install / "runtime/python/python.exe").is_file():
            raise ValueError("Missing installed Python runtime")
        require_idle_binary(install / "runtime/python/python.exe")
        if (install / HOST).exists():
            require_idle_binary(install / HOST)
        present = verify_fragments(install, old, expected)
        work = install / ".portable-update"
        if work.exists() or before_upgrade:
            backup_install(install, session)
        if work.exists():
            # Never overwrite a file or consume a fragment. A crash leaves the old
            # launch guard and the complete backup. An identical restored file is
            # recognized by its digest on the next invocation.
            for name in sorted(expected.keys() - present):
                target = install / "engine" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                copy = session / "publish-file"
                shutil.copyfile(old / "engine" / name, copy)
                copy.rename(target)
            if not (install / HOST).exists():
                copy = session / "publish-host"
                shutil.copyfile(old / HOST, copy)
                copy.rename(install / HOST)
            if verify_fragments(install, old, expected) != expected.keys():
                raise ValueError("Restored pair failed byte verification")
            # Both live components are byte-identical to the pair preflighted in old.
            # One atomic rename archives all markers and every original backup.
            work.rename(session / "legacy-transaction")
    verify_pair(install)


def maintain(install: Path, old_zip: Path, target_zip: Path | None = None) -> Path:
    if os.name != "nt":
        raise RuntimeError("Requires Windows")
    install = filesystem_path(install)
    for ancestor in (*reversed(install.parents), install):
        ordinary(ancestor)
    install = install.resolve(strict=True)
    if (install / "uninstall.exe").exists():
        raise ValueError("Requires a portable installation")
    inputs = [Path(__file__), Path(sys.executable), old_zip]
    if target_zip:
        inputs.append(target_zip)
    if install == install.parent or any(filesystem_path(p).resolve().is_relative_to(install) for p in inputs):
        raise ValueError("Run the external tool, interpreter and packages from outside the installation")
    session = Path(tempfile.mkdtemp(prefix=".maintenance-", dir=install.parent))
    print(f"Maintenance directory beside installation: {session.name}", flush=True)
    old = session / "official-beta22"
    with filesystem_path(old_zip).open("rb") as stream:
        if updater._stream_sha256(stream) != OLD_SHA256:
            raise ValueError("Official beta.22 archive digest mismatch")
        stream.seek(0)
        updater.safe_extract_zip(stream, old)
    verify_pair(old)
    if target_zip:
        # Only the official versioned release checksum is eligible in production.
        digest = updater.DesktopUpdater().official_portable_sha256(TARGET)
        scripts = updater.generate_portable_apply_scripts(
            staged_dir=display_path(session) / "target", install_dir=display_path(install), target_version=TARGET,
            archive=filesystem_path(target_zip), trusted_sha256=digest, script_dir=display_path(session),
            previous_host_sha256=updater.compute_file_sha256(old / HOST),
            previous_engine_hashes=manifest(old / "engine"),
        )
    recover(install, old, session, before_upgrade=bool(target_zip))
    if target_zip:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", scripts["ps1_path"]], check=True)
    return display_path(session)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", required=True, type=Path)
    parser.add_argument("--beta22-package", required=True, type=Path)
    parser.add_argument("--target-package", type=Path)
    args = parser.parse_args()
    maintain(args.install, args.beta22_package, args.target_package)
