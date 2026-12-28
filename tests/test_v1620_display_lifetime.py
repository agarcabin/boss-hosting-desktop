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
        self.native.monitors.return_value.append(dict(device="virtual", primary=False, handle=2))
        with patch.object(vdd, "driver_status", return_value={"installed": True}), \
             patch.object(vdd, "physical_monitors", return_value=self.native.monitors()[:1]):
            return vdd.activate_virtual_display(native=self.native)

    def test_desktop_watch_reuses_thread_and_stops_on_exit(self):
        self.activate()
        logger = Mock()
        with patch.object(vdd.threading, "Thread") as spawn:
            vdd.observe_desktop_output(logger)
            vdd.observe_desktop_output(logger)
            spawn.assert_not_called()
        self.native.monitors.reset_mock()
        def tick(seconds):
            self.assertTrue(self.session.desktop_owned)
            self.assertEqual(seconds, 0.5)
            if self.native.monitors.called:
                self.session.stop.set()
        with patch.object(self.session.stop, "wait", side_effect=tick) as wait, \
             patch.object(vdd, "activate_virtual_display") as activate:
            self.session._watch()
            self.assertEqual(wait.call_count, 2)
            self.native.monitors.assert_called_once()
            activate.assert_not_called()
        logger.assert_not_called()

    def test_non_desktop_watch_uses_idle_interval(self):
        self.assertFalse(self.session.desktop_owned)
        def stop_on_wait(seconds):
            self.assertEqual(seconds, 5)
            self.session.stop.set()
        with patch.object(self.session.stop, "wait", side_effect=stop_on_wait) as wait:
            self.session._watch()
            wait.assert_called_once_with(5)

    def test_output_watch_logs_only_changes_and_never_moves_windows(self):
        self.activate()
        logger = Mock()
        vdd.observe_desktop_output(logger)
        self.session._check_output()
        logger.assert_not_called()
        second = self.native.monitors.return_value.pop()
        self.session._check_output()
        self.session._check_output()
        logger.assert_called_once()
        self.assertIn("vdd_output=missing", logger.call_args.args[-1])
        self.native.monitors.return_value.append(second)
        self.session._check_output()
        self.assertIn("vdd_output=restored", logger.call_args.args[-1])
        self.session.release.assert_not_called()

    def test_missing_output_rebuilds_once_and_requires_real_monitor(self):
        self.assertFalse(vdd.is_virtual_active())
        replacement = Mock(device="new", index=1, native=self.native)
        replacement.stop.is_set.return_value = False
        def attach(**kwargs):
            self.native.monitors.return_value.append(dict(device="new", primary=False, handle=3))
            return {"state": "started"}
        replacement.start.side_effect = attach
        with patch.object(vdd, "_wait_monitor", return_value=(None, self.native.monitors())), \
             patch.object(vdd, "physical_monitors", return_value=self.native.monitors()[:1]), \
             patch.object(vdd, "driver_status", return_value={"installed": True}), \
             patch.object(vdd, "_Session", return_value=replacement) as create:
            result = vdd.activate_virtual_display(native=self.native)
            self.assertEqual(result["monitor"]["device"], "new")
            self.assertIsNotNone(result["recovery"])
            self.assertTrue(vdd.is_virtual_active())
            self.session.release.assert_called_once()
            create.assert_called_once()

    def test_transient_loss_reuses_without_unplugging(self):
        def reappears(*args):
            second = dict(device="virtual", primary=False, handle=2)
            self.native.monitors.return_value.append(second)
            return second, self.native.monitors()
        with patch.object(vdd, "_wait_monitor", side_effect=reappears), \
             patch.object(vdd, "physical_monitors", return_value=self.native.monitors()[:1]), \
             patch.object(vdd, "driver_status", return_value={"installed": True}):
            self.assertIsNone(vdd.activate_virtual_display(native=self.native)["recovery"])
            self.session.release.assert_not_called()

    def test_missing_after_start_fails_closed(self):
        def disconnect(**kwargs):
            self.native.monitors.return_value.pop()
            return {"monitor": {"device": "virtual"}}
        self.session.start.side_effect = disconnect
        with self.assertRaisesRegex(vdd.VirtualDisplayError, "monitor_not_detected"):
            self.activate()
        self.assertIsNone(vdd._session)

    def test_external_display_appearing_during_retry_never_unplugs_it(self):
        second = dict(device="external", primary=False, handle=2)
        with patch.object(vdd, "physical_monitors", return_value=self.native.monitors()[:1]), \
             patch.object(vdd, "_wait_monitor", return_value=(second, [*self.native.monitors(), second])), \
             patch.object(vdd, "_Session") as create:
            with self.assertRaisesRegex(vdd.VirtualDisplayError, "topology_changed"):
                vdd.activate_virtual_display(native=self.native)
            create.assert_not_called()
            self.session.release.assert_not_called()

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
