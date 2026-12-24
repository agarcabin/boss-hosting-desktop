"""Check a staged or extracted Windows bundle without installing any device."""
import sys
from pathlib import Path
from unittest.mock import Mock, patch


def check(root: Path):
    sys.path.insert(0, str(root / "engine"))
    import virtual_display as vd
    import vdd_installer as vdd
    import platform_client as pc

    path = root / vdd.INSTALLER_PATH
    vdd.verify_checksum(path.read_bytes())
    vdd.verify_signature(path)
    assert hasattr(pc.PlatformClient, "session_monitor")
    assert "stop_session_monitor.set()" in (root / "engine/hosting_sidecar/server.py").read_text(encoding="utf8")
    # Mock only device state and installer launch. Signature verification remains real.
    with patch.object(vd.urllib.request, "urlretrieve", side_effect=AssertionError("unexpected download")), \
         patch.object(vd, "driver_status", side_effect=[{"installed": False}, {"installed": True}, {"installed": False}]), \
         patch.object(vd, "subprocess", Mock()) as proc:
        assert vd._ensure_driver()["installed"]
        proc.run.assert_called_once()
        command = proc.run.call_args.args[0][-1]
        assert str(path).replace("'", "''") in command and "-Verb RunAs" in command
        with patch.object(Path, "read_bytes", return_value=b"damaged"):
            try:
                vd._ensure_driver()
            except vd.VirtualDisplayError as exc:
                assert "checksum_mismatch" in str(exc)
            else:
                raise AssertionError("damaged installer accepted")
        proc.run.assert_called_once()
    print("Verified bundled signature, offline selection, UAC, corruption rejection and session monitor")


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
