"""Offline resume lifecycle, modal discovery and report isolation regressions."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import test_electron_greeting_loop as fixture
import test_beta16_schedule_reminders_resume as schedule
import test_v1667_resume_close as close
import test_v1651_resume_wait as recovery


class ReportIsolation(unittest.TestCase):
    def test_spool_follows_ledger_even_when_process_has_default_profile(self):
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as shared:
            default = Path(shared) / "error_reports_queue.json"
            default.write_bytes(b'[{"owner":"untouched"}]')
            with patch("state_paths.error_reports_queue_path", return_value=default):
                srv = schedule._make_server(Path(td))
                try:
                    reporter = srv.error_reporter
                    self.assertEqual(reporter.queue_path, Path(td) / default.name)
                    self.assertEqual(reporter.pending_count, 0)
                    reporter._is_online_ready = lambda: False
                    self.assertTrue(reporter.submit_report(title="offline fixture")["queued"])
                    self.assertEqual(len(json.loads(reporter.queue_path.read_text("utf-8-sig"))), 1)
                    self.assertEqual(default.read_bytes(), b'[{"owner":"untouched"}]')
                finally:
                    srv.shutdown(timeout_seconds=3)


class ModalTests(unittest.TestCase):
    def setUp(self):
        self.case = fixture.ElectronGreetingLoopTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.boss = fixture._PinnedHarness([fixture._CandidateFixture(
            "fixture", ["电子测试 3年"], "三年电子测试和产线检验经验，熟练使用万用表与示波器执行检验标准。")])
        self.loop = self.case._build_loop(fixture._write_job_md(self.case.tmp_dir), self.boss, target=1)
        self.loop._ensure_run_record()
        self.card = self.boss._cards[0]

    def test_mounting_third_read_one_click(self):
        read = self.boss.extract_resume_overlay
        def delayed(**kw):
            overlay = read(**kw)
            return None if self.boss.full_reads < 3 else overlay
        self.boss.extract_resume_overlay = delayed
        self.assertIsNotNone(self.loop._open_resume_overlay(self.card))
        self.assertEqual((self.boss.full_reads, self.boss.open_clicks), (3, 1))

    def test_slow_first_mount_has_final_observation(self):
        read = self.boss.extract_resume_overlay
        def delayed(**kw):
            overlay = read(**kw)
            if self.boss.full_reads == 1:
                self.case.clock.sleep(16)
                return None
            return overlay
        self.boss.extract_resume_overlay = delayed
        self.assertIsNotNone(self.loop._open_resume_overlay(self.card))
        self.assertEqual((self.boss.full_reads, self.boss.open_clicks), (2, 1))

    def test_unknown_action_delivery_does_not_click_again(self):
        def late(target):
            self.boss.dispatch_action(target)
            raise be.BossElectronError("uia3_action_dispatch_failed:timeout")
        self.boss.dispatch_action_once = late
        self.boss.click_resume_open_target_background = Mock()
        self.assertIsNotNone(self.loop._open_resume_overlay(self.card))
        self.boss.click_resume_open_target_background.assert_not_called()
        self.assertEqual((self.boss.open_clicks, self.boss.greet_clicks), (1, 0))

    def test_pending_close_blocks_next_click(self):
        previous = self.loop._open_resume_overlay(self.card)
        self.assertIsNotNone(previous)
        with patch.object(self.loop, "_try_close_resume_overlay", return_value=False) as close_once:
            self.assertFalse(self.loop._close_resume_overlay(previous))
            self.assertIsNone(self.loop._open_resume_overlay(self.card))
            self.assertEqual(self.loop._last_open_failure_reason, "previous_resume_overlay_not_closed")
            self.assertIs(self.loop._stuck_resume, previous)
            self.assertEqual(close_once.call_count, 1)
            self.assertEqual(self.boss.open_clicks, 1)

    def test_rebuilt_modal_requires_matching_native_account_and_candidate(self):
        for different in (False, True):
            case = recovery.TestBackdrop()
            case.setUp()
            self.addCleanup(case.doCleanups)
            loop, card = case.recovery()
            loop._stuck_stamp = loop._current_window_display_stamp()
            case.live = replace(case.dialog, dialog_automation_id="remounted",
                                native_geek_id="other" if different else case.dialog.native_geek_id)
            self.assertEqual(loop._recover_stuck_before_retry(card), not different)
            self.assertEqual(loop._close_resume_overlay.call_count, int(not different))

    def test_changed_identity_never_accepted(self):
        read = self.boss.extract_resume_overlay
        self.boss.extract_resume_overlay = lambda **kw: replace(read(**kw), native_identity_conflict=True)
        self.loop._close_resume_overlay = Mock(return_value=True)
        self.assertIsNone(self.loop._open_resume_overlay(self.card))
        self.assertEqual(self.loop._last_open_failure_reason, "resume_overlay_identity_unverified")
        self.assertEqual(self.boss.greet_clicks, 0)

    def test_final_close_poll_does_not_spin_until_fifteen_seconds(self):
        case = close.ResumeCloseTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.loop.config.close_overlay_timeout_s = 15
        case.backend.send_escape_key_to_renderer.return_value = True
        case.a.dismiss_resume_backdrop = Mock(return_value=False)
        self.assertFalse(case.loop._close_resume_overlay(case.ov))
        self.assertLess(case.now, 6)
        case.a.dismiss_resume_backdrop.assert_called_once()


class DialogBatch(unittest.TestCase):
    def test_raw_children_batch_rechecks_live_dialog_and_skips_list(self):
        prefix = be.RESUME_DIALOG_AUTOMATION_ID_PREFIX
        root = NS(CurrentAutomationId="root")
        dialog = NS(CurrentAutomationId=prefix + "a", CurrentControlType=be.CT_GROUP, CurrentIsOffscreen=False)
        def children(parent):
            self.assertIs(parent, root)
            return [(object(), ("recommend-list", False)), (dialog, (dialog.CurrentAutomationId, False))]
        self.assertIs(be._find_resume_dialog(root, None, batch_children=children), dialog)
        dialog.CurrentIsOffscreen = True
        self.assertIsNone(be._find_resume_dialog(root, None, batch_children=lambda n: children(n) if n is root else []))

    def test_cache_error_falls_back_to_raw_walker(self):
        dialog = NS(CurrentAutomationId=be.RESUME_DIALOG_AUTOMATION_ID_PREFIX + "b",
                    CurrentControlType=be.CT_GROUP, CurrentIsOffscreen=False)
        root = NS(CurrentAutomationId="root", raw_children=[dialog])
        self.assertIs(be._find_resume_dialog(root, None, batch_children=Mock(side_effect=OSError())), dialog)
