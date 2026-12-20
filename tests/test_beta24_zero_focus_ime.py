"""Targeted offline regression test suite for 0.3.1-beta.24:
Zero-focus, zero-IME-interruption background reply chain on secondary/background BOSS Electron.

Covers all 4 empirical root causes established via SetWinEventHook + 10ms poller + live DoubaoIME probes:
1) focus_guard.composition_visible() detects DoubaoIME (`OimeDirectUIWindow`), WeType (`wetype`/`wxime`),
   and standard TSF/MSCTFIME windows while ignoring non-composition helper/notify/tray windows and <=2x2 rects.
2) Dual-layer `Win32BossBackend.noactivate_window_scope` applies and restores `WS_EX_NOACTIVATE` (0x08000000)
   on both top-level `Chrome_WidgetWin_0` and all `Chrome_RenderWidgetHostHWND` children (even on exception),
   and `click_chat_point_direct` uses `SW_SHOWNOACTIVATE` (4) + `noactivate_window_scope`.
3) `write_chat_editor_direct(..., activate_window=False)` prioritizes `LegacyIAccessiblePattern.SetValue` (10018)
   -> `ValuePattern.SetValue` (10002) under `noactivate_window_scope` (preserving `\n` multiline drafts without
   mouse clicks), and its `WM_CHAR` fallback never posts `WM_ACTIVATE(WA_ACTIVE)` or cold background `WM_LBUTTONDOWN`.
4) `_send_chat_reply_segments_impl` never escalates `_chat_activate_on_write` to `True` (`restore_foreground` +
   `editor.SetFocus()`) when BOSS is not already the OS foreground window or when IME composition is visible.
5) Adjacent steps (`_click_chat_row`, `_invoke_chat_submit`, `_click_uia_or_direct`, `open_chat_online_resume`,
   `dispatch_action`, `dispatch_action_once`) execute under `_noactivate_scope()` and prefer `PAT_LEGACY`
   (`DoDefaultAction`) over `PAT_INVOKE` (`Invoke`).
6) `_match_group_chat_composer` and `_read_chat_editor_raw` accept multi-line `<div contenteditable>` drafts
   containing `CT_CUSTOM` (50025, Chromium `<br>`) and line `CT_GROUP` children.
7) Full-repo version alignment for `0.3.1-beta.24` / `app.manifest` `0.3.1.24`.
"""
from __future__ import annotations

