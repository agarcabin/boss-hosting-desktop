import ctypes
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import progress_window as overlay


class CombinedStatusTests(unittest.TestCase):
    def test_missing_or_bad_snapshot_has_truthful_status(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / 'combined.json'
            self.assertEqual(overlay.read_combined_snapshot(state)['mode'], 'mapping')
            state.write_text('[]', encoding='utf-8')
            self.assertEqual(overlay.read_combined_snapshot(state)['health'], 'red')

    def test_eta_and_progress_differ_between_greeting_reply_and_quiet(self):
        _, _, eta, fraction = overlay.combined_status(dict(mode='greeting', progress=0.8))
        self.assertEqual((eta, fraction), ('', None))
        _, _, eta, fraction = overlay.combined_status(dict(mode='reply', remaining_seconds=8.3, progress=0.4))
        self.assertEqual((eta, fraction), ('预计剩余 9 秒', 0.4))
        _, _, eta, fraction = overlay.combined_status(dict(mode='quiet', quiet_seconds=15))
        self.assertEqual((eta, fraction), ('静默倒计时 15 秒', 0.5))

    def test_unknown_etas_and_queue_counts_are_not_rendered_as_zero(self):
        _, _, eta, fraction = overlay.combined_status(dict(mode='reply', remaining_seconds=float('nan')))
        self.assertEqual((eta, fraction), ('回复处理中', None))
        self.assertEqual(overlay.combined_metrics({'sent': 0, 'handoff': 1}, eta),
                         '待回复 — · 已回复 0 · 待人工 1 · 回复处理中')


@unittest.skipUnless(os.name == 'nt', 'Windows native overlay fixture')
class CombinedNativeOverlayTests(unittest.TestCase):
    def test_hover_controls_and_clean_shutdown_without_live_window_actions(self):
        overlay.enable_dpi_awareness()
        root = overlay.create_overlay_root()
        native = overlay.display_switch.NativeDisplays()
        foreground = native.api.GetForegroundWindow()
        handle = root.native_hwnd
        native.api.SendMessageW.argtypes = (overlay.wintypes.HWND, overlay.wintypes.UINT,
                                           overlay.wintypes.WPARAM, overlay.wintypes.LPARAM)
        native.api.SendMessageW.restype = ctypes.c_ssize_t

        def pointer(message, x=0, y=0):
            return native.api.SendMessageW(handle, message, 0, (y << 16) | x)

        def pump_until(condition):
            deadline = time.monotonic() + 1.5
            while not condition() and time.monotonic() < deadline:
                root.update()
                time.sleep(0.01)
            self.assertTrue(condition())

        try:
            with tempfile.TemporaryDirectory() as folder:
                work = Path(folder)
                combined_path = work / 'combined.json'
                ledger_data = dict(state='draining', current=None, remaining_minutes=1,
                                   daily_judged=4, daily_resume_viewed=3, daily_sent=2,
                                   sent=2, target=3)
                ledgers = []
                def enqueue_command(run_id, action, db):
                    ledgers.append(db.execute('PRAGMA database_list').fetchone()[2])
                    return {'state': 'queued'}
                enqueue = Mock(side_effect=enqueue_command)
                coordinator = SimpleNamespace(submit_command=enqueue)
                with (patch.object(overlay.ProgressWindow, 'combined_mode_enabled', return_value=True),
                      patch.object(overlay.ProgressWindow, 'read', return_value=ledger_data),
                      patch.object(overlay.ProgressWindow, 'begin_termination', side_effect=AssertionError('legacy drain')),
                      patch.object(overlay, 'workflow_dir', return_value=work),
                      patch.object(overlay, 'KeepAwake'),
                      patch.object(overlay, 'layout_dpi_scale', return_value=1.5),
                      patch.object(overlay.display_switch, 'button_state', return_value=dict(label='副屏', color='yellow')),
                      patch('message_badge.poll', side_effect=AssertionError('legacy badge read')),
                      patch.dict(sys.modules, combined_run=coordinator)):
                    window = overlay.ProgressWindow(root, work / 'ledger.sqlite3', 'example', work)
                    self.assertTrue(window.edge_collapsed)
                    self.assertIs(window.button_window, root)
                    self.assertEqual(root.winfo_height(), window.edge_height)
                    primary_work = overlay.display_switch.primary_monitor(native.monitors())['work']
                    self.assertEqual(root.winfo_rooty(), primary_work[1])
                    self.assertLessEqual(window.panel_size[0], primary_work[2] - primary_work[0])
                    self.assertEqual(window.status_canvas.itemcget(window.edge_signal, 'fill'), overlay.SIGNAL_COLORS['yellow'])

                    combined_path.write_text(json.dumps(dict(mode='reply', health='green', pending=3, sent=1,
                                                            handoff=1, remaining_seconds=12, progress=0.5)),
                                             encoding='utf-8')
                    window.refresh()
                    self.assertGreater(window.edge_progress_width, 0)
                    self.assertEqual(window.status_canvas.itemcget(window.edge_signal, 'fill'), overlay.SIGNAL_COLORS['green'])
                    self.assertIn('预计剩余 12 秒', window.status_canvas.itemcget(window.reply_item, 'text'))
                    self.assertEqual(pointer(0x0021), 3)  # WM_MOUSEACTIVATE
                    pointer(0x0200, window.edge_width // 2, window.edge_height // 2)
                    self.assertFalse(window.edge_collapsed)
                    self.assertEqual(root.winfo_height(), window.panel_size[1])
                    self.assertEqual(len(window.button_rects), 7)

                    def press(index):
                        left, top, right, bottom = window.button_canvas.items[window.button_rects[index]]['bounds']
                        x, y = (left + right) // 2, (top + bottom) // 2
                        pointer(0x0200, x, y)
                        pointer(0x0201, x, y)

                    press(4)
                    self.assertEqual(enqueue.call_args.args, ('example', 'reply_current'))
                    self.assertIsNone(window.edge_timer)
                    press(3)
                    self.assertEqual(enqueue.call_args.args, ('example', 'toggle_display'))
                    press(1)
                    self.assertEqual(enqueue.call_args.args, ('example', 'stop'))
                    self.assertEqual([Path(entry) for entry in ledgers], [work / 'ledger.sqlite3'] * 3)
                    self.assertFalse(root.destroyed)
                    self.assertEqual(native.api.GetForegroundWindow(), foreground)

                    pointer(0x02A3)  # WM_MOUSELEAVE
                    self.assertIsNotNone(window.edge_timer)
                    pump_until(lambda: window.edge_collapsed)
                    self.assertEqual(root.winfo_height(), window.edge_height)
                    combined_path.write_text('{"mode":"stopping"}', encoding='utf-8')
                    window.refresh()
                    self.assertEqual(window.status_canvas.itemcget(window.edge_signal, 'fill'), overlay.SIGNAL_COLORS['yellow'])
                    self.assertIn('正在终止', window.status_canvas.itemcget(window.state_item, 'text'))
                    self.assertFalse(root.destroyed)
                    combined_path.write_text('{"mode":"stopped"}', encoding='utf-8')
                    window.refresh()
                    self.assertTrue(root.destroyed)
                    self.assertIsNone(root.last_error)
        finally:
            root.destroy()


if __name__ == '__main__':
    unittest.main()
