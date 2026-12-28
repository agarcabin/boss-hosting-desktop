"""beta.13 regression: BOSS self-error dialog detection, dialog-identity hardening, launch guard.

All fixtures are synthetic; no real candidate names, chats, credentials or machine paths.
"""
from __future__ import annotations

from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import anomaly_monitor as am
import electron_auto_reply as ear
import electron_greeting_loop as egl
from test_beta6_codex_15_findings import _MockUiaNode, _MockWalker
from test_beta11_auto_reply_identity import (
    _IdentityReplyBoss,
    _row_item,
    diagnostics_from,
)
from test_beta5_coworker_display_reply_force import (
    _FakePlatformForReply,
    _make_test_provider,
)


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class GroupChatComposerTests(unittest.TestCase):
    def test_plain_chromium_composer_requires_an_exact_send_label(self):
        def bounds(x, y, width, height):
            return {"x": x, "y": y, "width": width, "height": height}

        editor = _MockUiaNode(
            be.CT_GROUP, bounds=bounds(840, 1340, 980, 112),
            children=[_MockUiaNode(be.CT_TEXT, name="Test draft")],
        )
        label = _MockUiaNode(be.CT_TEXT, name="发送")
        button = _MockUiaNode(be.CT_GROUP, children=[label])
        send_area = _MockUiaNode(be.CT_GROUP, bounds=bounds(1640, 1410, 140, 70), children=[button])
        container_bounds = bounds(840, 1340, 980, 160)
        composer = _MockUiaNode(be.CT_GROUP, bounds=container_bounds, children=[editor, send_area])
        walker = _MockWalker()
        walker.link(composer)

        self.assertEqual(be._match_group_chat_composer(composer, container_bounds, walker=walker), (editor, button))
        self.assertEqual(be._read_chat_editor_raw(editor, walker=walker), "Test draft")
        label.CurrentName = "Cancel"
        self.assertIsNone(be._match_group_chat_composer(composer, container_bounds, walker=walker))


    def test_group_composer_submits_two_segments_only_after_matching_each_draft(self):
        clock = _FakeClock()
        adapter = be.BossElectronAdapter(
            backend=SimpleNamespace(), sleep_fn=clock.sleep, monotonic_fn=clock.monotonic,
        )
        editor = _MockUiaNode(be.CT_GROUP)
        send = _MockUiaNode(be.CT_GROUP)
        messages = []
        draft = ""
        visible_at = 0.0

        def read_dialog():
            return {
                "ok": True,
                "candidate_name": "Fixture Person",
                "job_title": "Fixture Job",
                "conversation_id": "conv-fixture",
                "editor_element": editor,
                "send_button": send,
                "draft": draft if clock.now >= visible_at else "",
                "messages": list(messages),
            }

        def write_draft(_editor, text):
            nonlocal draft, visible_at
            draft = text
            visible_at = clock.now + 0.25
            return False

        def submit(element):
            nonlocal draft
            self.assertIs(element, send)
            messages.append({"role": "recruiter", "text": draft})
            draft = ""

        with (
            patch.object(adapter, "detect_boss_app_error_window", return_value=None),
            patch.object(adapter, "detect_state", return_value={"state": "workbench_ready"}),
            patch.object(adapter, "read_current_chat_dialog", side_effect=read_dialog),
            patch.object(adapter, "_write_chat_editor_text", side_effect=write_draft),
            patch.object(be, "_invoke_chat_submit", side_effect=submit) as send_action,
        ):
            result = adapter.send_chat_reply_segments(["First", "Second"])
            self.assertTrue(result["ok"])
            self.assertEqual(result["sent_texts"], ["First", "Second"])
            self.assertEqual(send_action.call_count, 2)

            def submit_with_provider_error(element):
                submit(element)
                raise be.BossElectronError("uia3_action_dispatch_failed:invoke")

            send_action.side_effect = submit_with_provider_error
            result = adapter.send_chat_reply_segments(["Verified despite delayed provider"])
            self.assertTrue(result["ok"])
            self.assertEqual(send_action.call_count, 3)

            adapter._write_chat_editor_text.side_effect = lambda *_args: True
            result = adapter.send_chat_reply_segments(["Unverified"])
            self.assertFalse(result["ok"])
            self.assertEqual(result["reason"], "chat_editor_write_failed")
            self.assertEqual(send_action.call_count, 3)

            parts = ["好嘞，那咱们就聊这个岗位", "主要看能不能接受站班和两班倒", "您想先了解工资还是班次？"]
            adapter._write_chat_editor_text.side_effect = write_draft
            send_action.side_effect = submit
            result = adapter.send_chat_reply_segments(parts)
            self.assertEqual(result["sent_texts"], parts)
            self.assertEqual([m["text"] for m in messages[-3:]], parts)
            self.assertEqual(send_action.call_count, 6)

            for problem in ("draft_conflict", "submit_disabled"):
                draft = ""
                send.CurrentIsEnabled = problem != "submit_disabled"
                adapter.read_current_chat_dialog.side_effect = lambda: {
                    **read_dialog(), "draft_conflict": problem == "draft_conflict",
                }
                result = adapter.send_chat_reply_segments(parts)
                self.assertEqual(result["receipt_state"], problem)
                self.assertEqual(send_action.call_count, 6)

    def test_interrupt_segment_on_changed_native_thread_and_no_blind_click(self):
        for mode in ("candidate", "recruiter", "before_write", "delayed"):
            with self.subTest(mode=mode):
                clock = _FakeClock()
                backend = SimpleNamespace(click_chat_point_direct=Mock())
                adapter = be.BossElectronAdapter(backend=backend, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)
                adapter.bound_window = SimpleNamespace(hwnd=1)
                messages = [{"role":"candidate","text":"问题","id":"aid:q"}]
                dialog = {"ok": True, "candidate_name":"Fixture Person","job_title":"Fixture Job",
                          "conversation_id":"boss-conv-1234", "native_conversation_id":"boss-conv-1234",
                          "editor_element":_MockUiaNode(be.CT_GROUP), "send_button":_MockUiaNode(be.CT_GROUP),
                          "draft":"", "messages":messages}
                expected = be._chat_message_identity(dialog)
                if mode == "before_write":
                    messages.append({"role":"candidate","text":"新消息","id":"aid:q2"})
                def write(_, text):
                    dialog["draft"] = text
                    return True
                def submit(_):
                    if mode != "delayed":
                        messages.extend([{"role":"recruiter","text":dialog["draft"],"id":"aid:r"},
                                         {"role":mode,"text":"新消息","id":"aid:new"}])
                        dialog["draft"] = ""
                with (
                    patch.object(adapter, "detect_state", return_value={"state":"workbench_ready"}),
                    patch.object(adapter, "read_current_chat_dialog", return_value=dialog),
                    patch.object(adapter, "_write_chat_editor_text", side_effect=write) as writer,
                    patch.object(be, "_invoke_chat_submit", side_effect=submit) as action,
                ):
                    result = adapter.send_chat_reply_segments(["第一个回答", "第二段"], expected_messages=expected,
                                                             expected_conversation_id="boss-conv-1234")
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["reason"], "send_receipt_unconfirmed" if mode == "delayed" else "chat_turn_changed", result)
                    self.assertEqual(action.call_count, 0 if mode == "before_write" else 1)
                    self.assertEqual(writer.call_count, action.call_count)
                    backend.click_chat_point_direct.assert_not_called()

    def test_group_editor_uses_single_native_writer(self):
        backend = be.Win32BossBackend()
        adapter = be.BossElectronAdapter(backend=backend, sleep_fn=lambda _seconds: None)
        adapter.bound_window = SimpleNamespace(hwnd=1)
        editor = _MockUiaNode(
            be.CT_GROUP, bounds={"x": 840, "y": 1340, "width": 980, "height": 112},
        )
        editor.GetCurrentPattern = Mock(side_effect=AssertionError("Group must skip SetValue"))
        api = Mock()
        api.GetAncestor.return_value = 1
        with (
            patch.object(be.os, "name", "nt"),
            patch.object(be.ctypes, "WinDLL", return_value=api, create=True),
            patch.object(backend, "list_render_child_hwnds", return_value=[2]),
            patch.object(backend, "_foreground_input_ready", return_value=True),
        ):
            self.assertTrue(adapter._write_chat_editor_text(editor, "测试"))
        editor.GetCurrentPattern.assert_not_called()
        typed = [call.args[2] for call in api.PostMessageW.call_args_list if call.args[1] == 0x0102]
        self.assertEqual(typed, list(map(ord, "测试")))
        self.assertEqual(api.PostMessageW.call_count, 2)

    def test_foreground_deferral_rereads_dialog_before_retry(self):
        for change_identity in (False, True):
            with self.subTest(change_identity=change_identity):
                clock = _FakeClock()
                adapter = be.BossElectronAdapter(
                    backend=SimpleNamespace(), sleep_fn=clock.sleep, monotonic_fn=clock.monotonic,
                )
                editor = _MockUiaNode(be.CT_GROUP)
                send = _MockUiaNode(be.CT_GROUP)
                messages = []
                state = {"draft": "", "name": "Fixture Person"}
                reads = []
                writes = []

                def read_dialog():
                    reads.append((state["name"], state["draft"]))
                    return {
                        "ok": True, "candidate_name": state["name"], "job_title": "Fixture Job",
                        "conversation_id": "conv-fixture", "editor_element": editor, "send_button": send,
                        "draft": state["draft"], "messages": list(messages),
                    }

                def write(_editor, text):
                    writes.append(text)
                    if len(writes) == 1:
                        if change_identity:
                            state["name"] = "Other Person"
                        raise be.BossElectronError("foreground_input_deferred")
                    state["draft"] = text
                    return True

                def submit(_element):
                    messages.append({"role": "recruiter", "text": state["draft"]})
                    state["draft"] = ""

                with (
                    patch.object(adapter, "detect_boss_app_error_window", return_value=None),
                    patch.object(adapter, "detect_state", return_value={"state": "workbench_ready"}),
                    patch.object(adapter, "read_current_chat_dialog", side_effect=read_dialog),
                    patch.object(adapter, "_write_chat_editor_text", side_effect=write),
                    patch.object(be, "_invoke_chat_submit", side_effect=submit) as send_action,
                ):
                    result = adapter.send_chat_reply_segments(["重试回复"])
                    if change_identity:
                        self.assertFalse(result["ok"])
                        self.assertEqual(result["reason"], "conversation_changed_before_send")
                        self.assertEqual(len(writes), 1)
                        send_action.assert_not_called()
                        self.assertGreaterEqual(len(reads), 2)
                    else:
                        self.assertTrue(result["ok"])
                        self.assertEqual(writes, ["重试回复", "重试回复"])
                        self.assertGreaterEqual(len(reads), 3)
                        send_action.assert_called_once()

    def test_receipt_requires_exact_new_text_and_marks_pending_verification(self):
        for surname, receipt_text, expected in (
            ("Fixture Person", "精确回复", None),
            ("Fixture Person", "精确\n回复", None),
            ("Other Person", "精确回复", "conversation_changed_during_send"),
            ("Fixture Person", "前缀精确回复后缀", "send_receipt_unconfirmed"),
        ):
            with self.subTest(expected=expected, receipt_text=receipt_text):
                clock = _FakeClock()
                adapter = be.BossElectronAdapter(
                    backend=SimpleNamespace(), sleep_fn=clock.sleep, monotonic_fn=clock.monotonic,
                )
                editor = _MockUiaNode(be.CT_GROUP)
                send = _MockUiaNode(be.CT_GROUP)
                messages = []
                state = {"draft": "", "reads": 0}

                def read_dialog():
                    state["reads"] += 1
                    current_name = surname if state["reads"] >= 3 else "Fixture Person"
                    return {
                        "ok": True, "candidate_name": current_name, "job_title": "Fixture Job",
                        "conversation_id": "conv-fixture", "editor_element": editor, "send_button": send,
                        "draft": state["draft"], "messages": list(messages),
                    }

                def write(_editor, text):
                    state["draft"] = text
                    return True

                def submit(_element):
                    state["draft"] = ""
                    messages.append({"role": "recruiter", "text": receipt_text})

                with (
                    patch.object(adapter, "detect_boss_app_error_window", return_value=None),
                    patch.object(adapter, "detect_state", return_value={"state": "workbench_ready"}),
                    patch.object(adapter, "read_current_chat_dialog", side_effect=read_dialog),
                    patch.object(adapter, "_write_chat_editor_text", side_effect=write),
                    patch.object(be, "_invoke_chat_submit", side_effect=submit),
                ):
                    result = adapter.send_chat_reply_segments(["精确回复"])
                    if expected is None:
                        self.assertTrue(result["ok"])
                        self.assertEqual(result["sent_texts"], ["精确回复"])
                    else:
                        self.assertFalse(result["ok"])
                        self.assertEqual(result["reason"], expected)
                        self.assertTrue(result["pending_verification"])
                        self.assertTrue(result["submit_unconfirmed"])

    def test_right_header_matches_text_by_position_not_uia_walk_order(self):
        def item(control_type, name, x, y, width=80, height=25):
            return _MockUiaNode(
                control_type, name=name,
                bounds={"x": x, "y": y, "width": width, "height": height},
            )

        header = [
            item(be.CT_TEXT, "31岁", 440, 90),
            item(be.CT_TEXT, "沟通职位：", 680, 142),
            item(be.CT_TEXT, "工作经历", 440, 142),
            item(be.CT_TEXT, "示例岗位", 780, 142),
            item(be.CT_TEXT, "示例候选人", 440, 45),
            item(be.CT_EDIT, "", 440, 810, 500, 100),
        ]
        root = item(be.CT_DOCUMENT, "", 0, 0, 1000, 1000)
        root._children = header
        walker = _MockWalker()
        walker.link(root)
        dialog = be.extract_current_chat_dialog(root, walker=walker)
        self.assertEqual(dialog["candidate_name"], "示例候选人")
        self.assertEqual(dialog["job_title"], "示例岗位")


    def test_wide_candidate_bubble_uses_sender_avatar_instead_of_midpoint(self):
        def node(control_type, x, y, width, height, *, name="", children=None):
            return _MockUiaNode(
                control_type, name=name, children=children,
                bounds={"x": x, "y": y, "width": width, "height": height},
            )

        transcript = node(be.CT_LIST, 450, 190, 500, 560, children=[
            node(be.CT_LIST_ITEM, 450, 250, 500, 130, children=[
                node(be.CT_IMAGE, 480, 265, 42, 42),
                node(be.CT_TEXT, 550, 265, 310, 88, name="Wide candidate message"),
            ]),
            node(be.CT_LIST_ITEM, 450, 400, 500, 110, children=[
                node(be.CT_TEXT, 550, 410, 315, 75, name="Recruiter message"),
                node(be.CT_IMAGE, 888, 410, 42, 42),
            ]),
        ])
        doc = node(be.CT_DOCUMENT, 0, 0, 1000, 1000, children=[
            transcript,
            node(be.CT_EDIT, 450, 800, 500, 100),
        ])
        walker = _MockWalker()
        walker.link(doc)
        dialog = be.extract_current_chat_dialog(doc, walker=walker)
        self.assertEqual([message["role"] for message in dialog["messages"]], ["candidate", "recruiter"])

    def test_classless_history_uses_edges_and_keeps_the_tail(self):
        class TailWalker(_MockWalker):
            def GetLastChildElement(self, node):
                return node._children[-1] if node._children else None

            def GetPreviousSiblingElement(self, node):
                return getattr(node, "_previous", None)

        def row(text, x, y, width):
            child = _MockUiaNode(be.CT_TEXT, name=text, bounds=dict(x=x, y=y, width=width, height=26))
            return _MockUiaNode(be.CT_LIST_ITEM, children=[child], bounds=dict(x=420, y=y, width=580, height=26))

        for earlier_count in (0, 2050):
            with self.subTest(earlier_count=earlier_count):
                rows = [_MockUiaNode(be.CT_LIST_ITEM, is_offscreen=True) for _ in range(earlier_count)]
                rows += [row("Synthetic recruiter reply", 840, 640, 170),
                         row("Synthetic wide candidate question", 510, 700, 526)]
                for previous, current in zip(rows, rows[1:]):
                    current._previous = previous
                history = _MockUiaNode(be.CT_LIST, children=rows, bounds=dict(x=500, y=180, width=540, height=578))
                editor = _MockUiaNode(be.CT_EDIT, bounds=dict(x=500, y=800, width=540, height=100))
                doc = _MockUiaNode(
                    be.CT_DOCUMENT, children=[history, editor], bounds=dict(x=0, y=0, width=1100, height=1000),
                )
                walker = TailWalker()
                dialog = be.extract_current_chat_dialog(walker.link(doc), walker=walker)
                self.assertEqual([m["role"] for m in dialog["messages"]], ["recruiter", "candidate"])
                self.assertEqual(dialog["messages"][-1]["text"], "Synthetic wide candidate question")

    def test_non_text_messages_keep_only_card_and_system_metadata(self):
        def bubble(classes, sequence, children):
            return _MockUiaNode(be.CT_GROUP, class_name=classes, automation_id=f"messageId=fixture-{sequence}",
                                children=children)

        doc = _MockUiaNode(be.CT_DOCUMENT, children=[
            bubble("item-friend", 1, [_MockUiaNode(be.CT_GROUP, class_name="attachment-card")]),
            bubble("message-item", 2, [_MockUiaNode(be.CT_TEXT, name="请求交换电话")]),
            bubble("item-system", 3, [_MockUiaNode(be.CT_TEXT, name="Synthetic notice")]),
            _MockUiaNode(be.CT_EDIT, class_name="boss-chat-editor-input"),
        ])
        walker = _MockWalker()
        dialog = be.extract_current_chat_dialog(walker.link(doc), walker=walker)
        self.assertEqual(dialog["messages"], [])
        self.assertEqual([(m["role"], m["kind"], m["text"]) for m in dialog["archive_messages"]],
                         [("candidate", "attachment", ""), ("system", "contact_exchange", "")])
        self.assertEqual(dialog["empty_body_skipped_count"], 1)

        doc._children[:] = doc._children[-2:]
        notices = be.extract_current_chat_dialog(walker.link(doc), walker=walker)
        self.assertEqual(notices["archive_messages"], [{"role": "system", "kind": "system", "text": ""}])


