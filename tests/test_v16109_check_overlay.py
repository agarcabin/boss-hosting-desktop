"""Self-check event lifecycle on a synthetic desktop. No real window or network."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from test_beta12_eight_improvements import TEST_TOKEN, _DummyPlatform, _make_provider
from test_planned_boss_restart import workbench
from hosting_sidecar.server import SidecarServer


class FakeBoss:
    def detect_state(self, **kwargs):
        return workbench(17, 42)

    def self_check(self, include_screenshot=True):
        return {**workbench(17, 42), "healthy": True, "main_process_count": 1,
                "document_count": 2, "screenshot_check": {"ok": True}, "blocking_issues": []}

    def list_display_monitors(self):
        return [{"is_primary": True, "width": 1920, "height": 1080}]

    def inspect_window_health(self, **kwargs):
        return {"ok": True, "state": "workbench_ready"}

    def fetch_published_jobs(self, **kwargs):
        return {"ok": True, "source": "job_management", "total_count": 1,
                "jobs": [{"key": "j1", "title": "测试岗位", "status": "active"}]}


class CheckOverlayTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        tmp = Path(td.name)
        s = self.server = SidecarServer(
            bearer_token=TEST_TOKEN, provider=_make_provider(tmp), boss_adapter=FakeBoss(),
            platform_client=_DummyPlatform(), db_path=tmp / "ledger.sqlite3",
            reply_db_path=tmp / "reply.sqlite3", auto_start_monitor=False)
        self.addCleanup(s.stop_retry_flush_worker)
        s._schedule_background_queue_flush = Mock(return_value=False)
        s._record_self_check_timing = Mock()
        s._presence_stop = Mock()
        s._presence_stop.is_set.return_value = False
        s._workbench_probe = None
        s._render_startup_pending = False
        s._daily_check_key = Mock(return_value=None)
        self.events = []
        s.emit_event = lambda method, event: self.events.append((method, event))

    def check(self):
        return self.server._rpc_system_self_check({
            "startup": True, "check_id": "new", "check_updates": False})

    def snapshots(self):
        return [e for m, e in self.events if m == "event.self_check_progress"]

    def overlays(self):
        return [e for m, e in self.events if m == "event.boss_jobs_fetch_state"]

    def test_parallel_tail_and_monthly_stay_covered_until_terminal_progress(self):
        s = self.server
        reminder = threading.Event()
        release = threading.Event()
        def read(_params):
            reminder.set()
            release.wait(3)

        s._xiaoba_setting = read
        worker = threading.Thread(target=s._rpc_xiaoba, args=({"check_id": "new"},))
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(release.set)
        self.assertTrue(reminder.wait(2))

        original = s.emit_event
        def observe(method, event):
            original(method, event)
            if event.get("stage_label") == "核对小八提醒":
                self.assertTrue(s._check_overlay_active)
                self.assertTrue(self.snapshots()[-1]["running"])
                release.set()

        s.emit_event = observe
        s._presence_stop.wait.side_effect = lambda _delay: self.assertTrue(s._check_overlay_active)
        result = self.check()
        self.assertTrue(result["ok"])
        self.assertTrue(release.is_set())
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(s._check_reminders, {})
        snapshots = self.snapshots()
        self.assertTrue(all(e["check_id"] == "new" for e in snapshots))
        sequence = [e["sequence"] for e in snapshots]
        self.assertEqual(sequence, sorted(set(sequence)))
        self.assertFalse(snapshots[-1]["running"])
        self.assertIn("monthly_data", [e["active_step_id"] for e in snapshots])
        overlays = self.overlays()
        self.assertEqual([e["phase"] for e in overlays if e["phase"] in ("started", "finished")],
                         ["started", "finished"])
        self.assertEqual(overlays[-1]["step_id"], "monthly_data")
        self.assertGreater(self.events.index(("event.boss_jobs_fetch_state", overlays[-1])),
                           self.events.index(("event.self_check_progress", snapshots[-1])))
        self.assertFalse(s._check_overlay_active)

    def test_login_releases_mask_then_restores_on_real_workbench(self):
        s = self.server
        win = workbench(17, 42)
        states = iter([win, {"state": "login_page"}])
        s.boss.detect_state = lambda **kwargs: next(states, win)
        showing = []
        s._presence_stop.wait.side_effect = lambda _delay: showing.append(s._check_overlay_active)
        self.check()
        self.assertEqual(showing[:3], [True, False, True])
        self.assertEqual([e["phase"] for e in self.overlays() if e["phase"] != "progress"],
                         ["started", "stopped", "started", "update_target", "finished"])

    def test_restart_wait_and_cancel_do_not_mask_controls(self):
        s = self.server
        def cancel():
            s._show_check_overlay(None)
            s._begin_restart_wait()
            self.assertFalse(s._check_overlay_active)
            s._show_check_overlay(None)
            self.assertFalse(s._check_overlay_active)
            wait = s._rpc_system_self_check_status({})["restart_wait"]
            s._rpc_restart_wait_action({"action": "cancel", "wait_id": wait["wait_id"]})
            return False
        s._wait_startup_workbench = cancel
        self.assertTrue(self.check()["cancelled"])
        self.assertFalse(self.snapshots()[-1]["running"])
        self.assertIsNone(self.snapshots()[-1]["restart_wait"])
        self.assertFalse(s._check_overlay_active)
        self.assertEqual(self.overlays()[-1]["phase"], "stopped")

    def test_concurrent_rejection_cannot_stop_original_round(self):
        s = self.server
        def reject(_delay):
            with self.assertRaisesRegex(RuntimeError, "正在进行"):
                self.check()
            self.assertTrue(s._check_overlay_active)
            self.assertEqual(s._self_check_in_progress, 1)
        s._presence_stop.wait.side_effect = reject
        self.check()
        self.assertEqual(s._self_check_in_progress, 0)
        self.assertEqual(sum(e["phase"] == "finished" for e in self.overlays()), 1)

    def test_late_failure_never_leaves_green_or_running_lights_or_native_mask(self):
        s = self.server
        def fail(*args):
            self.assertTrue(s._check_overlay_active)
            self.assertEqual(self.snapshots()[-1]["active_step_id"], "monthly_data")
            raise RuntimeError("monthly failed")

        with patch.object(s, "_check_monthly", fail), self.assertRaisesRegex(RuntimeError, "monthly failed"):
            self.check()
        end = self.snapshots()[-1]
        self.assertFalse(end["running"])
        self.assertFalse(end["ok"])
        self.assertEqual(end["items"][-1]["status"], "failed")
        self.assertFalse(self.overlays()[-1]["ok"])
        self.assertFalse(s._check_overlay_active)
        self.assertEqual(s._self_check_in_progress, 0)

    def test_timing_write_failure_still_releases_mask(self):
        self.server._record_self_check_timing.side_effect = OSError("timing write failed")
        self.assertTrue(self.check()["ok"])
        self.assertFalse(self.server._check_overlay_active)
        self.assertEqual(self.server._self_check_in_progress, 0)
        self.assertEqual(self.overlays()[-1]["phase"], "finished")

    def test_stop_while_monthly_is_running_closes_immediately(self):
        s = self.server
        def stop(*args):
            self.assertTrue(s._check_overlay_active)
            s._stop_check()
            self.assertTrue(s._monthly_cancel.is_set())
            self.assertFalse(s._check_overlay_active)
            s._update_self_check_step("monthly_data", status="passed", detail="late result")
        with patch.object(s, "_check_monthly", stop):
            result = self.check()
        self.assertTrue(result["cancelled"])
        self.assertFalse(self.snapshots()[-1]["running"])
        self.assertFalse(any(it["status"] == "running" for it in self.snapshots()[-1]["items"]))
        self.assertEqual(self.overlays()[-1]["phase"], "stopped")
        self.assertTrue(self.check()["ok"])

    def test_manual_prior_workbench_is_probed_before_document_enumeration(self):
        s = self.server
        s._confirmed_workbench = (17, 42)
        s._use_job_worker = s._auto_run_loop = True
        s._workbench_probe = Mock(return_value="ready")
        s._read_surface = Mock(return_value="ready")
        s._startup_render_check = Mock(return_value=False)
        def check_first():
            self.assertTrue(s._check_overlay_active)
            s._read_surface.assert_called_once_with((17, 42), "manual_overlay")
            raise RuntimeError("end test")
        s._wait_startup_workbench = check_first
        with self.assertRaisesRegex(RuntimeError, "end test"):
            s._rpc_system_self_check({"startup": False, "check_id": "manual", "check_updates": False})
        self.assertEqual(self.overlays()[-1]["phase"], "finished")

    def test_captcha_clears_overlay_and_prevents_reopening_during_same_check(self):
        s = self.server
        def during_check(*args):
            self.assertTrue(s._check_overlay_active)
            s._on_anomaly_freeze({"code": "human_verification_required"}, None)
            self.assertFalse(s._check_overlay_active)
            s._show_check_overlay(None)
            self.assertFalse(s._check_overlay_active)
            raise RuntimeError("verification")
        with patch.object(s, "_check_monthly", during_check), patch.object(s, "_notice_fault"), \
                self.assertRaisesRegex(RuntimeError, "verification"):
            self.check()
        self.assertEqual(self.overlays()[-1]["phase"], "stopped")
