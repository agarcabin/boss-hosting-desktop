"""Opt-in Windows package regression. Inputs are read-only, all mutations use a private copy."""
import os
from pathlib import Path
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


@unittest.skipUnless(sys.platform == "win32" and all(os.environ.get(name) for name in
                     ("TEST_BETA22_ZIP", "TEST_BETA23_ZIP", "TEST_BETA23_SHA256")),
                     "requires the official beta.22 and a checksum-verified beta.23 test artifact")
class TestPortablePackages(unittest.TestCase):
    def test_shipped_script_lock_recovery_and_fixed_path_sidecar(self):
        old = Path(os.environ["TEST_BETA22_ZIP"]).resolve(strict=True)
        target = Path(os.environ["TEST_BETA23_ZIP"]).resolve(strict=True)
        expected = os.environ["TEST_BETA23_SHA256"]
        self.assertEqual(updater.compute_file_sha256(old), bridge.OLD_SHA256)
        self.assertEqual(updater.compute_file_sha256(target), expected)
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
                return run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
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
    target_version='0.0.2-beta.23', archive=target, trusted_sha256=sys.argv[4], script_dir=root)
""", str(install), str(target), str(root), expected], check=True, timeout=240)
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
                name = f"BossHostingDesktop-{bridge.TARGET}-win64-portable.zip"
                self.assertEqual(url, f"https://github.com/{updater.DEFAULT_GITHUB_REPO}/releases/download/v{bridge.TARGET}/{name}.sha256")
                return f"{expected}  {name}"

            def invoke(args, **kwargs):
                if args[0] == "powershell.exe":
                    self.assertNotEqual(apply(args[-1], "lock").returncode, 0)
                    self.assertEqual(bridge.manifest(install / "engine"), old_engine)
                    result = apply(args[-1], "verify")
                    result.check_returncode()
                    return result
                return run(args, **kwargs)

            with patch.object(updater.DesktopUpdater, "_default_http_get_text", checksum), patch.object(subprocess, "run", invoke):
                session = bridge.maintain(install, old, target)
            self.assertTrue((install / "restart.fixture").exists())
            self.assertEqual(bridge.manifest(install / "engine"), bridge.manifest(session / "target/engine"))
            self.assertEqual(updater.compute_file_sha256(install / bridge.HOST),
                             updater.compute_file_sha256(session / "target" / bridge.HOST))
            self.assertEqual(runtime, bridge.manifest(install / "runtime"))
            self.assertEqual((install / "local-state.fixture").read_bytes(), b"preserve")

            # Use the package smoke's pipe client with an offline adapter so a local run
            # never observes the user's BOSS desktop. The host and Python are the installed ones.
            fixture = root / "sidecar.py"
            fixture.write_text("""
import os, sys
from pathlib import Path
from unittest.mock import Mock
root = Path(__file__).parent
engine = Path(sys.executable).resolve().parents[2] / 'engine'
assert engine == root / 'fixed/engine'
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
            probe.write_text(smoke.replace(entry, "$server = Join-Path $PSScriptRoot 'sidecar.py'"), encoding="utf-8-sig")
            run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(probe),
                 str(install), str(state), bridge.TARGET, "beta"], check=True, timeout=150, capture_output=True)
