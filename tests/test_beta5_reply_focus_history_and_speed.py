import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import adapters.boss_electron as be
import electron_auto_reply as ear
import electron_greeting_loop as egl
import focus_guard
from hosting_sidecar.server import SidecarServer
from platform_client import PlatformClient, PlatformClientError


class _Node:
    def __init__(
        self,
        ct: int,
        *,
        name: str = "",
        aid: str = "",
        cls: str = "",
        offscreen: bool = False,
        children: list | None = None,
        on_visit=None,
    ):
        self.CurrentControlType = ct
        self.CurrentName = name
        self.CurrentAutomationId = aid
        self.CurrentClassName = cls
        self.CurrentIsOffscreen = offscreen
        self.CurrentBoundingRectangle = SimpleNamespace(left=10, top=10, right=200, bottom=80)
        self.raw_children = list(children or [])
        self._on_visit = on_visit
        self.parent = None
        for ch in self.raw_children:
            ch.parent = self


class _Walker:
    def GetFirstChildElement(self, node):
        if getattr(node, "_on_visit", None):
            node._on_visit(node)
        return node.raw_children[0] if node.raw_children else None

    def GetNextSiblingElement(self, node):
        parent = getattr(node, "parent", None)
        if parent is None:
            return None
        idx = parent.raw_children.index(node)
        return parent.raw_children[idx + 1] if idx + 1 < len(parent.raw_children) else None

    def GetLastChildElement(self, node):
        if getattr(node, "_on_visit", None):
            node._on_visit(node)
        return node.raw_children[-1] if node.raw_children else None

    def GetPreviousSiblingElement(self, node):
        parent = getattr(node, "parent", None)
        if parent is None:
            return None
        idx = parent.raw_children.index(node)
        return parent.raw_children[idx - 1] if idx > 0 else None

    def GetParentElement(self, node):
        return getattr(node, "parent", None)


