import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import capture_control
import focus_guard
import foreground_activity
import workflow_windows

try:  # Optional in minimal cryptography-only test environments.
    import workflow_runner
except ModuleNotFoundError:  # pragma: no cover - exercised only without requirements.txt
    workflow_runner = None


class FocusGuardTests(unittest.TestCase):
    def test_foreground_fallback_checks_ime_input_caret_and_focus_race(self):
        def gui_info(_thread, info):
            info._obj.active = 200
            info._obj.focus = 201
            info._obj.caret = caret
            return known

        api = SimpleNamespace(GetGUIThreadInfo=gui_info, GetLastInputInfo=lambda _info: True)
        kernel = SimpleNamespace(GetTickCount=lambda: ticks)
        for fg, ime, ticks, caret, known, ready in (
            ([200, 200], False, 4000, None, True, True),
            ([200], True, 4000, None, True, False),
            ([200], False, 20, None, True, False),
            ([200], False, 4000, 201, True, False),
            ([100], False, 4000, None, True, False),
            ([200], False, 4000, None, False, False),
            ([200, 100], False, 4000, None, True, False),
        ):
            with self.subTest(fg=fg, ime=ime, ticks=ticks, caret=caret, known=known):
                with patch.object(focus_guard, "_kernel32", kernel), \
                        patch.object(focus_guard, "foreground_window", side_effect=fg), \
                        patch.object(focus_guard, "composition_visible", return_value=ime):
                    self.assertEqual(focus_guard.foreground_input_ready(200, api), ready)

    def test_foreground_input_allows_verified_editor_caret_and_unknown_ime_defers(self):
        def gui_info(_thread, info):
            info._obj.active = 200
            info._obj.focus = 201
            info._obj.caret = 201
            return True

        api = SimpleNamespace(GetGUIThreadInfo=gui_info, GetLastInputInfo=lambda _info: True)
        kernel = SimpleNamespace(GetTickCount=lambda: 4000)
        with patch.object(focus_guard, "_kernel32", kernel), \
                patch.object(focus_guard, "foreground_window", side_effect=[200, 200]), \
                patch.object(focus_guard, "composition_visible", return_value=False):
            self.assertTrue(focus_guard.foreground_input_ready(200, api, focused_editor=True))
        with patch.object(focus_guard, "_user32", SimpleNamespace(EnumWindows=lambda _cb, _lp: 0)):
            with self.assertRaisesRegex(focus_guard.UserTyping, "foreground_ime_state_unknown"):
                focus_guard.composition_visible(strict=True)

    def test_resume_scroll_defers_until_composition_closes(self):
        with patch.object(focus_guard, "composition_visible", side_effect=(True, False)):
            with self.assertRaises(focus_guard.ResumeScrollDeferred):
                focus_guard.require_resume_scroll_ready()
            focus_guard.require_resume_scroll_ready()

    def test_resume_retry_waits_for_a_fresh_quiet_interval(self):
        if workflow_runner is None:
            self.skipTest("workflow_runner requires engine/requirements.txt dependencies")
        runner = workflow_runner.Runner.__new__(workflow_runner.Runner)
        runner.data = {"resume_ime_pending": True, "scheduler_state": focus_guard.RESUME_IME_WAIT,
                       "phase_started_elapsed": 60, "candidate": {"candidate_id": "same"}}
        runner.resume_ime_quiet_since = None
        runner.status = lambda state: {"state": state}
        runner.save = Mock()
        visibility = (True, False, False, True, False, False)
        with patch.object(focus_guard, "composition_visible", side_effect=visibility), \
                patch.object(workflow_runner.time, "monotonic", side_effect=(10, 10.2, 12, 12.5)):
            for _ in range(5):
                self.assertEqual(runner.wait_for_resume_ime()["state"], focus_guard.RESUME_IME_WAIT)
            self.assertIsNone(runner.wait_for_resume_ime())
        self.assertEqual(runner.data, {"candidate": {"candidate_id": "same"}})
        runner.save.assert_called_once_with()

    def test_foreground_is_bound_only_for_bound_window(self):
        with patch.object(focus_guard, "_bound_window", return_value=200), \
                patch.object(focus_guard, "_foreground_window", return_value=200):
            self.assertTrue(focus_guard.foreground_is_bound())
        with patch.object(focus_guard, "_bound_window", return_value=200), \
                patch.object(focus_guard, "_foreground_window", return_value=100):
            self.assertFalse(focus_guard.foreground_is_bound())

    def test_boss_foreground_skips_wait(self):
        with patch.object(focus_guard, "_bound_window", return_value=200):
            result = focus_guard.wait_for_safe(
                foreground=lambda: 200,
                last_input_age=lambda: 0,
                composition_visible=lambda: False,
                clock=lambda: 0,
                sleep=lambda _seconds: self.fail("must not wait"),
            )
        self.assertEqual(result["state"], "boss_foreground")

    def test_keyboard_input_no_longer_defers(self):
        with patch.object(focus_guard, "_bound_window", return_value=200):
            result = focus_guard.wait_for_safe(
                foreground=lambda: 100,
                last_input_age=lambda: 0.0,
                composition_visible=lambda: False,
                sleep=lambda _seconds: self.fail("keyboard input must not wait"),
            )
        self.assertEqual(result["state"], "idle")
        self.assertEqual(result["waited_seconds"], 0.0)

    def test_visible_composition_waits_until_it_closes(self):
        now = [0.0]
        visible = [True]

        def advance(seconds):
            now[0] += seconds
            if now[0] >= 1.0:
                visible[0] = False

        with patch.object(focus_guard, "_bound_window", return_value=200):
            result = focus_guard.wait_for_safe(
                foreground=lambda: 100,
                last_input_age=lambda: 99.0,
                composition_visible=lambda: visible[0],
                sleep=advance,
                quiet_seconds=3.0,
            )
        self.assertEqual(result["state"], "idle")
        self.assertGreaterEqual(now[0], 1.0)
        self.assertLess(now[0], 3.0)

    def test_visible_composition_is_capped_at_three_seconds(self):
        now = [0.0]

        def advance(seconds):
            now[0] += seconds

        with patch.object(focus_guard, "_bound_window", return_value=200):
            result = focus_guard.wait_for_safe(
                foreground=lambda: 100,
                composition_visible=lambda: True,
                sleep=advance,
                quiet_seconds=3.0,
            )
        self.assertEqual(result["state"], "idle")
        self.assertGreaterEqual(now[0], 3.0)
        self.assertLessEqual(now[0], 3.2)

    def test_only_background_uia_actions_require_guard(self):
        self.assertTrue(
            focus_guard.requires_guard(
                ["powershell.exe", "-File", "guarded-uia-action.ps1", "-Action", "Invoke"]
            )
        )
        self.assertTrue(
            focus_guard.requires_guard(
                ["powershell.exe", "-File", "guarded-uia-action.ps1", "-Action", "Scroll"]
            )
        )
        self.assertFalse(
            focus_guard.requires_guard(
                ["powershell.exe", "-File", "guarded-uia-action.ps1", "-Action", "Probe"]
            )
        )
        self.assertFalse(
            focus_guard.requires_guard(["powershell.exe", "-File", "workflow-uia.ps1"])
        )

    def test_activity_track_pauses_on_continuous_input(self):
        with patch.object(focus_guard, "requires_guard", return_value=True), \
                patch.object(
                    focus_guard,
                    "wait_for_safe",
                    side_effect=focus_guard.UserTyping("正在输入"),
                ):
            with self.assertRaises(capture_control.CaptureInterrupted):
                with foreground_activity.track(
                    None,
                    "run",
                    ["powershell.exe", "-File", "guarded-uia-action.ps1", "-Action", "Invoke"],
                ):
                    self.fail("guarded action must not run while the user is typing")

    def test_background_uia_query_does_not_restore_foreground(self):
        adapter = object.__new__(workflow_windows.WindowsAdapter)
        adapter.hwnd = 200
        result = type("Result", (), {"returncode": 0, "stdout": '{"state":"ready"}'})()
        with patch.object(workflow_windows.subprocess, "run", return_value=result), \
                patch.object(focus_guard, "restore_foreground") as restore:
            self.assertEqual(adapter.uia3("ensure-recommendation"), {"state": "ready"})
            restore.assert_not_called()

    def test_secondary_zero_focus_loop_never_pauses_on_focus_guard_timeout(self) -> None:
        import threading
        import electron_greeting_loop as egl

        loop = object.__new__(egl.ElectronGreetingLoop)
        loop.config = SimpleNamespace(focus_timeout_seconds=0.3)
        loop._stop_event = threading.Event()
        loop._pause_event = threading.Event()
        loop._skip_current = threading.Event()
        loop._composition_visible = Mock(side_effect=AssertionError("background must not query IME"))
        loop._foreground_window = lambda: 9999
        loop._monotonic = Mock(side_effect=[0.0, 0.5, 1.0])
        loop._sleep = Mock(side_effect=AssertionError("zero-focus secondary loop must not sleep for IME"))
        loop._emit_log = Mock()
        loop._ledger_control_state = lambda: "running"
        loop._update_duration = Mock()
        loop._is_window_lost_check_enabled = lambda: False
        loop._last_clean_gate_mono = -999.0
        loop._run_id = "run-sec"
        loop.anomaly_monitor = SimpleNamespace(
            _on_alert=None,
            inspect_once=lambda **_kw: SimpleNamespace(anomaly_detected=False, alert=None),
            active_alert_dict=lambda: None,
        )
        loop.boss = SimpleNamespace(
            is_on_secondary_display=lambda: True,
            current_display_info=lambda: ("secondary", "副屏"),
            bound_window=SimpleNamespace(hwnd=1001),
            backend=SimpleNamespace(noactivate_window_scope=lambda _h: None),
        )
        loop._pre_action_gate(check_screenshot=False, allow_recent_scan=False)
        loop._emit_log.assert_not_called()

        # Primary zero-focus background mode (noactivate_window_scope + foreground != BOSS) also skips wait.
        loop.boss.is_on_secondary_display = lambda: False
        loop.boss.current_display_info = lambda: ("primary", "主屏")
        loop._pre_action_gate(check_screenshot=False, allow_recent_scan=False)
        loop._emit_log.assert_not_called()


if __name__ == "__main__":
    unittest.main()