class BossAppErrorWindowTests(unittest.TestCase):
    def test_classifies_native_javascript_error_dialog_and_redacts_user_path(self):
        sig = be.classify_boss_error_window(
            {
                "hwnd": 0x500,
                "class_name": "#32770",
                "title": "Error",
                "is_visible": True,
                "texts": [
                    "A JavaScript error occurred in the main process",
                    "Error: EPERM: operation not permitted, open "
                    "'C:\\Users\\TestUser\\AppData\\Roaming\\BOSS直聘\\ElectronStore\\boss-zhipin_localStorage.json.tmp-1'",
                ],
            }
        )
        self.assertIsNotNone(sig)
        assert sig is not None
        self.assertEqual(sig["matched_signal"], "javascript_error")
        self.assertNotIn("TestUser", repr(sig))
        self.assertNotIn("ElectronStore", repr(sig))

    def test_text_signal_matches_even_without_classic_error_title(self):
        sig = be.classify_boss_error_window(
            {
                "class_name": "Chrome_WidgetWin_1",
                "title": "提示",
                "is_visible": True,
                "texts": ["Uncaught Exception: retryify exhausted"],
            }
        )
        self.assertIsNotNone(sig)
        assert sig is not None
        self.assertEqual(sig["matched_signal"], "javascript_error")

    def test_classic_error_title_without_readable_text_is_detected(self):
        sig = be.classify_boss_error_window(
            {"class_name": "#32770", "title": "Error", "is_visible": True, "texts": []}
        )
        self.assertIsNotNone(sig)
        assert sig is not None
        self.assertEqual(sig["title"], "Error")

    def test_rate_limit_dialog_is_not_misclassified_as_app_error(self):
        sig = be.classify_boss_error_window(
            {
                "class_name": "#32770",
                "title": "提示",
                "is_visible": True,
                "texts": ["今日打招呼上限已满，操作频繁请明日再试"],
            }
        )
        self.assertIsNone(sig)

    def test_human_verification_popup_is_not_misclassified_as_app_error(self):
        sig = be.classify_boss_error_window(
            {
                "class_name": "Chrome_WidgetWin_1",
                "title": "安全验证",
                "is_visible": True,
                "texts": ["请拖动滑块完成验证"],
            }
        )
        self.assertIsNone(sig)