class Beta5FocusGuardAndEditorTests(unittest.TestCase):
    def setUp(self):
        focus_guard.reset_self_input_state()

    def tearDown(self):
        focus_guard.reset_self_input_state()

    def test_companion_foreground_pulls_boss_and_ignores_sidebar_click_tick(self):
        focus_guard.register_companion_pid(4242)
        fg_state = [300]  # 300 = companion sidebar, 200 = BOSS

        def get_pid(hwnd, pid_ptr):
            pid_ptr._obj.value = 4242 if hwnd == 300 else (7777 if hwnd == 200 else 9999)
            return 1

        def get_gui(_thread, info):
            info._obj.active = fg_state[0]
            info._obj.focus = fg_state[0]
            info._obj.capture = 0
            info._obj.flags = 0
            info._obj.caret = 0
            return True

        def get_last_input(info):
            info._obj.tick = 10000
            return True

        def restore(hwnd, timeout_seconds=0.35):
            fg_state[0] = hwnd
            return True

        api = SimpleNamespace(
            GetWindowThreadProcessId=get_pid,
            GetAncestor=lambda hwnd, _flag: hwnd,
            GetGUIThreadInfo=get_gui,
            GetLastInputInfo=get_last_input,
            GetClassNameW=lambda _h, _b, _n: 0,
        )
        kernel = SimpleNamespace(GetTickCount=lambda: 10500)  # only 500ms since sidebar click
        with (
            patch.object(focus_guard, "_kernel32", kernel),
            patch.object(focus_guard, "foreground_window", side_effect=lambda: fg_state[0]),
            patch.object(focus_guard, "composition_visible", return_value=False),
            patch.object(focus_guard, "restore_foreground", side_effect=restore) as restore_mock,
        ):
            self.assertTrue(focus_guard.ensure_foreground_for_input(200, api))
            restore_mock.assert_called_once()
            # Immediately ready even though age is only 500ms because tick came from companion handoff.
            self.assertTrue(focus_guard.foreground_input_ready(200, api))

    def test_third_party_foreground_window_still_defers(self):
        focus_guard.register_companion_pid(4242)

        def get_pid(_hwnd, pid_ptr):
            pid_ptr._obj.value = 9999  # third-party process
            return 1

        api = SimpleNamespace(
            GetWindowThreadProcessId=get_pid,
            GetAncestor=lambda hwnd, _flag: hwnd,
            GetClassNameW=lambda _h, buf, _n: setattr(buf, "value", "Notepad") or 7,
        )
        with (
            patch.object(focus_guard, "foreground_window", return_value=500),
            patch.object(focus_guard, "composition_visible", return_value=False),
            patch.object(focus_guard, "_process_image_basename", return_value="notepad.exe"),
            patch.object(focus_guard, "restore_foreground") as restore_mock,
        ):
            self.assertFalse(focus_guard.ensure_foreground_for_input(200, api))
            restore_mock.assert_not_called()

    def test_self_input_scope_allows_own_tick_while_newer_human_input_defers(self):
        now_tick = [20000]
        last_input_tick = [20010]

        def get_gui(_thread, info):
            info._obj.active = 200
            info._obj.focus = 201
            info._obj.capture = 0
            info._obj.flags = 0
            info._obj.caret = 0
            return True

        def get_last_input(info):
            info._obj.tick = last_input_tick[0]
            return True

        api = SimpleNamespace(GetGUIThreadInfo=get_gui, GetLastInputInfo=get_last_input)
        kernel = SimpleNamespace(GetTickCount=lambda: now_tick[0])
        with (
            patch.object(focus_guard, "_kernel32", kernel),
            patch.object(focus_guard, "foreground_window", return_value=200),
            patch.object(focus_guard, "composition_visible", return_value=False),
        ):
            with focus_guard.self_input_scope():
                now_tick[0] = 20020
            now_tick[0] = 20150
            # Input tick 20010 occurred during our own self_input_scope -> allowed.
            self.assertTrue(focus_guard.foreground_input_ready(200, api))
            # Now a real human moves mouse at tick 21000 (outside self_input_scope + grace) -> deferred!
            last_input_tick[0] = 21000
            now_tick[0] = 21200
            self.assertFalse(focus_guard.foreground_input_ready(200, api))

    def test_restore_foreground_attaches_to_current_foreground_thread(self):
        fg = [300]
        attached_pairs = []

        def get_wtpid(hwnd, _pid_ptr):
            return 3001 if hwnd == 300 else (2001 if hwnd == 200 else 0)

        def attach(t1, t2, flag):
            attached_pairs.append((t1, t2, bool(flag)))
            return True

        def set_fg(hwnd):
            fg[0] = hwnd
            return True

        fake_user32 = SimpleNamespace(
            IsWindow=lambda _h: True,
            GetForegroundWindow=lambda: fg[0],
            GetWindowThreadProcessId=get_wtpid,
            AllowSetForegroundWindow=lambda _p: True,
            AttachThreadInput=attach,
            BringWindowToTop=lambda _h: True,
            SetForegroundWindow=set_fg,
            SwitchToThisWindow=lambda _h, _f: None,
        )
        fake_kernel32 = SimpleNamespace(GetCurrentThreadId=lambda: 9001)
        with (
            patch.object(focus_guard, "_user32", fake_user32),
            patch.object(focus_guard, "_kernel32", fake_kernel32),
        ):
            self.assertTrue(focus_guard.restore_foreground(200, timeout_seconds=0.3))
        self.assertIn((9001, 3001, True), attached_pairs)
        self.assertIn((9001, 3001, False), attached_pairs)
        self.assertIn((9001, 2001, True), attached_pairs)
        self.assertIn((9001, 2001, False), attached_pairs)

    def test_navigation_click_allows_idle_document_focus_and_editor_focuses_on_prepare(self):
        backend = be.Win32BossBackend()
        doc = SimpleNamespace(CurrentControlType=be.CT_DOCUMENT, CurrentHasKeyboardFocus=True)
        editor = _Node(be.CT_GROUP, name="")
        child_text = _Node(be.CT_TEXT, name="")
        child_text.parent = editor
        editor.raw_children.append(child_text)
        focused = [doc]

        def set_focus():
            focused[0] = child_text  # Chromium often focuses inner text node of contenteditable Group

        editor.SetFocus = set_focus
        child_text.CurrentHasKeyboardFocus = True
        uia = SimpleNamespace(
            GetFocusedElement=lambda: focused[0],
            CompareElements=lambda a, b: a is b,
            RawViewWalker=_Walker(),
        )
        user32 = Mock()
        with (
            patch.object(backend, "_get_uia", return_value=uia),
            patch.object(focus_guard, "ensure_foreground_for_input", return_value=True),
            patch.object(focus_guard, "foreground_input_ready", return_value=True),
        ):
            # Navigation click allows idle CT_DOCUMENT focus.
            self.assertTrue(
                backend._foreground_input_ready(200, user32, allow_navigation_focus=True, prepare_foreground=True)
            )
            # Editor write with prepare_foreground=True focuses editor via SetFocus and accepts child text node.
            self.assertTrue(
                backend._foreground_input_ready(200, user32, editor=editor, prepare_foreground=True)
            )
            self.assertIs(focused[0], child_text)