import ctypes
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import Mock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_ROOT = REPO_ROOT / "engine"
for _p in (str(ENGINE_ROOT), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters import boss_electron as be  # noqa: E402
import focus_guard  # noqa: E402
import updater as updater_mod  # noqa: E402


def _make_fake_enum_user32(windows: list[dict]) -> SimpleNamespace:
    """Build a deterministic fake Win32 user32 namespace for EnumWindows inspection."""

    def enum_windows(cb, lparam):
        for item in windows:
            cont = cb(int(item["hwnd"]), lparam)
            if not cont:
                return 0
        return 1

    by_hwnd = {int(w["hwnd"]): w for w in windows}

    def is_visible(hwnd):
        return bool(by_hwnd[int(hwnd)].get("visible", True))

    def get_class(hwnd, buf, max_len):
        val = str(by_hwnd[int(hwnd)].get("class_name", ""))[: max_len - 1]
        buf.value = val
        return len(val)

    def get_text(hwnd, buf, max_len):
        val = str(by_hwnd[int(hwnd)].get("title", ""))[: max_len - 1]
        buf.value = val
        return len(val)

    def get_rect(hwnd, rc_ptr):
        l, t, r, b = by_hwnd[int(hwnd)].get("rect", (100, 100, 706, 189))
        rc = rc_ptr._obj
        rc.left, rc.top, rc.right, rc.bottom = int(l), int(t), int(r), int(b)
        return 1

    return SimpleNamespace(
        EnumWindows=enum_windows,
        IsWindowVisible=is_visible,
        GetClassNameW=get_class,
        GetWindowTextW=get_text,
        GetWindowRect=get_rect,
    )


class _FakeWalker:
    def __init__(self, tree: dict[int, list[Any]], parents: dict[int, Any] | None = None) -> None:
        self._tree = tree
        self._parents = parents or {}

    def GetFirstChildElement(self, el: Any) -> Any:
        kids = self._tree.get(id(el), [])
        return kids[0] if kids else None

    def GetNextSiblingElement(self, el: Any) -> Any:
        for kids in self._tree.values():
            for idx, item in enumerate(kids):
                if item is el:
                    return kids[idx + 1] if idx + 1 < len(kids) else None
        return None

    def GetParentElement(self, el: Any) -> Any:
        return self._parents.get(id(el))


class Beta24FocusGuardImeTests(unittest.TestCase):
    def test_focus_guard_detects_doubao_and_wetype_candidates_while_ignoring_helper_windows(self) -> None:
        # 1) Helper/background windows from DoubaoIME when NOT composing -> False
        idle_windows = [
            {"hwnd": 101, "visible": True, "class_name": "OimeTsfNotifyWindow", "rect": (0, 0, 100, 40)},
            {"hwnd": 102, "visible": True, "class_name": "OimeCrossDeviceClipboardWindow.v1", "rect": (0, 0, 320, 240)},
            {"hwnd": 103, "visible": True, "class_name": "OimeTrayWindow", "rect": (0, 0, 40, 40)},
            {"hwnd": 104, "visible": True, "class_name": "OimeMessageWindow", "rect": (0, 0, 40, 40)},
            {"hwnd": 105, "visible": True, "class_name": "OimeVoiceWaveWindow", "rect": (0, 0, 200, 60)},
            # Degenerate 1x1 parking window
            {"hwnd": 106, "visible": True, "class_name": "OimeDirectUIWindow", "rect": (0, 0, 1, 1)},
            # Hidden real candidate window
            {"hwnd": 107, "visible": False, "class_name": "OimeDirectUIWindow", "rect": (480, 620, 1086, 709)},
        ]
        with patch.object(focus_guard, "_user32", _make_fake_enum_user32(idle_windows)):
            self.assertFalse(focus_guard.composition_visible())

        # 2) Live DoubaoIME candidate bar OimeDirectUIWindow (606x89) -> True
        active_doubao = [
            *idle_windows,
            {"hwnd": 201, "visible": True, "class_name": "OimeDirectUIWindow", "rect": (480, 620, 1086, 709)},
        ]
        with patch.object(focus_guard, "_user32", _make_fake_enum_user32(active_doubao)):
            self.assertTrue(focus_guard.composition_visible())

        # 3) Live WeType / WeChat IME candidate bar -> True
        active_wetype = [
            {"hwnd": 301, "visible": True, "class_name": "WeTypeCandidateWnd", "rect": (500, 700, 920, 772)},
        ]
        with patch.object(focus_guard, "_user32", _make_fake_enum_user32(active_wetype)):
            self.assertTrue(focus_guard.composition_visible())

    def test_focus_guard_ignores_doubao_floating_status_bar_and_persistent_idle_toolbar(self) -> None:
        focus_guard.reset_self_input_state()
        # 1) Compact DoubaoIME floating status bar (178x45 @ 100% DPI) -> immediately False
        status_100 = [
            {"hwnd": 401, "visible": True, "class_name": "OimeDirectUIWindow", "rect": (1283, 821, 1461, 866)},
        ]
        with patch.object(focus_guard, "_user32", _make_fake_enum_user32(status_100)):
            self.assertFalse(focus_guard.composition_visible())

        # 2) Same floating status bar under 175% DPI (312x79 physical -> 178x45 DIP) -> immediately False
        dpi_user32 = _make_fake_enum_user32(
            [{"hwnd": 402, "visible": True, "class_name": "OimeDirectUIWindow", "rect": (2245, 1437, 2557, 1516)}]
        )
        dpi_user32.IsProcessDPIAware = lambda: 1
        dpi_user32.GetDpiForWindow = lambda _h: 168
        with patch.object(focus_guard, "_user32", dpi_user32):
            self.assertFalse(focus_guard.composition_visible())

        # 3) Non-compact static OimeDirectUIWindow remaining unchanged >= 4s -> transitions to False
        sticky_user32 = _make_fake_enum_user32(
            [{"hwnd": 403, "visible": True, "class_name": "OimeDirectUIWindow", "rect": (0, 0, 232, 111)}]
        )
        now = [100.0]
        with (
            patch.object(focus_guard, "_user32", sticky_user32),
            patch.object(focus_guard.time, "monotonic", side_effect=lambda: now[0]),
        ):
            self.assertTrue(focus_guard.composition_visible())
            now[0] = 102.0
            self.assertTrue(focus_guard.composition_visible())
            now[0] = 104.2
            self.assertFalse(focus_guard.composition_visible())
        focus_guard.reset_self_input_state()


class Beta24ZeroFocusBackendAndAdapterTests(unittest.TestCase):
    def test_noactivate_window_scope_protects_top_and_render_children_and_restores_on_exception(self) -> None:
        backend = be.Win32BossBackend()
        ex_styles = {
            1001: 0x00040100,
            2001: 0x00000000,
            2002: 0x08000020,  # Already has WS_EX_NOACTIVATE; must not be stripped on exit!
        }
        set_calls: list[tuple[int, int, int]] = []

        def get_long(hwnd: int, idx: int) -> int:
            self.assertEqual(idx, -20)
            return ex_styles[int(hwnd)]

        def set_long(hwnd: int, idx: int, new_val: int) -> int:
            self.assertEqual(idx, -20)
            prev = ex_styles[int(hwnd)]
            ex_styles[int(hwnd)] = int(new_val)
            set_calls.append((int(hwnd), idx, int(new_val)))
            return prev

        fake_user32 = SimpleNamespace(
            IsWindow=lambda h: int(h) in ex_styles,
            GetWindowLongW=get_long,
            SetWindowLongW=set_long,
        )

        with (
            patch.object(be.os, "name", "nt"),
            patch.object(backend, "list_render_child_hwnds", return_value=[2001, 2002]),
        ):
            with self.assertRaisesRegex(RuntimeError, "synthetic_boom"):
                with backend.noactivate_window_scope(1001, user32=fake_user32):
                    # Inside scope: both 1001 and 2001 must carry WS_EX_NOACTIVATE
                    self.assertTrue(ex_styles[1001] & 0x08000000)
                    self.assertTrue(ex_styles[2001] & 0x08000000)
                    self.assertTrue(ex_styles[2002] & 0x08000000)
                    raise RuntimeError("synthetic_boom")

        # Restored cleanly in reverse order, leaving pre-existing 2002 untouched
        self.assertEqual(ex_styles[1001], 0x00040100)
        self.assertEqual(ex_styles[2001], 0x00000000)
        self.assertEqual(ex_styles[2002], 0x08000020)
        self.assertEqual(
            set_calls,
            [
                (1001, -20, 0x00040100 | 0x08000000),
                (2001, -20, 0x08000000),
                (2001, -20, 0x00000000),
                (1001, -20, 0x00040100),
            ],
        )

    def test_click_chat_point_direct_uses_sw_shownoactivate_when_background_iconic(self) -> None:
        backend = be.Win32BossBackend()
        user32 = Mock()
        user32.IsIconic.return_value = True
        user32.IsWindow.return_value = True
        user32.GetWindowLongW.return_value = 0x100
        user32.SetWindowLongW.return_value = 0x100
        elem = SimpleNamespace(CurrentControlType=be.CT_GROUP, CurrentIsOffscreen=False)

        with (
            patch.object(be.os, "name", "nt"),
            patch.object(backend, "_enable_dpi"),
            patch.object(be.ctypes, "WinDLL", return_value=user32, create=True),
            patch.object(focus_guard, "foreground_window", return_value=9999),
            patch.object(backend, "wake_window", side_effect=AssertionError("Must not wake_window to foreground")),
            patch.object(backend, "list_render_child_hwnds", return_value=[2002]),
            patch.object(backend, "click_render_point_for_element", return_value=True) as click_mock,
            patch.object(be.time, "sleep"),
        ):
            self.assertTrue(backend.click_chat_point_direct(1001, elem))

        user32.ShowWindow.assert_called_once_with(1001, 4)  # SW_SHOWNOACTIVATE = 4
        click_mock.assert_called_once_with(1001, elem, None, ignore_composition=True)

    def test_write_chat_editor_direct_prefers_legacy_set_value_then_value_pattern_under_noactivate(self) -> None:
        backend = be.Win32BossBackend()
        boss_hwnd = 1001
        render_hwnd = 2002
        keeper_fg_hwnd = 8888
        ex_styles = {boss_hwnd: 0x100, render_hwnd: 0x0}
        written_values: list[tuple[str, bool, bool]] = []

        user32 = Mock()
        user32.IsWindowEnabled.return_value = True
        user32.IsIconic.return_value = False
        user32.IsWindow.side_effect = lambda h: int(h) in ex_styles
        user32.GetForegroundWindow.return_value = keeper_fg_hwnd
        user32.GetAncestor.return_value = boss_hwnd
        user32.GetWindowLongW.side_effect = lambda h, _idx: ex_styles[int(h)]

        def set_long(h, _idx, val):
            prev = ex_styles[int(h)]
            ex_styles[int(h)] = int(val)
            return prev

        user32.SetWindowLongW.side_effect = set_long
        user32.PostMessageW = Mock(side_effect=AssertionError("UIA SetValue path must not PostMessageW"))

        def make_editor(support_legacy: bool):
            def get_pat(pid: int):
                if pid == be.PAT_LEGACY and support_legacy:
                    return SimpleNamespace(
                        SetValue=lambda val: written_values.append(
                            (val, bool(ex_styles[boss_hwnd] & 0x08000000), bool(ex_styles[render_hwnd] & 0x08000000))
                        )
                    )
                if pid == be.PAT_VALUE:
                    return SimpleNamespace(
                        CurrentIsReadOnly=False,
                        SetValue=lambda val: written_values.append(
                            (val, bool(ex_styles[boss_hwnd] & 0x08000000), bool(ex_styles[render_hwnd] & 0x08000000))
                        ),
                    )
                return None

            return SimpleNamespace(
                CurrentControlType=be.CT_GROUP,
                CurrentName="",
                CurrentClassName="chat-editor",
                CurrentIsOffscreen=False,
                CurrentBoundingRectangle=SimpleNamespace(left=800, top=1300, right=1400, bottom=1420),
                GetCurrentPattern=get_pat,
                SetFocus=Mock(side_effect=AssertionError("Must never call editor.SetFocus()")),
            )

        with (
            patch.object(be.os, "name", "nt"),
            patch.object(backend, "_enable_dpi"),
            patch.object(backend, "_get_uia", return_value=SimpleNamespace(RawViewWalker=None)),
            patch.object(be, "assert_safe_action_target"),
            patch.object(backend, "map_uia_point_to_physical_screen", return_value=(900, 1360)),
            patch.object(backend, "list_render_child_hwnds", return_value=[render_hwnd]),
            patch.object(backend, "_select_render_target_hwnd", return_value=render_hwnd),
            patch.object(be.ctypes, "WinDLL", return_value=user32, create=True),
            patch.object(be.time, "sleep"),
        ):
            # Case A: LegacyIAccessiblePattern.SetValue (10018)
            self.assertTrue(
                backend.write_chat_editor_direct(
                    boss_hwnd, make_editor(True), "您好，岗位在招\r\n方便发简历吗？", activate_window=False
                )
            )
            self.assertEqual(backend._last_chat_write_diag["route"], "uia_legacy_set_value_noactivate")
            self.assertTrue(backend._last_chat_write_diag["fg_preserved"])
            self.assertEqual(written_values[-1], ("您好，岗位在招\n方便发简历吗？", True, True))
            self.assertEqual((ex_styles[boss_hwnd], ex_styles[render_hwnd]), (0x100, 0x0))

            # Case B: Fallback to ValuePattern.SetValue (10002)
            self.assertTrue(
                backend.write_chat_editor_direct(
                    boss_hwnd, make_editor(False), "第二条测试\n第二行", activate_window=False
                )
            )
            self.assertEqual(backend._last_chat_write_diag["route"], "uia_value_set_value_noactivate")
            self.assertEqual(written_values[-1], ("第二条测试\n第二行", True, True))
            self.assertEqual((ex_styles[boss_hwnd], ex_styles[render_hwnd]), (0x100, 0x0))

    def test_send_segments_never_activates_window_in_background_or_during_ime_composition(self) -> None:
        for fg_hwnd, ime_vis, expect_activate_retry in (
            (9999, False, False),  # User is working in another app on primary screen -> NEVER steal focus!
            (1001, True, False),   # BOSS is foreground but user's IME candidate bar is open -> NEVER steal focus!
            (1001, False, True),   # BOSS itself is already foreground and no IME composition -> active repair allowed
        ):
            with self.subTest(fg_hwnd=fg_hwnd, ime_vis=ime_vis):
                t_now = [100.0]

                def sleep_fn(dt: float):
                    t_now[0] += float(dt)

                activate_flags: list[bool] = []
                state = {"draft": "", "sent": False}
                editor = SimpleNamespace(CurrentControlType=be.CT_GROUP, CurrentIsOffscreen=False)
                send_btn = SimpleNamespace(CurrentControlType=be.CT_BUTTON, CurrentName="发送", CurrentIsOffscreen=False)

                def write_direct(hwnd, el, text, *, activate_window=False, target_override=None):
                    activate_flags.append(bool(activate_window))
                    # Succeed on the final retry attempt so the loop completes cleanly
                    if len(activate_flags) >= 2:
                        state["draft"] = text
                        return True
                    return False

                backend = SimpleNamespace(
                    write_chat_editor_direct=write_direct,
                    noactivate_window_scope=lambda hwnd, **kw: be.contextlib.nullcontext(),
                )
                adapter = be.BossElectronAdapter(backend=backend, sleep_fn=sleep_fn, monotonic_fn=lambda: t_now[0])
                adapter.bound_window = SimpleNamespace(hwnd=1001)

                base_msgs = [{"id": "m1", "role": "candidate", "text": "您好"}]

                def read_dlg():
                    msgs = list(base_msgs)
                    if state["sent"]:
                        msgs.append({"id": "m2", "role": "recruiter", "text": "欢迎沟通"})
                    return {
                        "ok": True,
                        "closed": False,
                        "candidate_name": "测试候选人",
                        "job_title": "测试岗位",
                        "conversation_id": "conv-1",
                        "selected_row_id": "row-1",
                        "draft": state["draft"],
                        "messages": msgs,
                        "editor_element": editor,
                        "send_button": send_btn,
                        "chat_diagnostics": {
                            "header_name": "测试候选人",
                            "header_name_masked": "测试候选人",
                            "same_header_identity_count": 1,
                            "selected_row_count": 1,
                        },
                    }

                def do_submit(_btn):
                    state["draft"] = ""
                    state["sent"] = True
                    return {"ok": True, "pattern": "LegacyIAccessiblePattern"}

                with (
                    patch.object(adapter, "detect_state", return_value={"state": "workbench_ready", "active_module": "chat"}),
                    patch.object(adapter, "read_current_chat_dialog", side_effect=read_dlg),
                    patch.object(be, "_invoke_chat_submit", side_effect=do_submit),
                    patch.object(focus_guard, "foreground_window", return_value=fg_hwnd),
                    patch.object(focus_guard, "composition_visible", return_value=ime_vis),
                ):
                    res = adapter.send_chat_reply_segments(
                        ["欢迎沟通"],
                        expected_candidate_name="测试候选人",
                        expected_job_title="测试岗位",
                        expected_conversation_id="conv-1",
                        expected_selected_row_id="row-1",
                        expected_messages=be._chat_message_identity(read_dlg()),
                        ignore_foreground_guard=True,
                        poll_interval_s=0.2,
                    )

                self.assertTrue(res["ok"], res)
                self.assertEqual(activate_flags[0], False)
                self.assertEqual(activate_flags[-1], expect_activate_retry)

    def test_adjacent_chat_actions_prefer_legacy_pattern_inside_noactivate_scope(self) -> None:
        scope_depth = [0]
        events: list[tuple[str, int]] = []

        @be.contextlib.contextmanager
        def track_scope(hwnd: int, **kw):
            scope_depth[0] += 1
            try:
                yield
            finally:
                scope_depth[0] -= 1

        backend = SimpleNamespace(noactivate_window_scope=track_scope)
        adapter = be.BossElectronAdapter(backend=backend)
        adapter.bound_window = SimpleNamespace(hwnd=1001)

        def make_dual_pattern_node(tag: str, *, control_type: int = be.CT_BUTTON, name: str = ""):
            def get_pat(pid: int):
                if pid == be.PAT_LEGACY:
                    return SimpleNamespace(
                        CurrentDefaultAction="点击",
                        DoDefaultAction=lambda: events.append((f"{tag}:legacy", scope_depth[0])),
                    )
                if pid == be.PAT_INVOKE:
                    return SimpleNamespace(
                        Invoke=lambda: events.append((f"{tag}:invoke", scope_depth[0])),
                    )
                return None

            return SimpleNamespace(
                CurrentControlType=control_type,
                CurrentName=name,
                CurrentClassName="",
                CurrentAutomationId="",
                CurrentIsOffscreen=False,
                CurrentBoundingRectangle=SimpleNamespace(left=100, top=100, right=200, bottom=140),
                GetCurrentPattern=get_pat,
            )

        with patch.object(be, "assert_safe_action_target"):
            # 1) _click_uia_or_direct (used by contact exchange buttons, confirm modals, filter tabs)
            exch_btn = make_dual_pattern_node("exchange_btn", name="换微信")
            ok, route = adapter._click_uia_or_direct(exch_btn, walker=None, prefer_direct=False)
            self.assertTrue(ok)
            self.assertEqual(route, "uia_legacy_d0")
            self.assertEqual(events[-1], ("exchange_btn:legacy", 1))
            self.assertEqual(scope_depth[0], 0)

            # 2) _invoke_chat_submit (Send button) inside adapter._noactivate_scope()
            send_btn = make_dual_pattern_node("send_btn", name="发送")
            with adapter._noactivate_scope():
                sub_res = be._invoke_chat_submit(send_btn)
            self.assertEqual(sub_res["pattern"], "LegacyIAccessiblePattern")
            self.assertEqual(events[-1], ("send_btn:legacy", 1))
            self.assertEqual(scope_depth[0], 0)

            # 3) _click_chat_row unique candidate label node
            label_node = make_dual_pattern_node("row_label", control_type=be.CT_GROUP, name="候选人甲")
            row_node = make_dual_pattern_node("row_root", control_type=be.CT_LIST_ITEM)
            walker = _FakeWalker({id(row_node): [label_node]}, {id(label_node): row_node})
            adapter._resolve_walker = lambda *_: walker  # type: ignore[method-assign]
            row_target = {
                "candidate_name": "候选人甲",
                "job_title": "测试岗",
                "conversation_id": "conv-a",
                "is_selected": False,
                "element": row_node,
            }
            adapter.scan_chat_conversations = lambda **_: [row_target]  # type: ignore[method-assign]
            self.assertEqual(adapter._click_chat_row(row_target, ()), (True, None))
            self.assertEqual(events[-1], ("row_label:legacy", 1))
            self.assertEqual(scope_depth[0], 0)

    def test_multiline_contenteditable_composer_with_ct_custom_br_and_line_groups(self) -> None:
        line1 = SimpleNamespace(CurrentControlType=be.CT_TEXT, CurrentName="您好，岗位还在招的", CurrentIsOffscreen=False)
        br_node = SimpleNamespace(CurrentControlType=be.CT_CUSTOM, CurrentName="", CurrentIsOffscreen=False)
        line2 = SimpleNamespace(CurrentControlType=be.CT_TEXT, CurrentName="方便发份简历看下吗？", CurrentIsOffscreen=False)
        send_label = SimpleNamespace(CurrentControlType=be.CT_TEXT, CurrentName="发送", CurrentIsOffscreen=False)
        editor = SimpleNamespace(
            CurrentControlType=be.CT_GROUP,
            CurrentName="",
            CurrentClassName="boss-chat-editor-input",
            CurrentAutomationId="",
            CurrentIsOffscreen=False,
            CurrentBoundingRectangle=SimpleNamespace(left=760, top=1260, right=2200, bottom=1410),
        )
        send_btn = SimpleNamespace(
            CurrentControlType=be.CT_BUTTON,
            CurrentName="发送",
            CurrentClassName="btn-send",
            CurrentAutomationId="",
            CurrentIsOffscreen=False,
            CurrentBoundingRectangle=SimpleNamespace(left=2100, top=1420, right=2220, bottom=1468),
        )
        send_area = SimpleNamespace(
            CurrentControlType=be.CT_GROUP,
            CurrentName="",
            CurrentClassName="operate-send",
            CurrentAutomationId="",
            CurrentIsOffscreen=False,
            CurrentBoundingRectangle=SimpleNamespace(left=2080, top=1412, right=2230, bottom=1476),
        )
        composer_box = SimpleNamespace(
            CurrentControlType=be.CT_GROUP,
            CurrentName="",
            CurrentClassName="chat-conversation",
            CurrentAutomationId="",
            CurrentIsOffscreen=False,
            CurrentBoundingRectangle=SimpleNamespace(left=760, top=1260, right=2240, bottom=1480),
        )
        tree = {
            id(composer_box): [editor, send_area],
            id(editor): [line1, br_node, line2],
            id(send_area): [send_btn],
            id(send_btn): [send_label],
        }
        parents = {
            id(editor): composer_box,
            id(send_area): composer_box,
            id(line1): editor,
            id(br_node): editor,
            id(line2): editor,
            id(send_btn): send_area,
            id(send_label): send_btn,
        }
        walker = _FakeWalker(tree, parents)
        composer_bounds = {"x": 760, "y": 1260, "width": 1480, "height": 220}

        matched = be._match_group_chat_composer(composer_box, composer_bounds, walker=walker)
        self.assertEqual(matched, (editor, send_btn))
        raw_draft = be._read_chat_editor_raw(editor, walker=walker)
        self.assertEqual(raw_draft, "您好，岗位还在招的\n方便发份简历看下吗？")


class Beta24VersionAlignmentTests(unittest.TestCase):
    def test_beta24_full_repo_version_alignment(self) -> None:
        expected = "0.3.1-beta.25"
        expected_manifest = "0.3.1.25"

        self.assertEqual(updater_mod.APP_VERSION, expected)
        ver_json = json.loads((REPO_ROOT / "engine" / "version.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(ver_json["version"], expected)
        self.assertEqual(ver_json["channel"], "beta")
        self.assertEqual(ver_json["epoch"], 2)

        pkg = json.loads((REPO_ROOT / "apps" / "desktop" / "package.json").read_text(encoding="utf-8-sig"))
        pkg_lock = json.loads((REPO_ROOT / "apps" / "desktop" / "package-lock.json").read_text(encoding="utf-8-sig"))
        tauri_conf = json.loads(
            (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8-sig")
        )
        cargo_toml = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8-sig")
        cargo_lock = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.lock").read_text(encoding="utf-8-sig")
        app_manifest = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "app.manifest").read_text(encoding="utf-8-sig")

        self.assertEqual(pkg["version"], expected)
        self.assertEqual(pkg_lock["version"], expected)
        self.assertEqual(pkg_lock["packages"][""]["version"], expected)
        self.assertEqual(tauri_conf["version"], expected)
        self.assertIn(f'version = "{expected}"', cargo_toml)
        self.assertIn(f'name = "boss-hosting-desktop"\nversion = "{expected}"', cargo_lock)
        self.assertIn(f'version="{expected_manifest}"', app_manifest)

        for rel in (
            "apps/desktop/src/App.tsx",
            "apps/desktop/src/components/PlatformAuthGate.tsx",
            "apps/desktop/src/components/SettingsTab.tsx",
            "apps/desktop/src/lib/ipc.ts",
        ):
            src = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn(expected, src, f"{rel} missing {expected}")
            self.assertNotIn("0.3.1-beta.23", src, f"{rel} still contains stale 0.3.1-beta.23")


if __name__ == "__main__":
    unittest.main()
