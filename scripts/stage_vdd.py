"""Stage only the pinned, signed Parsec installer. Never run it during packaging."""
from pathlib import Path
import sys
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
import vdd_installer as vdd


def stage():
    target = ROOT / "dist/windows-stage" / vdd.INSTALLER_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        vdd.verify_checksum(target.read_bytes())
        vdd.verify_signature(target)
        return
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        path = Path(folder) / vdd.INSTALLER_NAME
        url = "https://github.com/HaliComing/parsec-vdd-cli/releases/download/v1.0/" + path.name
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read(2 * 1024 * 1024)
        vdd.verify_checksum(data)
        path.write_bytes(data)
        vdd.verify_signature(path)
        path.replace(target)


if __name__ == "__main__":
    stage()
