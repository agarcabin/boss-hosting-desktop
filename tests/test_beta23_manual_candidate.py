import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile


REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("manual_candidate", REPO / "scripts/assemble-beta23-manual.py")
candidate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(candidate)
COMMIT = "a" * 40


class ManualCandidateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.input = Path(temporary.name)
        self.output = self.input / "candidate"
        self.portable = self.input / candidate.PORTABLE
        self.checksum = self.input / f"{candidate.PORTABLE}.sha256"

    def fixture(self, *, replace=None):
        with ZipFile(self.portable, "w") as archive:
            for name in candidate.TOOL_FILES:
                archive.writestr(name, b"changed" if name == replace else (REPO / name).read_bytes())
            archive.writestr("engine/version.json", json.dumps(dict(version=candidate.VERSION, channel="beta", epoch=2)))
            archive.writestr("boss-hosting-desktop.exe", b"inert fixture")
        self.checksum.write_text(f"{candidate.sha256(self.portable)}  {candidate.PORTABLE}", encoding="ascii")

    def assemble(self, commit=COMMIT):
        with patch.object(candidate.subprocess, "check_output", return_value=COMMIT + "\n"), \
             patch.object(candidate.subprocess, "run"):
            candidate.assemble(REPO, self.input, self.output, commit)

    def test_exact_assets_and_external_tool(self):
        self.fixture()
        self.assemble()
        assets = self.output / "assets"
        manifest = json.loads((self.output / "candidate-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["source_commit"], COMMIT)
        self.assertEqual((assets / candidate.MANUAL).read_bytes(), self.portable.read_bytes())
        expected = {candidate.MANUAL, candidate.TOOLS, self.checksum.name,
                    f"{candidate.MANUAL}.sha256", f"{candidate.TOOLS}.sha256"}
        self.assertEqual({path.name for path in assets.iterdir()}, expected)
        self.assertEqual(manifest["assets"], {name: candidate.sha256(assets / name) for name in expected})
        self.assertEqual((assets / self.checksum.name).read_bytes(), self.checksum.read_bytes())
        for name in (candidate.MANUAL, candidate.TOOLS):
            self.assertEqual((assets / f"{name}.sha256").read_text(encoding="ascii"),
                             f"{candidate.sha256(assets / name)}  {name}")
        isolated = self.input / "isolated"
        with ZipFile(assets / candidate.TOOLS) as archive:
            self.assertCountEqual(archive.namelist(), candidate.TOOL_FILES)
            archive.extractall(isolated)
        result = subprocess.run([sys.executable, "-I", "-B", str(isolated / "engine/portable_beta22.py"), "--help"],
                                cwd=isolated, check=True, capture_output=True, timeout=20)
        self.assertIn(b"--target-package", result.stdout)

    def test_rejects_wrong_commit_and_swapped_bytes(self):
        self.fixture()
        with self.assertRaisesRegex(ValueError, "checkout SHA"):
            self.assemble("b" * 40)
        with self.portable.open("ab") as archive:
            archive.write(b"changed")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.assemble()
        self.assertFalse(self.output.exists())

    def test_rejects_changed_tool_even_with_matching_checksum(self):
        self.fixture(replace="engine/updater.py")
        with self.assertRaisesRegex(ValueError, "differs from checkout"):
            self.assemble()
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
