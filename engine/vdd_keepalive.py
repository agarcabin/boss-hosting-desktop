"""Independent heartbeat for the desktop-owned virtual monitor."""
import subprocess
import sys
import threading
import time
from pathlib import Path


def start(handle):
    import _winapi
    from windows_process import hidden_options
    proc = _winapi.GetCurrentProcess()
    shared = _winapi.DuplicateHandle(proc, handle, proc, 0, True, _winapi.DUPLICATE_SAME_ACCESS)
    try:
        options = hidden_options()
        options["startupinfo"].lpAttributeList = {"handle_list": [shared]}
        return subprocess.Popen(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve()), str(shared)],
            close_fds=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, **options,
        )
    finally:
        _winapi.CloseHandle(shared)


def run(update):
    stop = threading.Event()
    def watch_owner():
        sys.stdin.buffer.read(1)  # EOF on parent exit
        stop.set()
    threading.Thread(target=watch_owner, daemon=True).start()
    previous = last_report = None
    peak = 0
    while not stop.is_set():
        update()
        now = time.monotonic()
        if previous is not None:
            peak = max(peak, round((now - previous) * 1000))
        previous = now
        if last_report is None or now - last_report >= 1:
            print(peak, flush=True)
            last_report = now
        stop.wait(.05)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from virtual_display import IOCTL_UPDATE, _ioctl
    device = int(sys.argv[1])
    run(lambda: _ioctl(device, IOCTL_UPDATE))
