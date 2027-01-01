"""0.3.1-beta.18 targeted backend unit tests:
1. reply.conversation.detail full chronological merge/dedup across local messages,
   ChatArchive, sent_replies, auto_sent_ledger, handoffs, and cloud fallback/degradation;
   plus linked electronic resume lookup and empty records_account tolerance.
2. Composite-identity sent replies persist & return `conversation_id` so reply records
   never mislabel valid records as missing identity.
3. extract_recommend_job_dropdown_options skips heavy `recommend-list` (>900 nodes)
   and parses multi-type popover options / extra_roots portal containers.
4. select_recommend_job escalates from silent no-op UIA dispatch_action to safe
   bounds/render click fallback and recovers from `job_selector_dropdown_empty`.
5. virtual_display._session_lock is reentrant (RLock) and activate/release never
   self-deadlock when `is_virtual_device` queries `_managed_virtual_devices`.
6. move_window_to_monitor preserves maximized windows, verifies actual landing,
   and keeps a guarded fallback for virtual displays ignoring placement.
7. Manifest & version alignment (`0.3.1-beta.18` / `app.manifest` `0.3.1.18`).
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
for p in (str(ENGINE_DIR), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import chat_archive  # noqa: E402
import config_provider  # noqa: E402
import electron_auto_reply as ear  # noqa: E402
import secrets_dpapi  # noqa: E402
import virtual_display as vd  # noqa: E402
from adapters import boss_electron as be  # noqa: E402
from hosting_sidecar import protocol, server as sidecar_server  # noqa: E402


class _FakeElement:
    def __init__(
        self,
        *,
        control_type: int,
        name: str = "",
        automation_id: str = "",
        bounds: tuple[int, int, int, int] = (0, 0, 0, 0),
        default_action: str = "",
        children: list["_FakeElement"] | None = None,
        invokable: bool = False,
        offscreen: bool = False,
    ):
        self.CurrentControlType = control_type
        self.CurrentName = name
        self.CurrentAutomationId = automation_id
        self.CurrentIsOffscreen = offscreen
        x, y, w, h = bounds
        self.CurrentBoundingRectangle = SimpleNamespace(left=x, top=y, right=x + w, bottom=y + h)
        self._default_action = default_action
        self._children = list(children or [])
        self._invokable = invokable

    def GetCurrentPattern(self, pattern_id: int):
        if pattern_id == be.PAT_LEGACY and self._default_action:
            return SimpleNamespace(CurrentDefaultAction=self._default_action)
        if pattern_id == be.PAT_INVOKE and self._invokable:
            return SimpleNamespace(Invoke=lambda: None)
        raise RuntimeError("pattern_not_supported")


class _FakeWalker:
    def GetFirstChildElement(self, el):
        kids = getattr(el, "_children", None) or []
        return kids[0] if kids else None

    def GetNextSiblingElement(self, el):
        return getattr(el, "_next_sibling", None)

    def GetParentElement(self, el):
        return getattr(el, "_parent", None)


def _wire_tree(root: _FakeElement) -> _FakeElement:
    for idx, child in enumerate(root._children):
        child._parent = root
        child._next_sibling = root._children[idx + 1] if idx + 1 < len(root._children) else None
        _wire_tree(child)
    return root


class _DummyCipher:
    def protect(self, data: bytes) -> bytes:
        return b"ENC:" + data

    def unprotect(self, data: bytes) -> bytes:
        assert data.startswith(b"ENC:")
        return data[4:]


class _DummyBossForRecords:
    def __init__(self, native_account: str = "acct-synth-01"):
        self._native_account = native_account

    def detect_state(self, ax_timeout_s: float = 0.2):
        return {
            "state": "workbench_ready",
            "active_module": "chat",
            "native_account_id": self._native_account,
            "window": {"hwnd": 1001},
        }

    def read_native_account_id(self, **_kwargs):
        return self._native_account

    def read_bound_native_account_id(self):
        return self._native_account

    def list_display_monitors(self):
        return [{"index": 0, "is_primary": True, "device": r"\\.\DISPLAY1", "rect": [0, 0, 2560, 1600], "work_rect": [0, 0, 2560, 1516]}]


class _DummyPlatform:
    def __init__(self, archive_path: Path, cloud_history=None):
        self.base_url = "https://example.invalid/platform"
        self.is_authenticated = True
        self.offline_mode = False
        self.is_guest = False
        self.user = {"id": 99, "username": "hr_tester"}
        self._chat_archive = chat_archive.ChatArchive(archive_path, _DummyCipher())
        self._cloud_history = cloud_history
        self.cloud_fetch_calls = 0

    def candidate_name_scope(self) -> str:
        return "platform:https://example.invalid/platform:user:99"

    def chat_archive_scope(self) -> str:
        return self.candidate_name_scope()

    def fetch_candidate_chat_history(self, **kwargs):
        self.cloud_fetch_calls += 1
        if callable(self._cloud_history):
            return self._cloud_history(**kwargs)
        return {"ok": False, "degraded": True, "messages": [], "reason": "cloud_http_404"}


def _make_b18_server(root: Path, *, boss: Any, cloud_history=None) -> sidecar_server.SidecarServer:
    provider = config_provider.LocalDesktopConfigProvider(
        configs_root=root / "configs",
        settings_file=root / "settings.json",
        secrets_store=secrets_dpapi.SecretsStore(root / "secrets.dpapi", in_memory=True),
    )
    srv = sidecar_server.SidecarServer(
        bearer_token="b" * 64,
        provider=provider,
        boss_adapter=boss,
        db_path=root / "ledger.sqlite3",
        reply_db_path=root / "reply.sqlite3",
        reply_prefs_root=root / "prefs",
        auto_start_monitor=False,
    )
    srv.platform_client._base_url = "https://platform.example.invalid/platform"
    srv.platform_client._access_token = "tok_synthetic_b18"
    srv.platform_client._offline_mode = False
    srv.platform_client._user = {"id": 99, "username": "hr_beta18", "role": "recruiter"}
    srv.platform_client._chat_archive = chat_archive.ChatArchive(root / "chat_archive.sqlite3", _DummyCipher())
    srv._cloud_fetch_calls = 0

    def _wrapped_cloud(**kwargs):
        srv._cloud_fetch_calls += 1
        if callable(cloud_history):
            return cloud_history(**kwargs)
        return {"ok": False, "degraded": True, "messages": [], "reason": "cloud_http_404"}

    srv.platform_client.fetch_candidate_chat_history = _wrapped_cloud
    return srv


class Beta18ChatJobSwitchDisplayTests(unittest.TestCase):
    def test_reply_conversation_detail_merges_local_archive_and_cloud_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            boss = _DummyBossForRecords("acct-synth-01")
            srv = _make_b18_server(
                root,
                boss=boss,
                cloud_history=lambda **_kw: {
                    "ok": True,
                    "degraded": False,
                    "messages": [
                        {
                            "client_message_id": "cloud-m1",
                            "direction": "candidate",
                            "kind": "text",
                            "reply_source": "candidate",
                            "content": "请问你们包吃住吗？",
                            "sent_at": "2026-12-20T00:50:00+08:00",
                        },
                        {
                            "client_message_id": "cloud-m2",
                            "direction": "recruiter",
                            "kind": "text",
                            "reply_source": "manual",
                            "content": "您好，这边宿舍和餐补都有安排。",
                            "sent_at": "2026-12-20T00:51:00+08:00",
                        },
                    ],
                    "resume_image_url": "https://example.invalid/resumes/cand-a.webp",
                },
            )
            _, owner, account_key = srv._business_record_access(strict=True, require_native=True)

            # Persist a composite-identity sent reply (NO native conversation_key!)
            dialog = {
                "ok": True,
                "candidate_name": "候选人甲",
                "source_candidate_name": "候选人甲",
                "job_title": "合成普工岗位A",
                "conversation_id": "composite:cand-a:job-a",
                "selected_row_id": "composite:cand-a:job-a",
                "native_account_id": "acct-synth-01",
                "native_conversation_id": "",
            }
            srv.auto_reply_controller._persist_sent_reply(
                candidate_alias="候选人甲",
                candidate_name="候选人甲",
                source_name_masked=False,
                account_key=account_key,
                conversation_key=None,
                conversation_id="composite:cand-a:job-a",
                candidate_uid=None,
                job_title="合成普工岗位A",
                question_summary="请问白夜班怎么倒？",
                reply_text="您好，两班倒半个月一倒班，详情可以加微发您。",
                needs_verification=False,
                turn_fingerprint="fp-1",
                run_id="run-1",
                name_source=dialog,
                name_owner=owner,
                exchange_flags={"wechat_exchanged": True, "exchanged_wechat": None},
                reply_source="auto_rag",
            )

            # 1) reply.records.list must return conversation_id even when native conversation_key is None
            listed = srv._rpc_reply_records_list({"scope": "all", "records_account": ""})
            self.assertTrue(listed["ok"])
            self.assertEqual(len(listed["sent_records"]), 1)
            rec = listed["sent_records"][0]
            self.assertEqual(rec["candidate_name"], "候选人甲")
            self.assertEqual(rec["conversation_id"], "composite:cand-a:job-a")
            self.assertTrue(rec["wechat_exchanged"])

            # 2) reply.conversation.detail merges local turns + cloud history chronologically & returns resume
            detail = srv._rpc_reply_conversation_detail(
                {
                    "conversation_id": "composite:cand-a:job-a",
                    "candidate_name": "候选人甲",
                    "job_title": "合成普工岗位A",
                    "record_id": rec["id"],
                    "records_account": "",
                }
            )
            self.assertTrue(detail["ok"])
            self.assertTrue(detail["cloud_synced"])
            self.assertEqual(srv._cloud_fetch_calls, 1)
            self.assertEqual(detail["candidate_name"], "候选人甲")
            self.assertEqual(detail["job_title"], "合成普工岗位A")
            self.assertTrue(detail["wechat_exchanged"])
            self.assertTrue(detail["has_resume_image"])
            self.assertIsNotNone(detail["resume_record"])
            self.assertEqual(detail["resume_record"]["resume_image_url"], "https://example.invalid/resumes/cand-a.webp")
            contents = [m["content"] for m in detail["messages"]]
            self.assertIn("请问你们包吃住吗？", contents)
            self.assertIn("您好，这边宿舍和餐补都有安排。", contents)
            self.assertIn("请问白夜班怎么倒？", contents)
            self.assertIn("您好，两班倒半个月一倒班，详情可以加微发您。", contents)
            self.assertEqual(detail["total_messages"], len(detail["messages"]))
            # Verify chronological ordering (00:50 before 00:51)
            self.assertLess(contents.index("请问你们包吃住吗？"), contents.index("您好，这边宿舍和餐补都有安排。"))

            # 3) Mismatched non-empty records_account is still strictly rejected
            with self.assertRaises(protocol.ProtocolError) as ctx:
                srv._rpc_reply_conversation_detail({"records_account": "wrong-account"})
            self.assertEqual(ctx.exception.message, "records_identity_changed")

    def test_dashboard_chat_never_joins_same_name_and_job(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = _make_b18_server(Path(td), boss=_DummyBossForRecords("acct-synth-02"))
            self.addCleanup(srv.shutdown)
            _, _, owner = srv._business_record_access(strict=True, require_native=True)
            for suffix in ("a", "b"):
                srv.auto_reply_controller.record_conversation_messages(
                    messages=[{"client_message_id": "id-" + suffix, "direction": "candidate",
                               "content": "模拟内容-" + suffix, "sent_at": "2026-12-20T01:00:00+08:00"}],
                    conv_id="composite:" + suffix, candidate_name="样例同名", job_title="样例岗位",
                    record_owner=owner)
            params = {"candidate_name": "样例同名", "job_title": "样例岗位", "record_id": "record-a",
                      "records_account": owner, "conversation_id": "composite:a"}
            detail = srv._rpc_reply_conversation_detail(params)
            self.assertEqual([row["content"] for row in detail["messages"]], ["模拟内容-a"])
            params.pop("conversation_id")
            self.assertFalse(srv._rpc_reply_conversation_detail(params)["messages"])
            self.assertEqual(srv._cloud_fetch_calls, 0)

    def test_reply_conversation_detail_degrades_gracefully_when_cloud_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            def _boom(**_kw):
                raise TimeoutError("cloud_timeout")

            boss = _DummyBossForRecords("acct-synth-02")
            srv = _make_b18_server(root, boss=boss, cloud_history=_boom)
            _, owner, account_key = srv._business_record_access(strict=True, require_native=True)

            # Record full dialog locally via record_conversation_messages (offline/composite safe)
            srv.auto_reply_controller.record_conversation_messages(
                messages=[
                    {"client_message_id": "m1", "direction": "candidate", "content": "岗位还在招吗", "sent_at": "2026-12-20T01:00:00+08:00"},
                    {"client_message_id": "m2", "direction": "recruiter", "reply_source": "auto_rag", "content": "还在招的，方便发份简历吗", "sent_at": "2026-12-20T01:00:30+08:00"},
                    {"client_message_id": "m2", "direction": "recruiter", "reply_source": "auto_rag", "content": "还在招的，方便发份简历吗", "sent_at": "2026-12-20T01:00:30+08:00"},
                ],
                conv_id="composite:cand-b",
                candidate_name="候选人乙",
                job_title="合成质检岗位B",
                record_owner=account_key,
            )
            detail = srv._rpc_reply_conversation_detail(
                {"conversation_id": "composite:cand-b", "candidate_name": "候选人乙", "job_title": "合成质检岗位B"}
            )
            self.assertTrue(detail["ok"])
            self.assertFalse(detail["cloud_synced"])
            # Rich local transcript skips unnecessary cloud call & deduplicates m2
            self.assertEqual(srv._cloud_fetch_calls, 0)
            self.assertEqual(detail["total_messages"], 2)
            self.assertEqual(detail["messages"][0]["direction"], "candidate")
            self.assertEqual(detail["messages"][1]["reply_source_label"], "托管回复")

    def test_extract_dropdown_skips_heavy_recommend_list_and_supports_popover_types(self) -> None:
        walker = _FakeWalker()
        selector = _FakeElement(
            control_type=be.CT_GROUP,
            bounds=(120, 60, 380, 36),
            default_action="点击",
            children=[_FakeElement(control_type=be.CT_TEXT, name="岗位甲 _ 合成企业 _ 宁波 7000-8000元/月", bounds=(130, 66, 320, 24))],
        )
        header = _FakeElement(control_type=be.CT_GROUP, automation_id="headerWrap", bounds=(100, 50, 1200, 50), children=[selector])

        # Build a heavy recommend-list with 15 candidate cards * 70 descendants = 1050 nodes (> old 800 limit!)
        heavy_cards = []
        for idx in range(15):
            card_kids = [_FakeElement(control_type=be.CT_TEXT, name=f"属性{idx}-{j}", bounds=(120, 180 + idx * 90, 200, 20)) for j in range(68)]
            card_kids.append(_FakeElement(control_type=be.CT_BUTTON, name="打招呼", bounds=(800, 180 + idx * 90, 90, 30)))
            heavy_cards.append(
                _FakeElement(control_type=be.CT_LIST_ITEM, bounds=(110, 170 + idx * 90, 900, 80), children=card_kids)
            )
        rec_list = _FakeElement(control_type=be.CT_GROUP, automation_id="recommend-list", bounds=(100, 160, 1000, 1500), children=heavy_cards)

        # Dropdown popover mounted AFTER recommend-list at bottom of document using CT_MENU_ITEM / CT_GROUP
        opt1 = _FakeElement(
            control_type=be.CT_MENU_ITEM,
            bounds=(120, 102, 360, 34),
            default_action="点击",
            children=[_FakeElement(control_type=be.CT_TEXT, name="岗位甲 _ 合成企业 _ 宁波 7000-8000元/月", bounds=(130, 108, 320, 22))],
        )
        opt2 = _FakeElement(
            control_type=be.CT_MENU_ITEM,
            bounds=(120, 140, 360, 34),
            default_action="点击",
            children=[_FakeElement(control_type=be.CT_TEXT, name="岗位乙 _ 合成企业 _ 宁波 8000-9000元/月", bounds=(130, 146, 320, 22))],
        )
        popover = _FakeElement(control_type=be.CT_MENU, bounds=(120, 100, 360, 90), children=[opt1, opt2])

        doc = _wire_tree(_FakeElement(control_type=be.CT_DOCUMENT, children=[header, rec_list, popover]))
        opts = be.extract_recommend_job_dropdown_options(doc, job_selector=selector, walker=walker)
        labels = [o["label"] for o in opts]
        self.assertEqual(len(opts), 2)
        self.assertIn("岗位甲 _ 合成企业 _ 宁波 7000-8000元/月", labels)
        self.assertIn("岗位乙 _ 合成企业 _ 宁波 8000-9000元/月", labels)

        # Also verify extra_roots portal popover fallback when dropdown mounts on sibling document
        doc_no_popover = _wire_tree(_FakeElement(control_type=be.CT_DOCUMENT, children=[header, rec_list]))
        host_portal = _wire_tree(_FakeElement(control_type=be.CT_DOCUMENT, children=[popover]))
        opts_portal = be.extract_recommend_job_dropdown_options(
            doc_no_popover, job_selector=selector, walker=walker, extra_roots=[host_portal]
        )
        self.assertEqual(len(opts_portal), 2)
        self.assertEqual(opts_portal[0]["source"], "extra_root_0")

    def test_select_recommend_job_escalates_to_bounds_click_when_uia_invoke_is_silent_noop(self) -> None:
        walker = _FakeWalker()
        state = {"dropdown_open": False, "current_title": "岗位甲 _ 合成企业 _ 宁波 7000-8000元/月"}

        def _make_doc():
            selector = _FakeElement(
                control_type=be.CT_GROUP,
                bounds=(120, 60, 380, 36),
                default_action="点击",
                children=[_FakeElement(control_type=be.CT_TEXT, name=state["current_title"], bounds=(130, 66, 320, 24))],
            )
            header = _FakeElement(control_type=be.CT_GROUP, automation_id="headerWrap", bounds=(100, 50, 1200, 50), children=[selector])
            children = [header]
            if state["dropdown_open"]:
                opt1 = _FakeElement(control_type=be.CT_LIST_ITEM, bounds=(120, 102, 360, 34), name="岗位甲 _ 合成企业 _ 宁波 7000-8000元/月", default_action="点击")
                opt2 = _FakeElement(control_type=be.CT_LIST_ITEM, bounds=(120, 140, 360, 34), name="岗位乙 _ 合成企业 _ 宁波 8000-9000元/月", default_action="点击")
                children.append(_FakeElement(control_type=be.CT_LIST, bounds=(120, 100, 360, 80), children=[opt1, opt2]))
            return _wire_tree(_FakeElement(control_type=be.CT_DOCUMENT, children=children))

        adapter = be.BossElectronAdapter(backend=SimpleNamespace())
        adapter._sleep = lambda _s: None
        adapter._resolve_walker = lambda _w=None: walker
        adapter.bound_window = SimpleNamespace(hwnd=1001, bounds={"x": 0, "y": 0, "width": 1600, "height": 1000})

        def _refresh_layers():
            doc = be.DocumentInfo(
                runtime_id=(1, 2, 3),
                url="https://www.zhipin.com/web/frame/recommend/",
                source_hwnd=1001,
                name="推荐牛人",
                element=_make_doc(),
            )
            adapter.bound_layers = SimpleNamespace(recommend_frame=doc, client_host=None, resume_frame=None)
            adapter.bound_documents = [doc]
            return {"state": "workbench_ready"}

        _refresh_layers()
        adapter.detect_state = lambda **_kw: _refresh_layers()
        adapter.extract_recommend_cards = lambda *_a, **_kw: [SimpleNamespace(texts=["候选人X", "新岗"])]

        # UIA dispatch_action on CT_GROUP selector returns silently WITHOUT opening dropdown!
        def _fake_dispatch(el):
            if el.CurrentControlType == be.CT_LIST_ITEM and "岗位乙" in el.CurrentName:
                state["current_title"] = el.CurrentName
                state["dropdown_open"] = False
                _refresh_layers()
            return {"ok": True}

        def _fake_bounds_click(el, **_kw):
            state["dropdown_open"] = True
            _refresh_layers()
            return True, "click_render_point_for_element"

        adapter.dispatch_action = _fake_dispatch
        adapter._click_element_bounds_safe = _fake_bounds_click

        res = adapter.select_recommend_job("岗位乙", wait_cards_timeout_s=1.0, poll_interval_s=0.05, max_attempts=1)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["switched"])
        self.assertEqual(res["cards_count"], 1)
        self.assertIn("bounds_after_empty", res["open_route"])
        self.assertEqual(res["options_count"], 2)

    def test_virtual_display_session_lock_reentrant_no_deadlock(self) -> None:
        # Prove _session_lock is reentrant and calling _managed_virtual_devices / classify_display_device
        # while holding _session_lock returns immediately without deadlocking.
        self.assertIsInstance(vd._session_lock, type(threading.RLock()))
        done = threading.Event()
        err: list[BaseException] = []

        def _worker():
            try:
                with vd._session_lock:
                    managed = vd._managed_virtual_devices()
                    cls = vd.classify_display_device(r"\\.\DISPLAY99", metadata={}, managed_devices=managed, is_primary=False)
                    self.assertFalse(cls["is_virtual"])
                    done.set()
            except BaseException as exc:
                err.append(exc)
                done.set()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        self.assertTrue(done.wait(timeout=2.0), "Deadlock detected acquiring _session_lock reentrantly!")
        self.assertEqual(err, [])

    def test_maximized_switch_keeps_native_state_and_verifies_landing(self) -> None:
        calls = []
        win = dict(zoomed=True, device="primary", pid=17, visible=True, iconic=False,
                   placement=True, allow_maximize=True, restore_polls=0, readable=True,
                   rect=[0, 0, 2560, 1516], style=0, wrong_device=False)
        monitors = [
            dict(device="primary", is_primary=True, work_rect=[0, 0, 2560, 1516]),
            dict(device="virtual", is_primary=False, work_rect=[2560, 0, 3840, 720]),
        ]
        api = mock.Mock()
        api.IsWindowEnabled.return_value = True
        api.IsWindow.return_value = True
        api.IsHungAppWindow.return_value = False
        api.IsWindowVisible.side_effect = lambda _: win["visible"]
        api.IsIconic.side_effect = lambda _: win["iconic"]
        api.GetAncestor.return_value = 12345

        def owner(_, ptr):
            ptr._obj.value = win["pid"]
            return 1

        def window_class(_, buffer, size):
            buffer.value = "Chrome_WidgetWin_0"
            return len(buffer.value)

        def zoomed(_):
            if win["restore_polls"]:
                win["restore_polls"] -= 1
                return True
            return win["zoomed"]

        def show(_, cmd):
            self.assertTrue(win["style"] & 0x8000000)
            calls.append(("show", cmd))
            if cmd == be.SW_RESTORE:
                win.update(zoomed=False, restore_polls=1)
            elif cmd == 3 and win["allow_maximize"]:
                win.update(zoomed=True)
            return True

        def set_rect(x, y, right, bottom):
            device = "primary" if x < 2560 else "virtual"
            win.update(rect=[x, y, right, bottom], device="other" if win["wrong_device"] else device)

        def place(_, ptr):
            self.assertTrue(win["style"] & 0x8000000)
            wp = ptr._obj
            calls.append(("place", wp.showCmd))
            if win["placement"]:
                rect = wp.rcNormalPosition
                set_rect(rect.left, rect.top, rect.right, rect.bottom)
            return True  # API success alone is insufficient proof of a move.

        def position(_, after, x, y, width, height, flags):
            self.assertTrue(flags & 0x10)
            self.assertTrue(win["style"] & 0x8000000)
            calls.append(("position", win["zoomed"]))
            if not win["zoomed"]:
                self.assertFalse(win["restore_polls"])
                set_rect(x, y, x + width, y + height)
            return True

        def get_rect(_, ptr):
            rect = ptr._obj
            rect.left, rect.top, rect.right, rect.bottom = win["rect"]
            return True

        def monitor(_, ptr):
            ptr._obj.dwFlags = be.MONITORINFOF_PRIMARY if win["device"] == "primary" else 0
            ptr._obj.szDevice = win["device"]
            return win["readable"]

        api.GetWindowThreadProcessId.side_effect = owner
        api.GetClassNameW.side_effect = window_class
        api.GetWindowLongW.side_effect = lambda *_: win["style"]
        api.SetWindowLongW.side_effect = lambda _, key, style: win.update(style=style)
        api.IsZoomed.side_effect = zoomed
        api.ShowWindow.side_effect = show
        api.SetWindowPlacement.side_effect = place
        api.SetWindowPos.side_effect = position
        api.GetWindowRect.side_effect = get_rect
        api.MonitorFromWindow.return_value = 1
        api.GetMonitorInfoW.side_effect = monitor
        backend = be.Win32BossBackend()
        backend._enable_dpi = lambda: None
        backend._query_image = lambda *_: be.BOSS_MAIN_EXE
        backend.list_render_child_hwnds = lambda _: []
        backend.list_display_monitors = lambda: monitors
        backend.sync_chromium_window_frame = mock.Mock(return_value={"ok": True})
        with mock.patch.object(be.os, "name", "nt"), \
                mock.patch.object(be.ctypes, "WinDLL", return_value=api), \
                mock.patch.object(be.time, "sleep"), \
                mock.patch.object(vd, "is_virtual_device", return_value=True) as is_virtual, \
                mock.patch("focus_guard.restore_foreground", return_value=True) as foreground:
            for target in [monitors[1], monitors[0], monitors[1]]:
                calls.clear()
                result = backend.move_window_to_monitor(12345, target)
                self.assertTrue(result["ok"], result)
                self.assertTrue(result["is_zoomed"])
                self.assertEqual(result["device"], target["device"])
                self.assertEqual(calls, [("place", 3)])
                self.assertEqual(win["style"], 0)
            self.assertEqual(backend.sync_chromium_window_frame.call_count, 3)
            foreground.assert_not_called()

            calls.clear()
            recalled = backend.recall_window_to_primary(12345)
            self.assertTrue(recalled["ok"] and recalled["moved_to_primary"])
            self.assertEqual(calls, [("place", 3)])
            foreground.assert_called_once()
            foreground.reset_mock()

            # A VDD may ignore maximized placement and the maximized SetWindowPos.
            # Preserve the previous guarded restore, wait, move, maximize fallback.
            calls.clear()
            win.update(placement=False)
            result = backend.move_window_to_monitor(12345, monitors[1])
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["move_route"], "restore_fallback")
            self.assertEqual(calls, [("place", 3), ("position", True), ("show", be.SW_RESTORE),
                                     ("position", False), ("show", 3)])
            self.assertEqual(win["style"], 0)

            win.update(allow_maximize=False)
            result = backend.recall_window_to_primary(12345)
            self.assertFalse(result["ok"])
            self.assertFalse(result["moved_to_primary"])
            self.assertFalse(result["is_zoomed"])

            # Wrong secondary device or missing native readback cannot be treated as success.
            win.update(allow_maximize=True, zoomed=True, placement=True, wrong_device=True)
            self.assertFalse(backend.move_window_to_monitor(12345, monitors[1])["ok"])
            win.update(wrong_device=False, readable=False)
            self.assertFalse(backend.move_window_to_monitor(12345, monitors[1])["ok"])

            is_virtual.return_value = False
            calls.clear()
            self.assertFalse(backend.move_window_to_monitor(12345, monitors[1])["ok"])
            self.assertNotIn(("show", be.SW_RESTORE), calls)

            calls.clear()
            for visible, iconic in [(False, False), (True, True)]:
                win.update(visible=visible, iconic=iconic)
                self.assertFalse(backend.move_window_to_monitor(12345, monitors[1])["ok"])
            self.assertFalse(calls)
            foreground.assert_not_called()

    def test_beta_version_alignment(self) -> None:
        expected = "1.6.133"
        expected_manifest = "1.6.133.0"
        pkg = json.loads((REPO_ROOT / "apps/desktop/package.json").read_text(encoding="utf-8"))
        tauri_conf = json.loads((REPO_ROOT / "apps/desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
        eng_ver = json.loads((REPO_ROOT / "engine/version.json").read_text(encoding="utf-8"))
        cargo_toml = (REPO_ROOT / "apps/desktop/src-tauri/Cargo.toml").read_text(encoding="utf-8")
        app_manifest = (REPO_ROOT / "apps/desktop/src-tauri/app.manifest").read_text(encoding="utf-8")
        self.assertEqual(pkg["version"], expected)
        self.assertEqual(tauri_conf["version"], expected)
        self.assertEqual(eng_ver["version"], expected)
        self.assertIn(f'version = "{expected}"', cargo_toml)
        self.assertIn(f'version="{expected_manifest}"', app_manifest)


if __name__ == "__main__":
    unittest.main()
