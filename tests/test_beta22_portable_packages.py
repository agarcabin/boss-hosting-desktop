"""Opt-in Windows package regression. Inputs are read-only, all mutations use a private copy."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
import portable_beta22 as bridge
import updater


PACKAGE_ENV = ("TEST_BETA22_ZIP", "TEST_PORTABLE_TARGET_ZIP", "TEST_PORTABLE_TARGET_SHA256")


def package_inputs_available():
    return sys.platform == "win32" and all(os.environ.get(name) for name in PACKAGE_ENV)


class TestPortablePackages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not package_inputs_available():
            raise unittest.SkipTest("requires Windows and both portable test artifacts")
        cls.old = Path(os.environ["TEST_BETA22_ZIP"]).resolve(strict=True)
        cls.target = Path(os.environ["TEST_PORTABLE_TARGET_ZIP"]).resolve(strict=True)
        cls.target_version = updater.APP_VERSION
        cls.target_channel = updater.infer_release_channel(cls.target_version)
        cls.expected = os.environ["TEST_PORTABLE_TARGET_SHA256"]
        if (updater.compute_file_sha256(cls.old) != bridge.OLD_SHA256 or
                updater.compute_file_sha256(cls.target) != cls.expected):
            raise ValueError("Portable regression archive checksum mismatch")

    def test_deep_split_recovery_survives_two_process_terminations(self):
        import _winapi

        with tempfile.TemporaryDirectory(prefix="portable-deep-") as tmp:
            root = Path(tmp)
            parent = root / ("合成 工作目录 " + "a" * 60) / ("b" * 75)
            stem = str(parent / "固定 安装 ")
            install = Path(stem + "c" * (270 - len(stem)))
            self.assertEqual(len(str(install)), 270)
            deep = bridge.filesystem_path(install)
            try:
                deep.mkdir(parents=True)
                with self.old.open("rb") as stream:
                    updater.safe_extract_zip(stream, deep)
                expected = bridge.manifest(deep)
                work = deep / ".portable-update"
                fragments = work / "failed-engine/engine"
                fragments.parent.mkdir(parents=True)
                (deep / "engine").rename(fragments)
                (deep / bridge.HOST).rename(work / "previous.exe")
                (deep / "engine").mkdir()
                version = deep / "engine/version.json"
                (fragments / "version.json").rename(version)
                (work / "pending").touch()
                (deep / "local-state.fixture").write_bytes(b"preserve")
                original = bridge.manifest(deep)

                handle = _winapi.CreateFile(str(version), 0x80000000, 0, 0, 3, 0x80, 0)
                try:
                    with self.assertRaises(PermissionError):
                        bridge.maintain(install, self.old)
                finally:
                    _winapi.CloseHandle(handle)

                def snapshot():
                    files = bridge.manifest(deep)
                    files.pop(".portable-update.lock", None)
                    return files

                self.assertEqual(snapshot(), original)
                transaction = bridge.manifest(work)
                locked_session = next(deep.parent.glob(".maintenance-*"))
                self.assertFalse((locked_session / "original-install").exists())
                shutil.rmtree(locked_session)
                for checkpoint, exit_code in (("publish-file", 81), ("publish-host", 82)):
                    with self.subTest(checkpoint=checkpoint):
                        completed = subprocess.run([sys.executable, "-I", "-B", "-c", """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import portable_beta22
sys.stdout.reconfigure(encoding='cp1252', errors='strict')
rename = Path.rename
def interrupt(source, destination):
    result = rename(source, destination)
    if source.name == sys.argv[4]:
        os._exit(int(sys.argv[5]))
    return result
