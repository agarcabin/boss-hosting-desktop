"""Sidecar CLI peer for the Windows named-pipe tests."""
import os
from pathlib import Path
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "engine"))

from adapters.boss_electron import BossElectronAdapter
from hosting_sidecar.server import SidecarServer, main
from platform_client import PlatformClient


class SyntheticBackend:
    def list_boss_processes(self):
        if os.environ["PIPE_TEST_PROBE"] == "health" and threading.current_thread() is threading.main_thread():
            Path(os.environ["BOSS_HOSTING_DESKTOP_STATE_DIR"], "health-probe-entered").touch()
            threading.Event().wait()
        return []

    def list_top_windows(self, pids):
        return []


class SyntheticBoss(BossElectronAdapter):
    def read_current_native_account_id(self):
        marker = Path(os.environ["BOSS_HOSTING_DESKTOP_STATE_DIR"], "record-probe-entered")
        with marker.open("a", encoding="ascii") as stream:
            stream.write("entered\n")
        threading.Event().wait()


class SyntheticPlatform(PlatformClient):
    def candidate_name_scope(self):
        return "fixture-platform"


def make_server(**kwargs):
    probe = os.environ["PIPE_TEST_PROBE"]
    boss_type = SyntheticBoss if probe == "records" else BossElectronAdapter
    platform_type = SyntheticPlatform if probe == "records" else PlatformClient
    return SidecarServer(
        boss_adapter=boss_type(backend=SyntheticBackend()),
        platform_client=platform_type(in_memory=True),
        vdd_closer_fn=lambda: {"ok": True, "virtual_display_closed": False},
        **kwargs,
    )


if __name__ == "__main__":
    main(server_factory=make_server)
