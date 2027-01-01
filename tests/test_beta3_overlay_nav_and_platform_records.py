"""Regression tests for 0.3.1-beta.3: nested overlay close, canvas OCR, nav COM fallback, and platform-only records."""
from __future__ import annotations

import contextlib
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
for p in (str(ENGINE_DIR), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from adapters import boss_electron as be
from chat_archive import chat_archive_keys
import electron_greeting_loop as egl
from hosting_sidecar.protocol import ProtocolError
from hosting_sidecar.server import SidecarServer
import resume_acquisition as ra
from test_boss_electron_adapter import _FakeBackend, _MockRawViewWalker, _MockUiaNode


def _make_nested_canvas_dialog(
    *,
    dialog_aid: str = "boss-dynamic-dialog-1ka3sample",
    close_img_offscreen: bool = False,
    duplicate_close: bool = False,
    include_resume_doc: bool = True,
):
    """Build a RawView tree mirroring real BOSS Electron nested modal shells with empty ClassName."""
    close_group = _MockUiaNode(
        be.CT_GROUP,
        bounds={"x": 1857, "y": 67, "width": 46, "height": 46},
        legacy_action="点击",
        children=[
            _MockUiaNode(
                be.CT_IMAGE,
                bounds={"x": 1863, "y": 73, "width": 34, "height": 34},
                is_offscreen=close_img_offscreen,
            )
        ],
    )
    prev_group = _MockUiaNode(
        be.CT_GROUP,
        bounds={"x": 145, "y": 758, "width": 56, "height": 56},
        legacy_action="点击",
    )
    next_group = _MockUiaNode(
        be.CT_GROUP,
        bounds={"x": 1835, "y": 758, "width": 57, "height": 56},
        legacy_action="点击",
    )
    resume_img = _MockUiaNode(
        be.CT_IMAGE,
        automation_id="resume",
        bounds={"x": 123, "y": 56, "width": 1147, "height": 1124},
        legacy_action="点击",
    )
    resume_img.GetRuntimeId = lambda: (42, 72287776, 4, -18356)
    left_children = []
    if include_resume_doc:
        resume_doc = _MockUiaNode(
            be.CT_DOCUMENT,
            name="BOSS直聘",
            value="https://www.zhipin.com/web/frame/c-resume/?source=rec",
            bounds={"x": 123, "y": 56, "width": 1148, "height": 1124},
            children=[
                _MockUiaNode(
                    be.CT_GROUP,
                    automation_id="resume",
                    bounds={"x": 123, "y": 56, "width": 1148, "height": 1124},
                    children=[resume_img],
                )
            ],
        )
        left_children.append(_MockUiaNode(be.CT_PANE, children=[resume_doc]))
    greet_btn = _MockUiaNode(
        be.CT_BUTTON,
        name="打招呼",
        bounds={"x": 1326, "y": 236, "width": 525, "height": 75},
        legacy_action="按",
    )
    unsuitable = _MockUiaNode(
        be.CT_GROUP,
        bounds={"x": 1719, "y": 112, "width": 132, "height": 103},
        legacy_action="点击",
        children=[_MockUiaNode(be.CT_TEXT, name="不合适")],
    )
    content = _MockUiaNode(
        be.CT_GROUP,
        bounds={"x": 123, "y": 56, "width": 1791, "height": 1460},
        children=[
            _MockUiaNode(be.CT_GROUP, bounds={"x": 123, "y": 56, "width": 1147, "height": 1460}, children=left_children),
            _MockUiaNode(
                be.CT_GROUP,
                bounds={"x": 1269, "y": 56, "width": 645, "height": 1460},
                children=[unsuitable, greet_btn],
            ),
        ],
    )
    shell_children = [content, prev_group, next_group, close_group]
    if duplicate_close:
        shell_children.append(
            _MockUiaNode(
                be.CT_GROUP,
                bounds={"x": 1857, "y": 67, "width": 46, "height": 46},
                legacy_action="点击",
                children=[_MockUiaNode(be.CT_IMAGE, bounds={"x": 1863, "y": 73, "width": 34, "height": 34})],
            )
        )
    inner_shell = _MockUiaNode(
        be.CT_GROUP,
        bounds={"x": 123, "y": 56, "width": 1791, "height": 1460},
        children=shell_children,
    )
    outer_shell = _MockUiaNode(
        be.CT_GROUP,
        bounds={"x": 123, "y": 56, "width": 1791, "height": 1460},
        children=[inner_shell],
    )
    backdrop = _MockUiaNode(
        be.CT_GROUP,
        bounds={"x": 123, "y": 56, "width": 1791, "height": 1460},
        legacy_action="点击",
    )
    dialog = _MockUiaNode(
        be.CT_GROUP,
        automation_id=dialog_aid,
        bounds={"x": 123, "y": 56, "width": 1791, "height": 1460},
        children=[outer_shell, backdrop],
    )
    dialog.GetRuntimeId = lambda: (42, 72287776, 4, -9001)
    rec_doc = _MockUiaNode(be.CT_DOCUMENT, children=[_MockUiaNode(be.CT_GROUP, children=[dialog])])
    return rec_doc, dialog, close_group, resume_img


class Beta3OverlayCloseAndCanvasTests(unittest.TestCase):
    def test_extract_nested_shell_close_button_with_visible_image_and_canvas_readiness(self):
        walker = _MockRawViewWalker()
        rec_doc, _dialog, close_group, resume_img = _make_nested_canvas_dialog(close_img_offscreen=False)
        adapter = be.BossElectronAdapter(backend=_FakeBackend())
        overlay = adapter.extract_resume_overlay(rec_doc, walker=walker)
        self.assertIsNotNone(overlay)
        assert overlay is not None
        self.assertIs(overlay.close_button, close_group)
        self.assertIs(overlay.resume_canvas_element, resume_img)
        self.assertTrue(overlay.is_canvas_only())
        self.assertTrue(overlay.is_content_ready())

        # Ambiguity guard: two matching close controls still yield None
        dup_doc, _, _, _ = _make_nested_canvas_dialog(duplicate_close=True)
        dup_overlay = adapter.extract_resume_overlay(dup_doc, walker=walker)
        self.assertIsNotNone(dup_overlay)
        self.assertIsNone(dup_overlay.close_button)

        # Even if resume_doc is still mounting, close button is still found so stuck modal can close
        mounting_doc, _, mounting_close, _ = _make_nested_canvas_dialog(include_resume_doc=False)
        mounting_overlay = adapter.extract_resume_overlay(mounting_doc, walker=walker)
        self.assertIsNotNone(mounting_overlay)
        self.assertIs(mounting_overlay.close_button, mounting_close)

    def test_same_resume_dialog_for_close_tolerates_unmounting_runtime_id_failure(self):
        walker = _MockRawViewWalker()
        rec_doc, dialog1, _, _ = _make_nested_canvas_dialog()
        adapter = be.BossElectronAdapter(backend=_FakeBackend())
        ov1 = adapter.extract_resume_overlay(rec_doc, walker=walker)
        rec_doc2, dialog2, _, _ = _make_nested_canvas_dialog()
        dialog2.GetRuntimeId = Mock(side_effect=OSError("unmounting"))
        ov2 = adapter.extract_resume_overlay(rec_doc2, walker=walker)
        assert ov1 is not None and ov2 is not None
        self.assertTrue(be.same_resume_dialog_for_close(ov1, ov2))

        # Distinct dialog automation ID must still be rejected
        rec_doc3, _, _, _ = _make_nested_canvas_dialog(dialog_aid="boss-dynamic-dialog-different")
        ov3 = adapter.extract_resume_overlay(rec_doc3, walker=walker)
        assert ov3 is not None
        self.assertFalse(be.same_resume_dialog_for_close(ov1, ov3))

    def test_close_resume_overlay_waits_for_slow_teardown_and_fallback_uses_bg_escape(self):
        walker = _MockRawViewWalker()
        rec_doc, _, close_group, _ = _make_nested_canvas_dialog()
        adapter = be.BossElectronAdapter(backend=_FakeBackend())
        ov = adapter.extract_resume_overlay(rec_doc, walker=walker)
        assert ov is not None

        # 1) Teardown takes 1.1s after close_button click -> succeeds without failing at 0.5s
        tick = [0.0]

        def monotonic():
            return tick[0]

        def sleep(dt):
            tick[0] += dt

        def extract():
            return ov if tick[0] < 1.1 else None

        boss = SimpleNamespace(
            extract_resume_overlay=extract,
            dispatch_action_once=Mock(return_value={"ok": True}),
            dismiss_resume_overlay_fallback=Mock(return_value=False),
        )
        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.boss = boss
        loop.config = SimpleNamespace(close_overlay_timeout_s=4.0, poll_interval_s=0.2)
        loop._pre_action_gate = lambda: None
        loop._monotonic = monotonic
        loop._sleep = sleep
        self.assertTrue(loop._close_resume_overlay(ov))
        boss.dispatch_action_once.assert_called_once_with(close_group)
        boss.dismiss_resume_overlay_fallback.assert_not_called()

        # 2) dismiss_resume_overlay_fallback tries fresh UIA close -> render click -> bg escape
        backend = Mock()
        backend.noactivate_window_scope = None  # Exercise the guarded foreground fallback.
        backend.click_render_point_for_element.return_value = False
        backend.send_escape_key_message.return_value = False
        backend.send_escape_key_to_renderer.return_value = True
        fb_adapter = be.BossElectronAdapter(backend=backend)
        win = be.WindowInfo(hwnd=1234, pid=1, class_name="Chrome_WidgetWin_0", title="BOSS直聘",
                            is_visible=True, width=1900, height=1500, rect=(0, 0, 1900, 1500))
        fb_adapter.bound_window = win
        fb_adapter.detect_state = Mock(return_value={"state": "workbench_ready", "active_module": "recommend"})
        fb_adapter.extract_resume_overlay = Mock(return_value=ov)
        fb_adapter.detect_boss_app_error_window = Mock(return_value=None)
        fb_adapter.has_resume_rejection_prompt = Mock(return_value=False)
        fb_adapter.dispatch_action_once = Mock(side_effect=be.BossElectronError("uia3_action_dispatch_failed:-2147220992"))
        # An uncertain UIA dispatch must first be observed, never followed by blind input.
        self.assertFalse(fb_adapter.dismiss_resume_overlay_fallback(ov))
        fb_adapter.dispatch_action_once.assert_called_once_with(close_group)
        backend.click_render_point_for_element.assert_not_called()
        backend.send_escape_key_to_renderer.assert_not_called()
        # With no UIA action available, the verified renderer and Escape paths are safe.
        fb_adapter.dispatch_action_once.side_effect = be.BossElectronError("uia3_no_supported_action_pattern")
        self.assertTrue(fb_adapter.dismiss_resume_overlay_fallback(ov))
        backend.click_render_point_for_element.assert_called_once_with(1234, close_group)
        backend.send_escape_key_to_renderer.assert_called_once_with(1234)

    def test_canvas_only_ocr_verifies_card_identity_and_parses_spaced_cjk_footer(self):
        walker = _MockRawViewWalker()
        rec_doc, _, _, _ = _make_nested_canvas_dialog()
        adapter = be.BossElectronAdapter(backend=_FakeBackend())
        ov = adapter.extract_resume_overlay(rec_doc, walker=walker)
        assert ov is not None
        card = be.RecommendCard(
            0, 0, None, None, "", False, False, {}, ["样例甲", "32岁", "大专", "合成样本工厂"],
        )
        ocr_match = "\n".join([
            "样 例 甲 刚刚活跃",
            "32岁 | 大专 | 5年经验",
            "个人优势",
            "熟悉数控机床操作和日常质检。",
            "期望职位",
            "宁波 | 普工/操作工 | 6-8K",
            "工作经历",
            "合成样本工厂 2021.01-2024.06",
            "普工/操作工",
            "牛 人 分 析 器 牛人3小时前沟通过boss",
        ])
        lines, footer = ra.body_lines(ocr_match)
        self.assertTrue(footer)
        self.assertTrue(egl._ocr_matches_card(card, ocr_match))

        boss = Mock(spec=[
            "detect_state", "extract_resume_overlay", "capture_region_frame",
            "is_on_secondary_display", "read_resume_accessibility", "resume_scroll_pattern",
        ])
        boss.extract_resume_overlay.return_value = ov
        boss.capture_region_frame.return_value = {"ok": True, "bgra": b"x" * 16, "width": 2, "height": 2}
        boss.read_resume_accessibility.return_value = []
        boss.resume_scroll_pattern.return_value = None
        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.boss = boss
        loop.config = SimpleNamespace(poll_interval_s=0.01)
        loop._run_id = "canvas-ocr-test"
        loop._pre_action_gate = Mock()
        loop._interruptible_sleep = Mock()
        loop._ocr_fn = Mock(return_value=ocr_match)
        ev = loop._capture_and_ocr_resume(ov, expected_card=card)
        self.assertEqual(ev.status, "complete")

        # Mismatched candidate in OCR fails closed to unknown/identity
        loop._ocr_fn.return_value = ocr_match.replace("样 例 甲", "样 例 乙").replace("32岁", "45岁")
        mismatch = loop._capture_and_ocr_resume(ov, expected_card=card)
        self.assertEqual((mismatch.status, mismatch.stage, mismatch.reason),
                         ("unknown", "identity", "resume_ocr_card_mismatch"))


class Beta3NavComFallbackTests(unittest.TestCase):
    def test_left_nav_click_recovers_from_com_2147220992_via_live_relocate_and_coord_fallback(self):
        stale_nav = _MockUiaNode(be.CT_HYPERLINK, bounds={"x": 12, "y": 413, "width": 101, "height": 78})
        fresh_nav = _MockUiaNode(be.CT_HYPERLINK, bounds={"x": 12, "y": 413, "width": 101, "height": 78})
        backend = Mock()
        backend.click_element_point.side_effect = be.BossElectronError("foreground_input_deferred")
        backend.click_render_point_for_element.return_value = True

        adapter = be.BossElectronAdapter(backend=backend)
        adapter.bound_window = be.WindowInfo(
            hwnd=5555, pid=1, class_name="Chrome_WidgetWin_0", title="BOSS直聘",
            is_visible=True, width=1900, height=1500, rect=(0, 0, 1900, 1500),
        )
        adapter.bound_layers = be.DocumentLayers(client_host=be.DocumentInfo((1,), "https://www.zhipin.com/web/client/data-recruit", 5555, element=object()))
        adapter.detect_state = Mock(return_value={"state": "workbench_ready", "active_module": "data"})
        adapter.extract_left_nav = Mock(return_value={"nav_recommend": fresh_nav})

        # Case 1: stale fails with COM -2147220992, fresh live re-locate succeeds via UIA
        com_err = be.BossElectronError(
            "uia3_action_dispatch_failed:legacy=(-2147220992, None, (None, None, None, 0, None));"
            "invoke=(-2147220992, None, (None, None, None, 0, None))"
        )
        adapter.dispatch_action = Mock(side_effect=[com_err, {"ok": True, "pattern": "LegacyIAccessiblePattern"}])
        res = adapter._dispatch_left_nav_click("nav_recommend", initial_element=stale_nav)
        self.assertTrue(res["ok"])
        self.assertEqual(adapter.dispatch_action.call_count, 2)
        self.assertIs(adapter.dispatch_action.call_args_list[1].args[0], fresh_nav)
        backend.click_render_point_for_element.assert_not_called()

        # Case 2: both stale and fresh fail UIA COM -> falls back to verified render coordinate click
        adapter.dispatch_action = Mock(side_effect=[com_err, com_err])
        res2 = adapter._dispatch_left_nav_click("nav_recommend", initial_element=stale_nav)
        self.assertEqual(res2, {"ok": True, "pattern": "click_render_point_for_element"})
        backend.click_render_point_for_element.assert_called_once_with(5555, fresh_nav)


class Beta3HistoryAndPlatformRecordsTests(unittest.TestCase):
    def test_boss_history_saves_and_uploads_without_boss_account_id_or_label(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"BOSS_HOSTING_DESKTOP_STATE_DIR": tmp},
        ):
            server = SidecarServer.__new__(SidecarServer)
            server._boss_history_lock = threading.Lock()
            logs = []
            server.log = lambda level, source, msg: logs.append((level, source, msg))
            person = ("platform-user-1", 1)
            server.platform_client = Mock()
            server.platform_client.operation_person_stamp.return_value = person
            server.platform_client.ingest_boss_history.return_value = {"ok": True, "saved_count": 1}

            body = {
                "boss_account_label": "",
                "items": [{
                    "boss_job_title": "示例岗位",
                    "company_name": "示例公司",
                    "city": "宁波",
                    "salary": "6-8K",
                    "status": "open",
                    "viewed_me_count": 1,
                    "chatted_count": 2,
                    "interested_count": 0,
                }],
            }
            server._save_boss_history("open-jobs", body, person, "")
            self.assertFalse(any("boss_history_account_unverified" in m for _, _, m in logs))
            server.platform_client.ingest_boss_history.assert_called_once()
            sent_kind, sent_body = server.platform_client.ingest_boss_history.call_args.args[:2]
            self.assertEqual(sent_kind, "open-jobs")
            self.assertEqual(sent_body["boss_account_label"], "当前BOSS账号")

            # Monthly backfill also succeeds with empty BOSS account_id / label
            server.platform_client.ingest_boss_history.reset_mock()
            server.platform_client.boss_monthly_missing.return_value = [["2026-12-17"]]
            server.platform_client.ingest_boss_monthly_missing.return_value = {"ok": True, "saved_count":1, "existing_count":0}
            monthly = {
                "boss_account_label": "",
                "boss_account_id": None,
                "scopes": [{
                    "items": [{
                        "stat_date": "2026-12-17",
                        **dict.fromkeys(be.MONTHLY_METRIC_COLUMNS.values(), 1),
                    }],
                }],
            }
            with patch("platform_client._china_today_iso", return_value="2026-12-18"):
                server._save_monthly_backfill(monthly, person, "2026-12-18")
            self.assertFalse(any("boss_history_account_unverified" in m for _, _, m in logs))
            server.platform_client.ingest_boss_history.assert_not_called()
            server.platform_client.ingest_boss_monthly_missing.assert_called_once()
            m_body = server.platform_client.ingest_boss_monthly_missing.call_args.args[0]
            self.assertEqual(m_body["boss_account_label"], "当前BOSS账号")

    def test_greeting_and_reply_records_isolate_by_platform_account_and_ignore_boss_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server = SidecarServer(
                bearer_token="c" * 64,
                auto_start_monitor=False,
                db_path=root / "ledger.sqlite3",
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root / "reply-cfg",
            )
            # BOSS is completely unavailable / returns empty native account
            server.boss = SimpleNamespace(
                read_current_native_account_id=Mock(side_effect=AssertionError("must not probe BOSS")),
                read_bound_native_account_id=lambda: "",
            )
            server._records_today = lambda: "2026-12-18"
            owner_a = "platform:https://example.test:user:101"
            owner_b = "platform:https://example.test:user:202"
            key_a = chat_archive_keys(owner_a, "", "")[0]
            key_b = chat_archive_keys(owner_b, "", "")[0]

            with contextlib.closing(server._open_ledger()) as db:
                db.execute("""CREATE TABLE assessments(run_id, candidate_hash, candidate_name, updated_at,
                    electronic_score, overall_score, decision, pros, cons, electronic_evidence)""")
                db.executemany("INSERT INTO assessments VALUES (?, ?, ?, ?, 80, 80, 'sent', '', '', '')", [
                    ("run-a", "hash-a1", "样例甲", "2026-12-18T10:00:00+08:00"),
                    ("run-b", "hash-b1", "样例乙", "2026-12-18T10:05:00+08:00"),
                ])
                db.executemany("INSERT INTO greeting_record_owners VALUES (?, ?, ?)", [
                    ("run-a", "hash-a1", key_a),
                    ("run-b", "hash-b1", key_b),
                ])
                db.commit()

            prefs = server._open_reply_preferences()
            prefs.data["sent_replies"] = [
                {"id": "rep-a", "record_owner": key_a, "sent_at": "2026-12-18T10:00:00+08:00",
                 "candidate_name": "样例甲", "question_summary": "A问题", "reply_text": "A回复"},
                {"id": "rep-b", "record_owner": key_b, "sent_at": "2026-12-18T10:05:00+08:00",
                 "candidate_name": "样例乙", "question_summary": "B问题", "reply_text": "B回复"},
            ]
            prefs.flush()

            # Logged in as platform user A -> sees only A's greeting & reply records (without touching BOSS)
            server.platform_client.candidate_name_scope = lambda: owner_a
            g_a = server._rpc_run_greeting_records({"scope": "all"})
            r_a = server._rpc_reply_records_list({"scope": "all"})
            self.assertEqual([i["candidate_name"] for i in g_a["items"]], ["样例甲"])
            self.assertEqual([i["candidate_name"] for i in r_a["sent_records"]], ["样例甲"])

            # Logged in as platform user B -> sees only B's greeting & reply records
            server.platform_client.candidate_name_scope = lambda: owner_b
            g_b = server._rpc_run_greeting_records({"scope": "all"})
            r_b = server._rpc_reply_records_list({"scope": "all"})
            self.assertEqual([i["candidate_name"] for i in g_b["items"]], ["样例乙"])
            self.assertEqual([i["candidate_name"] for i in r_b["sent_records"]], ["样例乙"])

            # Logged out of platform -> still fails closed with records_platform_unavailable
            server.platform_client.candidate_name_scope = lambda: ""
            for fn in (server._rpc_run_greeting_records, server._rpc_reply_records_list):
                with self.assertRaisesRegex(ProtocolError, "records_platform_unavailable"):
                    fn({"scope": "all"})


if __name__ == "__main__":
    unittest.main()