Path.rename = interrupt
portable_beta22.maintain(Path(sys.argv[2]), Path(sys.argv[3]))
""", str(ROOT / "engine"), str(install), str(self.old), checkpoint, str(exit_code)],
                                                   timeout=240, capture_output=True)
                        self.assertEqual(completed.returncode, exit_code, completed.stderr)
                        self.assertTrue((work / "pending").is_file())
                        self.assertEqual(bridge.manifest(work), transaction)
                        self.assertEqual((deep / bridge.HOST).is_file(), checkpoint == "publish-host")
                session = bridge.filesystem_path(bridge.maintain(install, self.old))
                self.assertTrue(session.parent.samefile(deep.parent))
                self.assertFalse(work.exists())
                self.assertEqual(bridge.manifest(session / "legacy-transaction"), transaction)
                snapshots = [bridge.manifest(path / "original-install") for path in
                             deep.parent.glob(".maintenance-*") if not path.samefile(session)]
                self.assertIn(original, snapshots)
                self.assertEqual(snapshot(), {**expected, "local-state.fixture": original["local-state.fixture"]})
            finally:
                shutil.rmtree(deep.parent)

    def test_shipped_script_lock_recovery_and_fixed_path_sidecar(self):
        old, target, expected = self.old, self.target, self.expected
        run = subprocess.run
        with tempfile.TemporaryDirectory(prefix="portable-beta22-package-") as tmp:
            root = Path(tmp)
            install = root / "fixed"
            with ZipFile(old) as archive:
                archive.extractall(install)
            state = root / "state"
            state.mkdir()
            runtime = bridge.manifest(install / "runtime")
            old_engine = bridge.manifest(install / "engine")
            old_host = updater.compute_file_sha256(install / bridge.HOST)
            (install / "local-state.fixture").write_bytes(b"preserve")
            wrapper = root / "apply.ps1"
            wrapper.write_text(r"""
param($Script, $Install, $Mode)
$ErrorActionPreference = 'Stop'
function Start-Process($FilePath, $WorkingDirectory) {
    if ($Mode -ne 'verify' -or $FilePath -ne (Join-Path $Install 'boss-hosting-desktop.exe') -or
        $WorkingDirectory -ne $Install) { throw 'Unexpected launch' }
    # Verify after the updater releases its exclusive handle.
    Set-Content -LiteralPath (Join-Path $Install 'restart.fixture') -Value 'requested'
}
try {
    if ($Mode -eq 'lock') {
        $held = [IO.File]::Open((Join-Path $Install 'engine/version.json'),'Open','Read','None')
    }
    & $Script
} finally { if ($held) { $held.Dispose() } }
""", encoding="utf-8-sig")

            def apply(script, mode):
                return run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                            str(wrapper), str(script), str(install), mode], capture_output=True, timeout=240)

            # Run the published generator in a separate interpreter to avoid module reuse.
            run([sys.executable, "-I", "-B", "-c", """
import sys
from pathlib import Path
install, target, root = map(Path, sys.argv[1:4])
sys.path.insert(0, str(install / 'engine'))
import updater
assert updater.APP_VERSION == '0.0.2-beta.22'
updater.generate_portable_apply_scripts(staged_dir=root/'legacy-stage', install_dir=install,
    target_version=sys.argv[5], archive=target, trusted_sha256=sys.argv[4], script_dir=root)
""", str(install), str(target), str(root), expected, self.target_version], check=True, timeout=240)
            script = root / "apply-portable-update.ps1"
            for mode in ("lock", "retry", "retry"):
                self.assertNotEqual(apply(script, mode).returncode, 0)
            self.assertFalse((install / bridge.HOST).exists())
            self.assertFalse((install / "engine/hosting_sidecar/server.py").exists())
            bridge.maintain(install, old)
            self.assertEqual(bridge.manifest(install / "engine"), old_engine)
            self.assertEqual(updater.compute_file_sha256(install / bridge.HOST), old_host)

            # Only this fixture supplies a CI checksum and intercepts the graphical restart.
            def checksum(client, url, *args):
                name = f"BossHostingDesktop-{self.target_version}-win64-portable.zip"
                self.assertEqual(url, f"https://github.com/{updater.DEFAULT_GITHUB_REPO}/releases/download/v{self.target_version}/{name}.sha256")
                return f"{expected}  {name}"

            def invoke(args, **kwargs):
                if args[0] == "powershell.exe":
                    self.assertNotEqual(apply(args[-1], "lock").returncode, 0)
                    self.assertEqual(bridge.manifest(install / "engine"), old_engine)
                    result = apply(args[-1], "verify")
                    self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                    return result
                return run(args, **kwargs)

            # The maintenance CLI pins its public target. Verify this build without changing that pin.
            with (patch.object(bridge, "TARGET", self.target_version),
                  patch.object(updater.DesktopUpdater, "_default_http_get_text", checksum),
                  patch.object(subprocess, "run", invoke)):
                session = bridge.maintain(install, old, target)
            self.assertTrue((install / "restart.fixture").exists())
            self.assertEqual(bridge.manifest(install / "engine"), bridge.manifest(session / "target/engine"))
            self.assertEqual(updater.compute_file_sha256(install / bridge.HOST),
                             updater.compute_file_sha256(session / "target" / bridge.HOST))
            self.assertEqual(runtime, bridge.manifest(install / "runtime"))
            self.assertEqual((install / "local-state.fixture").read_bytes(), b"preserve")

            # Cross the two hosts in the disposable copies, leaving both engines
            # at their verified locations. Both preflights must reject the mix.
            reference = session / "official-beta22"
            for host_root, engine_root in ((reference, install), (install, reference)):
                with self.subTest(mixed_engine=engine_root.name):
                    host = engine_root / bridge.HOST
                    saved = host.rename(root / "saved-host.exe")
                    try:
                        shutil.copyfile(host_root / bridge.HOST, host)
                        mixed = run([str(host), "--verify-installed-pair"], cwd=state,
                                    capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
                        self.assertEqual(mixed.returncode, 1, "Mixed host and engine must fail preflight")
                    finally:
                        saved.replace(host)

            # Use the package smoke's pipe client with an offline adapter so a local run
            # never observes the user's BOSS desktop. The host and Python are the installed ones.
            fixture = root / "sidecar.py"
            fixture.write_text("""
