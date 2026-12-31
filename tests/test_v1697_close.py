"""Synthetic, offline regressions for delayed background resume close."""
from dataclasses import replace
from types import SimpleNamespace as NS
import threading
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import electron_greeting_loop as egl
import test_electron_greeting_loop as fixture
import test_v1651_resume_wait as recovery


class BackgroundReview(unittest.TestCase):
    def setUp(self):
        case = recovery.TestBackdrop()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.loop, self.card = case.recovery()
        loop, a = self.loop, case.adapter
        self.a = a
        del loop._close_resume_overlay
        loop._emit_log = Mock()
        loop._stop_event = threading.Event()
        loop._pause_event = threading.Event()
        loop._monotonic = lambda: 10.
        loop._sleep = lambda seconds: None
        loop.config = NS(close_overlay_timeout_s=.01, poll_interval_s=.01)
        self.ov = replace(case.dialog, dialog_automation_id="boss-dynamic-dialog-sample",
                          resume_anchor_id="anchor", close_button=None)
        self.dialog = NS(CurrentAutomationId=self.ov.dialog_automation_id)
        self.io = Mock()
        a.dismiss_resume_overlay_fallback = self.io.fallback
        a.dismiss_resume_backdrop = self.io.mask
        a.dispatch_action_once = self.io.uia
        a.backend.send_escape_key_to_renderer = self.io.esc
        self.io.fallback.return_value = True

    def staged(self, second, probes):
        self.a.probe_resume_dialog = Mock(side_effect=[self.dialog, self.dialog] + probes)
        self.a.extract_resume_overlay = Mock(side_effect=[self.ov, second])
        ticks = iter((0., 1., 2., 3., 4., 5., 6., 7., 8., 9.))
        self.loop._monotonic = lambda: next(ticks)

    def test_replaced_dialog_must_clear_twice_without_acting_on_replacement(self):
        replacement = NS(CurrentAutomationId="boss-dynamic-dialog-changing")
        self.a.probe_resume_dialog = Mock(side_effect=[self.dialog, replacement, replacement, None, None])
        self.a.extract_resume_overlay = Mock(return_value=self.ov)
        self.assertFalse(self.loop._close_resume_overlay(self.ov))
        self.assertEqual(self.loop._pending_close_hold, "replaced")
        self.assertTrue(self.loop._recover_stuck_before_retry(self.card))
        self.assertEqual(self.a.probe_resume_dialog.call_count, 5)
        self.assertIsNone(self.loop._pending_close)
        self.io.fallback.assert_called_once()
        self.io.mask.assert_not_called()
        self.io.esc.assert_not_called()

    def test_replaced_dialog_still_visible_never_authorizes_close_or_retry(self):
        self.loop._stuck_resume = self.ov
        self.loop._pending_close_hold = "replaced"
        self.a.probe_resume_dialog = Mock(return_value=NS(CurrentAutomationId="other"))
        self.assertFalse(self.loop._recover_stuck_before_retry(self.card))
        self.assertFalse(self.io.mock_calls)

    def test_foreground_escape_rebinds_instead_of_sending_again(self):
        self.staged(self.ov, [None, None])
        self.io.fallback.side_effect = lambda *a, **k: be._close_step("esc:foreground:queued") or True
        self.assertTrue(self.loop._close_resume_overlay(self.ov))
        self.io.fallback.assert_called_once()
        self.io.esc.assert_not_called()
        self.io.mask.assert_not_called()

    def test_close_zoom_only_restores_same_foreground_window_without_user_input(self):
        from hosting_sidecar.window_zoom import watch_resume_close, Frame
        win = NS(pid=1, hwnd=22)
        boss = NS(bound_window=win, bound_state="workbench_ready")
        original = Frame(22, 1, True, (0, 0, 800, 600), 4, 168)
        smaller = replace(original, zoomed=False, rect=(20, 20, 720, 550))
        for after, foreground, tick, allowed in (
                (smaller, 22, 8, True), (smaller, 22, 9, False), (smaller, 23, 8, False),
                (replace(smaller, monitor=5), 22, 8, False), (None, 22, 8, False),
                (original, 22, 8, False)):
            native = Mock()
            native.api.GetForegroundWindow.return_value = 22
            native.api.GetLastInputInfo.side_effect = lambda ref: ref._obj.__setitem__(1, value) or True
            native.sample.side_effect = [original, after]
            value = 8
            check = watch_resume_close(boss, native=native)
            native.api.GetForegroundWindow.return_value = foreground
            value = tick
            check(lambda: True)
            self.assertEqual(native.restore.called, allowed)

    def test_missing_identity_then_double_clear(self):
        self.staged(replace(self.ov, native_geek_id=""), [None, None])
        with patch("uia_metrics.record") as record:
            self.assertTrue(self.loop._close_resume_overlay(self.ov))
        self.assertEqual(self.a.probe_resume_dialog.call_count, 4)
        self.io.fallback.assert_called_once()
        self.io.mask.assert_not_called()
        self.io.esc.assert_not_called()
        self.io.uia.assert_not_called()
        stat = record.call_args
        self.assertEqual(stat.args, ("close",))
        self.assertEqual(stat.kwargs["uncertain"], 1)
        self.assertEqual(stat.kwargs["closed"], 1)
        self.assertTrue(all(type(v) is int for v in stat.kwargs.values()))

    def test_wrong_candidate_never_retried(self):
        self.staged(replace(self.ov, native_geek_id="other"), [])
        self.assertFalse(self.loop._close_resume_overlay(self.ov))
        self.assertFalse(self.loop._recover_stuck_before_retry(self.card))
        self.assertEqual(self.a.probe_resume_dialog.call_count, 2)
        self.io.mask.assert_not_called()
        self.io.esc.assert_not_called()

    def test_residual_frame_keeps_pending_close(self):
        self.staged(replace(self.ov, native_account_id=""), [None] * 4)
        self.a.bound_layers.resume_frame = object()
        self.assertFalse(self.loop._close_resume_overlay(self.ov))
        self.assertIs(self.loop._pending_close, self.ov)
        self.io.mask.assert_not_called()

    def test_absence_then_reappearance_is_not_clean(self):
        self.staged(None, [None, self.dialog])
        self.assertFalse(self.loop._close_resume_overlay(self.ov))
        self.io.mask.assert_not_called()

    def test_account_change_and_login_block_clearance(self):
        for change in ("account", "login"):
            with self.subTest(change=change):
                self.staged(None, [None, None])
                self.a.read_bound_native_account_id = lambda: "other" if change == "account" else "acct"
                self.a.detect_state.return_value["state"] = "login_required" if change == "login" else "workbench_ready"
                self.assertFalse(self.loop._close_resume_overlay(self.ov))
                self.io.mask.assert_not_called()

    def test_unknown_legacy_dispatch_is_read_only(self):
        ov = replace(self.ov, close_button=object())
        self.a.resume_control_current = Mock(return_value=True)
        self.a.probe_resume_dialog = Mock(return_value=self.dialog)
        self.io.uia.side_effect = be.BossElectronError("uia3_action_dispatch_failed:legacy")
        self.assertFalse(self.loop._close_resume_overlay(ov))
        self.io.uia.assert_called_once()
        self.io.fallback.assert_not_called()
        self.io.esc.assert_not_called()
        self.io.mask.assert_not_called()

    def test_incomplete_probe_cannot_claim_empty(self):
        self.staged(None, [be.BossElectronError("incomplete")] * 4)
        self.assertFalse(self.loop._close_resume_overlay(self.ov))
        self.io.mask.assert_not_called()

    def test_uncertain_recovery_observes_without_clicking(self):
        self.loop._stuck_resume = self.ov
        self.a.probe_resume_dialog = Mock(side_effect=[self.dialog, self.dialog, None, None])
        self.a.extract_resume_overlay = Mock(side_effect=[replace(self.ov, native_geek_id=""), self.ov])
        self.assertTrue(self.loop._recover_stuck_before_retry(self.card))
        self.io.fallback.assert_not_called()
        self.io.mask.assert_not_called()

    def test_provider_failure_and_truncated_tree_are_not_empty(self):
        root = NS(CurrentAutomationId="root", CurrentIsOffscreen=False)
        with self.assertRaises(be.BossElectronError):
            be._find_resume_dialog(root, None, strict=True, batch_children=Mock(side_effect=ValueError()))
        with self.assertRaises(be.BossElectronError):
            be._find_resume_dialog(root, None, strict=True, batch_children=lambda node: [(node, ("a", False))])

    def test_legacy_unknown_outcome_never_invokes_second_pattern(self):
        control = Mock()
        control.GetCurrentPattern.return_value.DoDefaultAction.side_effect = RuntimeError("timeout")
        with patch.object(be, "assert_safe_action_target"), self.assertRaises(be.BossElectronError):
            be.dispatch_uia3_action(control, retry_after_dispatch=False)
        control.GetCurrentPattern.assert_called_once_with(be.PAT_LEGACY)

    def test_close_review_is_independent_from_open_retry(self):
        f = fixture.ElectronGreetingLoopTests()
        f.setUp()
        self.addCleanup(f.tearDown)
        h = fixture._MockBossHarness([fixture._CandidateFixture(
            "recheck", ["电子测试 3年"], "电子测试与产线检验经验。")])
        loop = f._build_loop(fixture._write_job_md(f.tmp_dir, min_view_s=0), h, dry_run=True)
        loop._ensure_run_record()
        def slow(card, retry):
            loop._last_open_failure_reason = ("previous_resume_overlay_not_closed" if retry
                                              else "resume_overlay_open_timeout")
        loop._open_resume_overlay = Mock(side_effect=slow)
        loop._recover_stuck_before_retry = Mock(return_value=True)
        summary = egl.LoopSummary(loop.run_id, loop.position, "running", "", 1, True)
        card = h._cards[0]
        self.assertEqual(loop._process_single_card(card, egl.candidate_fingerprint(card), summary), "skipped")
        self.assertEqual(loop._open_resume_overlay.call_count, 2)
        loop._recover_stuck_before_retry.assert_called_once()
        self.assertEqual((h.greet_clicks, h.open_clicks), (0, 0))
