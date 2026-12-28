"""Synthetic active-run controls, with no live UI, scheduling or messages."""
import threading
import unittest
from unittest.mock import Mock

from hosting_sidecar.server import SidecarServer
from hosting_sidecar.protocol import ProtocolError


class ContinueTests(unittest.TestCase):
    def setUp(self):
        self.s = s = SidecarServer.__new__(SidecarServer)
        s._lock = threading.RLock()
        s._active_run_id = s._loop_run_id = "r"
        s._active_loop = Mock()
        s._active_loop_config = Mock(quota_store=None)
        s._terminating = threading.Event()
        s._stopping_run_ids = set()
        s._schedule_managed_run = True
        s.platform_client = Mock(is_authenticated=False)
        s._current_hosting_runtime_state = Mock(return_value=("running", "combined"))
        s._rpc_run_status = Mock(return_value=dict(run_id="r", phase="running", sent=5))
        s._rpc_run_start = Mock(side_effect=AssertionError("duplicate task"))
        s.log = Mock()
        self.params = dict(run_id="r", continue_active=True)

    def test_running_keeps_existing_run_and_schedule(self):
        result = self.s._rpc_run_force_start_from_current_resume(self.params)
        self.s._active_loop.request_skip_current.assert_called_once()
        self.assertEqual((result["run_id"],result["sent"]), ("r",5))
        self.assertTrue(self.s._schedule_managed_run)

    def test_paused_checks_alert_before_resuming(self):
        s = self.s
        s._current_hosting_runtime_state.return_value = ("paused","combined")
        s.anomaly_monitor = Mock()
        s.anomaly_monitor.check_before_resume.return_value = dict(
            can_resume=False, alert={"code":"human_verification_required"})
        s._control_run = Mock(return_value=dict(run_id="r", phase="running"))
        with self.assertRaises(ProtocolError):
            s._rpc_run_force_start_from_current_resume(self.params)
        s._control_run.assert_not_called()
        s.anomaly_monitor.check_before_resume.return_value = dict(can_resume=True)
        s._schedule_account_key = Mock(return_value="a")
        s.schedule_store = Mock()
        s.schedule_store.get_config.return_value = dict(armed=False)
        s._rpc_run_force_start_from_current_resume(self.params)
        s._control_run.assert_called_once_with({"run_id":"r","_skip_current":True},"resume")

    def test_stale_click_and_stop_cannot_start_or_skip_another_run(self):
        s = self.s
        with self.assertRaises(ProtocolError):
            s._rpc_run_force_start_from_current_resume(dict(self.params, run_id="old"))
        s._stopping_run_ids.add("r")
        with self.assertRaises(ProtocolError):
            s._rpc_run_force_start_from_current_resume(self.params)
        s._active_loop.request_skip_current.assert_not_called()
