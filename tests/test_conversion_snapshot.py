import unittest
import tempfile
from pathlib import Path
from chat_archive import ChatArchive
from secrets_dpapi import InMemoryMockCipher
from electron_auto_reply import followup_snapshot

class ConversionSnapshot(unittest.TestCase):
    chat = dict(ok=True, native_account_id="account", native_conversation_id="dialog")

    def test_only_same_chat_before_conversion(self):
        before = self.chat
        after = dict(before)
        self.assertIn("_followup_day", followup_snapshot(before, after))
        self.assertNotIn("_followup_day", after)
        for key in ("native_account_id", "native_conversation_id", "native_identity_conflict"):
            self.assertNotIn("_followup_day", followup_snapshot(before, {**after, key: "changed"}))
        for key in ("wechat_exchanged", "phone_exchanged", "resume_exchanged"):
            self.assertNotIn("_followup_day", followup_snapshot({**before, key: True}, after))
        self.assertNotIn("_followup_day", followup_snapshot(None, after))

    def test_retry_and_out_of_order_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ChatArchive(Path(tmp)/"outbox.db", InMemoryMockCipher())
            flagged = followup_snapshot(self.chat, self.chat)
            store.capture_metadata("scope", self.chat)
            def stale(rows):
                store.capture_metadata("scope", flagged)
                return {"acknowledged_conversation_keys":[rows[0]["conversation_key"]]}
            store.flush_metadata("scope", stale)
            self.assertEqual(store.flush_metadata("scope", lambda rows: 1/0), 0)
            store.capture_metadata("scope", {**self.chat, "_exchange_flags":{"phone_exchanged":True, "exchanged_phone":"private"}})
            def upload(rows):
                self.assertEqual(len(rows),1)
                self.assertEqual(rows[0]["followup_day"],flagged["_followup_day"])
                self.assertTrue(rows[0]["phone_exchanged"])
                self.assertNotIn("exchanged_phone", rows[0])
                return {"acknowledged_conversation_keys":[rows[0]["conversation_key"]]}
            self.assertEqual(store.flush_metadata("other", upload),0)
            self.assertEqual(store.flush_metadata("scope", upload),1)
            self.assertEqual(store.flush_metadata("scope", upload),0)

    def test_skip_promo_not_normal_job_or_badge(self):
        from unittest.mock import patch
        from adapters import boss_electron as be
        with patch.object(be,"_element_name",return_value=""):
            self.assertTrue(be._is_promo_card(None,["热搜牛人推荐","查看更多"]))
            self.assertTrue(be._is_promo_card(None,["热搜牛人","相关推荐"]))
            self.assertTrue(be._is_promo_card(None,["广告"]))
            self.assertFalse(be._is_promo_card(None,["热搜","广告设计师","打招呼"]))

    def test_external_screen_uses_maximized_placement_only(self):
        import ctypes
        from unittest.mock import Mock,patch
        from adapters import boss_electron as be
        user=Mock()
        user.MonitorFromWindow.return_value=1
        user.IsZoomed.return_value=True
        def monitor(_,info):
            info._obj.dwFlags=0
            info._obj.szDevice="test-monitor"
            return True
        user.GetMonitorInfoW.side_effect=monitor
        def placement(_,wp):
            r=wp._obj.rcNormalPosition
            self.assertEqual([r.left,r.top,r.right,r.bottom],[-2560,0,0,1400])
            self.assertEqual(wp._obj.showCmd,3)
            return True
        user.SetWindowPlacement.side_effect=placement
        with patch.object(ctypes,'WinDLL',return_value=user),patch('virtual_display.is_virtual_device',return_value=False):
            result=be.Win32BossBackend.move_window_to_monitor(Mock(),1,dict(
                device="test-monitor",work_rect=[-2560,0,0,1400],is_primary=False))
        self.assertTrue(result['ok'])
        user.ShowWindow.assert_called_once_with(1,3)
        user.SetWindowPos.assert_not_called()
        user.ChangeDisplaySettingsExW.assert_not_called()
