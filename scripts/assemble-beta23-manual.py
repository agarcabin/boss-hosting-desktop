"""Assemble the branch CI candidate from the canonical portable bundle."""

import argparse
import filecmp
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile


VERSION = "0.0.2-beta.23"
PREFIX = f"BossHostingDesktop-{VERSION}"
PORTABLE = f"{PREFIX}-win64-portable.zip"
MANUAL = f"{PREFIX}-win64-manual-full.zip"
TOOLS = f"{PREFIX}-recovery-tools.zip"
TOOL_FILES = (
    "docs/BETA22-PORTABLE-RECOVERY.md",
    "engine/portable_beta22.py",
    "engine/state_paths.py",
    "engine/updater.py",
)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def assemble(repo: Path, artifacts: Path, output: Path, commit: str) -> None:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    if head != commit:
        raise ValueError("Candidate commit must equal the full checkout SHA")
    subprocess.run(["git", "diff", "--quiet", "HEAD", "--"], cwd=repo, check=True)

    portable = artifacts / PORTABLE
    canonical_digest = sha256(portable)
    checksum = f"{PORTABLE}.sha256"
    if (artifacts / checksum).read_text(encoding="ascii").strip() != f"{canonical_digest}  {PORTABLE}":
        raise ValueError("Canonical portable checksum does not match the archive and filename")

    with ZipFile(portable) as archive:
        names = [name.casefold() for name in archive.namelist()]
        for name in (*TOOL_FILES, "engine/version.json"):
            if names.count(name.casefold()) != 1 or name not in archive.namelist():
                raise ValueError(f"Expected one canonical archive member {name}")
        version = json.loads(archive.read("engine/version.json").decode("utf-8-sig"))
        if (version["version"], version["channel"], version["epoch"]) != (VERSION, "beta", 2):
            raise ValueError("Canonical archive has unexpected version metadata")
        tool_files = {name: archive.read(name) for name in TOOL_FILES}
    for name, contents in tool_files.items():
        if contents != (repo / name).read_bytes():
            raise ValueError(f"Archive member differs from checkout: {name}")

    output.mkdir()
    assets = output / "assets"
    assets.mkdir()
    shutil.copyfile(portable, assets / MANUAL)
    if sha256(assets / MANUAL) != canonical_digest:
        raise ValueError("Manual archive bytes differ from canonical portable archive")
    with ZipFile(assets / TOOLS, "x", compression=ZIP_DEFLATED) as archive:
        for name, contents in tool_files.items():
            archive.writestr(name, contents)
    shutil.copyfile(artifacts / checksum, assets / checksum)
    for name in (MANUAL, TOOLS):
        (assets / f"{name}.sha256").write_text(f"{sha256(assets / name)}  {name}", encoding="ascii")

    manifest = {
        "schema": 1,
        "version": VERSION,
        "source_commit": head,
        "canonical_portable": {"name": PORTABLE, "sha256": canonical_digest},
        "assets": {asset.name: sha256(asset) for asset in sorted(assets.iterdir())},
    }
    (output / "candidate-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    verify_candidate(repo, artifacts, output, commit)


def verify_candidate(repo: Path, artifacts: Path, output: Path, commit: str) -> None:
    portable = artifacts / PORTABLE
    canonical_digest = sha256(portable)
    assets = output / "assets"
    checksum = f"{PORTABLE}.sha256"
    names = {MANUAL, TOOLS, checksum, f"{MANUAL}.sha256", f"{TOOLS}.sha256"}
    if {path.name for path in assets.iterdir()} != names:
        raise ValueError("Expected exactly five manual candidate files")
    digests = {name: sha256(assets / name) for name in names}
    expected = {
        "schema": 1,
        "version": VERSION,
        "source_commit": commit,
        "canonical_portable": {"name": PORTABLE, "sha256": canonical_digest},
        "assets": digests,
    }
    if json.loads((output / "candidate-manifest.json").read_text(encoding="utf-8")) != expected:
        raise ValueError("Manual candidate manifest does not bind the checkout and files")
    if not filecmp.cmp(portable, assets / MANUAL, shallow=False):
        raise ValueError("Manual archive differs from the canonical portable archive")
    if (assets / checksum).read_bytes() != (artifacts / checksum).read_bytes():
        raise ValueError("Candidate canonical checksum differs from the build checksum")
    if (assets / checksum).read_text(encoding="ascii").strip() != f"{canonical_digest}  {PORTABLE}":
        raise ValueError("Candidate canonical checksum has an unexpected name or digest")
    for name in (MANUAL, TOOLS):
        if (assets / f"{name}.sha256").read_text(encoding="ascii") != f"{digests[name]}  {name}":
            raise ValueError(f"Incorrect candidate checksum for {name}")
    with ZipFile(assets / TOOLS) as archive:
        if sorted(archive.namelist()) != sorted(TOOL_FILES):
            raise ValueError("Candidate recovery tools have unexpected members")
        for name in TOOL_FILES:
            if archive.read(name) != (repo / name).read_bytes():
                raise ValueError(f"Packaged recovery tool differs from checkout: {name}")
    print(f"Verified five manual candidate assets for {commit}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    assemble(Path(__file__).resolve().parents[1], args.artifacts, args.output, args.commit)