class BossAppErrorAnomalyTests(unittest.TestCase):
    def test_snapshot_with_boss_error_popup_freezes_as_critical(self):
        snap = am.BossSignalSnapshot(
            boss_state="workbench_ready",
            popup_windows=[
                {
                    "hwnd": 0x500,
                    "class_name": "#32770",
                    "title": "Error",
                    "is_visible": True,
                    "texts": [
                        "A JavaScript error occurred in the main process",
                        "Error: EPERM: operation not permitted, open 'C:\\Users\\TestUser\\AppData\\Roaming\\BOSS直聘\\ElectronStore\\x.json.tmp-1'",
                    ],
                }
            ],
        )
        alert = am.detect_anomaly_from_snapshot(snap)
        self.assertIsNotNone(alert)
        assert alert is not None
        self.assertEqual(alert.code, am.AnomalyCode.BOSS_APP_ERROR)
        self.assertEqual(alert.severity, "critical")
        self.assertTrue(alert.requires_manual_resume)
        self.assertTrue(alert.play_sound)
        self.assertTrue(alert.send_toast)
        self.assertEqual(alert.source, "boss_error_window")
        self.assertNotIn("TestUser", alert.detail)

    def test_native_dialog_child_texts_are_collected_and_latched(self):
        class _Backend:
            def __init__(self) -> None:
                self.processes = [be.ProcessInfo(pid=900, exe="boss-zhipin.exe")]
                self.windows = [
                    be.WindowInfo(
                        hwnd=0x3102A,
                        pid=900,
                        class_name="Chrome_WidgetWin_0",
                        title="BOSS直聘",
                        is_visible=True,
                        width=1200,
                        height=800,
                    ),
                    be.WindowInfo(
                        hwnd=0x500,
                        pid=900,
                        class_name="#32770",
                        title="Error",
                        is_visible=True,
                        width=620,
                        height=220,
                    ),
                ]
                self.docs_by_hwnd = {
                    0x3102A: [
                        be.DocumentInfo(
                            runtime_id=(1, 1),
                            url="https://www.zhipin.com/web/chat/recommend",
                            source_hwnd=0x3102A,
                        )
                    ]
                }

            def list_boss_processes(self):
                return list(self.processes)

            def list_top_windows(self, pids):
                return [w for w in self.windows if w.pid in pids]

            def list_render_child_hwnds(self, _hwnd):
                return []

            def find_documents_for_hwnd(self, hwnd):
                return list(self.docs_by_hwnd.get(int(hwnd), []))

            def read_window_texts(self, hwnd):
                if int(hwnd) == 0x500:
                    return [
                        "Error",
                        "A JavaScript error occurred in the main process",
                        "Error: EPERM: operation not permitted, open 'C:\\Users\\TestUser\\AppData\\Roaming\\BOSS直聘\\ElectronStore\\x.json.tmp-1'",
                    ]
                return []

            def launch_exe(self, _exe_path):
                raise AssertionError("must not launch BOSS while scanning anomalies")

            def capture_print_window_bgra(self, _hwnd, flags=be.PW_RENDERFULLCONTENT):
                return b"", 0, 0

        alerts: list[dict] = []
        adapter = be.BossElectronAdapter(backend=_Backend())
        monitor = am.AnomalyMonitor(boss_adapter=adapter, on_alert=alerts.append)
        result = monitor.inspect_once()
        self.assertTrue(result.anomaly_detected)
        self.assertIsNotNone(result.alert)
        assert result.alert is not None
        self.assertEqual(result.alert.code, am.AnomalyCode.BOSS_APP_ERROR)
        self.assertEqual(result.alert.matched_signal, "javascript_error")
        self.assertNotIn("TestUser", result.alert.detail)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["code"], "boss_app_error")
        latched = monitor.active_alert_dict()
        self.assertEqual(latched["code"], "boss_app_error")

    def test_report_boss_app_error_uses_acknowledge_resume_pipeline(self):
        alerts: list[dict] = []
        monitor = am.AnomalyMonitor(
            collector=am.BossElectronSignalCollector(be.BossElectronAdapter()),
            on_alert=alerts.append,
        )
        res = monitor.report_boss_app_error(
            {"title": "Error", "text_summary": "A JavaScript error occurred in the main process", "matched_signal": "Error"}
        )
        self.assertTrue(res.anomaly_detected)
        self.assertEqual(res.alert.code, am.AnomalyCode.BOSS_APP_ERROR)
        ack = monitor.acknowledge()
        self.assertTrue(ack["acknowledged"])
        self.assertTrue(ack["active_alert"]["acknowledged"])


