"""Verify Windows packaging metadata against the bundled Sidecar's channel."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
import updater

POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")


@unittest.skipUnless(POWERSHELL, "requires PowerShell to run the workflow step")
class WindowsReleaseChannelTests(unittest.TestCase):
    def assert_package_channel(self, ref, event, package_version, version, channel, artifact):
        workflow = (ROOT / ".github/workflows/ci-release.yml").read_text(encoding="utf-8")
        # Execute the production metadata step without running any packaging or publishing step.
        step = re.search(r"^        id: meta\n        run: \|\n((?: {10}[^\n]*\n)+)", workflow, re.M)
        self.assertIsNotNone(step, "missing release metadata run block")
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            package = root / "apps/desktop/package.json"
            package.parent.mkdir(parents=True)
            package.write_text(json.dumps({"version": package_version}), encoding="utf-8")
            script = root / "metadata.ps1"
            script.write_text("$ErrorActionPreference = 'Stop'\n" + dedent(step[1]), encoding="utf-8")
            output = root / "output.txt"
            github_env = root / "env.txt"
            env = {key: os.environ[key] for key in ("SystemRoot", "windir") if key in os.environ}
            env.update(
                GITHUB_REF=ref,
                GITHUB_REF_NAME=ref.split("/", 2)[2],
                GITHUB_EVENT_NAME=event,
                GITHUB_OUTPUT=str(output),
                GITHUB_ENV=str(github_env),
                TEMP=temp_dir,
                TMP=temp_dir,
            )
            result = subprocess.run(
                [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                cwd=root,
                env=env,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            metadata = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8-sig").splitlines())
            self.assertEqual(metadata["artifact_version"], version)
            self.assertEqual(metadata["artifact_name"], artifact)
            self.assertEqual(github_env.read_text(encoding="utf-8-sig").strip(),
                             "BOSS_HOSTING_RELEASE_CHANNEL=" + metadata["channel"])

            # Mirror staging's version.json and the smoke test's lack of a host channel override.
            (root / "version.json").write_text(json.dumps({
                "version": metadata["artifact_version"], "channel": metadata["channel"], "epoch": 2,
            }), encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True), patch.object(updater.state_paths, "engine_root", return_value=root):
                installed = updater.load_installed_version_info()
            self.assertEqual((metadata["channel"], installed["channel"]), (channel, channel))

    def test_integration_manual_dispatch_uses_prerelease_version(self):
        self.assert_package_channel(
            "refs/heads/integration/beta20-cross-regression", "workflow_dispatch", "0.0.2-beta.20",
            "0.0.2-beta.20", "beta", "boss-hosting-desktop-windows-x64",
        )

    def test_existing_beta_and_stable_packaging(self):
        for ref, event, package_version, version, channel, artifact_suffix in (
            ("refs/heads/beta", "push", "0.0.2-beta.20", "0.0.2-beta.20", "beta", "-beta"),
            ("refs/heads/beta", "push", "0.0.2", "0.0.2-beta", "beta", "-beta"),
            ("refs/tags/v0.0.2-beta.20", "push", "0.0.1", "0.0.2-beta.20", "beta", ""),
            ("refs/heads/main", "workflow_dispatch", "0.0.1", "0.0.1", "stable", ""),
            ("refs/tags/v0.0.1", "push", "0.0.2-beta.20", "0.0.1", "stable", ""),
            ("refs/heads/integration/stable-0.3.0", "workflow_dispatch", "0.3.0", "0.3.0", "stable", ""),
            ("refs/heads/main", "push", "0.3.0", "0.3.0", "stable", ""),
            ("refs/tags/v0.3.0", "push", "0.3.0", "0.3.0", "stable", ""),
            ("refs/heads/integration/stable-check", "workflow_dispatch", "0.0.1+build-1", "0.0.1+build-1", "stable", ""),
        ):
            with self.subTest(ref=ref, package_version=package_version):
                self.assert_package_channel(
                    ref, event, package_version, version, channel, "boss-hosting-desktop-windows-x64" + artifact_suffix,
                )
