"""A new greeting run must not unplug the desktop's virtual monitor."""
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import ledger
import run_admission
import run_cleanup
import stop_controller
import virtual_display as vdd


class DesktopDisplayLifetime(unittest.TestCase):
    def setUp(self):
        self.native = Mock()
        self.native.monitors.return_value = [dict(device="primary", primary=True, handle=1)]
        self.native.monitor_for_window.return_value = 1
        with patch.object(vdd, "_open_device", return_value=(1, "fake")), \
             patch.object(vdd.threading, "Thread"):
            self.session = vdd._Session(self.native, 42)
        self.session.index = 0
        self.session.device = "virtual"
        self.session.start = Mock(return_value={"monitor": {"device": "virtual"}})
        self.session.release = Mock()
        scoped = patch.object(vdd, "_session", self.session)
        scoped.start()
        self.addCleanup(scoped.stop)

    def activate(self):
        with patch.object(vdd, "driver_status", return_value={"installed": True}), \
             patch.object(vdd, "physical_monitors", return_value=self.native.monitors()):
            vdd.activate_virtual_display(native=self.native)

    def test_startup_finalizes_prior_run_without_unplugging_desktop(self):
        self.activate()
        with tempfile.TemporaryDirectory() as tmp, closing(ledger.connect(Path(tmp) / "test.db")) as db:
            db.execute("""INSERT INTO runs(run_id,started_at,deadline_at,target,profile_path,profile_hash,stop_reason,admission_build_id)
                          VALUES ('prev',?,'',4,'example','hash','manual_stop',?)""", (ledger.iso(ledger.now()), run_admission.BUILD_ID))
            with patch.object(stop_controller, "final_report", return_value=Path(tmp) / "report.xlsx"), \
                 patch.object(stop_controller, "report_status", return_value={"report_pending": False}):
                result = run_cleanup.close_previous(db, root=Path(tmp))
            self.assertIn("report", result[0])
            self.assertTrue(ledger.run_row(db, "prev")["finalized_at"])
        self.session.release.assert_not_called()
        self.assertIs(vdd._session, self.session)
        vdd.close_virtual_display_only(native=self.native)
        self.session.release.assert_called_once()
        self.assertIsNone(vdd._session)

    def test_idle_on_primary_keeps_desktop_session(self):
        self.activate()
        self.session.last_used -= vdd.PERSISTENT_IDLE_SECONDS + 10
        self.session.stop = Mock()
        self.session.stop.is_set.side_effect = [False, False, True]
        self.session._watch()
        self.session.release.assert_not_called()

    def test_legacy_switch_does_not_rebenchmark_desktop(self):
        self.activate()
        self.native.monitors.return_value.append(dict(device="virtual", primary=False, handle=2))
        self.session.start.return_value = {"state": "reused", "mode": "persistent"}
        with patch.object(vdd, "physical_monitors", return_value=self.native.monitors()[:1]), \
             patch.object(vdd, "is_virtual_device", return_value=True), \
             patch.object(vdd, "_wait_no_virtual"), patch.object(vdd, "_stored_startup") as benchmark:
            result = vdd.ensure(None, "run", 42, native=self.native)
            self.assertEqual(result["monitor"]["device"], "virtual")
            self.assertEqual(vdd.after_return(None, "run", 42)["state"], "kept")
        benchmark.assert_not_called()
        self.session.release.assert_not_called()

    def test_freeze_logs_screen_and_reason_without_exception_text(self):
        from hosting_sidecar.server import SidecarServer
        server = Mock(_lock=threading.RLock(), _loop_run_id="run", followup_controller=None)
        server._open_ledger.side_effect = OSError()
        alert = dict(code="capture_black_frame", matched_signal="capture_error:private path",
                     boss_on_secondary_display=False)
        SidecarServer._on_anomaly_freeze(server, alert, "run")
        server._active_loop.request_pause.assert_called_once()
        message = server.log.call_args.args[-1]
        self.assertIn("capture_reason=capture_error on_secondary=False", message)
        self.assertNotIn("private path", message)

    def test_cli_cleanup_still_releases_persistent_display(self):
        self.session.mode = "persistent"
        vdd.release_all()
        self.session.release.assert_called_once()
        self.assertIsNone(vdd._session)