class _DialogAdapter(be.BossElectronAdapter):
    def __init__(self, *, dialogs=(), error_after_click=False, **kwargs):
        super().__init__(backend=SimpleNamespace(click_screen_point=self._click), **kwargs)
        self.dialogs = dialogs
        self.error_after_click = error_after_click
        self.clicks = []
        self.scans = 0
        self.target = _row_item(
            candidate_name="候选人甲", job_title="装配检验员", conversation_id="conv-demo-1",
        )
        self.target["is_selected"] = False
        self.bound_window = be.WindowInfo(hwnd=1, pid=2, class_name="Chrome_WidgetWin_1", title="BOSS",
                                         is_visible=True, width=1280, height=900)

    def detect_state(self, **_kwargs):
        return {"state": "workbench_ready", "active_module": "chat"}

    def detect_boss_app_error_window(self):
        if self.error_after_click and self.clicks:
            return {"title": "Error", "matched_signal": "javascript_error"}
        return None

    def _resolve_walker(self, _walker):
        return _MockWalker()

    def scan_chat_conversations(self, **_kwargs):
        self.scans += 1
        y = 40 + self.scans * 50
        name = _MockUiaNode(
            be.CT_GROUP, name=self.target["candidate_name"],
            bounds={"x": -260, "y": y + 8, "width": 40, "height": 18},
        )
        row = _MockUiaNode(
            be.CT_LIST_ITEM, children=[name],
            bounds={"x": -290, "y": y, "width": 240, "height": 46},
        )
        return [dict(self.target, element=row)]

    def _click(self, hwnd, x, y):
        self.clicks.append((hwnd, x, y))
        return True

    def dispatch_action(self, _element):
        raise AssertionError("UIA action must not be used to open a chat row")

    def read_current_chat_dialog(self, **_kwargs):
        self.reads = getattr(self, "reads", 0) + 1
        if self.reads == 1 or not self.dialogs:
            return {"ok": False, "reason": "no_open_chat_dialog",
                    "chat_diagnostics": {"selected_row_count": 0}}
        return self.dialogs[min(self.reads - 2, len(self.dialogs) - 1)]


