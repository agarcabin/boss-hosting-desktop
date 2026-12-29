"""Comprehensive offline regression test suite for 0.0.1-beta.6:
Covers all 15 source-level defects confirmed by Codex review & Antigravity verification (3 P0 + 11 P1 + 1 P2):

- P0-1: Wrong-conversation send guard (`open_chat_conversation` timeout never returns old dialog; strict
        pre-open/pre-write/pre-submit `candidate_name + conversation_id + job_title` identity check).
- P0-2: Per-run cancellation token (`threading.Event`) prevents post-stop send & old thread resurrection;
        combined mode propagates greeting loop stop/pause signal into interleaved auto-reply.
- P0-3: Multi-segment reply send checks `detect_state()` / `safety_check_fn` / `cancel_check_fn` before write,
        before submit, and during receipt polling — mid-flight CAPTCHA halts subsequent segments immediately.
- P1-4: Chinese/OCR datetime preserves space after `日` (`2025年08月15日 05:20` & tight `日05:20`), scrubs
        unparseable date-prefixed spans to manual review (never degrading to today `HH:MM`), and resolves
        yearless `02-29` in non-leap years to the latest valid past leap year (`2024-02-29`).
- P1-5: 175% primary vs 100% secondary DPI crop resolves exact hardware/monitor DPI (`168 / 96 = 1.75`)
        without blind `1.25..2.5` enumeration, rejecting ambiguous/out-of-bounds crops to manual review.
- P1-6: ResumeOverlay identity signature fuses profile facts & body anchors (avoiding same-surname collision)
        while filtering volatile tags & detecting async DOM appends on the same candidate.
- P1-7: Unified BOSS UI ownership (greeting loop stops standalone reply even when `auto_reply_enabled=False`
        and blocks concurrent `reply.start`/`reply.resume`); interleaved return resets `_recommend_job_synced`
        and breaks out of stale `unseen` UIA cards immediately.
- P1-8: `force_start_from_current_resume` verifies/auto-aligns BOSS Recommend active job against cloud mapping
        (blocking unmapped mismatches) and restores list cursor by exact primary name/fingerprint without
        marking unprocessed intermediate candidates as `seen`.
- P1-9: Removes fake timeout send confirmation (`send_receipt_unconfirmed` locks turn & avoids blind resend);
        remembers opened unread threads whose cloud reply failed transiently so follow-up is not lost.
- P1-10: Separates KB generation from cloud `chats/ingest(sent)` & `unanswered-questions` side effects:
         preview and failed/unconfirmed sends perform zero cloud writes.
- P1-11: Automatic polling (`allow_active_fallback=False`) routes missing/unmapped job titles to manual
         handoff; `cloud.py` resolves `(company_id, job_id)` as an atomic pair without cross-mapping splicing.
- P1-12: Force-start runs read-only anomaly & job prechecks BEFORE stopping any existing paused run, and
         emits matched `cleared_code` + `cleared_codes`.
- P1-13: Offline retry queue (`chat_ingest` / `unanswered_question`) encrypts payloads at rest via DPAPI.
- P1-14: `prepare_exit_cleanup` refuses to close Parsec VDD unless BOSS return to primary is confirmed.
- P2-15: Multi-record coworker evaluation always selects the latest timestamp regardless of list order and
         aligns 168-hour threshold vs calendar-day display copy.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Any
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_ROOT = REPO_ROOT / "engine"
REPLY_SCRIPTS = ENGINE_ROOT / "combined_reply" / "backend" / "scripts"
for _p in (str(ENGINE_ROOT), str(REPO_ROOT), str(REPLY_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters import boss_electron as be  # noqa: E402
import anomaly_monitor as am  # noqa: E402
import cloud as cloud_mod  # noqa: E402
import config_provider as cfg_mod  # noqa: E402
import coworker_progress  # noqa: E402
import electron_auto_reply as ear  # noqa: E402
import electron_greeting_loop as egl  # noqa: E402
from hosting_sidecar import protocol  # noqa: E402
from hosting_sidecar import server as sidecar_server  # noqa: E402
import ledger  # noqa: E402
import platform_client as pc  # noqa: E402
import secrets_dpapi  # noqa: E402


def _make_provider(tmp_path: Path) -> cfg_mod.LocalDesktopConfigProvider:
    return cfg_mod.LocalDesktopConfigProvider(
        configs_root=tmp_path,
        settings_file=tmp_path / "settings.json",
        secrets_store=secrets_dpapi.SecretsStore(path=tmp_path / "secrets.dpapi", in_memory=True),
    )


def _write_job_md(dir_path: Path, title: str = "装配检验员", keyword: str = "装配") -> Path:
    comp_dir = dir_path / "示例智造企业"
    comp_dir.mkdir(parents=True, exist_ok=True)
    md = comp_dir / f"{title}.md"
    md.write_text(
        "\n".join(
            [
                f"# {title}",
                "## 一、列表卡片",
                "### 1. 初筛词库",
                "### 2. 否决词库",
                "## 二、电子简历",
                "### 1. 初筛词库",
                f"- A1：{keyword}",
                f"- B1：{keyword}",
                "### 2. 减分词库",
                "### 3. 误判复诊",
                "关",
                "## 三、其他配置",
                "- 单简历查看时间（为期望平均值）：0.05 秒",
                "- 查看十人后休息：0.05 秒",
                "- 同事几天以上可打招呼（填 0 为不判断同事）：7 天",
                "- 三句招呼（关闭为单句）：关",
                "- AI优缺点判断：关",
                "- 减分至合格线后AI整体复盘：关",
                "- 过及格线就进行AI整体复盘：关",
                "- 偏好地点筛选：关",
                "- 求职意愿筛选：关",
                "- 无牛人分析器处理：符合",
                "- 沟通Boss门槛：50%",
                "- 沟通Boss未知处理：符合",
            ]
        ),
        encoding="utf-8",
    )
    return md


def _make_nonflat_bgra(w: int = 32, h: int = 32) -> bytes:
    buf = bytearray()
    for y in range(h):
        for x in range(w):
            buf.extend([(x * 17 + 23) % 256, (y * 29 + 11) % 256, ((x + y) * 13) % 256, 255])
    return bytes(buf)


class _MockUiaNode:
    def __init__(
        self,
        control_type: int,
        *,
        name: str = "",
        automation_id: str = "",
        class_name: str = "",
        value: str = "",
        bounds: dict[str, int] | None = None,
        is_offscreen: bool = False,
        legacy_action: str = "",
        runtime_id: tuple[int, ...] | None = None,
        children: list["_MockUiaNode"] | None = None,
        on_invoke=None,
        on_set_value=None,
    ) -> None:
        self.CurrentControlType = control_type
        self.CurrentName = name
        self.CurrentAutomationId = automation_id
        self.CurrentClassName = class_name
        self._value = value
        self._bounds = bounds or {"x": 0, "y": 0, "width": 0, "height": 0}
        self.CurrentIsOffscreen = is_offscreen
        self._legacy_action = legacy_action
        self._runtime_id = runtime_id
        self._children = list(children or [])
        self._on_invoke = on_invoke
        self._on_set_value = on_set_value

    def GetRuntimeId(self):
        return self._runtime_id

    @property
    def CurrentBoundingRectangle(self):
        b = self._bounds
        return type(
            "Rect",
            (),
            {"left": b["x"], "top": b["y"], "right": b["x"] + b["width"], "bottom": b["y"] + b["height"]},
        )()

    def GetCurrentPattern(self, pattern_id: int):
        node = self
        if pattern_id == 10002:
            class _ValPat:
                @property
                def CurrentValue(self):
                    return node._value

                def SetValue(self, val: str):
                    node._value = str(val)
                    if node._on_set_value is not None:
                        node._on_set_value(str(val))

            return _ValPat()
        if pattern_id == 10000 and self._on_invoke is not None:
            return type("Inv", (), {"Invoke": staticmethod(self._on_invoke)})()
        if pattern_id == 10018 and (self._legacy_action or self._value or self._on_invoke):
            return type(
                "Leg",
                (),
                {
                    "CurrentDefaultAction": self._legacy_action or "点击",
                    "CurrentValue": self._value,
                    "DoDefaultAction": staticmethod(self._on_invoke or (lambda: None)),
                    "SetValue": lambda val: setattr(node, "_value", str(val)),
                },
            )()
        return None


class _MockWalker:
    def GetFirstChildElement(self, elem):
        kids = getattr(elem, "_children", [])
        return kids[0] if kids else None

    def GetNextSiblingElement(self, elem):
        return getattr(elem, "_next", None)

    def link(self, root: _MockUiaNode) -> _MockUiaNode:
        for i, child in enumerate(root._children):
            child._next = root._children[i + 1] if i + 1 < len(root._children) else None
            self.link(child)
        return root


class _FakePlatform:
    def __init__(self, *, has_answer: bool = True, segments: list[str] | None = None) -> None:
        self.is_authenticated = True
        self.offline_mode = False
        self.is_guest = False
        self.user = {"username": "demo_recruiter", "role": "recruiter"}
        self.base_url = "http://127.0.0.1:18999/platform"
        self.access_token = ""
        self.has_answer = has_answer
        self.segments = list(segments or ["您好，岗位包吃包住。", "每天八小时常白班。", "月休四天。"])
        self.kb_queries: list[dict[str, Any]] = []
        self.unanswered_reports: list[dict[str, Any]] = []
        self.chat_ingests: list[dict[str, Any]] = []
        self.fail_kb_once = False
        self.kb_block_event: threading.Event | None = None
        self.kb_entered_event: threading.Event | None = None
        self.active_mapping: dict[str, Any] = {
            "company_id": 10,
            "company_name": "示例制造企业A",
            "job_id": 223,
            "job_title": "装配检验员",
            "boss_published_title": "装配检验员",
            "reply_enabled": True,
        }
        self._daily_mappings: list[dict[str, Any]] = [dict(self.active_mapping)]
        self.active_wordbook = None
        self.wordbook_md_by_job: dict[int, Path] = {}

    def can_use_cloud_rag(self) -> bool:
        return True

    def can_use_cloud_ai(self) -> bool:
        return True

    def daily_mappings_list(self) -> list[dict[str, Any]]:
        return [dict(m) for m in self._daily_mappings]

    def fetch_effective_wordbook_markdown(self, *, job_id: int, wordbook_id=None, ensure_hr_format: bool = True):
        md_path = self.wordbook_md_by_job[int(job_id)]
        matched = next((m for m in self._daily_mappings if int(m["job_id"]) == int(job_id)), self.active_mapping)
        return {
            "job_id": int(job_id),
            "wordbook_id": wordbook_id or (1000 + int(job_id)),
            "title": f"{matched['job_title']}词库",
            "job_title": matched["job_title"],
            "company_name": matched.get("company_name", "示例制造企业A"),
            "source": "team_published",
            "published_version": 1,
            "display_label": f"{matched['job_title']} v1",
            "cache_path": str(md_path),
            "markdown": md_path.read_text(encoding="utf-8"),
        }

    def query_knowledge(self, question: str, **kwargs) -> dict[str, Any]:
        if self.kb_entered_event is not None:
            self.kb_entered_event.set()
        if self.kb_block_event is not None:
            self.kb_block_event.wait(timeout=3.0)
        if self.fail_kb_once:
            self.fail_kb_once = False
            raise RuntimeError("transient_kb_timeout")
        rec = dict(kwargs)
        rec["question"] = question
        self.kb_queries.append(rec)
        if self.has_answer:
            return {
                "ok": True,
                "has_answer": True,
                "replies": list(self.segments),
                "reply": " ".join(self.segments),
                "needs_verification": False,
                "sources": [{"track": "job_core", "visibility": "external", "title": "岗位待遇"}],
            }
        return {
            "ok": True,
            "has_answer": False,
            "reply": "",
            "needs_verification": True,
            "sources": [],
        }

    def report_unanswered_question(self, question: str, **kwargs) -> dict[str, Any]:
        rec = dict(kwargs)
        rec["question"] = question
        self.unanswered_reports.append(rec)
        return {"ok": True}

    def ingest_chat(self, candidate_name: str, messages: list[dict[str, Any]], **kwargs) -> dict[str, Any]:
        rec = dict(kwargs)
        rec["candidate_name"] = candidate_name
        rec["messages"] = messages
        self.chat_ingests.append(rec)
        return {"ok": True}

    def submit_error_report(self, _payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "id": 1}

    @property
    def pending_queue_size(self) -> int:
        return 0


def _build_live_chat_adapter(
    *,
    active_candidate: str = "刘先生",
    active_job: str = "装配检验员",
    initial_question: str = "请问包吃住吗？",
    append_bubble_on_send: bool = True,
    clear_draft_on_send: bool = True,
    on_editor_write=None,
    on_after_first_send=None,
):
    walker = _MockWalker()
    state: dict[str, Any] = {
        "candidate": active_candidate,
        "job": active_job,
        "security_hits": [],
        "boss_state": "workbench_ready",
        "submit_clicks": 0,
    }
    name_node = _MockUiaNode(be.CT_TEXT, name=active_candidate, bounds={"x": 510, "y": 78, "width": 90, "height": 28})
    job_node = _MockUiaNode(
        be.CT_TEXT,
        name=f"沟通职位：{active_job}" if active_job else "",
        bounds={"x": 620, "y": 80, "width": 200, "height": 24},
    )
    msg_list = _MockUiaNode(
        be.CT_LIST,
        class_name="chat-message-list",
        bounds={"x": 490, "y": 130, "width": 680, "height": 520},
        children=[
            _MockUiaNode(be.CT_TEXT, name=initial_question, bounds={"x": 520, "y": 260, "width": 220, "height": 34}),
        ],
    )

    def _handle_set_val(val: str):
        if on_editor_write is not None:
            on_editor_write(val, state, name_node, job_node)

    editor_node = _MockUiaNode(
        be.CT_EDIT,
        class_name="boss-chat-editor-input",
        value="",
        bounds={"x": 500, "y": 680, "width": 620, "height": 90},
        on_set_value=_handle_set_val,
    )

    def _on_submit():
        state["submit_clicks"] += 1
        txt = editor_node._value
        if clear_draft_on_send:
            editor_node._value = ""
        if txt and append_bubble_on_send:
            msg_list._children.append(
                _MockUiaNode(be.CT_TEXT, name=txt, bounds={"x": 960, "y": 320 + state["submit_clicks"] * 30, "width": 240, "height": 30})
            )
            walker.link(doc)
        if state["submit_clicks"] == 1 and on_after_first_send is not None:
            on_after_first_send(state, name_node, job_node)

    send_btn = _MockUiaNode(
        be.CT_BUTTON,
        name="发送",
        bounds={"x": 1040, "y": 780, "width": 76, "height": 32},
        on_invoke=_on_submit,
    )
    row_a = _MockUiaNode(
        be.CT_LIST_ITEM,
        class_name="geek-item selected",
        bounds={"x": 90, "y": 160, "width": 280, "height": 74},
        on_invoke=lambda: None,
        children=[
            _MockUiaNode(be.CT_TEXT, name=active_candidate, bounds={"x": 150, "y": 168, "width": 90, "height": 24}),
            _MockUiaNode(be.CT_TEXT, name="21:06", bounds={"x": 310, "y": 168, "width": 46, "height": 20}),
            _MockUiaNode(be.CT_TEXT, name=active_job, bounds={"x": 150, "y": 194, "width": 120, "height": 20}),
            _MockUiaNode(be.CT_TEXT, name=initial_question, bounds={"x": 150, "y": 214, "width": 180, "height": 20}),
        ],
    )
    doc = walker.link(
        _MockUiaNode(
            be.CT_DOCUMENT,
            value="https://www.zhipin.com/web/client/index",
            bounds={"x": 0, "y": 0, "width": 1280, "height": 860},
            children=[
                _MockUiaNode(be.CT_LIST, bounds={"x": 80, "y": 120, "width": 320, "height": 700}, children=[row_a]),
                _MockUiaNode(
                    be.CT_GROUP,
                    bounds={"x": 480, "y": 60, "width": 700, "height": 780},
                    children=[name_node, job_node, msg_list, editor_node, send_btn],
                ),
            ],
        )
    )

    class _Backend:
        def get_raw_view_walker(self):
            return walker

        def element_from_hwnd(self, _hwnd: int):
            return doc

    clock = [100.0]

    def _fake_sleep(sec: float):
        clock[0] += max(0.01, float(sec))

    adapter = be.BossElectronAdapter(backend=_Backend(), sleep_fn=_fake_sleep, monotonic_fn=lambda: clock[0])
    adapter.bound_window = be.WindowInfo(
        hwnd=0x5100, pid=1, title="BOSS直聘", class_name="Chrome_WidgetWin_1", width=1280, height=860, rect=(0, 0, 1280, 860), is_visible=True, is_iconic=False
    )
    doc_info = be.DocumentInfo(element=doc, runtime_id=(1, 1), url="https://www.zhipin.com/web/client/index", source_hwnd=0x5100)
    adapter.bound_documents = [doc_info]
    adapter.bound_layers = be.DocumentLayers(client_host=doc_info, active_module="chat")
    adapter.detect_state = lambda ax_timeout_s=0.3: {  # type: ignore[assignment]
        "state": state["boss_state"],
        "active_module": "chat",
        "window": {"hwnd": 0x5100, "is_visible": True, "is_iconic": False},
        "documents": [{"url": "https://www.zhipin.com/web/client/index"}],
        "security_hits": list(state["security_hits"]),
    }
    return adapter, state, name_node, job_node, row_a


class TestBeta6Codex15Findings(unittest.TestCase):
    def test_failed_uia_chat_dispatch_has_one_guarded_coordinate_attempt(self):
        for mode in (
            "stuck", "fallback_opens", "slow_fallback", "delayed", "selected", "guarded",
            "challenge", "challenge_during_fallback_read", "wrong_native_candidate", "stopped",
        ):
            with self.subTest(mode=mode):
                adapter, state, _, _, _ = _build_live_chat_adapter(
                    active_candidate="候选人甲", active_job="示例职位",
                )
                actions = []

                def invoke(*_args):
                    actions.append("uia")
                    if mode == "challenge":
                        state["security_hits"] = ["安全验证"]

                row = _MockUiaNode(
                    be.CT_LIST_ITEM, bounds={"x": 90, "y": 240, "width": 280, "height": 74},
                    on_invoke=invoke,
                )
                target = {
                    "candidate_name": "候选人乙", "job_title": "示例职位",
                    "conversation_id": "sample-dialog", "native_candidate_id": "sample-candidate",
                    "is_selected": False, "element": row,
                }
                reads_after_action = 0

                def read(**_kwargs):
                    nonlocal reads_after_action
                    if mode == "slow_fallback":
                        adapter._sleep(0.8)
                    reads_after_action += bool(actions)
                    if mode == "challenge_during_fallback_read" and reads_after_action == 3:
                        state["security_hits"] = ["安全验证"]
                    if mode == "wrong_native_candidate" and actions:
                        return {
                            "ok": True, "candidate_name": target["candidate_name"],
                            "job_title": target["job_title"], "conversation_id": "sample-dialog",
                            "selected_row_id": "sample-dialog", "native_candidate_id": "different-candidate",
                        }
                    if ((mode == "delayed" and reads_after_action >= 2)
                            or (mode in ("fallback_opens", "slow_fallback") and "coordinate" in actions)):
                        return {"ok": True, **{key: target[key] for key in (
                            "candidate_name", "job_title", "conversation_id",
                        )}, "selected_row_id": "sample-dialog"}
                    return {"ok": False, "reason": "no_open_chat_dialog",
                            "chat_diagnostics": {"selected_row_count": 0}}

                def scan(**_kwargs):
                    return [dict(target, is_selected=bool(actions) and mode == "selected")]

                def click(*_args):
                    actions.append("coordinate")
                    if mode == "guarded":
                        raise be.BossElectronError("foreground_input_deferred")
                    return True

                adapter.scan_chat_conversations = scan
                adapter.read_current_chat_dialog = read
                adapter.backend.click_screen_point = click
                result = adapter.open_chat_conversation(
                    target, timeout_s=0.6, poll_interval_s=0.15,
                    cancel_check_fn=lambda: "manual_stop" if actions and mode == "stopped" else None,
                )
                expected = ["uia", "coordinate"] if mode in ("stuck", "fallback_opens", "slow_fallback", "guarded") else ["uia"]
                self.assertEqual(actions, expected)
                self.assertEqual(result["ok"], mode in ("delayed", "fallback_opens", "slow_fallback"), result)
                if mode == "guarded":
                    self.assertEqual(result["reason"], "foreground_input_deferred")
                if mode == "stopped":
                    self.assertEqual(result["reason"], "cancelled:manual_stop")
                if mode in ("challenge", "challenge_during_fallback_read"):
                    self.assertEqual(result["reason"], "anomaly:human_verification_required")
                if mode == "wrong_native_candidate":
                    self.assertEqual(result["detail_reason"], "conversation_id_mismatch")

    def test_chat_row_uses_unique_candidate_label_invoke(self):
        adapter, _, _, _, _ = _build_live_chat_adapter(
            active_candidate="候选人甲", active_job="示例职位",
        )
        actions = []
        label = _MockUiaNode(be.CT_GROUP, name="候选人乙", on_invoke=lambda: actions.append("label"))
        row = _MockUiaNode(be.CT_LIST_ITEM, children=[label], on_invoke=lambda *_: actions.append("row"))
        target = {
            "candidate_name": "候选人乙", "job_title": "示例职位",
            "conversation_id": "sample-dialog", "is_selected": False, "element": row,
        }
        adapter.scan_chat_conversations = lambda **_: [target]
        self.assertEqual(adapter._click_chat_row(target, ()), (True, None))
        self.assertEqual(actions, ["label"])

        actions.clear()
        row._children.append(_MockUiaNode(be.CT_GROUP, name="候选人乙"))
        _MockWalker().link(row)
        self.assertEqual(adapter._click_chat_row(target, ()), (True, None))
        self.assertEqual(actions, ["row"])

    # ==========================================================================
    # P0-1: Wrong-conversation send guard
    # ==========================================================================
    def test_p0_1_wrong_conversation_blocked_on_switch_timeout_and_pre_submit_identity_mismatch(self):
        # 1) Clicking Conversation B when right pane remains stuck on Conversation A MUST return ok=False!
        adapter, state, _name_node, _job_node, _row_a = _build_live_chat_adapter(
            active_candidate="候选人甲",
            active_job="装配检验员",
        )
        dead_click_row_b = _MockUiaNode(
            be.CT_LIST_ITEM,
            bounds={"x": 90, "y": 240, "width": 280, "height": 74},
            on_invoke=lambda: None,  # Click fails to switch right pane away from 候选人甲!
        )
        item_b = {
            "candidate_name": "候选人乙",
            "job_title": "装配检验员",
            "conversation_id": be._make_chat_conversation_id("候选人乙", "装配检验员"),
            "is_selected": False,
            "element": dead_click_row_b,
        }
        adapter.scan_chat_conversations = lambda **_kw: [item_b]
        adapter.backend.click_screen_point = lambda _hwnd, _x, _y: True
        open_res = adapter.open_chat_conversation(item_b, timeout_s=0.6, poll_interval_s=0.2)
        self.assertFalse(open_res["ok"], f"Stuck switch to B must NEVER return A with ok=True: {open_res}")
        self.assertEqual(open_res["reason"], "conversation_switch_timeout")

        # 2) Missing job_title identity in dialog must abort immediately before any send
        adapter_no_job, st_no_job, _, _, _ = _build_live_chat_adapter(
            active_candidate="候选人甲",
            active_job="",
        )
        # Remove selected row job fallback too
        dlg_missing = adapter_no_job.read_current_chat_dialog()
        self.assertEqual(dlg_missing["job_title"], "")
        send_missing = adapter_no_job.send_chat_reply_segments(
            ["您好"],
            expected_candidate_name="候选人甲",
            expected_job_title="装配检验员",
            expected_conversation_id="conv-123",
        )
        self.assertFalse(send_missing["ok"])
        self.assertEqual(send_missing["reason"], "missing_job_identity")
        self.assertEqual(st_no_job["submit_clicks"], 0)

        # 3) Conversation switches AFTER writing editor text and right BEFORE submit click -> MUST abort click!
        def _hijack_conversation_during_write(_val, _st, nm_node, _jb_node):
            nm_node.CurrentName = "突然插队候选人丙"

        adapter_hijack, st_hijack, _, _, _ = _build_live_chat_adapter(
            active_candidate="候选人甲",
            active_job="装配检验员",
            on_editor_write=_hijack_conversation_during_write,
        )
        hijack_res = adapter_hijack.send_chat_reply_segments(
            ["这句绝对不能发给丙"],
            expected_candidate_name="候选人甲",
            expected_job_title="装配检验员",
            expected_conversation_id=be._make_chat_conversation_id("候选人甲", "装配检验员"),
        )
        self.assertFalse(hijack_res["ok"])
        self.assertEqual(hijack_res["reason"], "conversation_changed_before_submit")
        self.assertEqual(st_hijack["submit_clicks"], 0, "Submit button must NEVER be clicked after identity shift!")

    # ==========================================================================
    # P0-2: Per-run cancel token & no old thread resurrection + combined cancel
    # ==========================================================================
    def test_p0_2_per_run_cancel_token_blocks_post_stop_send_and_prevents_old_thread_resurrection(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            adapter, state, _, _, row_a = _build_live_chat_adapter(
                active_candidate="王先生",
                active_job="装配检验员",
            )
            # Mark row_a unread for standalone polling
            conv_id = adapter.scan_chat_conversations()[0]["conversation_id"]
            adapter.ensure_chat_page = lambda **_kw: {"ok": True, "navigated": False, "previous_module": "chat", "active_module": "chat"}  # type: ignore[assignment]
            adapter.read_unread_chat_badge = lambda **_kw: 1  # type: ignore[assignment]
            adapter.scan_chat_conversations = lambda **_kw: [  # type: ignore[assignment]
                {
                    "conversation_id": conv_id,
                    "candidate_name": "王先生",
                    "job_title": "装配检验员",
                    "is_unread": True,
                    "is_selected": True,
                    "unread_count": 1,
                    "element": row_a,
                }
            ]

            kb_entered = threading.Event()
            kb_release = threading.Event()
            platform = _FakePlatform(has_answer=True, segments=["您好，包吃住。"])
            platform.kb_entered_event = kb_entered
            platform.kb_block_event = kb_release
            monitor = am.AnomalyMonitor(boss_adapter=adapter, db_path=tmp_path / "ledger.sqlite3")

            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=adapter,
                anomaly_monitor=monitor,
                platform_client=platform,
                config_provider=_make_provider(tmp_path),
                reply_db_path=tmp_path / "reply.sqlite3",
                reply_prefs_root=tmp_path,
                poll_interval_s=0.2,
                sleep_fn=lambda _s: None,
            )

            ctrl.start_standalone()
            self.assertTrue(kb_entered.wait(timeout=2.0), "Worker 1 should enter cloud KB query")

            # Stop with tiny join timeout while Worker 1 is still blocked inside query_knowledge
            ctrl.stop_standalone(join_timeout=0.05)

            # Immediately calling start_standalone() while Worker 1 is still unwinding MUST refuse a 2nd thread
            # and MUST NOT clear Worker 1's cancellation token!
            restart_while_stopping = ctrl.start_standalone()
            self.assertFalse(restart_while_stopping["ok"])
            self.assertEqual(restart_while_stopping["reason"], "previous_worker_still_stopping")

            # Now release Worker 1's KB query -> Worker 1 MUST observe its per-run cancel token and NOT send!
            kb_release.set()
            deadline = time.time() + 2.0
            while ctrl.is_standalone_active_or_stopping() and time.time() < deadline:
                time.sleep(0.02)

            self.assertFalse(ctrl.is_standalone_active_or_stopping())
            self.assertEqual(state["submit_clicks"], 0, "Terminated worker must send ZERO messages after KB unblocks!")
            sent_recruiter_msgs = [
                m
                for rec in platform.chat_ingests
                for m in (rec.get("messages") or [])
                if m.get("direction") == "recruiter" and m.get("sent_status") == "sent"
            ]
            self.assertEqual(len(sent_recruiter_msgs), 0)

            # Once Worker 1 has fully exited, a fresh start_standalone() succeeds with a brand-new token
            platform.kb_block_event = None
            platform.kb_entered_event = None
            adapter.scan_chat_conversations = lambda **_kw: []  # type: ignore[assignment]
            fresh_start = ctrl.start_standalone()
            self.assertTrue(fresh_start["ok"])
            self.assertEqual(fresh_start["state"], "running")
            ctrl.stop_standalone(join_timeout=1.0)

    # ==========================================================================
    # P0-3: Per-segment CAPTCHA halt during multi-segment reply send
    # ==========================================================================
    def test_p0_3_multi_segment_send_aborts_immediately_on_mid_flight_captcha(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            def _trigger_captcha_after_seg1(st, _nm, _jb):
                st["security_hits"] = ["请完成安全验证"]

            adapter, state, _, _, _ = _build_live_chat_adapter(
                active_candidate="赵先生",
                active_job="装配检验员",
                on_after_first_send=_trigger_captcha_after_seg1,
            )
            monitor = am.AnomalyMonitor(boss_adapter=adapter, db_path=tmp_path / "ledger.sqlite3")
            platform = _FakePlatform(
                has_answer=True,
                segments=["您好，这边包吃包住。", "每天八小时常白班。", "月休四天，五险一金齐全。"],
            )
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=adapter,
                anomaly_monitor=monitor,
                platform_client=platform,
                config_provider=_make_provider(tmp_path),
                reply_db_path=tmp_path / "reply.sqlite3",
                reply_prefs_root=tmp_path,
                sleep_fn=lambda _s: None,
            )
            dlg = adapter.read_current_chat_dialog()
            mapping = ctrl._resolve_job_mapping("装配检验员", allow_active_fallback=False)
            res = ctrl._execute_dialog_reply(dlg, mapping, force=False, preview_only=False)

            self.assertFalse(res["ok"])
            self.assertEqual(res["action"], "frozen")
            self.assertIn("human_verification_required", res["reason"])
            self.assertEqual(state["submit_clicks"], 1, "Must halt immediately before segment 2 & 3 submit!")
            self.assertEqual(len(res["sent_texts"]), 1)
            self.assertIn("包吃包住", res["sent_texts"][0])

    # ==========================================================================
    # P1-4: Chinese/OCR datetime space, invalid date review, & 02-29 leap year
    # ==========================================================================
    def test_p1_4_chinese_ocr_datetime_space_preserved_invalid_date_reviews_and_02_29_leap_year(self):
        now_utc = datetime(2026, 12, 11, 13, 5, 0, tzinfo=timezone.utc)  # 2026-12-11 21:05 CST (non-leap year)

        # 1) Chinese date + space + HH:MM (and OCR spaced + fullwidth + tight 日05:20)
        for sample in (
            "2025年08月15日 05:20",
            "2 0 2 5 年 0 8 月 1 5 日 0 5 : 2 0",
            "２０２５年０８月１５日 ０５：２０",
            "2025年08月15日05:20",
        ):
            stamps, bad = coworker_progress.extract_greeting_timestamps_with_status(sample, reference_time=now_utc)
            self.assertFalse(bad, f"Valid Chinese datetime flagged bad: {sample!r}")
            self.assertEqual(len(stamps), 1, f"Expected 1 stamp for {sample!r}, got {stamps}")
            self.assertTrue(
                coworker_progress.format_cn_timestamp(stamps[0]).startswith("2025-08-15 05:20"),
                f"{sample!r} parsed to {stamps[0]}",
            )

        # 2) Invalid calendar date prefix with trailing HH:MM MUST NOT degrade to today's 05:20 -> MUST route to review!
        for invalid_sample in (
            "王主管 向Ta发起沟通 2026-02-29 05:20",
            "王主管 向Ta发起沟通 2026年13月40日 05:20",
            "王主管 向Ta发起沟通 13月40日 05:20",
            "王主管 向Ta发起沟通 2026-08-?? 05:20",
        ):
            stamps, bad = coworker_progress.extract_greeting_timestamps_with_status(
                invalid_sample, reference_time=now_utc
            )
            self.assertEqual(stamps, [], f"Invalid date {invalid_sample!r} leaked fallback timestamp: {stamps}")
            self.assertTrue(bad, f"Invalid date {invalid_sample!r} must flag has_unparseable_date=True")

            ov = be.ResumeOverlay(
                dialog_element="dlg",
                dialog_automation_id="boss-dynamic-dialog-p1-4",
                dialog_bounds={"x": 0, "y": 0, "width": 1200, "height": 800},
                coworker_records_raw=[[invalid_sample]],
            )
            obs = egl.parse_coworker_observation_from_overlay(ov, now_utc=now_utc)
            ev = coworker_progress.evaluate(obs, at=now_utc, threshold_days=7)
            self.assertEqual(ev["action"], "review", f"Must conservatively route {invalid_sample!r} to review: {ev}")
            self.assertFalse(ev["skip"])
            self.assertFalse(ev["may_continue"])

        # 3) Yearless 02-29 / 2月29日 in non-leap year 2026 resolves to most recent valid past leap year (2024-02-29)
        for leap_sample, expected_prefix in (
            ("02-29 14:30", "2024-02-29 14:30"),
            ("2月29日", "2024-02-29"),
        ):
            stamps = coworker_progress.extract_greeting_timestamps(leap_sample, reference_time=now_utc)
            self.assertEqual(len(stamps), 1, f"Leap sample {leap_sample!r} failed: {stamps}")
            self.assertTrue(coworker_progress.format_cn_timestamp(stamps[0]).startswith(expected_prefix))

    # ==========================================================================
    # P1-5: 175% DPI deterministic conversion (zero 1.25 blind guess)
    # ==========================================================================
    def test_p1_5_175pct_dpi_secondary_crop_uses_exact_monitor_dpi_never_guesses_1_25_and_rejects_unknown(self):
        class _DpiBackend:
            def __init__(self, *, primary_dpi: int, monitor_dpi: int) -> None:
                self.primary_dpi = primary_dpi
                self.monitor_dpi = monitor_dpi

            def get_window_rect(self, _hwnd: int) -> tuple[int, int, int, int]:
                return (2560, 0, 4480, 1080)  # 1920x1080 physical secondary monitor

            def capture_print_window_bgra(self, _hwnd: int, flags: int = 2) -> tuple[bytes, int, int]:
                return _make_nonflat_bgra(1920, 1080), 1920, 1080

            def get_primary_dpi(self) -> int:
                return self.primary_dpi

            def get_monitor_dpi_for_window(self, _hwnd: int) -> int:
                return self.monitor_dpi

        # Choose bounds virtualized at 1.75x (rel_x=350, req_w=1750 -> 350+1750=2100 > 1920):
        # Notice under old buggy `for ratio in (1.25, 1.5, 1.75...)`:
        #   2100 / 1.25 = 1680 <= 1920 -> old code WRONGLY picked 1.25 (crop_w=1400, rel_x=280)!
        # With deterministic 168/96 = 1.75: rel_x = 350/1.75 = 200, crop_w = 1750/1.75 = 1000!
        adapter_175 = be.BossElectronAdapter(backend=_DpiBackend(primary_dpi=168, monitor_dpi=96))
        adapter_175.bound_window = be.WindowInfo(
            hwnd=0x7001, pid=1, title="BOSS直聘", class_name="Chrome_WidgetWin_1",
            width=1920, height=1080, rect=(2560, 0, 4480, 1080), is_visible=True, is_iconic=False, dpi=96,
        )
        adapter_175.list_display_monitors = lambda: [  # type: ignore[assignment]
            {"index": 0, "is_primary": True, "rect": [0, 0, 2560, 1440], "work_rect": [0, 0, 2560, 1400], "width": 2560, "height": 1440, "dpi": 168},
            {"index": 1, "is_primary": False, "rect": [2560, 0, 4480, 1080], "work_rect": [2560, 0, 4480, 1040], "width": 1920, "height": 1080, "dpi": 96},
        ]
        res_ok = adapter_175.capture_region_frame({"x": 2560 + 350, "y": 175, "width": 1750, "height": 1400})
        self.assertTrue(res_ok["ok"], f"Exact 1.75x DPI crop failed: {res_ok}")
        self.assertEqual(res_ok["relative_crop"]["x"], 200)
        self.assertEqual(res_ok["relative_crop"]["y"], 100)
        self.assertEqual(res_ok["width"], 1000)
        self.assertEqual(res_ok["height"], 800)

        # When both monitors are 96 DPI (no DPI mismatch) yet bounds overflow window -> MUST reject to review!
        adapter_ambig = be.BossElectronAdapter(backend=_DpiBackend(primary_dpi=96, monitor_dpi=96))
        adapter_ambig.bound_window = adapter_175.bound_window
        adapter_ambig.list_display_monitors = lambda: [  # type: ignore[assignment]
            {"index": 0, "is_primary": True, "rect": [0, 0, 1920, 1080], "work_rect": [0, 0, 1920, 1040], "width": 1920, "height": 1080, "dpi": 96},
            {"index": 1, "is_primary": False, "rect": [2560, 0, 4480, 1080], "work_rect": [2560, 0, 4480, 1040], "width": 1920, "height": 1080, "dpi": 96},
        ]
        res_reject = adapter_ambig.capture_region_frame({"x": 2560 + 350, "y": 175, "width": 1750, "height": 1400})
        self.assertFalse(res_reject["ok"])
        self.assertEqual(res_reject["fallback_decision"], "review")
        self.assertEqual(res_reject["reason"], "ambiguous_dpi_crop_bounds")

    # ==========================================================================
    # P1-6: Same-surname collision vs async DOM node append on same candidate
    # ==========================================================================
    def test_p1_6_overlay_signature_avoids_same_surname_collision_and_ignores_async_node_append(self):
        # 1) Two DIFFERENT candidates sharing display name "张先生" -> MUST NOT collide!
        ov_zhang_1 = be.ResumeOverlay(
            dialog_element="dlg",
            dialog_automation_id="boss-dynamic-dialog-1",
            dialog_bounds={"x": 0, "y": 0, "width": 1200, "height": 800},
            resume_canvas_bounds={"x": 20, "y": 60, "width": 800, "height": 700},
            candidate_name="张先生",
            header_texts=["张先生", "刚刚活跃"],
            profile_facts=["28岁", "大专", "3年经验"],
            body_anchors=["示例制造有限公司"],
        )
        ov_zhang_2 = be.ResumeOverlay(
            dialog_element="dlg",
            dialog_automation_id="boss-dynamic-dialog-1",
            dialog_bounds={"x": 0, "y": 0, "width": 1200, "height": 800},
            resume_canvas_bounds={"x": 20, "y": 60, "width": 800, "height": 700},
            candidate_name="张先生",
            header_texts=["张先生", "今日活跃"],
            profile_facts=["34岁", "高中", "7年经验"],
            body_anchors=["示例智造科技有限公司"],
        )
        self.assertNotEqual(ov_zhang_1.identity_signature(), ov_zhang_2.identity_signature())
        self.assertFalse(be.is_same_candidate_overlay(ov_zhang_1, ov_zhang_2))

        # 2) Async DOM append on the SAME "张先生" (volatile activity tag change + extra late node)
        ov_zhang_1_late_dom = be.ResumeOverlay(
            dialog_element="dlg",
            dialog_automation_id="boss-dynamic-dialog-1",
            dialog_bounds={"x": 0, "y": 0, "width": 1200, "height": 800},
            resume_canvas_bounds={"x": 20, "y": 60, "width": 800, "height": 700},
            candidate_name="张先生",
            header_texts=["张先生", "在线", "期望：装配"],
            profile_facts=["28岁", "大专", "3年经验"],
            body_anchors=["示例制造有限公司", "2022.03-至今 装配组长"],
        )
        self.assertTrue(
            be.is_same_candidate_overlay(ov_zhang_1, ov_zhang_1_late_dom),
            "Async DOM node append on the same candidate must STILL be recognized as the same candidate!",
        )

    # ==========================================================================
    # P1-7: Unified BOSS UI ownership + fresh UIA cards & job resync on return
    # ==========================================================================
    def test_p1_7_unified_boss_ui_ownership_and_fresh_cards_plus_job_resync_after_interleaved_reply(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            md_path = _write_job_md(tmp_path, "装配检验员", "装配")
            db_path = tmp_path / "ledger.sqlite3"
            provider = _make_provider(tmp_path)
            platform = _FakePlatform(has_answer=True, segments=["您好，提供免费食宿。"])
            platform.wordbook_md_by_job[223] = md_path

            class _GenerationTrackingBoss:
                def __init__(self) -> None:
                    self.active_module = "recommend"
                    self.doc_generation = 1
                    self.unread_badge = 0
                    self.select_job_calls = 0
                    self.stale_card_opened = False
                    self.open_overlay: be.ResumeOverlay | None = None
                    self._btn_a = type("Btn", (), {"CurrentName": "打招呼"})()
                    self._btn_b = type("Btn", (), {"CurrentName": "打招呼"})()
                    conv_id = be._make_chat_conversation_id("周先生", "装配检验员")
                    self.conv_row = {
                        "conversation_id": conv_id,
                        "candidate_name": "周先生",
                        "job_title": "装配检验员",
                        "is_unread": True,
                        "is_selected": True,
                        "unread_count": 1,
                        "element": "row_zhou",
                    }
                    self.chat_dialog = {
                        "ok": True,
                        "conversation_id": conv_id,
                        "candidate_name": "周先生",
                        "job_title": "装配检验员",
                        "closed": False,
                        "draft": "",
                        "messages": [{"id": "m1", "role": "candidate", "text": "请问有住宿吗？", "kind": "text"}],
                    }

                def current_display_info(self):
                    return "primary", "主屏"

                def detect_state(self, **_kw):
                    return {
                        "state": "workbench_ready",
                        "active_module": self.active_module,
                        "window": {"hwnd": 0x1111, "is_visible": True, "is_iconic": False},
                        "documents": [{"url": f"https://www.zhipin.com/web/frame/{self.active_module}"}],
                    }

                def ensure_recommend_page(self, **_kw):
                    prev = self.active_module
                    if prev != "recommend":
                        self.doc_generation += 1
                    self.active_module = "recommend"
                    return {"ok": True, "navigated": prev != "recommend", "active_module": "recommend", "cards_count": 2}

                def select_recommend_job(self, target_title: str, **_kw):
                    self.select_job_calls += 1
                    return {"ok": True, "switched": True, "current_job_title": target_title, "cards_count": 2}

                def extract_recommend_cards(self):
                    gen = self.doc_generation
                    return [
                        be.RecommendCard(
                            row_index=0, card_index=0, element=f"cardA_gen{gen}", action_button=self._btn_a,
                            action_name=self._btn_a.CurrentName, greeted=(self._btn_a.CurrentName != "打招呼"),
                            is_offscreen=False, bounds={"x": 100, "y": 150, "width": 800, "height": 120},
                            texts=["样例甲", "28岁", "装配经验", "合成甲工厂"], open_target=f"openA_gen{gen}",
                        ),
                        be.RecommendCard(
                            row_index=1, card_index=1, element=f"cardB_gen{gen}", action_button=self._btn_b,
                            action_name=self._btn_b.CurrentName, greeted=(self._btn_b.CurrentName != "打招呼"),
                            is_offscreen=False, bounds={"x": 100, "y": 300, "width": 800, "height": 120},
                            texts=["样例乙", "30岁", "装配经验", "合成乙工厂"], open_target=f"openB_gen{gen}",
                        ),
                    ]

                def dispatch_action(self, target):
                    if isinstance(target, str) and target.startswith("openB_gen1"):
                        # Gen 1 was BEFORE navigating to Chat! Touching openB_gen1 means stale UIA card consumption!
                        self.stale_card_opened = True
                        raise AssertionError("Consumed stale pre-navigation UIA card openB_gen1!")
                    if isinstance(target, str) and target.startswith("openA_gen"):
                        self.open_overlay = be.ResumeOverlay(
                            dialog_element="dlg", dialog_automation_id="d1",
                            dialog_bounds={"x": 100, "y": 60, "width": 1100, "height": 800},
                            resume_canvas_bounds={"x": 120, "y": 100, "width": 760, "height": 700},
                            greeting_button=self._btn_a, greeting_button_name="打招呼", greeted=False,
                            close_button="close", candidate_name="样例甲", profile_facts=["28岁"],
                            body_anchors=["合成甲工厂"], resume_anchor_id="fixture:gen-a",
                        )
                    elif isinstance(target, str) and target.startswith("openB_gen"):
                        self.open_overlay = be.ResumeOverlay(
                            dialog_element="dlg", dialog_automation_id="d2",
                            dialog_bounds={"x": 100, "y": 60, "width": 1100, "height": 800},
                            resume_canvas_bounds={"x": 120, "y": 100, "width": 760, "height": 700},
                            greeting_button=self._btn_b, greeting_button_name="打招呼", greeted=False,
                            close_button="close", candidate_name="样例乙", profile_facts=["30岁"],
                            body_anchors=["合成乙工厂"], resume_anchor_id="fixture:gen-b",
                        )
                    elif target == "close":
                        self.open_overlay = None
                    elif target is self._btn_a:
                        self._btn_a.CurrentName = "继续沟通"
                        # Trigger unread chat badge right after greeting Candidate A!
                        self.unread_badge = 1
                    elif target is self._btn_b:
                        self._btn_b.CurrentName = "继续沟通"
                    return {"ok": True}

                def extract_resume_overlay(self):
                    return self.open_overlay

                def capture_region_frame(self, _bounds, flags=2):
                    return {"ok": True, "bgra": _make_nonflat_bgra(), "width": 32, "height": 32}

                def read_unread_chat_badge(self, **_kw):
                    return self.unread_badge

                def ensure_chat_page(self, **_kw):
                    prev = self.active_module
                    self.active_module = "chat"
                    return {"ok": True, "navigated": prev != "chat", "previous_module": prev, "active_module": "chat"}

                def scan_chat_conversations(self, **_kw):
                    return [dict(self.conv_row)] if self.unread_badge > 0 else []

                def open_chat_conversation(self, _item, **_kw):
                    self.unread_badge = 0
                    return dict(self.chat_dialog)

                def read_current_chat_dialog(self, **_kw):
                    return dict(self.chat_dialog)

                def send_chat_reply_segments(self, segments, **_kw):
                    return {"ok": True, "sent_texts": list(segments)}

            boss = _GenerationTrackingBoss()
            monitor = am.AnomalyMonitor(boss_adapter=boss, db_path=db_path)
            reply_ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=platform,
                config_provider=provider,
                reply_db_path=tmp_path / "reply.sqlite3",
                reply_prefs_root=tmp_path,
                sleep_fn=lambda _s: None,
            )
            loop = egl.ElectronGreetingLoop(
                config=egl.LoopConfig(
                    run_id="run_p1_7",
                    profile_path=md_path,
                    target=2,
                    db_path=db_path,
                    boss_job_title="装配检验员",
                    auto_reply_enabled=True,
                    open_overlay_timeout_s=0.05,
                    close_overlay_timeout_s=0.05,
                    receipt_timeout_s=0.05,
                    poll_interval_s=0.01,
                ),
                boss_adapter=boss,
                anomaly_monitor=monitor,
                config_provider=provider,
                ocr_fn=lambda _b, _w, _h: {
                    "ok": True,
                    "text": f"{boss.open_overlay.candidate_name}\n个人优势\n3年装配经验\n工作经历\n公司: {boss.open_overlay.body_anchors[0]}\n牛人分析器",
                },
                auto_reply_handler=lambda trig, cancel_check_fn=None: reply_ctrl.process_unread_round(
                    trigger=trig, cancel_check_fn=cancel_check_fn
                ),
                sleep_fn=lambda _s: None,
            )
            summary = loop.run()
            self.assertFalse(boss.stale_card_opened, "Must break out of unseen loop and fetch gen2 fresh UIA cards!")
            self.assertEqual(summary.sent, 2)
            self.assertEqual(summary.replied, 1)
            self.assertGreaterEqual(boss.select_job_calls, 2, "Must re-sync Recommend job dropdown after Chat return!")

            # Also verify SidecarServer mutex: starting greeting with auto_reply_enabled=False stops standalone reply
            # and blocks `reply.start` while greeting loop is active!
            hold_loop = threading.Event()
            server = sidecar_server.SidecarServer(
                bearer_token="a" * 64,
                boss_adapter=boss,
                provider=provider,
                platform_client=platform,
                db_path=tmp_path / "srv_ledger.sqlite3",
                reply_db_path=tmp_path / "srv_reply.sqlite3",
                reply_prefs_root=tmp_path,
                auto_start_monitor=False,
                auto_run_loop=True,
                loop_factory=lambda **kw: type(
                    "_HoldLoop",
                    (),
                    {
                        "run": lambda _self: (hold_loop.wait(2.0), {"state": "stopped", "stop_reason": "done"})[1],
                        "request_stop": lambda _self: hold_loop.set(),
                    },
                )(),
            )
            server._rpc_reply_start({})
            self.assertEqual(server.auto_reply_controller.status()["standalone_state"], "running")

            server._rpc_run_start({"job_id": "cloud:223", "target_count": 2, "auto_reply_enabled": False})
            try:
                self.assertEqual(
                    server.auto_reply_controller.status()["standalone_state"],
                    "idle",
                    "Starting greeting loop even with auto_reply_enabled=False MUST stop standalone reply!",
                )
                with self.assertRaises(protocol.ProtocolError) as ctx:
                    server._rpc_reply_start({})
                self.assertEqual(ctx.exception.code, protocol.CONFLICT)
                self.assertIn("greeting_run_active_ui_busy", ctx.exception.message)
            finally:
                hold_loop.set()
                server._rpc_run_stop({})

    # ==========================================================================
    # P1-8: Force-start Recommend job check/auto-align & exact cursor restore
    # ==========================================================================
    def test_p1_8_force_start_verifies_or_auto_aligns_recommend_job_and_restores_exact_cursor(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            md_assembly = _write_job_md(tmp_path, "装配检验员", "装配")
            md_forklift = _write_job_md(tmp_path, "叉车司机", "叉车")
            provider = _make_provider(tmp_path)
            platform = _FakePlatform()
            platform.wordbook_md_by_job[223] = md_assembly
            platform.wordbook_md_by_job[224] = md_forklift
            platform.candidate_name_scope = lambda: "fixture-platform-owner"

            class _ForceJobBoss:
                def __init__(self) -> None:
                    self.live_rec_job = "叉车司机"
                    self.greeted_names: list[str] = []
                    self._b0 = type("Btn", (), {"CurrentName": "打招呼"})()
                    self._b1 = type("Btn", (), {"CurrentName": "打招呼"})()
                    self._b2 = type("Btn", (), {"CurrentName": "打招呼"})()
                    self.open_overlay: be.ResumeOverlay | None = be.ResumeOverlay(
                        dialog_element="dlg", dialog_automation_id="d0",
                        dialog_bounds={"x": 100, "y": 60, "width": 1100, "height": 800},
                        resume_canvas_bounds={"x": 120, "y": 100, "width": 760, "height": 700},
                        greeting_button=self._b0, greeting_button_name="打招呼", greeted=False,
                        close_button="close", next_button=None,
                        candidate_name="张先生", header_texts=["张先生", "叉车司机"],
                        body_anchors=["合成一号工厂"], resume_anchor_id="fixture:force-a",
                    )

                def current_display_info(self):
                    return "primary", "主屏"

                def read_current_native_account_id(self):
                    return "fixture-native-account"

                def read_current_recommend_job_title(self) -> str:
                    return self.live_rec_job

                def detect_state(self, **_kw):
                    return {
                        "state": "workbench_ready",
                        "active_module": "recommend",
                        "window": {"hwnd": 0x2222, "is_visible": True, "is_iconic": False},
                        "documents": [{"url": "https://www.zhipin.com/web/frame/recommend"}],
                    }

                def select_recommend_job(self, title: str, **_kw):
                    return {"ok": True, "already_selected": True, "current_job_title": title, "cards_count": 3}

                def extract_resume_overlay(self):
                    return self.open_overlay

                def extract_recommend_cards(self):
                    # Card 0: 张先生 (processed in open overlay)
                    # Card 1: 李女士 (unprocessed intermediate candidate — MUST NOT be skipped!)
                    # Card 2: 另一个张先生 (duplicate display name at tail — old substring loop jumped here!)
                    return [
                        be.RecommendCard(
                            row_index=0, card_index=0, element="c0", action_button=self._b0,
                            action_name=self._b0.CurrentName, greeted=(self._b0.CurrentName != "打招呼"),
                            is_offscreen=False, bounds={"x": 100, "y": 150, "width": 800, "height": 120},
                            texts=["张先生", "叉车经验", "合成一号工厂"], open_target="open0",
                        ),
                        be.RecommendCard(
                            row_index=1, card_index=1, element="c1", action_button=self._b1,
                            action_name=self._b1.CurrentName, greeted=(self._b1.CurrentName != "打招呼"),
                            is_offscreen=False, bounds={"x": 100, "y": 300, "width": 800, "height": 120},
                            texts=["李女士", "叉车经验", "前主管张先生推荐", "合成二号工厂"], open_target="open1",
                        ),
                        be.RecommendCard(
                            row_index=2, card_index=2, element="c2", action_button=self._b2,
                            action_name=self._b2.CurrentName, greeted=(self._b2.CurrentName != "打招呼"),
                            is_offscreen=False, bounds={"x": 100, "y": 450, "width": 800, "height": 120},
                            texts=["张先生", "重型叉车经验", "合成三号工厂"], open_target="open2",
                        ),
                    ]

                def dispatch_action(self, target):
                    if target == "close":
                        self.open_overlay = None
                    elif target == "open1":
                        self.open_overlay = be.ResumeOverlay(
                            dialog_element="dlg", dialog_automation_id="d1",
                            dialog_bounds={"x": 100, "y": 60, "width": 1100, "height": 800},
                            resume_canvas_bounds={"x": 120, "y": 100, "width": 760, "height": 700},
                            greeting_button=self._b1, greeting_button_name="打招呼", greeted=False,
                            close_button="close", candidate_name="李女士",
                            body_anchors=["合成二号工厂"], resume_anchor_id="fixture:force-b",
                        )
                    elif target == "open2":
                        self.open_overlay = be.ResumeOverlay(
                            dialog_element="dlg", dialog_automation_id="d2",
                            dialog_bounds={"x": 100, "y": 60, "width": 1100, "height": 800},
                            resume_canvas_bounds={"x": 120, "y": 100, "width": 760, "height": 700},
                            greeting_button=self._b2, greeting_button_name="打招呼", greeted=False,
                            close_button="close", candidate_name="张先生", profile_facts=["35岁"],
                            body_anchors=["合成三号工厂"], resume_anchor_id="fixture:force-c",
                        )
                    elif target is self._b0:
                        self._b0.CurrentName = "继续沟通"
                        self.greeted_names.append("张先生#0")
                    elif target is self._b1:
                        self._b1.CurrentName = "继续沟通"
                        self.greeted_names.append("李女士#1")
                    elif target is self._b2:
                        self._b2.CurrentName = "继续沟通"
                        self.greeted_names.append("张先生#2")
                    return {"ok": True}

                def capture_region_frame(self, _bounds, flags=2):
                    return {"ok": True, "bgra": _make_nonflat_bgra(), "width": 32, "height": 32}

            boss = _ForceJobBoss()
            server = sidecar_server.SidecarServer(
                bearer_token="b" * 64,
                boss_adapter=boss,
                provider=provider,
                platform_client=platform,
                db_path=tmp_path / "ledger.sqlite3",
                reply_db_path=tmp_path / "reply.sqlite3",
                reply_prefs_root=tmp_path,
                auto_start_monitor=False,
                auto_run_loop=False,
            )

            # 1) When BOSS is on "叉车司机" and only "装配检验员" is mapped -> MUST block with FAILED_PRECONDITION!
            with self.assertRaises(protocol.ProtocolError) as ctx:
                server._rpc_run_force_start_from_current_resume({"job_id": "cloud:223", "target_count": 3})
            self.assertEqual(ctx.exception.code, protocol.FAILED_PRECONDITION)
            self.assertEqual(ctx.exception.message, "recommend_job_mapping_mismatch")

            # 2) Once "叉车司机" is bound in daily_mappings_list -> auto-aligns to cloud:224 ("叉车司机")!
            platform._daily_mappings.append(
                {
                    "company_id": 10,
                    "company_name": "示例制造企业A",
                    "job_id": 224,
                    "job_title": "叉车司机",
                    "boss_published_title": "叉车司机",
                    "reply_enabled": True,
                }
            )
            aligned_res = server._rpc_run_force_start_from_current_resume({"job_id": "cloud:223", "target_count": 3})
            self.assertEqual(aligned_res["active_job_id"], "cloud:224")
            self.assertEqual(aligned_res["aligned_boss_job"], "叉车司机")

            # 3) Run the greeting loop with "叉车司机" rules and verify intermediate 李女士#1 is NEVER skipped!
            loop = egl.ElectronGreetingLoop(
                config=egl.LoopConfig(
                    run_id="run_p1_8_cursor",
                    profile_path=md_forklift,
                    target=3,
                    db_path=tmp_path / "cursor_ledger.sqlite3",
                    boss_job_title="叉车司机",
                    start_mode="force_current_resume",
                    open_overlay_timeout_s=0.05,
                    close_overlay_timeout_s=0.05,
                    receipt_timeout_s=0.05,
                    poll_interval_s=0.01,
                ),
                boss_adapter=boss,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss, db_path=tmp_path / "cursor_ledger.sqlite3"),
                config_provider=provider,
                ocr_fn=lambda _b, _w, _h: {
                    "ok": True,
                    "text": f"{boss.open_overlay.candidate_name}\n个人优势\n熟练叉车司机经验\n工作经历\n公司: {boss.open_overlay.body_anchors[0]}\n牛人分析器",
                },
                sleep_fn=lambda _s: None,
            )
            sum_cursor = loop.run()
            self.assertEqual(sum_cursor.sent, 3)
            self.assertEqual(boss.greeted_names, ["张先生#0", "李女士#1", "张先生#2"])

    # ==========================================================================
    # P1-9 & P1-10: Strict send receipt + read-failed retry + zero cloud pollution
    # ==========================================================================
    def test_p1_9_and_p1_10_strict_send_receipt_pending_retry_and_deferred_cloud_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 1) Submit clears draft, but NO recruiter message bubble ever renders -> send_receipt_unconfirmed!
            adapter_no_bubble, st_no_bubble, _, _, row_a = _build_live_chat_adapter(
                active_candidate="孙先生",
                active_job="装配检验员",
                append_bubble_on_send=False,
                clear_draft_on_send=True,
            )
            conv_id = adapter_no_bubble.scan_chat_conversations()[0]["conversation_id"]
            adapter_no_bubble.ensure_chat_page = lambda **_kw: {"ok": True, "navigated": False, "previous_module": "chat", "active_module": "chat"}  # type: ignore[assignment]
            adapter_no_bubble.read_unread_chat_badge = lambda **_kw: 0  # type: ignore[assignment]

            platform = _FakePlatform(has_answer=False)  # fallback + unanswered question path
            monitor = am.AnomalyMonitor(boss_adapter=adapter_no_bubble, db_path=tmp_path / "ledger.sqlite3")
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=adapter_no_bubble,
                anomaly_monitor=monitor,
                platform_client=platform,
                config_provider=_make_provider(tmp_path),
                reply_db_path=tmp_path / "reply.sqlite3",
                reply_prefs_root=tmp_path,
                sleep_fn=lambda _s: None,
            )

            # A) Preview mode (even with needs_verification=True) -> ZERO cloud chat_ingests & ZERO unanswered_reports!
            preview = ctrl.force_reply_current_dialog(preview_only=True)
            self.assertTrue(preview["ok"])
            self.assertTrue(preview["preview_only"])
            self.assertEqual(len(platform.chat_ingests), 0, "Preview must NEVER write chats/ingest!")
            self.assertEqual(len(platform.unanswered_reports), 0, "Preview must NEVER create unanswered tickets!")

            # B) Real send where bubble never appears -> returns send_receipt_unconfirmed, ZERO cloud sent pollution,
            #    and locks turn in _unconfirmed_turns so subsequent poll does NOT blindly double-send!
            unconf = ctrl.force_reply_current_dialog(preview_only=False)
            self.assertFalse(unconf["ok"])
            self.assertEqual(unconf["reason"], "send_receipt_unconfirmed")
            self.assertTrue(unconf["pending_verification"])
            unconf_sent_msgs = [
                m
                for rec in platform.chat_ingests
                for m in (rec.get("messages") or [])
                if m.get("direction") == "recruiter" and m.get("sent_status") == "sent"
            ]
            self.assertEqual(len(unconf_sent_msgs), 0, "Unconfirmed send must NEVER mark chats/ingest(sent)!")
            self.assertEqual(len(platform.unanswered_reports), 0)
            self.assertEqual(st_no_bubble["submit_clicks"], 1)

            again = ctrl.force_reply_current_dialog(preview_only=False)
            self.assertEqual(again["reason"], "pending_receipt_verification")
            self.assertEqual(st_no_bubble["submit_clicks"], 1)

            # Subsequent automatic poll on the same unconfirmed turn must NOT re-submit!
            adapter_no_bubble.scan_chat_conversations = lambda **_kw: [  # type: ignore[assignment]
                {
                    "conversation_id": conv_id,
                    "candidate_name": "孙先生",
                    "job_title": "装配检验员",
                    "is_unread": True,
                    "is_selected": True,
                    "unread_count": 1,
                    "element": row_a,
                }
            ]
            self.assertEqual(ctrl._stats["handoffs"], 0)
            self.assertEqual(ctrl.process_unread_round(trigger="poll")["replied_count"], 0)
            ctrl._clear_failed_conversation_cooldown(conv_id)
            poll_after_unconf = ctrl.process_unread_round(trigger="poll")
            self.assertEqual(poll_after_unconf["replied_count"], 0)
            self.assertEqual(poll_after_unconf["outcomes"][0]["reason"], "pending_receipt_verification")
            self.assertEqual(st_no_bubble["submit_clicks"], 1, "Must NOT blindly duplicate-send unconfirmed turn!")

            # C) Keep the retry pending until the operator returns to the now-read thread.
            adapter_ok, st_ok, _, _, row_ok = _build_live_chat_adapter(
                active_candidate="钱女士",
                active_job="装配检验员",
                append_bubble_on_send=True,
                clear_draft_on_send=True,
            )
            conv_qian = adapter_ok.scan_chat_conversations()[0]["conversation_id"]
            adapter_ok.backend.click_screen_point = lambda _hwnd, _x, _y: True
            unread_flag = {"unread": True, "selected": False}

            def _scan_convs(**_kw):
                return [
                    {
                        "conversation_id": conv_qian,
                        "candidate_name": "钱女士",
                        "job_title": "装配检验员",
                        "is_unread": unread_flag["unread"],
                        "is_selected": unread_flag["selected"],
                        "unread_count": 1 if unread_flag["unread"] else 0,
                        "element": row_ok,
                    }
                ]

            orig_open = adapter_ok.open_chat_conversation

            def _open_clears_unread(item, **kw):
                dialog = orig_open(item, **kw)
                if dialog.get("ok"):
                    unread_flag["unread"] = False
                return dialog

            adapter_ok.open_chat_conversation = _open_clears_unread  # type: ignore[assignment]
            adapter_ok.scan_chat_conversations = _scan_convs  # type: ignore[assignment]
            adapter_ok.ensure_chat_page = lambda **_kw: {"ok": True, "navigated": False, "previous_module": "chat", "active_module": "chat"}  # type: ignore[assignment]
            adapter_ok.read_unread_chat_badge = lambda **_kw: (1 if unread_flag["unread"] else 0)  # type: ignore[assignment]

            platform2 = _FakePlatform(has_answer=False)
            platform2.fail_kb_once = True
            ctrl2 = ear.ElectronAutoReplyController(
                boss_adapter=adapter_ok,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=adapter_ok, db_path=tmp_path / "l2.sqlite3"),
                platform_client=platform2,
                config_provider=_make_provider(tmp_path),
                reply_db_path=tmp_path / "reply2.sqlite3",
                reply_prefs_root=tmp_path,
                sleep_fn=lambda _s: None,
            )
            round1 = ctrl2.process_unread_round(trigger="poll")
            self.assertEqual(round1["replied_count"], 0)
            self.assertFalse(unread_flag["unread"], "BOSS cleared unread badge upon opening conversation")
            self.assertIn(conv_qian, ctrl2._pending_retry_conversations)

            # A pending retry cannot reopen a deselected row once its unread dot clears.
            round2 = ctrl2.process_unread_round(trigger="poll")
            self.assertEqual(round2["replied_count"], 0)
            self.assertIn(conv_qian, ctrl2._pending_retry_conversations)
            self.assertEqual(st_ok["submit_clicks"], 0)

            # Once the operator selects the row, retry without switching conversations.
            unread_flag["selected"] = True
            round3 = ctrl2.process_unread_round(trigger="poll")
            self.assertEqual(round3["replied_count"], 1)
            self.assertNotIn(conv_qian, ctrl2._pending_retry_conversations)
            self.assertGreaterEqual(len(platform2.chat_ingests), 1)
            sent_replies_p2 = [
                m
                for rec in platform2.chat_ingests
                for m in (rec.get("messages") or [])
                if m.get("direction") == "recruiter" and m.get("sent_status") == "sent"
            ]
            self.assertGreaterEqual(len(sent_replies_p2), 1)
            self.assertEqual(len(platform2.unanswered_reports), 1)

    # ==========================================================================
    # P1-11: No missing-title fallback in auto poll & atomic (company_id, job_id)
    # ==========================================================================
    def test_p1_11_auto_poll_never_falls_back_on_missing_or_unmapped_title_and_cloud_never_splices_cross_company_ids(self):
        logs = []
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            adapter, state, _, _, row_a = _build_live_chat_adapter(
                active_candidate="吴先生",
                active_job="焊工",
            )
            adapter.ensure_chat_page = lambda **_kw: {"ok": True, "navigated": False, "previous_module": "chat", "active_module": "chat"}  # type: ignore[assignment]
            adapter.read_unread_chat_badge = lambda **_kw: 2  # type: ignore[assignment]
            adapter.scan_chat_conversations = lambda **_kw: [  # type: ignore[assignment]
                {
                    "conversation_id": "conv-missing-job",
                    "candidate_name": "郑先生",
                    "job_title": "",  # Missing title!
                    "is_unread": True,
                    "is_selected": False,
                    "unread_count": 1,
                    "element": row_a,
                },
                {
                    "conversation_id": be._make_chat_conversation_id("吴先生", "焊工"),
                    "candidate_name": "吴先生",
                    "job_title": "焊工",  # Unmapped job (active_mapping is 装配检验员)!
                    "is_unread": True,
                    "is_selected": False,
                    "unread_count": 1,
                    "element": row_a,
                },
            ]
            platform = _FakePlatform(has_answer=True)
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=adapter,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=adapter, db_path=tmp_path / "l.sqlite3"),
                platform_client=platform,
                config_provider=_make_provider(tmp_path),
                reply_db_path=tmp_path / "reply.sqlite3",
                reply_prefs_root=tmp_path,
                sleep_fn=lambda _s: None,
                on_log=lambda _level, message: logs.append(message),
            )
            from unittest.mock import Mock
            handoffs = Mock(wraps=ctrl._queue_skipped_handoff)
            ctrl._queue_skipped_handoff = handoffs
            res = ctrl.process_unread_round(trigger="poll")
            self.assertEqual(res["replied_count"], 0)
            self.assertEqual(len(platform.kb_queries), 0, "Must NEVER query active_mapping KB for missing/unmapped job!")
            self.assertEqual([o["reason"] for o in res["outcomes"]], ["missing_job_title", "job_not_mapped"])
            # Since 1.6.62 the reminder is separate from the manual conversation lock.
            self.assertEqual([o["action"] for o in res["outcomes"]], ["skipped", "skipped"])
            self.assertEqual([call.args[-1] for call in handoffs.call_args_list],
                             ["missing_job_title", "job_not_mapped"])
            diagnostics = [
                json.loads(message.split(" ", 1)[1])
                for message in logs if message.startswith("reply_job_diagnostic ")
            ]
            row, handoff, unmapped_row, mapping = diagnostics
            self.assertEqual(row["stage"], "conversation_row")
            self.assertEqual(row["title_state"], "missing")
            self.assertFalse(row["selected"])
            self.assertEqual(handoff["stage"], "job_handoff")
            self.assertEqual(handoff["trace_id"], row["trace_id"])
            self.assertFalse(handoff["mapping_attempted"])
            self.assertEqual(mapping["trace_id"], unmapped_row["trace_id"])
            self.assertEqual(mapping["stage"], "row_mapping")
            self.assertEqual(mapping["reason"], "job_not_mapped")
            self.assertEqual(mapping["match_count"], 0)
            self.assertTrue(mapping["candidates"]["active"]["has_job_id"])
            self.assertFalse(mapping["allow_active_fallback"])
            for raw in ("郑先生", "吴先生", "焊工", "装配检验员", "conv-missing-job"):
                self.assertNotIn(raw, str(diagnostics))

            # Direct Cloud atomic pair check: job_id=999 with company_id=None MUST NOT splice company_id=10 from active_mapping(job_id=223)!
            cloud_engine = cloud_mod.Cloud({"reply_identity": "hr-sim"}, platform_client=platform)
            req = {
                "conversation_id": "conv-atomic-1",
                "platform_job_id": 999,
                "platform_company_id": None,
                "defer_side_effects": True,
                "allow_active_mapping_fallback": False,
                "snapshot": {
                    "conversation_id": "conv-atomic-1",
                    "candidate_name": "测试候选人",
                    "job_id": "999",
                    "job_title": "独立岗位",
                    "platform_job_id": 999,
                    "platform_company_id": None,
                    "messages": [{"id": "1", "role": "candidate", "text": "请问上班时间？"}],
                },
            }
            gen = cloud_engine.generate(req)
            self.assertEqual(gen["action"], "reply")
            self.assertEqual(len(platform.kb_queries), 1)
            self.assertEqual(platform.kb_queries[0]["job_id"], 999)
            self.assertIsNone(
                platform.kb_queries[0]["company_id"],
                f"Must NEVER splice active_mapping company_id=10 onto job_id=999: {platform.kb_queries[0]}",
            )

    # ==========================================================================
    # P1-12: Precheck CAPTCHA BEFORE stopping paused run & matched clear codes
    # ==========================================================================
    def test_p1_12_force_start_prechecks_captcha_before_killing_paused_run_and_emits_matched_clear_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            md_path = _write_job_md(tmp_path)
            db_path = tmp_path / "ledger.sqlite3"
            provider = _make_provider(tmp_path)
            platform = _FakePlatform()
            platform.wordbook_md_by_job[223] = md_path

            captcha_state = {"captcha": False}

            class _Boss:
                def detect_state(self, **_kw):
                    if captcha_state["captcha"]:
                        return {
                            "state": "workbench_ready",
                            "active_module": "recommend",
                            "window": {"hwnd": 0x3333, "is_visible": True, "is_iconic": False},
                            "documents": [{"url": "https://www.zhipin.com/web/user/safe/verify"}],
                            "security_hits": ["请完成滑块验证"],
                        }
                    return {
                        "state": "workbench_ready",
                        "active_module": "recommend",
                        "window": {"hwnd": 0x3333, "is_visible": True, "is_iconic": False},
                        "documents": [{"url": "https://www.zhipin.com/web/frame/recommend"}],
                    }

                def read_current_recommend_job_title(self) -> str:
                    return "装配检验员"

            boss = _Boss()
            server = sidecar_server.SidecarServer(
                bearer_token="d" * 64,
                boss_adapter=boss,
                provider=provider,
                platform_client=platform,
                db_path=db_path,
                reply_db_path=tmp_path / "reply.sqlite3",
                reply_prefs_root=tmp_path,
                auto_start_monitor=False,
                auto_run_loop=False,
            )
            emitted_events: list[tuple[str, dict[str, Any]]] = []
            orig_emit = server.emit_event
            server.emit_event = lambda ev, payload: (emitted_events.append((ev, dict(payload))), orig_emit(ev, payload))[1]  # type: ignore[assignment]

            # Start Run 1 and pause it
            r1 = server._rpc_run_start({"job_id": "cloud:223", "target_count": 10})
            paused_run_id = r1["run_id"]
            server._rpc_run_pause({"run_id": paused_run_id})

            # Latch stale window_lost AND turn on live CAPTCHA
            server.anomaly_monitor._active_alert = am.build_alert(
                am.AnomalyCode.WINDOW_LOST, "stale window lost", detected_at="2026-12-12T00:00:00Z"
            )
            captcha_state["captcha"] = True
            emitted_events.clear()

            with self.assertRaises(protocol.ProtocolError) as ctx:
                server._rpc_run_force_start_from_current_resume({"job_id": "cloud:223", "target_count": 5})
            self.assertEqual(ctx.exception.code, protocol.ANOMALY_ACTIVE)
            self.assertIn("human_verification_required", ctx.exception.message)

            # CRITICAL 1: Existing paused run MUST NOT have been killed!
            self.assertEqual(server._active_run_id, paused_run_id)
            with contextlib.closing(ledger.connect(db_path)) as db:
                self.assertEqual(ledger.control_state(db, paused_run_id), "paused")

            # CRITICAL 2: ZERO `cleared: True` health_alert events may be emitted when live CAPTCHA blocked start!
            cleared_emits = [p for ev, p in emitted_events if ev == "event.health_alert" and p.get("cleared")]
            self.assertEqual(cleared_emits, [], f"Must emit zero cleared events on live CAPTCHA block: {cleared_emits}")

            # Once CAPTCHA is resolved and only stale window_lost is latched, cleared event includes BOTH keys!
            captcha_state["captcha"] = False
            server.anomaly_monitor.acknowledge()
            server.anomaly_monitor._active_alert = am.build_alert(
                am.AnomalyCode.WINDOW_LOST, "stale window lost", detected_at="2026-12-12T00:01:00Z"
            )
            emitted_events.clear()
            r2 = server._rpc_run_force_start_from_current_resume({"job_id": "cloud:223", "target_count": 5})
            self.assertNotEqual(r2["run_id"], paused_run_id)
            cleared_emits_ok = [p for ev, p in emitted_events if ev == "event.health_alert" and p.get("cleared")]
            self.assertTrue(cleared_emits_ok)
            self.assertEqual(cleared_emits_ok[-1]["cleared_code"], "window_lost")
            self.assertEqual(cleared_emits_ok[-1]["cleared_codes"], ["window_lost"])

    # ==========================================================================
    # P1-13: Offline retry queue DPAPI encryption for chat PII on disk
    # ==========================================================================
    def test_p1_13_retry_queue_encrypts_chat_and_unanswered_pii_with_dpapi_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            queue_file = tmp_path / "platform_retry_queue.json"
            session_file = tmp_path / "platform_session.dpapi"
            cipher = secrets_dpapi.WindowsDpapiCipher(description="BossHostingDesktop Test") if sys.platform == "win32" else secrets_dpapi.InMemoryMockCipher()

            client1 = pc.PlatformClient(
                "http://127.0.0.1:18999/platform",
                session_path=session_file,
                retry_queue_path=queue_file,
                cipher=cipher,
            )
            client1._access_token = "tok_ephemeral_memory_only"
            client1._user = {"id": 1}

            def _offline_fail(*_args, **_kwargs):
                raise pc.PlatformClientError("network_down", status_code=503, code="service_unavailable", retryable=True)

            client1._request_json = _offline_fail  # type: ignore[assignment]
            secret_cand_name = "敏感姓名欧阳测试"
            secret_chat_msg = "我的私人联系方式是微信号 wx_private_candidate_99，请问薪资多少？"
            secret_unanswered = "夜班补贴和公积金基数具体怎么算？"

            r_chat = client1.ingest_chat(
                secret_cand_name,
                [{"direction": "candidate", "content": secret_chat_msg}],
                candidate_uid="conv-pii-1",
            )
            self.assertTrue(r_chat["queued"])
            r_unans = client1.report_unanswered_question(
                secret_unanswered,
                candidate_uid="conv-pii-1",
                context_messages=[{"role": "candidate", "text": secret_chat_msg}],
            )
            self.assertTrue(r_unans["queued"])

            raw_disk = queue_file.read_text(encoding="utf-8")
            parsed_disk = json.loads(raw_disk)
            self.assertEqual(len(parsed_disk["items"]), 2)
            for entry in parsed_disk["items"]:
                self.assertEqual(entry["scheme"], "dpapi-current-user")
                self.assertIn("payload_dpapi", entry)
                self.assertNotIn("payload", entry)

            # ZERO plaintext candidate name or chat message on disk!
            self.assertNotIn(secret_cand_name, raw_disk)
            self.assertNotIn("wx_private_candidate_99", raw_disk)
            self.assertNotIn(secret_chat_msg, raw_disk)
            self.assertNotIn(secret_unanswered, raw_disk)

            # Reload into a brand-new PlatformClient instance and verify lossless decryption & replay!
            client2 = pc.PlatformClient(
                "http://127.0.0.1:18999/platform",
                session_path=session_file,
                retry_queue_path=queue_file,
                cipher=cipher,
            )
            client2._access_token = "tok_ephemeral_memory_only"
            client2._user = {"id": 1}
            replayed: list[tuple[str, dict[str, Any]]] = []

            def _online_ok(method: str, path: str, *, body=None, **_kw):
                replayed.append((f"{method} {path}", dict(body or {})))
                return {"ok": True}

            client2._request_json = _online_ok  # type: ignore[assignment]
            flushed = client2.flush_retry_queue(ignore_backoff=True)
            self.assertEqual(flushed["succeeded"], 2)
            self.assertEqual(replayed[0][0], "POST /chats/ingest")
            self.assertEqual(replayed[0][1]["candidate_name"], secret_cand_name)
            self.assertEqual(replayed[0][1]["messages"][0]["content"], secret_chat_msg)
            self.assertEqual(replayed[1][0], "POST /unanswered-questions")
            self.assertEqual(replayed[1][1]["question_text"], secret_unanswered)

    # ==========================================================================
    # P1-14: Refuse to close Parsec VDD if BOSS fails to return to primary
    # ==========================================================================
    def test_p1_14_prepare_exit_refuses_to_close_vdd_when_boss_return_to_primary_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            vdd_close_calls = 0

            class _StrandedSecondaryBoss:
                def detect_state(self, **_kw):
                    return {
                        "state": "workbench_ready",
                        "window": {
                            "hwnd": 0x8888,
                            "is_visible": True,
                            "is_on_primary_monitor": False,
                        },
                    }

                def switch_display(self, target: str = "primary"):
                    return {"ok": False, "reason": "win32_move_failed"}

                def recall_to_primary(self):
                    return {"ok": False, "reason": "recall_failed"}

            def _vdd_closer():
                nonlocal vdd_close_calls
                vdd_close_calls += 1
                return {"ok": True, "virtual_display_closed": True}

            server = sidecar_server.SidecarServer(
                bearer_token="e" * 64,
                boss_adapter=_StrandedSecondaryBoss(),
                provider=_make_provider(tmp_path),
                platform_client=_FakePlatform(),
                db_path=tmp_path / "ledger.sqlite3",
                reply_db_path=tmp_path / "reply.sqlite3",
                reply_prefs_root=tmp_path,
                auto_start_monitor=False,
                vdd_closer_fn=_vdd_closer,
            )
            server._display_side = "secondary"

            res = server.prepare_exit_cleanup(timeout_seconds=1.5)
            self.assertFalse(res["ok"], f"Must return ok=False when BOSS stays on secondary: {res}")
            self.assertEqual(res["reason"], "boss_return_to_primary_unconfirmed")
            self.assertFalse(res["boss_returned_to_primary"])
            self.assertFalse(res["virtual_display_closed"])
            self.assertEqual(vdd_close_calls, 0, "MUST NEVER close virtual display while BOSS is still on it!")

    # ==========================================================================
    # P2-15: Multi-record coworker latest-first & 168h vs calendar-day alignment
    # ==========================================================================
    def test_p2_15_coworker_multi_records_pick_latest_regardless_of_order_and_align_168h_boundary_copy(self):
        at = datetime(2026, 12, 11, 13, 5, 0, tzinfo=timezone.utc)  # 2026-12-11 21:05 CST

        # 1) Multi-record order independence (within 7 days: 6 days ago + 1 day ago)
        rec_6d = {"greeting_at": "2026-12-05 10:00:00+08:00"}
        rec_1d = {"greeting_at": "2026-12-10 18:30:00+08:00"}
        for ordered in ([rec_6d, rec_1d], [rec_1d, rec_6d]):
            obs = {
                "state": "records",
                "evidence": "test",
                "lookup_completed": True,
                "records": ordered,
                "records_complete": True,
            }
            ev = coworker_progress.evaluate(obs, at=at, threshold_days=7)
            self.assertTrue(ev["skip"])
            self.assertEqual(ev["matched_display"], "2026-12-10 18:30")
            self.assertEqual(ev["matched_days_ago"], 1)
            self.assertIn("1 天前", ev["reason_zh"])

        # 2) Multi-record order independence (all > 7 days: 120 days ago + 15 days ago)
        rec_120d = {"greeting_at": "2026-08-13 09:00:00+08:00"}
        rec_15d = {"greeting_at": "2026-11-26 15:00:00+08:00"}
        for ordered in ([rec_120d, rec_15d], [rec_15d, rec_120d]):
            obs_old = {
                "state": "records",
                "evidence": "test",
                "lookup_completed": True,
                "records": ordered,
                "records_complete": True,
            }
            ev_old = coworker_progress.evaluate(obs_old, at=at, threshold_days=7)
            self.assertTrue(ev_old["may_continue"])
            self.assertEqual(ev_old["latest_display"], "2026-11-26 15:00")
            self.assertEqual(ev_old["latest_days_ago"], 15)

        # 3) 168h boundary alignment on the 7th calendar day (2026-12-04):
        #    a) 2026-12-04 09:05 CST = 180.0h ago (> 168h) -> allowed, NEVER contradictory "7 天前，超过 7 天放行"!
        obs_180h = {
            "state": "records",
            "evidence": "test",
            "lookup_completed": True,
            "records": [{"greeting_at": "2026-12-04 09:05:00+08:00"}],
            "records_complete": True,
        }
        ev_180h = coworker_progress.evaluate(obs_180h, at=at, threshold_days=7)
        self.assertTrue(ev_180h["may_continue"])
        self.assertNotIn("7 天前，超过 7 天放行", ev_180h["reason_zh"])
        self.assertIn("180 小时", ev_180h["reason_zh"])
        self.assertIn("168 小时", ev_180h["reason_zh"])

        #    b) 2026-12-04 22:05 CST = 167.0h ago (<= 168h) -> skipped, clearly states < 168h!
        obs_167h = {
            "state": "records",
            "evidence": "test",
            "lookup_completed": True,
            "records": [{"greeting_at": "2026-12-04 22:05:00+08:00"}],
            "records_complete": True,
        }
        ev_167h = coworker_progress.evaluate(obs_167h, at=at, threshold_days=7)
        self.assertTrue(ev_167h["skip"])
        self.assertIn("167 小时前", ev_167h["reason_zh"])
        self.assertIn("未满 7 天/168 小时", ev_167h["reason_zh"])


if __name__ == "__main__":
    unittest.main()
