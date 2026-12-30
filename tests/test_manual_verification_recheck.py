"""Offline manual verification checks. No live windows, clicks, or network."""
import unittest
from dataclasses import replace
from unittest.mock import patch

import anomaly_monitor as am
from adapters import boss_electron as be
from test_anomaly_monitor import _FakeBossBackendForMonitor, _NoActionElement


class ManualVerificationRecheckTests(unittest.TestCase):
    def setUp(self):
        self.backend = _FakeBossBackendForMonitor()
        self.hwnd = self.backend.windows[0].hwnd
        self.adapter = be.BossElectronAdapter(backend=self.backend)
        self.monitor = am.AnomalyMonitor(
            boss_adapter=self.adapter, is_window_lost_check_enabled=lambda: False,
        )
        self.work = self.document(1, "https://www.zhipin.com/web/client/recommend", "推荐")
        self.check = self.document(2, "https://www.zhipin.com/web/security_check", "请完成验证")
        self.docs = self.backend.docs_by_hwnd[self.hwnd] = [self.work, self.check]
        result = self.monitor.inspect_once()
        self.assertEqual(result.alert.matched_signal, "security_check")
        self.assertEqual(result.alert.source, "webview_url")
        self.monitor.acknowledge()

    def document(self, n, url, text):
        root = _NoActionElement(control_type=be.CT_DOCUMENT, children=[
            _NoActionElement(control_type=be.CT_TEXT, name=text),
        ])
        root.GetRuntimeId = lambda: (n,)
        root.CurrentBoundingRectangle = {"width": 800, "height": 600}
        return be.DocumentInfo(runtime_id=(n,), url=url, source_hwnd=self.hwnd, element=root)

    def collapse(self):
        self.check.is_offscreen = self.check.element.CurrentIsOffscreen = True
        self.check.element.CurrentBoundingRectangle = {"width": 0, "height": 0}
        self.check.element.raw_children[0].CurrentIsOffscreen = True

    def blocked(self):
        self.assertFalse(self.monitor.check_before_resume()["can_resume"])
        self.assertFalse(self.monitor.clear_if_resolved()["resolved"])
        self.assertEqual(self.monitor.active_alert.code, am.AnomalyCode.HUMAN_VERIFICATION_REQUIRED)

    def test_manual_review_clears_only_collapsed_old_document_and_rechecks_new_one(self):
        self.blocked()
        self.collapse()
        self.check.name = "安全验证"
        self.work.element.raw_children.append(self.check.element)
        self.assertFalse(self.monitor.inspect_once().anomaly_detected)
        self.assertIsNotNone(self.monitor.active_alert)
        self.assertTrue(self.monitor.check_before_resume()["can_resume"])
        self.assertIsNone(self.monitor.active_alert)
        self.assertFalse(self.monitor.inspect_once().anomaly_detected)
        self.docs.append(self.document(3, self.check.url, "安全验证"))
        self.assertTrue(self.monitor.inspect_once().anomaly_detected)
        self.blocked()

    def test_offscreen_flag_is_insufficient(self):
        self.check.is_offscreen = True
        self.blocked()
        self.check.element.CurrentIsOffscreen = True
        self.blocked()
        self.collapse()
        self.check.element.raw_children[0].CurrentIsOffscreen = False
        self.blocked()
        self.collapse()
        del self.check.element.CurrentBoundingRectangle
        self.blocked()

    def test_live_inline_text_title_and_popup_still_block(self):
        self.collapse()
        self.work.name = "安全验证"
        self.blocked()
        self.work.name = ""
        self.work.element.raw_children.append(_NoActionElement(control_type=be.CT_TEXT, name="请完成验证"))
        self.blocked()
        self.work.element.raw_children.pop()
        self.backend.windows.append(replace(self.backend.windows[0], hwnd=self.hwnd + 1, title="安全验证"))
        self.blocked()
        self.backend.windows.pop()
        self.assertTrue(self.monitor.clear_if_resolved()["resolved"])

    def test_missing_workbench_or_login_cannot_clear_verification(self):
        self.docs.remove(self.check)
        self.work.url = "file:///fixture/index.html#/main/webview"
        self.blocked()
        self.work.url = "https://www.zhipin.com/web/user/passport"
        self.blocked()
        self.work.url = "https://www.zhipin.com/web/client/recommend"
        self.work.element.raw_children[0].CurrentIsOffscreen = True
        self.blocked()
        self.work.element.raw_children.clear()
        self.blocked()
        self.backend.windows.clear()
        self.blocked()

    def test_review_explains_workbench_and_login_while_keeping_freeze(self):
        self.docs.remove(self.check)
        self.work.url = "file:///fixture/index.html#/main/webview"
        self.assertEqual(self.monitor.check_before_resume()["review_code"], "workbench_unconfirmed")
        self.work.url = "https://www.zhipin.com/web/user/passport"
        self.assertEqual(self.monitor.check_before_resume()["review_code"], "login_expired")
        self.assertEqual(self.monitor.clear_if_resolved()["review_code"], "login_expired")
        self.assertEqual(self.monitor.active_alert.code, am.AnomalyCode.HUMAN_VERIFICATION_REQUIRED)

    def test_new_detection_after_clean_snapshot_wins(self):
        self.collapse()
        inspect = self.monitor.inspect_once

        def concurrent_check(**kwargs):
            clean = inspect(**kwargs)
            self.assertFalse(clean.anomaly_detected)
            self.work.name = "安全验证"
            self.assertTrue(inspect().anomaly_detected)
            self.work.name = ""
            return clean

        with patch.object(self.monitor, "inspect_once", side_effect=concurrent_check):
            self.blocked()

    def test_failed_popup_scan_and_inconsistent_binding_cannot_clear(self):
        self.collapse()
        self.backend.windows.append(replace(self.backend.windows[0], hwnd=self.hwnd + 1, title="提示"))
        fetch = self.backend.find_documents_for_hwnd

        def read(hwnd):
            if hwnd != self.hwnd:
                raise RuntimeError("missing_document")
            return fetch(hwnd)

        with patch.object(self.backend, "find_documents_for_hwnd", side_effect=read):
            self.blocked()
        self.backend.windows.pop()
        state = self.adapter.detect_state()
        self.adapter.bound_documents = [self.work]
        with patch.object(self.adapter, "detect_state", return_value=state):
            self.blocked()
        self.assertTrue(self.monitor.check_before_resume()["can_resume"])