class DialogMouseClickTests(unittest.TestCase):
    @staticmethod
    def dialog(name="候选人甲", **details):
        return {
            "ok": True, "candidate_name": name, "job_title": "装配检验员",
            "conversation_id": "conv-demo-header",
            "chat_diagnostics": {"header_name_masked": name[0] + "***"},
            **details,
        }

    def adapter(self, **kwargs):
        clock = _FakeClock()
        return _DialogAdapter(sleep_fn=clock.sleep, monotonic_fn=clock.monotonic, **kwargs)

    def test_late_header_is_verified_without_clicking_twice(self):
        adapter = self.adapter(dialogs=[self.dialog("候选人乙"), self.dialog()])
        self.assertTrue(adapter.open_chat_conversation(adapter.target, timeout_s=0.4)["ok"])
        self.assertEqual(adapter.clicks, [(1, -240, 107)])

    def test_stale_header_is_blocked_without_repeating_click(self):
        adapter = self.adapter(dialogs=[self.dialog("测试姓名")])
        result = adapter.open_chat_conversation(adapter.target, timeout_s=0.4)
        self.assertFalse(result["ok"])
        self.assertEqual(result["detail_reason"], "conversation_candidate_mismatch")
        self.assertEqual(result["chat_diagnostics"]["header_name_masked"], "测***")
        self.assertEqual(result["chat_diagnostics"]["click_points"], [(-240, 107)])
        self.assertNotIn("测试姓名", repr(result))

    def test_missing_header_job_is_not_filled_from_stale_target(self):
        adapter = self.adapter(dialogs=[self.dialog(job_title="")])
        result = adapter.open_chat_conversation(adapter.target, timeout_s=0.4)
        self.assertEqual(result["detail_reason"], "missing_job_identity")

    def test_same_header_with_different_selected_row_is_rejected(self):
        adapter = self.adapter(dialogs=[self.dialog(selected_row_id="conv-other-row")])
        result = adapter.open_chat_conversation(adapter.target, timeout_s=0.4)
        self.assertEqual(result["detail_reason"], "conversation_id_mismatch")

    def test_missing_fresh_row_never_clicks_cached_element(self):
        adapter = self.adapter()
        adapter.scan_chat_conversations = lambda **_kw: []
        result = adapter.open_chat_conversation(adapter.target)
        self.assertEqual(result["reason"], "conversation_row_not_clickable")
        self.assertEqual(adapter.clicks, [])

    def test_error_after_first_click_short_circuits_switch(self):
        adapter = self.adapter(error_after_click=True)
        result = adapter.open_chat_conversation(adapter.target)
        self.assertEqual(result["reason"], "boss_app_error")
        self.assertEqual(len(adapter.clicks), 1)

    def test_pause_after_first_click_short_circuits_switch(self):
        adapter = self.adapter()
        result = adapter.open_chat_conversation(
            adapter.target, cancel_check_fn=lambda: "manual_pause" if adapter.clicks else None,
        )
        self.assertEqual(result["reason"], "cancelled:manual_pause")
        self.assertEqual(len(adapter.clicks), 1)

    def test_focus_deferral_reacquires_row_and_dispatches_only_once(self):
        adapter = self.adapter(dialogs=[self.dialog()])
        adapter.backend.click_screen_point = Mock(side_effect=[
            be.BossElectronError("foreground_input_deferred"), True,
        ])
        result = adapter.open_chat_conversation(adapter.target)
        self.assertTrue(result["ok"])
        self.assertEqual(adapter.scans, 2)
        self.assertEqual(adapter.backend.click_screen_point.call_args.args, (1, -240, 157))

    def test_background_row_action_precedes_foreground_fallback(self):
        adapter = self.adapter(dialogs=[self.dialog()])
        with patch.object(adapter, "dispatch_action_once") as native:
            self.assertTrue(adapter.open_chat_conversation(adapter.target)["ok"])
            native.assert_called_once()
        self.assertEqual(adapter.clicks, [])

    def test_composite_list_without_selection_skips_noop_invoke_and_redundant_reads(self):
        adapter = self.adapter()
        initial = self.dialog("候选人乙", chat_diagnostics={"selected_row_count": 0})
        with patch.object(adapter, "read_current_chat_dialog", side_effect=[initial, self.dialog()]) as read:
            with patch.object(adapter, "dispatch_action_once") as invoke:
                self.assertTrue(adapter.open_chat_conversation(adapter.target)["ok"])
                invoke.assert_not_called()
        self.assertEqual((read.call_count, adapter.scans, len(adapter.clicks)), (2, 1, 1))


