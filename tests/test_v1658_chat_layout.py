"""Offline UIA fixtures at the two observed viewport sizes."""
import unittest
from test_v1642_compact_chat import Node, box, composer, _MockWalker, be
from test_beta13_dialog_identity import _DialogAdapter, _FakeClock


def text(name, x, y, w=100):
    return Node(be.CT_TEXT, name=name, bounds=box(x, y, w, 29))


def dialog(width=1918, *, x=520, y=190, job="合成岗位", extra=None, send_width=None,
           title_class="", list_x=None, shift=0, grouped=True):
    w = width - x - 300
    label = text("沟通职位：", x+135, y)
    title = text(job, x+245, y)
    title.CurrentClassName = title_class
    labels = [label, title] if job else []
    name = text("合成样例甲", x+100, 41)
    profile = Node(be.CT_LIST, bounds=box(x+20, 106, 140, 32), children=[
        Node(be.CT_LIST_ITEM, name="示例经历", bounds=box(x+20, 106, 140, 32))])
    fields = [name, profile, *labels] + ([extra] if extra else [])
    group = Node(be.CT_GROUP, bounds=box(x, 0, w, 235), children=fields)
    left = x if list_x is None else list_x
    history = Node(be.CT_LIST, bounds=box(left, 240, w, 390), children=[
        Node(be.CT_LIST_ITEM, bounds=box(left, 270, w, 84),
             children=[text("合成问题", left+60, 280)])])
    panel, editor, button = composer(x, 650, w, 310)
    editor._children = []
    area = panel._children[1]
    if send_width is not None:
        area._bounds = box(x+w-send_width, 890, send_width, 66)
    if shift:
        button._bounds = box(x+shift, 900, 114, 48)
    doc = Node(be.CT_DOCUMENT, bounds=box(0, 0, width, 973),
               children=([group] if grouped else fields)+[history, panel])
    walker = _MockWalker()
    walker.link(doc)
    return be.extract_current_chat_dialog(doc, walker=walker), editor, button


class LayoutTests(unittest.TestCase):
    def test_wide_chat_reads_profile_title_and_history_aligned_to_editor(self):
        result, _, _ = dialog()
        self.assertTrue(be._has_valid_chat_identity(result)[0], result["chat_diagnostics"])
        self.assertEqual(result["job_title"], "合成岗位")
        self.assertEqual([(m["role"], m["text"]) for m in result["messages"]], [("candidate", "合成问题")])
        self.assertFalse(be._chat_dialog_matches_expected(result, expected_job="另一岗位")[0])

    def test_wide_history_can_start_before_thirty_percent(self):
        result, _, _ = dialog(y=135)
        self.assertEqual(result["chat_diagnostics"]["message_row_count"], 1)

    def test_small_panel_wide_footer_only_accepts_unique_right_send(self):
        result, editor, button = dialog(1348, send_width=390)
        self.assertIs(result.get("editor_element"), editor)
        self.assertIs(result.get("send_button"), button)
        self.assertEqual(result["job_title"], "合成岗位")
        bad, _, _ = dialog(1348, send_width=490, shift=65)
        self.assertEqual(bad.get("reason"), "chat_editor_missing")

    def test_do_not_use_unscoped_or_missing_title(self):
        for kwargs in [dict(grouped=False), dict(job=""), dict(job="", extra=Node(
                be.CT_GROUP, class_name="quoted-message", bounds=box(680, 180, 300, 50),
                children=[text("沟通职位：合成岗位", 690, 190)]))]:
            with self.subTest(kwargs=kwargs):
                result, _, _ = dialog(**kwargs)
                self.assertFalse(be._has_valid_chat_identity(result)[0])

    def test_different_list_outside_chat_stays_excluded(self):
        result, _, _ = dialog(list_x=390)
        self.assertFalse(result.get("messages"))

    def test_slow_pane_missing_job_gets_one_read_without_another_click(self):
        clock = _FakeClock()
        from test_v1642_compact_chat import read
        initial = read(composer()[0], title=False)
        adapter = _DialogAdapter(sleep_fn=clock.sleep, monotonic_fn=clock.monotonic, dialogs=[initial])
        result = adapter.open_chat_conversation(adapter.target, timeout_s=.4)
        self.assertEqual(result["detail_reason"], "missing_job_identity")
        self.assertEqual(len(adapter.clicks), 1)
        self.assertGreaterEqual(clock.monotonic(), .58)


    def test_two_positions_in_extended_header_fail_closed(self):
        result, _, _ = dialog(extra=text("沟通职位：其他岗位", 700, 200, 180))
        self.assertFalse(result["ok"])

    def test_slow_pane_checks_the_new_identity_on_final_read(self):
        from test_v1642_compact_chat import read
        for same in (True, False):
            clock = _FakeClock()
            adapter = _DialogAdapter(sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)
            waiting = read(composer()[0], title=False)
            ready = dict(waiting, candidate_name=adapter.target["candidate_name"],
                         job_title=adapter.target["job_title"] if same else "不一致岗位",
                         conversation_id=adapter.target["conversation_id"])
            adapter.read_current_chat_dialog = lambda **kw: ready if clock.now > .5 else waiting
            result = adapter.open_chat_conversation(adapter.target, timeout_s=.4)
            self.assertEqual(result["ok"], same)
            self.assertEqual(len(adapter.clicks), 1)

    def test_simulated_reply_stops_when_job_changes_during_generation(self):
        import socket
        from unittest.mock import patch
        from test_beta19_panel_identity import ChatFixture, PanelIdentityTests

        for width in (1348, 1918):
            for changed in (False, True):
                with self.subTest(width=width, changed=changed):
                    fixture = ChatFixture(row_id="", pane_id="")
                    fixture.row.CurrentClassName = ""
                    fixture.document_bounds = box(0, 0, width, 973)
                    x, w = 520, width - 820
                    title = text("合成岗位", x+245, 190)
                    fixture.header = Node(be.CT_GROUP, bounds=box(x, 0, w, 235), children=[
                        text("合成甲", x+100, 41), text("沟通职位：", x+135, 190), title])
                    fixture.editor, field, button = composer(x, 650, w, 310)
                    field._children = []
                    fixture.editor._children[1]._bounds = box(x+w-390, 890, 390, 66)
                    fixture.button = Node(be.CT_TEXT, name="")
                    current = fixture.read()
                    self.assertIs(current.get("editor_element"), field)
                    self.assertIs(current.get("send_button"), button)
                    self.assertEqual(current["chat_diagnostics"]["same_header_identity_count"], 1)

                    def generate(_):
                        if changed:
                            title.CurrentName = "另一岗位"
                        return {"action": "reply", "segments": ["合成确认"]}

                    with patch.object(socket.socket, "connect", side_effect=OSError("offline")):
                        result, *_ = PanelIdentityTests().force_reply(fixture, generate)
                    self.assertEqual(result["action"], "skipped" if changed else "replied")
                    self.assertEqual(fixture.writes, [] if changed else ["合成确认"])
                    self.assertEqual(fixture.submits, [] if changed else ["合成确认"])
