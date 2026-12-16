"""Prepare a first portable upgrade using the updater from the new package."""
from __future__ import annotations

import argparse
from pathlib import Path
from zipfile import BadZipFile

from updater import (
    APP_VERSION,
    DesktopUpdater,
    UpdateError,
    generate_portable_apply_scripts,
    verify_file_sha256,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True, help="New release portable ZIP")
    parser.add_argument("--sha256", required=True, help="ZIP SHA-256 from the trusted release")
    parser.add_argument("--install-dir", type=Path, required=True, help="Existing portable directory")
    parser.add_argument("--work-dir", type=Path, required=True, help="New directory for staging, script and log")
    args = parser.parse_args()
    install = args.install_dir.resolve()
    work = args.work_dir.resolve()
    archive = args.archive.resolve()
    if work.is_relative_to(install) or install.is_relative_to(work) or archive.is_relative_to(install):
        parser.error("Keep the archive and migration workspace outside the installed directory.")
    if (install / "uninstall.exe").exists():
        parser.error("This command requires a portable installation.")
    for item in ("boss-hosting-desktop.exe", "engine/hosting_sidecar/server.py", "runtime/python/python.exe"):
        if not (install / item).is_file():
            parser.error(f"The installed portable directory is missing {item}.")
    try:
        supplied_sha = verify_file_sha256(archive, args.sha256)
        official_sha = DesktopUpdater().official_portable_sha256(APP_VERSION)
        if supplied_sha != official_sha:
            raise UpdateError("ZIP SHA-256 does not match the official release.", code="sha256_mismatch")
        work.mkdir()
        scripts = generate_portable_apply_scripts(
            staged_dir=work / "staged", install_dir=install, target_version=APP_VERSION,
            script_dir=work, archive=archive, trusted_sha256=official_sha,
        )
    except (OSError, ValueError, BadZipFile, UpdateError) as exc:
        parser.exit(1, f"{exc}\n")
    print(scripts["ps1_path"])


if __name__ == "__main__":
    main()