class Beta5AutoReplyCooldownAndInterleaveTests(unittest.TestCase):
    def test_auto_reply_cools_down_deferred_unread_and_greeting_loop_backs_off(self):
        now = [100.0]

        def monotonic():
            return now[0]

        boss = Mock()
        boss.read_unread_chat_badge.return_value = 1
        boss.ensure_chat_page.return_value = {"ok": True, "navigated": True, "previous_module": "recommend"}
        boss.read_bound_native_account_id.return_value = ""
        row = {
            "conversation_id": "conv-synth-1",
            "candidate_name": "候选人甲",
            "job_title": "示例岗位",
            "is_unread": True,
            "is_selected": False,
            "identity_ambiguous": False,
            "chat_diagnostics": {"title_source": "row"},
        }
        boss.scan_chat_conversations.return_value = [row]
        boss.open_chat_conversation.return_value = {"ok": False, "reason": "conversation_switch_timeout"}

        anomaly = Mock()
        anomaly.inspect_once.return_value = SimpleNamespace(anomaly_detected=False, alert=None)
        anomaly.active_alert_dict.return_value = None
        platform = Mock()
        platform.reply_session_stamp.return_value = ("owner-a", 1)
        platform.chat_archive_scope.return_value = ""
        provider = Mock()
        provider.get_settings.return_value = {}

        with tempfile.TemporaryDirectory() as td:
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=anomaly,
                platform_client=platform,
                config_provider=provider,
                reply_db_path=Path(td) / "reply.sqlite3",
                monotonic_fn=monotonic,
                sleep_fn=lambda _s: None,
            )
            ctrl._resolve_job_mapping = Mock(return_value={"mapped": True, "reply_enabled": True})
            ctrl._known_boss_job_titles = Mock(return_value=("示例岗位",))

            # Round 1: fails with foreground_input_deferred -> enters 75s cooldown
            r1 = ctrl.process_unread_round(trigger="after_candidate")
            self.assertEqual(r1["replied_count"], 0)
            self.assertEqual(boss.open_chat_conversation.call_count, 1)

            # Round 2 (9s later): conversation is skipped due to cooldown, open NOT called again!
            now[0] += 9.0
            r2 = ctrl.process_unread_round(trigger="batch_boundary")
            self.assertEqual(boss.open_chat_conversation.call_count, 1)
            self.assertTrue(r2["all_unread_cooled_down"])
            self.assertEqual(r2["cooldown_skipped_count"], 1)

            # Round 3 (after 76s cooldown expires): retried!
            now[0] += 76.0
            ctrl.process_unread_round(trigger="batch_boundary")
            self.assertEqual(boss.open_chat_conversation.call_count, 2)

        # Now verify ElectronGreetingLoop._maybe_interleave_auto_reply backoff
        loop_now = [200.0]
        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.config = SimpleNamespace(auto_reply_enabled=True, dry_run=False)
        loop._ui_lock = threading.RLock()
        loop._monotonic = lambda: loop_now[0]
        loop._pre_action_gate = lambda: None
        loop._emit_progress = lambda *_a, **_kw: None
        loop._ensure_recommend_ready = Mock()
        loop._infer_active_module = lambda st: st.get("active_module", "recommend")
        loop._reply_accepts_cancel = False
        loop._recommend_job_synced = True
        loop._auto_reply_no_progress_until = 0.0
        loop._auto_reply_no_progress_badge = 0
        loop._auto_reply_no_progress_cooldown_s = 75.0
        loop._last_auto_reply_interleave_at = -999.0
        loop._last_interleave_no_progress = False
        badge = [1]
        loop.boss = SimpleNamespace(
            read_unread_chat_badge=lambda: badge[0],
            extract_resume_overlay=lambda: None,
            detect_state=lambda **_kw: {"state": "workbench_ready", "active_module": "chat"},
        )
        handler = Mock(return_value={
            "ok": True,
            "replied_count": 0,
            "navigated_chat": True,
            "outcomes": [{"ok": False, "reason": "conversation_switch_timeout"}],
        })
        loop._auto_reply_handler = handler
        summary = egl.LoopSummary("run-1", "", "running", "", 5, False)

        # First interleave runs and records 75s backoff
        self.assertTrue(loop._maybe_interleave_auto_reply(summary, trigger="after_candidate"))
        self.assertEqual(handler.call_count, 1)

        # 9s later on batch_boundary with same badge=1: MUST skip!
        loop_now[0] += 9.0
        self.assertFalse(loop._maybe_interleave_auto_reply(summary, trigger="batch_boundary"))
        self.assertEqual(handler.call_count, 1)

        # If a brand-new unread arrives (badge jumps 1 -> 2): wakes up immediately!
        badge[0] = 2
        self.assertTrue(loop._maybe_interleave_auto_reply(summary, trigger="batch_boundary"))
        self.assertEqual(handler.call_count, 2)


