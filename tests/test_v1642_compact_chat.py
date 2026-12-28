"""Synthetic BOSS chat trees only. No desktop, platform or live chat IO."""
import threading
import unittest
from unittest.mock import Mock
from hosting_sidecar.server import SidecarServer
from electron_auto_reply import ElectronAutoReplyController
from adapters import boss_electron as be
from test_beta6_codex_15_findings import _MockUiaNode as Node, _MockWalker
from test_beta13_dialog_identity import _DialogAdapter, _FakeClock


def box(x, y, width, height):
    return dict(x=x, y=y, width=width, height=height)


def composer(x=318, y=672, w=480, h=330, *, label="发送", direct=False, named=False):
    editor = Node(be.CT_GROUP, bounds=box(x+4, y+3, w-10, int(h*.58)),
                  class_name="boss-chat-editor-input" if named else "",
                  children=[Node(be.CT_TEXT, name="示例草稿")])
    button = Node(be.CT_BUTTON, name=label if direct else "", bounds=box(x+w-122, y+h-60, 114, 48),
                  children=[] if direct else [Node(be.CT_TEXT, name=label)])
    area = Node(be.CT_GROUP, bounds=box(x+w-206, y+h-70, 206, 66), children=[button])
    parent = Node(be.CT_GROUP, bounds=box(x, y, w, h), children=[editor, button if direct else area])
    return parent, editor, button


def read(*nodes, size=(1372,1042), title=True):
    header = [Node(be.CT_TEXT, name="合成样例甲", bounds=box(460, 41, 110, 29))]
    if title:
        header += [Node(be.CT_TEXT, name="沟通职位：", bounds=box(561, 117, 98, 26)),
                   Node(be.CT_TEXT, name="合成岗位", bounds=box(667, 117, 135, 26))]
    doc = Node(be.CT_DOCUMENT, bounds=box(0, 0, *size), children=header+list(nodes))
    walker = _MockWalker()
    walker.link(doc)
    return be.extract_current_chat_dialog(doc, walker=walker)


class CompactChatTests(unittest.TestCase):
    def test_short_panel_has_header_but_no_selected_row(self):
        parent, editor, button = composer()
        result = read(parent)
        self.assertTrue(result["ok"], result.get("reason"))
        self.assertEqual(result["chat_diagnostics"]["selected_row_count"], 0)
        self.assertEqual((result["candidate_name"], result["job_title"]), ("合成样例甲", "合成岗位"))
        self.assertIs(result["editor_element"], editor)
        self.assertIs(result["send_button"], button)
        self.assertEqual(result["draft"], "示例草稿")
        self.assertTrue(be._chat_dialog_matches_expected(result, expected_name="合成样例甲",
                        expected_job="合成岗位", expected_conv_id="conv-test")[0])
        self.assertFalse(be._chat_dialog_matches_expected(result, expected_name="合成样例乙")[0])

    def test_compact_direct_send_and_scaling(self):
        for width, height in ((1024, 680), (1280, 720), (1372, 1042), (1920, 1080)):
            with self.subTest(width=width):
                group, editor, button = composer(int(width*.34), int(height*.59), int(width*.41),
                                                 int(height*.37), direct=True, named=True)
                result = read(group, size=(width,height))
                self.assertTrue(result["ok"], result.get("reason"))
                self.assertIs(result["editor_element"], editor)
                self.assertIs(result["send_button"], button)

    def test_header_without_input_is_not_an_empty_dialog(self):
        result = read()
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "chat_editor_missing")
        self.assertIn("输入框", result["message"])

    def test_ambiguous_composers_never_choose_the_first(self):
        result = read(composer()[0], composer(direct=True)[0])
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "chat_editor_ambiguous")

    def test_wrong_controls_are_not_composers(self):
        for label in ("取消", "发送简历", "发送给同事"):
            self.assertFalse(read(composer(label=label)[0])["ok"])
        for cls in ("sidebar", "item-friend", "quoted-message", "contact-list", "chat-message-list"):
            self.assertFalse(read(Node(be.CT_GROUP, class_name=cls, children=[composer()[0]]))["ok"], cls)
        for i in (1, 2):
            group = composer()
            group[i].CurrentIsOffscreen = True
            self.assertFalse(read(group[0])["ok"])
        group, editor, button = composer()
        editor.CurrentName = "搜索"
        self.assertFalse(read(group)["ok"])

    def test_no_job_never_allows_reply(self):
        result = read(composer()[0], title=False)
        self.assertFalse(be._has_valid_chat_identity(result)[0])

    def test_missing_editor_after_click_does_not_click_again(self):
        clock = _FakeClock()
        adapter = _DialogAdapter(sleep_fn=clock.sleep, monotonic_fn=clock.monotonic,
                                 dialogs=[read()])
        result = adapter.open_chat_conversation(adapter.target, timeout_s=.4)
        self.assertFalse(result["ok"])
        self.assertEqual(result["detail_reason"], "chat_editor_missing")
        self.assertEqual(len(adapter.clicks), 1)

class ReplyLayoutTests(unittest.TestCase):
    def setUp(self):
        s = self.s = SidecarServer.__new__(SidecarServer)
        s._desktop_connections = {object()}
        s._terminating = threading.Event()
        s._reply_layout_lock = threading.Lock()
        s._reply_layout_requests = {}
        s.log = Mock()
        self.calls = []
        self.controller = ctrl = ElectronAutoReplyController.__new__(ElectronAutoReplyController)
        ctrl.prepare_chat_layout = s._prepare_chat_layout
        ctrl.boss = Mock()
        ctrl._sleep = lambda delay: self.calls.append("settle")
        ctrl.boss.detect_state.side_effect = lambda **kw: self.calls.append("refresh")

    def test_waits_for_matching_ack_before_refresh(self):
        def emit(method, params):
            self.assertEqual(method, "event.reply_layout")
            ticket = params["ticket"]
            self.assertFalse(self.s._rpc_reply_layout_ready({"ticket": ticket-1, "collapsed": True})["ok"])
            self.calls.append("collapse")
            self.assertTrue(self.s._rpc_reply_layout_ready(dict(ticket=ticket, collapsed=True))["ok"])
            return 1
        self.s.emit_event = emit
        self.controller._ensure_chat_space()
        self.assertEqual(self.calls, ["collapse", "settle", "refresh"])
        self.assertFalse(self.s._reply_layout_requests)

    def test_no_change_no_reflow(self):
        def emit(method, params):
            self.s._rpc_reply_layout_ready(dict(params, collapsed=False))
            return 1
        self.s.emit_event = emit
        self.controller._ensure_chat_space()
        self.assertFalse(self.calls)

    def test_cancel_does_not_wait_for_window_response(self):
        def cancel(method, params):
            self.s._terminating.set()
            return 1
        self.s.emit_event = cancel
        self.controller._ensure_chat_space()
        self.assertFalse(self.calls)
        self.assertFalse(self.s._reply_layout_requests)

    def test_headless_does_not_touch_native_windows(self):
        self.s._desktop_connections.clear()
        self.s.emit_event = Mock()
        self.controller._ensure_chat_space()
        self.s.emit_event.assert_not_called()
