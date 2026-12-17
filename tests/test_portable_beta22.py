"""The bridge must keep a shipped beta.22 split transaction recoverable on Windows."""
import ctypes
import io
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import portable_beta22 as bridge


@unittest.skipUnless(sys.platform == "win32", "Windows file locks and atomic rename")
class TestLegacyRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.old = root / "verified-reference"
        self.install = root / "fixed-install"
        self.engine = self.install / "engine"
        self.work = self.install / ".portable-update"
        self.fragments = self.work / "failed-engine/engine"
        self.session = root / "external-backup"
        self.session.mkdir()
        for base in [self.old / "engine", self.engine, self.fragments, self.install / "runtime/python"]:
            base.mkdir(parents=True)
        for name in ("version.json", "module.py", "second.py"):
            (self.old / "engine" / name).write_bytes(name.encode())
            shutil.copyfile(self.old / "engine" / name,
                            (self.engine if name == "version.json" else self.fragments) / name)
        (self.old / bridge.HOST).write_bytes(b"original host")
        shutil.copyfile(self.old / bridge.HOST, self.work / "previous.exe")
        (self.work / "pending").touch()
        (self.work / "RECOVERY.txt").write_text("keep")
        (self.install / "runtime/python/python.exe").write_bytes(b"runtime")
        (self.install / "settings.json").write_bytes(b"state")
        self.verify = self.enterContext(patch.object(bridge, "verify_pair"))

    def recover(self):
        bridge.recover(self.install, self.old, self.session, before_upgrade=False)

    def test_split_repair_with_interruption_and_second_recovery(self):
        before = bridge.manifest(self.install)
        rename = Path.rename

        def interrupt(path, target):
            if target == self.engine / "second.py":
                raise OSError("simulated interruption")
            return rename(path, target)

        with patch.object(Path, "rename", interrupt), self.assertRaises(OSError):
            self.recover()
        self.assertEqual(bridge.manifest(self.session / "original-install"), before)
        self.assertTrue((self.work / "pending").exists())
        self.assertTrue((self.engine / "module.py").exists())
        self.assertFalse((self.install / bridge.HOST).exists())
        self.session = self.session.parent / "retry"
        self.session.mkdir()
        self.recover()
        self.recover()
        self.assertEqual(bridge.manifest(self.engine), bridge.manifest(self.old / "engine"))
        self.assertEqual((self.install / bridge.HOST).read_bytes(), b"original host")
        self.assertEqual((self.install / "settings.json").read_bytes(), b"state")
        self.assertEqual((self.session / "legacy-transaction/RECOVERY.txt").read_text(), "keep")
        self.verify.assert_called_with(self.install)

    def test_conflicting_missing_and_extra_fragments_leave_originals(self):
        file = self.fragments / "module.py"
        for mode in ("conflict", "missing", "extra", "host", "unknown", "nested"):
            with self.subTest(mode=mode):
                changed = file
                if mode == "conflict":
                    file.write_bytes(b"different")
                elif mode == "missing":
                    file.unlink()
                else:
                    changed = {"extra": self.fragments / "additional.py", "host": self.install / bridge.HOST,
                               "unknown": self.work / "atomic-v1.json",
                               "nested": self.fragments.parent / "another.py"}[mode]
                    changed.write_bytes(b"unknown")
                with self.assertRaises(ValueError):
                    self.recover()
                self.assertFalse((self.session / "original-install").exists())
                self.assertTrue((self.work / "pending").exists())
                if changed != file:
                    changed.unlink()
                file.write_bytes(b"module.py")

    def test_exclusive_lock_and_locked_residual_leave_transaction_untouched(self):
        import _winapi
        with bridge.update_lock(self.install), self.assertRaises(OSError):
            self.recover()
        handle = _winapi.CreateFile(str(self.engine / "version.json"), 0x80000000, 0, 0, 3, 0x80, 0)
        try:
            with self.assertRaises(OSError):
                self.recover()
            self.assertFalse((self.session / "original-install").exists())
            self.assertTrue((self.work / "pending").is_file())
        finally:
            _winapi.CloseHandle(handle)
        self.recover()

    def test_maintenance_preserves_deep_unicode_snapshot_and_nested_transaction(self):
        root = self.install.parent
        self.addCleanup(shutil.rmtree, bridge.filesystem_path(root))
        # Exercise a real DOS alias on volumes that generate short names.
        short_root = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetShortPathNameW(str(root), short_root, len(short_root))
        alias = Path(short_root.value) if 0 < length < len(short_root) else root
        self.assertTrue(alias.samefile(root))
        deep = bridge.filesystem_path(alias / ("合成 工作目录 " + "a" * 77) / ("b" * 90))
        deep.mkdir(parents=True)
        install = deep / "固定 安装"
        different_parent = deep.parent / "different" / deep.name
        different_parent.mkdir(parents=True)
        self.install.rename(install)
        runtime_data = install / "runtime" / ("d" * 90) / ("e" * 90) / "fixture.dat"
        runtime_data.parent.mkdir(parents=True)
        runtime_data.write_bytes(b"opaque fixture")
        self.assertGreater(len(str(bridge.display_path(runtime_data))), 260)

        official = root / "old.zip"
        with ZipFile(official, "w") as archive:
            archive.writestr("runtime/" + "f" * 90 + "/" + "g" * 90 + "/opaque", b"fixture")
            for source in self.old.rglob("*"):
                if source.is_file():
                    archive.write(source, source.relative_to(self.old).as_posix())
        old_digest = bridge.updater.compute_file_sha256(official)
        before = bridge.manifest(install)
        transaction = bridge.manifest(install / ".portable-update")
        output = io.BytesIO()
        with io.TextIOWrapper(output, encoding="cp1252", errors="strict") as redirected, \
                patch.object(sys, "stdout", redirected), patch.object(bridge, "OLD_SHA256", old_digest):
            session = bridge.filesystem_path(bridge.maintain(bridge.display_path(install), official))
            self.assertIn(session.name.encode("ascii"), output.getvalue())
        self.assertTrue(session.parent.samefile(install.parent))
        self.assertFalse(session.parent.samefile(different_parent))
        self.assertEqual(bridge.manifest(session / "original-install"), before)
        self.assertEqual(bridge.manifest(session / "legacy-transaction"), transaction)
        self.assertEqual(bridge.manifest(install / "engine"), bridge.manifest(self.old / "engine"))
        self.assertEqual(runtime_data.read_bytes(), b"opaque fixture")

    def test_maintenance_rejects_reparse_ancestors_and_tree_entries(self):
        import _winapi

        link = self.install.parent / "alias"
        _winapi.CreateJunction(str(self.install), str(link))
        try:
            with self.assertRaisesRegex(ValueError, "Reparse point"):
                bridge.maintain(link / "engine", self.old / "unused.zip")
        finally:
            link.rmdir()

        link = self.engine / "alias"
        _winapi.CreateJunction(str(self.old), str(link))
        try:
            with self.assertRaisesRegex(ValueError, "Reparse point"):
                self.recover()
            self.assertFalse((self.session / "original-install").exists())
            self.assertTrue((self.work / "pending").exists())
        finally:
            link.rmdir()