import os, sys
from pathlib import Path
from unittest.mock import Mock
root = Path(__file__).parent
engine = Path(sys.executable).resolve().parents[2] / 'engine'
assert engine.samefile(root / 'fixed/engine')
assert Path(sys.executable).samefile(root / 'fixed/runtime/python/python.exe')
assert 'PYTHONHOME' not in os.environ and 'PYTHONPATH' not in os.environ
sys.path.insert(0, str(engine))
from hosting_sidecar import server
class Offline(server.SidecarServer):
    def __init__(self, **kwargs):
        boss = Mock()
        boss.find_main_windows.return_value = []
        boss.detect_state.return_value = {'state':'not_running','main_process_count':0}
        super().__init__(boss_adapter=boss, **kwargs)
    def start_anomaly_monitor(self): pass
    def shutdown(self, **kwargs): pass
server.main(server_factory=Offline)
""", encoding="utf-8")
            smoke = (ROOT / "scripts/test-bundled-sidecar.ps1").read_text(encoding="utf-8-sig")
            entry = "$server = Join-Path $bundleRoot 'engine/hosting_sidecar/server.py'"
            self.assertEqual(smoke.count(entry), 1)
            probe = root / "probe.ps1"
            # Exercise Windows PowerShell's BOM-producing .NET Framework stdin
            # writer, even on developer machines with a legacy console code page.
            probe.write_text(smoke.replace(entry, "$server = Join-Path $PSScriptRoot 'sidecar.py'"), encoding="utf-8-sig")
            launcher = root / "probe-launcher.ps1"
            launcher.write_text("""
$original = [Console]::InputEncoding
try {
    [Console]::InputEncoding = [Text.UTF8Encoding]::new($true)
    & (Join-Path $PSScriptRoot 'probe.ps1') @args
} finally { [Console]::InputEncoding = $original }
""", encoding="utf-8-sig")
            env = {**os.environ, "PYTHONHOME": str(root / "foreign"), "PYTHONPATH": str(root / "foreign")}
            result = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                          "-File", str(launcher), str(install), str(state), self.target_version, self.target_channel],
                         env=env, timeout=150, capture_output=True)
            # PowerShell appends local script paths and source lines to stderr.
            reason = re.search(rb"(?m)^(Bundled sidecar before pipe connection|Bundled Python imports) "
                               rb"exited with code -?\d+ \((child error|invalid stdin bootstrap|dependency import failed)\)",
                               result.stderr)
            self.assertEqual(result.returncode, 0, reason[0].decode("ascii") if reason else "package probe failed")


if __name__ == "__main__":
    if not package_inputs_available():
        sys.exit("Required portable package regression needs Windows and both verified archive inputs")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestPortablePackages)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() and not result.skipped and result.testsRun == suite.countTestCases() else 1)