class Win32MouseTests(unittest.TestCase):
    def test_click_uses_secondary_screen_coordinates_without_moving_cursor(self):
        def to_client(_hwnd, point):
            self.assertEqual((point._obj.x, point._obj.y), (-240, 107))
            point._obj.x, point._obj.y = 40, 107
            return True

        user32 = SimpleNamespace(
            IsWindowVisible=Mock(return_value=True),
            IsWindowEnabled=Mock(return_value=True), WindowFromPoint=Mock(return_value=3),
            GetAncestor=Mock(return_value=1), ScreenToClient=Mock(side_effect=to_client),
            PostMessageW=Mock(return_value=True), SetCursorPos=Mock(), mouse_event=Mock(),
        )
        backend = be.Win32BossBackend()
        with patch.object(be.os, "name", "nt"), patch.object(be.ctypes, "WinDLL", return_value=user32, create=True), \
                patch.object(backend, "get_window_rect", return_value=(-280, 0, 0, 440)), \
                patch.object(backend, "_enable_dpi"), patch.object(backend, "list_render_child_hwnds", return_value=[3]), \
                patch.object(backend, "_foreground_input_ready", return_value=True) as ready:
            self.assertTrue(backend.click_screen_point(1, -240, 107))
            user32.SetCursorPos.assert_not_called()
            user32.mouse_event.assert_not_called()
            self.assertEqual([call.args[1] for call in user32.PostMessageW.call_args_list], [0x0201, 0x0202])
            user32.PostMessageW.reset_mock()
            ready.side_effect = [True, False]
            with self.assertRaisesRegex(be.BossElectronError, "foreground_input_deferred"):
                backend.click_screen_point(1, -240, 107)
            ready.side_effect = None
            ready.return_value = True
            self.assertFalse(backend.click_screen_point(1, -240, 107, verify_target=lambda: False))
            user32.PostMessageW.assert_not_called()
            user32.GetAncestor.return_value = 4
            self.assertFalse(backend.click_screen_point(1, -240, 107))
            user32.PostMessageW.assert_not_called()

    def test_focused_editor_write_defers_without_unique_renderer_or_lost_focus(self):
        backend = be.Win32BossBackend()
        adapter = be.BossElectronAdapter(backend=backend, sleep_fn=lambda _seconds: None)
        adapter.bound_window = SimpleNamespace(hwnd=1)
        editor = _MockUiaNode(be.CT_GROUP)
        api = Mock()
        api.GetAncestor.return_value = 1
        api.PostMessageW.return_value = True
        with (
            patch.object(be.os, "name", "nt"),
            patch.object(be.ctypes, "WinDLL", return_value=api, create=True),
            patch.object(backend, "list_render_child_hwnds", return_value=[2]),
            patch.object(backend, "_foreground_input_ready", return_value=True) as ready,
        ):
            self.assertTrue(adapter._write_chat_editor_text(editor, "测试"))
            typed = [call.args[2] for call in api.PostMessageW.call_args_list if call.args[1] == 0x0102]
            self.assertEqual(typed, list(map(ord, "测试")))
            self.assertEqual(api.PostMessageW.call_count, 2)
            api.PostMessageW.reset_mock()
            ready.side_effect = [True, True, False]
            self.assertFalse(adapter._write_chat_editor_text(editor, "测试"))
            self.assertEqual(api.PostMessageW.call_count, 1)
        with (
            patch.object(be.os, "name", "nt"),
            patch.object(be.ctypes, "WinDLL", return_value=api, create=True),
            patch.object(backend, "list_render_child_hwnds", return_value=[2, 3]),
            patch.object(backend, "_foreground_input_ready", return_value=True),
        ):
            with self.assertRaisesRegex(be.BossElectronError, "foreground_input_deferred"):
                adapter._write_chat_editor_text(editor, "测试")

    def test_escape_key_requires_single_renderer_and_foreground(self):
        backend = be.Win32BossBackend()
        api = Mock()
        api.GetAncestor.return_value = 1
        api.PostMessageW.return_value = True
        with (
            patch.object(be.os, "name", "nt"),
            patch.object(be.ctypes, "WinDLL", return_value=api, create=True),
            patch.object(backend, "list_render_child_hwnds", return_value=[3]),
            patch.object(backend, "_foreground_input_ready", return_value=True),
        ):
            self.assertTrue(backend.send_escape_key_message(1))
            self.assertEqual(
                [call.args[1] for call in api.PostMessageW.call_args_list], [0x0100, 0x0101],
            )
            api.PostMessageW.reset_mock()
            with patch.object(backend, "list_render_child_hwnds", return_value=[3, 4]):
                self.assertFalse(backend.send_escape_key_message(1))
            api.PostMessageW.assert_not_called()