class Beta5BossHistoryDiagnosticsAndFlushTests(unittest.TestCase):
    def test_ingest_normalizes_extra_keys_and_returns_sanitized_403_detail(self):
        client = Mock(offline_mode=False, is_guest=False)
        client._performance_owner.return_value = "owner-1"
        person = ("owner-1", 1)
        client.operation_person_stamp.return_value = person
        client._performance_request = client._request_json
        client._request_json.side_effect = PlatformClientError(
            "平台返回错误（organization_assignment_required / HTTP 403）",
            status_code=403,
            code="organization_assignment_required",
            detail="organization_assignment_required",
        )
        dirty_body = {
            "boss_account_label": "测试账号",
            "boss_account_id": "",  # empty optional must be stripped (OpenAPI minLength=1)
            "extra_unexpected_key": "must-not-be-sent",
            "items": [{
                "boss_job_title": "示例岗位",
                "boss_job_id": "",
                "company_name": "示例公司",
                "city": "宁波",
                "salary": "7k-8k",
                "status": "open",
                "viewed_me_count": 10,
                "chatted_count": 2,
                "interested_count": 1,
                "extra_item_field": "drop",
            }],
        }
        res = PlatformClient.ingest_boss_history(client, "open-jobs", dirty_body, expected_person=person)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "upload_failed")
        self.assertEqual(res["status_code"], 403)
        self.assertEqual(res["detail"], "organization_assignment_required")
        sent_body = client._request_json.call_args.kwargs["body"]
        self.assertNotIn("extra_unexpected_key", sent_body)
        self.assertNotIn("boss_account_id", sent_body)
        self.assertNotIn("boss_job_id", sent_body["items"][0])
        self.assertNotIn("extra_item_field", sent_body["items"][0])

    def test_save_and_flush_boss_history_logs_status_detail_and_replays_pending(self):
        with tempfile.TemporaryDirectory() as td:
            logs = []
            server = SidecarServer.__new__(SidecarServer)
            server._boss_history_lock = threading.Lock()
            server.log = lambda level, comp, msg: logs.append((level, comp, msg))
            person = ("owner-1", 1)
            server.platform_client = Mock(
                is_authenticated=True,
                offline_mode=False,
                is_guest=False,
            )
            server.platform_client.operation_person_stamp.return_value = person
            server.platform_client.status.return_value = {"user": {"display_name": "测试用户"}}
            server.platform_client.ingest_boss_history.side_effect = [
                {"ok": False, "code": "upload_failed", "status_code": 403, "detail": "organization_assignment_required"},
                {"ok": True, "saved_count": 1},
            ]
            body = {
                "boss_account_label": "测试账号",
                "items": [{
                    "boss_job_title": "示例岗位",
                    "company_name": "示例公司",
                    "city": "宁波",
                    "salary": "7k-8k",
                    "status": "open",
                    "viewed_me_count": 5,
                    "chatted_count": 1,
                    "interested_count": 0,
                }],
            }
            with patch("hosting_sidecar.server.state_paths.state_dir", return_value=Path(td)):
                server._save_boss_history("open-jobs", body, person, "")
                self.assertTrue(
                    any("status=403" in m and "detail=organization_assignment_required" in m for _, _, m in logs),
                    logs,
                )
                pending = list((Path(td) / "boss_history").glob("*.pending.json"))
                self.assertEqual(len(pending), 1)
                flushed = server.flush_boss_history_cache()
                self.assertEqual(flushed["attempted"], 1)
                self.assertEqual(flushed["uploaded"], 1)
                self.assertEqual(flushed["failed"], 0)
                self.assertEqual(list((Path(td) / "boss_history").glob("*.pending.json")), [])


