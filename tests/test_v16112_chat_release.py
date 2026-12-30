"""Offline checks of the primary All tab. No keyboard, mouse or live desktop."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from test_beta11_auto_reply_identity import Node, Walker


def tab(label, x, y=60, *, kind=be.CT_TAB_ITEM):
    return Node(kind, name=label, bounds=dict(x=x, y=y, width=72, height=25))


def header(*nodes):
    return Node(be.CT_GROUP, children=list(nodes))


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.primary = tab("全部", 12)
        self.tabs = header(self.primary, tab("新招呼(15)", 103), tab("沟通中", 199), tab("已约面", 293))
        self.filter = header(tab("全部", 12, 111), tab("未读", 99, 111))
        self.empty = tab("未选中联系人", 625, 325, kind=be.CT_TEXT)
        self.doc = Node(be.CT_DOCUMENT, bounds=dict(x=0, y=0, width=1200, height=800))
        self.walker = Walker()
        self.fill(self.filter, self.tabs)
        self.boss = object.__new__(be.BossElectronAdapter)
        self.boss._resolve_walker = Mock(return_value=self.walker)
        self.boss._sleep = Mock()
        self.boss.backend = None
        self.boss.bound_window = SimpleNamespace(hwnd=523, pid=532)
        self.boss._find_chat_document = Mock(return_value=be.DocumentInfo((43,), "chat", 523, element=self.doc))
        self.boss.detect_state = Mock(return_value=dict(state="workbench_ready", active_module="chat"))
        self.boss.read_bound_native_account_id = Mock(return_value="fixture")
        self.boss.dispatch_action_once = Mock(side_effect=self.release)
        self.prev = dict(ok=True, draft="", candidate_name="示例甲", job_title="测试岗位",
                         native_account_id="fixture", conversation_id="conv-test", selected_row_id="",
                         messages=[dict(role="candidate", kind="text", text="合成提问")])
        self.current = deepcopy(self.prev)

    def fill(self, *nodes):
        self.doc._children = list(nodes)
        self.walker.link(self.doc)

    def release(self, node):
        self.assertIs(node, self.primary)
        self.current = {"ok": False, "reason": "no_open_chat_dialog"}
        self.fill(self.tabs, self.filter, self.empty)
        return {"ok": True}

    def go(self, cancel=lambda: False):
        with patch.object(be, "extract_current_chat_dialog", side_effect=lambda *a, **kw: self.current):
            return self.boss.release_chat_to_all(self.prev, expected_account="fixture", cancel_check_fn=cancel)

    def test_selects_only_upper_all_and_requires_empty_view(self):
        self.assertTrue(self.go()["ok"])
        self.boss.dispatch_action_once.assert_called_once_with(self.primary)

    def test_no_second_dispatch_when_no_effect(self):
        self.boss.dispatch_action_once.side_effect = None
        self.boss.dispatch_action_once.return_value = {"ok": True}
        result = self.go()
        self.assertFalse(result["ok"])
        self.assertTrue(result["clicked"])
        self.boss.dispatch_action_once.assert_called_once()

    def test_reload_or_missing_placeholder_cannot_confirm(self):
        def loading(node):
            self.current = {"ok": False, "reason": "no_open_chat_dialog"}
            return {"ok": True}

        self.boss.dispatch_action_once.side_effect = loading
        self.assertFalse(self.go()["ok"])
        self.boss.dispatch_action_once.assert_called_once()

    def test_filter_or_person_named_all_cannot_trigger(self):
        person = header(tab("全部", 12, 245), tab("沟通中", 103, 245), tab("已约面", 199, 245))
        self.fill(self.filter, person)
        self.assertFalse(self.go()["ok"])
        self.boss.dispatch_action_once.assert_not_called()

    def test_duplicate_hidden_wrong_row_or_changed_tab_cannot_trigger(self):
        for bad in (header(tab("全部", 12), tab("全部", 93), tab("新招呼", 200), tab("沟通中", 299)),
                    header(tab("全部", 12, 140), tab("新招呼", 103), tab("沟通中", 292))):
            self.fill(bad)
            self.assertFalse(self.go()["ok"])
        self.primary.CurrentIsOffscreen = True
        self.fill(self.tabs)
        self.assertFalse(self.go()["ok"])
        self.primary.CurrentIsOffscreen = False
        self.tabs._children[1].CurrentClassName = "active"
        self.assertFalse(self.go()["ok"])
        self.boss.dispatch_action_once.assert_not_called()

    def test_revalidation_guards(self):
        for change in (dict(draft="人工输入"), dict(draft_conflict=True), dict(closed=True),
                       dict(messages=[dict(role="candidate", text="另一条")]),
                       dict(native_account_id="other"), dict(native_identity_conflict=True),
                       dict(selected_row_id="conv-other"), dict(candidate_name="示例乙"),
                       dict(job_title="其他岗位"), dict(conversation_id="conv-other")):
            with self.subTest(change=change):
                self.current = {**self.prev, **change}
                self.assertFalse(self.go()["ok"])
        self.boss.dispatch_action_once.assert_not_called()

    def test_cancelled_account_or_page_change_prevents_action(self):
        self.assertFalse(self.go(cancel=lambda: True)["ok"])
        self.boss.read_bound_native_account_id.return_value = "other"
        self.assertFalse(self.go()["ok"])
        self.boss.read_bound_native_account_id.return_value = "fixture"
        for state in (dict(state="workbench_ready", active_module="recommend"),
                      dict(state="workbench_ready", active_module="chat", security_hits=["challenge"]),
                      dict(state="login_required", active_module="chat")):
            self.boss.detect_state.return_value = state
            self.assertFalse(self.go()["ok"])
        self.boss.dispatch_action_once.assert_not_called()


class RowSelectionTests(unittest.TestCase):
    def test_explicit_selection_must_belong_to_row(self):
        row = Node(be.CT_LIST_ITEM, class_name="geek-item-wrap is-selected")
        self.assertTrue(be._is_element_selected(row))
        row.CurrentClassName = "not-selected"
        self.assertFalse(be._is_element_selected(row))
        row.GetCurrentPropertyValue = lambda prop: prop == 30079
        self.assertTrue(be._is_element_selected(row))
        row.GetCurrentPropertyValue = lambda prop: False
        row.CurrentName = "selected"
        self.assertFalse(be._is_element_selected(row))