class GreetingReplyLockTests(unittest.TestCase):
    def test_greeting_navigation_waits_for_reply_to_release_shared_lock(self):
        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop._ui_lock = threading.RLock()
        loop._config_lock = threading.RLock()
        loop.boss_job_title = ""
        loop._pre_action_gate = Mock()
        loop._emit_log = Mock()
        loop.config = SimpleNamespace(recommend_ready_timeout_s=1, poll_interval_s=0.1)
        entered = threading.Event()
        navigated = threading.Event()
        loop.boss = SimpleNamespace(
            ensure_recommend_page=lambda **_kw: navigated.set() or {"ok": True},
        )

        def greet():
            entered.set()
            loop._ensure_recommend_ready({"active_module": "chat"})

        worker = threading.Thread(target=greet, daemon=True)
        with loop._ui_lock:
            worker.start()
            self.assertTrue(entered.wait(1))
            self.assertFalse(navigated.wait(0.05))
        worker.join(1)
        self.assertTrue(navigated.is_set())
        self.assertFalse(worker.is_alive())


class _BossErrorReplyBoss(_IdentityReplyBoss):
    def __init__(self, conversations, error):
        super().__init__(conversations)
        self.error = error

    def open_chat_conversation(self, _item, **_kwargs):
        return {
            "ok": False,
            "reason": "boss_app_error",
            "detail_reason": "boss_error_dialog_blocks_chat_pane",
            "boss_error": dict(self.error),
            "chat_diagnostics": {"title_source": "none", "selected_row_count": 0},
        }


