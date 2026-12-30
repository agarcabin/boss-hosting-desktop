"""Offline coverage for Chromium sidebar variants and bounded telemetry."""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock

import uia_metrics as metrics
from adapters import boss_electron as be
from test_v1697_perf import node


class Sidebar98(TestCase):
    def setUp(self):
        metrics._take()
        self.addCleanup(metrics._take)
        self.backend = be.Win32BossBackend.__new__(be.Win32BossBackend)
        self.uia = Mock()
        self.backend._get_uia = lambda: self.uia
        self.uia.CreatePropertyConditionEx.side_effect = ValueError("unsupported")
        self.first = self.uia.CreateTreeWalker.return_value.GetFirstChildElement
        self.boss = be.BossElectronAdapter(backend=self.backend)
        self.boss.bound_window = NS(hwnd=1, pid=4)
        self.boss.bound_state = "workbench_ready"
        self.root = node(be.CT_DOCUMENT)
        host = be.DocumentInfo(element=self.root, runtime_id=(2,), source_hwnd=1,
                               url="https://www.zhipin.com/web/client/recommend")
        self.boss.bound_layers = be.DocumentLayers(client_host=host, active_module="recommend")
        self.boss._resolve_walker = Mock(return_value=None)
        self.boss.detect_state = Mock(return_value={"state": "workbench_ready"})

    def test_automation_id_on_root_with_detached_number(self):
        entry = node(be.CT_GROUP, kids=[node(be.CT_TEXT, "20")])
        entry.CurrentAutomationId = "menu-chat"
        self.first.return_value = entry
        self.assertEqual(self.boss.read_unread_chat_badge(), 20)
        self.boss.detect_state.assert_not_called()
        self.uia.CreatePropertyConditionEx.assert_not_called()
        self.uia.CreatePropertyCondition.assert_any_call(30011, "menu-chat")
        self.assertEqual(metrics._take()["badge"].total["scoped"], 1)

    def test_link_wrapped_twice_with_sibling(self):
        link = node(be.CT_HYPERLINK, "消息")
        group = node(be.CT_GROUP, kids=[link])
        menu = node(be.CT_MENU_ITEM, kids=[group, node(be.CT_TEXT, "23+")])
        self.first.return_value = link
        self.uia.RawViewWalker.GetParentElement.side_effect = [group, menu] * 2
        self.assertEqual(self.boss.read_unread_chat_badge(), 23)
        menu.raw_children.pop()
        self.assertEqual(self.boss.read_unread_chat_badge(), 0)
        self.boss.detect_state.assert_not_called()

    def test_unnamed_link_with_nonempty_label_and_chat_url(self):
        link = node(be.CT_HYPERLINK, "入口")
        link.GetCurrentPropertyValue = lambda _: "https://www.zhipin.com/web/client/index"
        self.first.return_value = link
        self.uia.RawViewWalker.GetParentElement.return_value = node(
            be.CT_LIST_ITEM, kids=[link, node(be.CT_TEXT, "14")])
        self.assertEqual(self.boss.read_unread_chat_badge(), 14)
        self.boss.detect_state.assert_not_called()

    def test_conflicting_numbers_do_not_clear_unread(self):
        self.root.raw_children = [node(be.CT_HYPERLINK, "消息 9")]
        self.first.return_value = node(be.CT_LIST_ITEM, kids=[
            node(be.CT_HYPERLINK, "消息 7"), node(be.CT_TEXT, "11")], cls="menu-chat")
        self.assertEqual(self.boss.read_unread_chat_badge(), 9)
        self.assertEqual(metrics._take()["badge"].total["ambiguous"], 1)
        self.boss.detect_state.assert_called_once()

    def test_provider_failure_exposes_numeric_reason_only(self):
        self.first.side_effect = RuntimeError("private")
        self.root.raw_children = [node(be.CT_HYPERLINK, "消息 20")]
        self.assertEqual(self.boss.read_unread_chat_badge(), 20)
        msg = metrics._take()["badge"].summary("badge")
        self.assertIn("provider_error=1", msg)
        self.assertNotIn("private", msg)