class Beta5SpeedOptimizationTests(unittest.TestCase):
    def test_extract_resume_overlay_empty_skips_recommend_list_subtree(self):
        visited = []
        card_node = _Node(be.CT_GROUP, aid="card-1", on_visit=lambda n: visited.append(n.CurrentAutomationId))
        rec_list = _Node(be.CT_LIST, aid="recommend-list", children=[card_node])
        header = _Node(be.CT_GROUP, aid="headerWrap", children=[
            _Node(be.CT_TEXT, aid="hdr-child", on_visit=lambda n: visited.append(n.CurrentAutomationId)),
        ])
        doc = _Node(be.CT_DOCUMENT, aid="rec-doc", children=[header, rec_list])
        res = be.extract_resume_overlay(doc, walker=_Walker())
        self.assertIsNone(res)
        self.assertEqual(visited, [])

    def test_has_resume_rejection_prompt_skips_nested_doc_and_avoids_read_uia_cache(self):
        visited = []
        nested_rec_doc = _Node(
            be.CT_DOCUMENT,
            aid="nested-rec",
            children=[_Node(be.CT_TEXT, name="普通文本", aid="nested-child", on_visit=lambda n: visited.append(n.CurrentAutomationId))],
        )
        client_host = _Node(be.CT_DOCUMENT, aid="host", children=[nested_rec_doc])
        rec_list = _Node(
            be.CT_LIST,
            aid="recommend-list",
            children=[_Node(be.CT_TEXT, name="卡片", aid="list-card", on_visit=lambda n: visited.append(n.CurrentAutomationId))],
        )
        rec_doc = _Node(be.CT_DOCUMENT, aid="rec-doc", children=[rec_list])
        adapter = be.BossElectronAdapter(backend=Mock())
        adapter._resolve_walker = lambda *_: _Walker()
        adapter._read_uia = Mock(side_effect=AssertionError("must not call BuildUpdatedCache _read_uia"))
        adapter.bound_layers = be.DocumentLayers(
            client_host=be.DocumentInfo(runtime_id=(1,), url="", source_hwnd=1, element=client_host),
            recommend_frame=be.DocumentInfo(runtime_id=(2,), url="", source_hwnd=1, element=rec_doc),
        )
        self.assertFalse(adapter.has_resume_rejection_prompt())
        self.assertEqual(visited, [])
        rec_doc.raw_children.append(_Node(be.CT_TEXT, name="选择原因，推荐更合适牛人"))
        self.assertTrue(adapter.has_resume_rejection_prompt())

    def test_close_resume_overlay_rechecks_without_reclick_on_uncertain_dispatch(self):
        tick = [0.0]
        close_btn = _Node(be.CT_GROUP, name="关闭")
        ov = be.ResumeOverlay(
            dialog_element=_Node(be.CT_GROUP, aid="boss-dynamic-dialog-1"),
            dialog_automation_id="boss-dynamic-dialog-1",
            dialog_bounds={"x": 0, "y": 0, "width": 800, "height": 900},
            resume_doc_element=None,
            resume_doc_url="",
            resume_canvas_element=None,
            greeting_button=None,
            greeting_button_name="",
            greeted=False,
            close_button=close_btn,
            next_button=None,
            prev_button=None,
            coworker_tab=None,
            candidate_name="样例甲",
        )
        class ProbeBoss(SimpleNamespace):
            def probe_resume_dialog(self):
                return self.probe()

        # A COM error can arrive after the click was delivered. Verify the
        # original surface twice, and hold the next round if the modal persists.
        for cleared in (True, False):
            with self.subTest(cleared=cleared):
                tick[0] = 0.0
                boss = ProbeBoss(
                    bound_window=SimpleNamespace(hwnd=41),
                    bound_layers=SimpleNamespace(recommend_frame=_Node(be.CT_DOCUMENT), resume_frame=None),
                    probe=Mock(side_effect=[ov.dialog_element] + (
                        [None, None] if cleared else [ov.dialog_element] * 4)),
                    resume_control_current=Mock(return_value=True),
                    detect_state=Mock(return_value={"state": "workbench_ready", "active_module": "recommend"}),
                    dispatch_action_once=Mock(side_effect=be.BossElectronError("uia3_action_dispatch_failed:-2147220992")),
                    dismiss_resume_overlay_fallback=Mock(),
                )
                loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
                loop.boss = boss
                loop.config = SimpleNamespace(close_overlay_timeout_s=4.0, poll_interval_s=0.1)
                loop._pre_action_gate = lambda **_kw: None
                loop._pre_read_gate = lambda: None
                loop._monotonic = lambda: tick[0]
                loop._interruptible_sleep = lambda dt: tick.__setitem__(0, tick[0] + dt)
                self.assertEqual(loop._close_resume_overlay(ov), cleared)
                boss.dispatch_action_once.assert_called_once_with(close_btn)
                boss.dismiss_resume_overlay_fallback.assert_not_called()
                self.assertEqual(boss.detect_state.call_count, 2 if cleared else 4)
                self.assertEqual(boss.probe.call_count, 3 if cleared else 5)
                self.assertIs(loop._pending_close, None if cleared else ov)
                self.assertEqual(loop._pending_close_hold, "" if cleared else "read_only")
                self.assertLessEqual(tick[0], 0.45)


if __name__ == "__main__":
    unittest.main()