class AutoReplyBossErrorTests(unittest.TestCase):
    def test_round_freezes_instead_of_retrying_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            boss = _BossErrorReplyBoss(
                [_row_item()],
                {
                    "title": "Error",
                    "text_summary": "A JavaScript error occurred in the main process",
                    "matched_signal": "JavaScript error",
                },
            )
            logs: list[str] = []
            controller = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
                platform_client=_FakePlatformForReply(),
                config_provider=_make_test_provider(root),
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                on_log=lambda _lvl, msg: logs.append(msg),
                sleep_fn=lambda _s: None,
            )
            result = controller.process_unread_round(trigger="test_poll")
            self.assertEqual(result["reason"], "anomaly:boss_app_error", result)
            self.assertEqual(result["outcomes"][0]["action"], "frozen")
            self.assertEqual(boss.sent_batches, [])
            self.assertEqual(controller.anomaly_monitor.active_alert_dict()["code"], "boss_app_error")
            self.assertTrue(any("BOSS 客户端自身异常弹窗" in message for message in logs))
            diagnostics = diagnostics_from(logs)
            identity = next(d for d in diagnostics if d["stage"] == "dialog_identity")
            self.assertFalse(identity["ok"])
            self.assertEqual(identity["reason"], "boss_app_error")


class _WakeBackend:
    def __init__(self, exe: Path) -> None:
        self.exe = exe
        self.processes = [be.ProcessInfo(pid=200, exe="boss-zhipin.exe", path=str(exe))]
        self.windows = [
            be.WindowInfo(
                hwnd=0x3102A,
                pid=200,
                class_name="Chrome_WidgetWin_0",
                title="BOSS直聘",
                is_visible=False,
                is_iconic=True,
                width=1200,
                height=800,
            )
        ]
        self.docs_by_hwnd = {
            0x3102A: [
                be.DocumentInfo(
                    runtime_id=(1, 2),
                    url="https://www.zhipin.com/web/chat/recommend",
                    source_hwnd=0x3102A,
                )
            ]
        }
        self.launched: list[Path] = []
        self.wake_calls: list[int] = []

    def list_display_monitors(self):
        return [
            {
                "index": 0,
                "is_primary": True,
                "device": r"\\.\DISPLAY1",
                "rect": [0, 0, 2560, 1600],
                "work_rect": [0, 0, 2560, 1520],
            }
        ]

    def list_boss_processes(self):
        return list(self.processes)

    def list_top_windows(self, pids):
        return [w for w in self.windows if w.pid in pids]

    def list_render_child_hwnds(self, _hwnd):
        return []

    def find_documents_for_hwnd(self, hwnd):
        return list(self.docs_by_hwnd.get(int(hwnd), []))

    def read_window_texts(self, _hwnd):
        return []

    def wake_window(self, hwnd):
        self.wake_calls.append(int(hwnd))
        for w in self.windows:
            if int(w.hwnd) == int(hwnd):
                w.is_visible = True
                w.is_iconic = False
        return True

    def launch_exe(self, exe_path):
        self.launched.append(Path(exe_path))

    def capture_print_window_bgra(self, _hwnd, flags=be.PW_RENDERFULLCONTENT):
        return b"", 0, 0


class WakeLaunchGuardTests(unittest.TestCase):
    def test_existing_main_process_is_woken_without_launching_second_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "boss-zhipin.exe"
            exe.write_bytes(b"stub")
            backend = _WakeBackend(exe)
            clock = _FakeClock()
            adapter = be.BossElectronAdapter(
                backend=backend, exe_path=exe, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic
            )
            res = adapter.wake_from_tray(timeout_s=2.0, poll_interval_s=0.2)
            self.assertTrue(res["woke"], res)
            self.assertTrue(res["reused_existing"])
            self.assertFalse(res["launched"])
            self.assertEqual(res["existing_main_process_count"], 1)
            self.assertEqual(backend.wake_calls, [0x3102A])
            self.assertEqual(backend.launched, [])

    def test_no_main_process_launches_exactly_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "boss-zhipin.exe"
            exe.write_bytes(b"stub")

            class _EmptyBackend(_WakeBackend):
                def __init__(self, exe_path: Path) -> None:
                    super().__init__(exe_path)
                    self.processes = []

                def launch_exe(self, exe_path):
                    super().launch_exe(exe_path)
                    self.processes = [be.ProcessInfo(pid=200, exe="boss-zhipin.exe", path=str(exe_path))]
                    for w in self.windows:
                        w.is_visible = True
                        w.is_iconic = False

            backend = _EmptyBackend(exe)
            clock = _FakeClock()
            adapter = be.BossElectronAdapter(
                backend=backend, exe_path=exe, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic
            )
            res = adapter.wake_from_tray(timeout_s=2.0, poll_interval_s=0.2)
            self.assertTrue(res["woke"], res)
            self.assertTrue(res["launched"])
            self.assertFalse(res["reused_existing"])
            self.assertEqual(backend.launched, [exe])


if __name__ == "__main__":
    unittest.main()
