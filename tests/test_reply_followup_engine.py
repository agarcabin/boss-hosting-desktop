"""Comprehensive unit tests for Tasks 1-4:
1. Auto-exchange WeChat -> Phone -> Resume after fallback/unknown/WeChat-guidance replies + UIA modal confirmation.
2. Full chat history scroll-up scraping, chronological dedup merge, multi-type card extraction, unconditional upload.
3. Follow-up reply engine (3-state sidebar parsing, date range boundaries, [送达] read-only backfill dedup,
   peer-read gentle follow-up with anti-repeat guardrails, IPC methods, progress events, stop & CAPTCHA freeze).
4. Follow-up config persistence & scheduling (after-greeting trigger + daily HH:MM dedup & busy queuing).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from adapters import boss_electron as be
import anomaly_monitor as am
import config_provider as cfg_mod
import electron_auto_reply as ear
import followup_reply as fr
from hosting_sidecar.server import SidecarServer
from platform_client import PlatformClient, PlatformClientError
from secrets_dpapi import InMemoryMockCipher, SecretsStore
from test_beta11_auto_reply_identity import Node, Walker

CN_TZ = timezone(timedelta(hours=8))
TEST_TOKEN = "a" * 64


def _make_provider(tmp: Path) -> cfg_mod.LocalDesktopConfigProvider:
    return cfg_mod.LocalDesktopConfigProvider(
        configs_root=tmp / "configs",
        settings_file=tmp / "settings.json",
        secrets_store=SecretsStore(path=tmp / "secrets.dpapi", cipher=InMemoryMockCipher()),
    )


class _FakeScrollPattern:
    def __init__(self, initial_percent: float = 100.0, scrollable: bool = True, on_scroll=None):
        self.CurrentVerticalScrollPercent = float(initial_percent)
        self.CurrentVerticallyScrollable = bool(scrollable)
        self.history: list[tuple[str, float]] = []
        self._on_scroll = on_scroll

    def Scroll(self, horizontal: int, vertical: int) -> None:
        if vertical == 0:  # LargeDecrement (scroll up)
            self.CurrentVerticalScrollPercent = max(0.0, self.CurrentVerticalScrollPercent - 50.0)
        elif vertical == 4:  # LargeIncrement (scroll down)
            self.CurrentVerticalScrollPercent = min(100.0, self.CurrentVerticalScrollPercent + 50.0)
        self.history.append(("Scroll", self.CurrentVerticalScrollPercent))
        if self._on_scroll:
            self._on_scroll(self.CurrentVerticalScrollPercent)

    def SetScrollPercent(self, horizontal: float, vertical: float) -> None:
        self.CurrentVerticalScrollPercent = max(0.0, min(100.0, float(vertical)))
        self.history.append(("SetScrollPercent", self.CurrentVerticalScrollPercent))
        if self._on_scroll:
            self._on_scroll(self.CurrentVerticalScrollPercent)


class _FakeInvokePattern:
    def __init__(self, callback):
        self._cb = callback

    def Invoke(self):
        self._cb()


class _FakePlatform:
    def __init__(self, *, kb_responder=None):
        self.is_authenticated = True
        self.offline_mode = False
        self.is_guest = False
        self.base_url = "https://platform.example.test"
        self.access_token = "tok-test"
        self.user = {"id": 1, "username": "test_user", "role": "recruiter", "is_active": True}
        self.active_mapping = {
            "company_id": 101,
            "job_id": 201,
            "boss_published_title": "装配普工",
            "job_title": "装配普工",
            "reply_enabled": True,
            "auto_reply": True,
        }
        self._daily_mappings = [dict(self.active_mapping)]
        self._kb_responder = kb_responder
        self.chat_ingests: list[dict] = []
        self.unanswered_reports: list[dict] = []
        self._local_job_configs: list[dict] = []

    def can_use_cloud_rag(self) -> bool:
        return True

    def can_use_cloud_ai(self) -> bool:
        return True

    def daily_mappings_list(self) -> list[dict]:
        return list(self._daily_mappings)

    def reply_session_stamp(self) -> tuple[str, int]:
        return "owner-test", 1

    def candidate_name_scope(self) -> str:
        return "owner-test"

    def chat_archive_scope(self) -> str:
        return ""

    def query_knowledge(self, question: str, **kwargs) -> dict:
        if self._kb_responder is not None:
            return self._kb_responder(question, **kwargs)
        return {
            "reply": "白班为主，包吃住，月薪6000左右",
            "sources": [{"library": "jobs", "visibility": "public", "track": "external"}],
            "needs_verification": False,
        }

    def ingest_chat(self, candidate_name: str, messages: list[dict], **kwargs) -> dict:
        self.chat_ingests.append({
            "candidate_name": candidate_name,
            "messages": list(messages),
            **kwargs,
        })
        return {"ok": True, "queued": False, "ingested": len(messages)}

    def report_unanswered_question(self, question_text: str, **kwargs) -> dict:
        self.unanswered_reports.append({"question_text": question_text, **kwargs})
        return {"ok": True, "queued": False}

    def save_local_job_configs(self, items, active_title=None) -> None:
        self._local_job_configs = list(items)

    def submit_error_report(self, payload: dict) -> dict:
        return {"ok": True}


class _ScriptedBossAdapter:
    """Deterministic fake BossElectronAdapter supporting multi-page chat lists, full-history scrolling,
    reply sending, and WeChat/phone/resume exchange actions.
    """

    def __init__(self, pages: list[list[dict]], dialogs_by_conv: dict[str, dict]):
        self.pages = pages
        self.page_index = 0
        self.dialogs_by_conv = dialogs_by_conv
        self.current_conv_id: str | None = None
        self.sent_batches: list[tuple[str, list[str]]] = []
        self.exchange_calls: list[tuple[str, str]] = []
        self.exchange_behavior: dict[str, dict] = {}
        self.opened_conv_ids: list[str] = []
        self.security_alert_active = False
        self.on_open_hook = None
        self.bound_window = None
        self.bound_layers = None

    def detect_state(self, **_kw) -> dict:
        if self.security_alert_active:
            return {
                "state": "security_verification",
                "security_hits": ["安全验证"],
                "documents": [{"url": "https://www.zhipin.com/web/user/safe/verify", "name": "安全验证"}],
                "window": {"hwnd": 1},
            }
        return {"state": "workbench_ready", "active_module": "chat", "documents": [], "window": {"hwnd": 1}}

    def detect_boss_app_error_window(self):
        return None

    def read_bound_native_account_id(self) -> str:
        return "acc-001"

    def read_unread_chat_badge(self, **_kw) -> int:
        return sum(1 for r in self.pages[self.page_index] if r.get("is_unread"))

    def ensure_chat_page(self, **_kw) -> dict:
        return {"ok": True, "navigated": False, "previous_module": "chat", "active_module": "chat"}

    def reset_chat_conversation_list_top(self, **_kw) -> bool:
        self.page_index = 0
        return True

    def scroll_chat_conversation_list(self, *, direction: str = "down", **_kw) -> dict:
        if direction == "down" and self.page_index + 1 < len(self.pages):
            self.page_index += 1
            return {"ok": True, "moved": True, "at_end": False}
        return {"ok": True, "moved": False, "at_end": True}

    def scan_chat_conversations(self, **_kw) -> list[dict]:
        return [dict(r) for r in self.pages[self.page_index]]

    def open_chat_conversation(self, item: dict, **_kw) -> dict:
        cid = str(item.get("conversation_id") or "")
        self.current_conv_id = cid
        self.opened_conv_ids.append(cid)
        if self.on_open_hook:
            self.on_open_hook(cid)
        dlg = self.dialogs_by_conv.get(cid)
        if not dlg:
            return {"ok": False, "reason": "conversation_not_opened"}
        return dict(dlg)

    def read_current_chat_dialog(self, **_kw) -> dict:
        if self.current_conv_id and self.current_conv_id in self.dialogs_by_conv:
            return dict(self.dialogs_by_conv[self.current_conv_id])
        return {"ok": False, "reason": "no_open_chat_dialog"}

    def read_full_chat_dialog(self, **_kw) -> dict:
        return self.read_current_chat_dialog(**_kw)

    def send_chat_reply_segments(self, segments: list[str], **kwargs) -> dict:
        cid = self.current_conv_id or str(kwargs.get("expected_conversation_id") or "")
        if kwargs.get("cancel_check_fn") and kwargs["cancel_check_fn"]():
            return {"ok": False, "cancelled": True, "reason": "cancelled:requested", "sent_texts": []}
        if kwargs.get("safety_check_fn") and kwargs["safety_check_fn"]() is not None:
            return {"ok": False, "frozen": True, "reason": "anomaly:human_verification_required", "sent_texts": []}
        self.sent_batches.append((cid, list(segments)))
        dlg = self.dialogs_by_conv.get(cid)
        if dlg is not None:
            msgs = list(dlg.get("messages") or [])
            all_msgs = list(dlg.get("all_messages") or msgs)
            for seg in segments:
                entry = {"id": f"sent-{len(msgs)}", "role": "recruiter", "text": seg, "kind": "text"}
                msgs.append(entry)
                all_msgs.append(entry)
            dlg["messages"] = msgs
            dlg["all_messages"] = all_msgs
        return {"ok": True, "reason": "sent", "sent_texts": list(segments), "text": " ".join(segments)}

    def request_chat_exchange(self, kind: str, **kwargs) -> dict:
        cid = self.current_conv_id or str(kwargs.get("expected_conversation_id") or "")
        self.exchange_calls.append((cid, kind))
        if kind in self.exchange_behavior:
            res = dict(self.exchange_behavior[kind])
            res.setdefault("kind", kind)
            return res
        return {
            "ok": True,
            "state": "exchange_sent",
            "kind": kind,
            "label": {"wechat": "换微信", "phone": "换电话", "resume": "求简历"}[kind],
            "route": "uia_invoke_d0",
            "confirm_route": "uia_invoke_d0",
            "confirmed_dialog": True,
            "receipt_observed": True,
            "reason": "exchange_confirmed",
        }


def _make_dialog(
    conv_id: str,
    candidate_name: str,
    job_title: str,
    messages: list[dict],
    *,
    draft: str = "",
    closed: bool = False,
    all_messages: list[dict] | None = None,
) -> dict:
    return {
        "ok": True,
        "reason": "ok",
        "conversation_id": conv_id,
        "native_conversation_id": conv_id,
        "selected_row_id": conv_id,
        "native_account_id": "acc-001",
        "candidate_name": candidate_name,
        "source_candidate_name": candidate_name,
        "source_name_masked": False,
        "job_title": job_title,
        "source_job_title": job_title,
        "observed_at": "2026-12-18T17:45:00+08:00",
        "closed": closed,
        "draft": draft,
        "messages": list(messages),
        "all_messages": list(all_messages if all_messages is not None else messages),
        "archive_messages": list(all_messages if all_messages is not None else messages),
        "chat_diagnostics": {"same_header_identity_count": 1},
    }


class ManualCooldownTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.now = 1000
        self.rows = [dict(conversation_id=cid, native_conversation_id=cid, candidate_name=name,
                          job_title="装配普工", is_unread=True, is_selected=False, unread_count=1)
                     for cid, name in [("boss-conv-a001", "甲示例"), ("boss-conv-b002", "乙示例")]]
        self.a, self.b = [r["conversation_id"] for r in self.rows]
        self.dialogs = {r["conversation_id"]: _make_dialog(r["conversation_id"], r["candidate_name"],
                        "装配普工", [{"id":"m1", "role":"candidate", "kind":"text", "text":"我超了"}])
                        for r in self.rows}
        self.boss = _ScriptedBossAdapter([self.rows], self.dialogs)
        self.ctrl = ear.ElectronAutoReplyController(
            boss_adapter=self.boss, anomaly_monitor=am.AnomalyMonitor(boss_adapter=self.boss, db_path=root / "a.db"),
            platform_client=_FakePlatform(), config_provider=_make_provider(root),
            reply_db_path=root / "reply.sqlite3", reply_prefs_root=root, sleep_fn=lambda _: None,
            monotonic_fn=lambda: self.now,
            clock_fn=lambda: datetime(2026, 12, 24, tzinfo=timezone.utc) + timedelta(seconds=self.now))

    def test_unmapped_unread_does_not_consume_open_budget(self):
        self.rows[0]["job_title"] = "未绑定岗位"
        self.ctrl.process_unread_round(max_conversations=1)
        self.assertNotIn(self.a, self.boss.opened_conv_ids)
        self.assertIn(self.b, self.boss.opened_conv_ids)
        self.assertTrue(self.rows[0]["is_unread"])

    def test_technical_retry_cap_and_receipt_guard(self):
        d = self.dialogs[self.a]
        for _ in range(self.ctrl._pending_retry_max_attempts):
            self.ctrl._record_pending_retry_conversation(self.a, candidate_name="甲示例", job_title="装配普工",
                question_summary="", reason="chat_editor_write_failed", name_source=d)
        self.assertEqual(self.ctrl._stats["handoffs"], 1)
        with self.ctrl._open_store().db() as db:
            self.assertIn("补回已达上限", db.execute("SELECT reason FROM handoffs").fetchone()[0])
        self.assertNotIn(self.a, self.ctrl._pending_retry_conversations)
        self.assertTrue(self.ctrl._exhausted_turns)
        self.ctrl._uncertain_inbound.add(self.ctrl._inbound_key(d))
        changed = dict(d, selected_row_id="other", messages=d["messages"] + [dict(role="recruiter", text="第一段")])
        self.assertTrue(self.ctrl._receipt_locked(changed, "other-fingerprint"))
        self.assertFalse(self.ctrl._receipt_locked(self.dialogs[self.b], "other-fingerprint"))

    def _reminder_reader(self):
        from hosting_sidecar.server import SidecarServer
        server = SidecarServer.__new__(SidecarServer)
        server.reply_db_path = self.ctrl.reply_db_path
        server._reply_takeover_cleared_at = lambda *_: 0
        return server, self.ctrl._business_record_owner("owner-test", None)

    def test_skipped_handoff_visible_deduplicated_and_scoped(self):
        self.rows[0].update(job_title="未绑定岗位", preview="原消息")
        self.ctrl.process_unread_round(max_conversations=1)
        server, owner = self._reminder_reader()
        def visible(scope=owner):
            return server._read_reply_takeovers(scope, preferences={})["handoffs"]
        self.assertEqual(visible("other"), [])
        self.assertEqual(len(visible()), 1)
        self.assertIn("未映射", visible()[0]["reason"])
        self.assertEqual(visible()[0]["candidate_name"], "甲示例")
        self.assertEqual(visible()[0]["source"], "未绑定岗位")
        self.assertNotIn("原消息", str(visible()))
        self.assertEqual(self.boss.opened_conv_ids, [self.b])
        self.assertEqual(server._clear_reply_handoffs_in_db(owner, cleared_at_ts=time.time()), 1)
        self.ctrl._skip_handoff_turns.clear()
        self.ctrl.process_unread_round(max_conversations=1)
        self.assertEqual(visible(), [])
        self.rows[0]["preview"] = "新消息"
        self.ctrl.process_unread_round(max_conversations=1)
        self.assertEqual(len(visible()), 1)
        self.assertEqual(self.ctrl._stats["handoffs"], 2)

    def test_missing_job_and_ambiguous_identity_are_separate_reminders(self):
        self.rows[0]["job_title"] = ""
        self.rows[1].update(identity_ambiguous=True, candidate_name="甲示例")
        result = self.ctrl.process_unread_round(max_conversations=2)
        self.assertEqual([o["action"] for o in result["outcomes"]], ["skipped", "skipped"])
        self.assertEqual(self.boss.opened_conv_ids, [])
        server, owner = self._reminder_reader()
        entries = server._read_reply_takeovers(owner, preferences={})["handoffs"]
        self.assertEqual(len(entries), 2)
        self.assertEqual(sorted(e["candidate_name"] for e in entries), ["", "甲示例"])

    def test_reminder_failure_still_advances_unread_round(self):
        self.rows[0]["job_title"] = "未绑定岗位"
        def locked(*_):
            raise OSError("locked")
        self.ctrl._write_skip_handoff = locked
        self.ctrl.process_unread_round(max_conversations=1)
        self.assertEqual(self.boss.opened_conv_ids, [self.b])
        self.assertTrue(self.rows[0]["is_unread"])
        self.assertEqual(self.ctrl._stats["handoffs"], 0)

    def test_retained_badge_counts_only_unopened_job_skips(self):
        self.rows[0].update(job_title="示例停用岗位", unread_count=3)
        platform = self.ctrl.platform_client
        platform._daily_mappings.append(dict(platform.active_mapping, job_id=202,
            boss_published_title="示例停用岗位", auto_reply=False, reply_enabled=False))
        result = self.ctrl.process_unread_round(trigger="after_candidate", max_conversations=1)
        self.assertEqual(result["outcomes"][0]["reason"], "reply_disabled")
        self.assertEqual((result["retained_job_badge"], result["replied_count"]), (1, 1))
        self.assertEqual(self.boss.opened_conv_ids, [self.b])
        self.assertTrue(self.rows[0]["is_unread"])
        self.assertEqual(self.ctrl._stats["handoffs"], 0)
        # A message counter and a conversation counter can have different units.
        self.assertEqual(self.ctrl._retained_job_badge(4, self.rows, [self.rows[0]]), 3)
        self.assertEqual(self.ctrl._retained_job_badge(5, self.rows, [self.rows[0]]), 0)

    def test_closed_and_unmapped_jobs_leave_unread_without_opening(self):
        self.rows[0]["job_title"] = "示例关闭岗位"
        self.rows[1]["job_title"] = "示例未绑定岗位"
        self.ctrl.boss_job_recruiting_status = lambda title: title != "示例关闭岗位"
        result = self.ctrl.process_unread_round(trigger="after_candidate")
        self.assertEqual([item["reason"] for item in result["outcomes"]], ["job_closed", "job_not_mapped"])
        self.assertEqual(result["retained_job_badge"], 2)
        self.assertEqual(self.boss.opened_conv_ids, [])

    def test_disabled_replies_and_old_session_do_not_create_reminders(self):
        self.ctrl.platform_client._daily_mappings[0].update(reply_enabled=False, auto_reply=False)
        self.ctrl.process_unread_round(max_conversations=2)
        self.assertEqual(self.boss.opened_conv_ids, [])
        self.ctrl._queue_skipped_handoff(self.rows[0], ("owner-test", 0), "job_not_mapped")
        self.assertEqual(self.ctrl._stats["handoffs"], 0)

    def test_unconfirmed_receipt_and_unsafe_answer_only_remind_once(self):
        session = self.ctrl._platform_reply_session()
        for reason in ("already_replied_turn", "human_draft_present", "latest_message_not_candidate",
                       "message_recalled", "manual_cooldown", "conversation_closed"):
            self.ctrl._review_skipped_result(self.rows[0], session, dict(action="skipped", reason=reason))
        self.assertEqual(self.ctrl._stats["handoffs"], 0)
        self.ctrl._review_skipped_result(self.rows[0], session, dict(action="unconfirmed"))
        self.ctrl._review_skipped_result(self.rows[0], session,
                                         dict(action="skipped", reason="pending_receipt_verification"))
        self.ctrl._review_skipped_result(self.rows[1], session, dict(action="skipped", reason="reply_policy_blocked"))
        server, owner = self._reminder_reader()
        entries = server._flatten_takeovers(server._read_reply_takeovers(owner, preferences={}))
        self.assertEqual(self.ctrl._stats["handoffs"], 2)
        self.assertEqual(len(entries), 2)
        self.assertTrue(any("回执" in e["reason"] and e["candidate_name"] == "甲示例" for e in entries))
        self.assertTrue(any("安全发送" in e["reason"] and e["candidate_name"] == "乙示例" for e in entries))

    def test_force_preview_never_adds_a_skip_reminder(self):
        self.boss.opened_conv_ids.append(self.a)
        self.boss.read_current_chat_dialog = lambda **kw: dict(self.dialogs[self.a], job_title="未绑定岗位")
        result = self.ctrl.force_reply_current_dialog(preview_only=True)
        self.assertEqual(result["action"], "skipped")
        self.assertEqual(self.ctrl._stats["handoffs"], 0)
        result = self.ctrl.force_reply_current_dialog(preview_only=False)
        self.assertEqual(result["action"], "skipped")
        self.assertEqual(self.ctrl._stats["handoffs"], 1)

    def test_resume_read_thread_without_blocking_others(self):
        d = self.dialogs[self.a]
        d["all_messages"].insert(0, dict(native_id="manual1", role="recruiter", text="我来安排",
                                         sent_at=self.ctrl._clock().isoformat()))
        self.ctrl.process_unread_round()
        self.assertTrue(self.ctrl.manual_cooling(d))
        self.assertEqual([c for c, _ in self.boss.sent_batches], [self.b])
        for row in self.rows:
            row["is_unread"] = False
        self.now += 29
        self.ctrl.process_unread_round()
        self.assertEqual(len(self.boss.sent_batches), 1)
        self.now += 1
        self.ctrl.process_unread_round()
        self.assertEqual([c for c, _ in self.boss.sent_batches], [self.b, self.a])
        self.assertFalse(self.ctrl.manual_cooling(d))

    def test_rebind_only_after_three_distinct_editor_failures(self):
        failure = {"ok":False, "reason":"chat_editor_write_failed"}
        with patch.object(self.boss, "invalidate_operation_session", create=True) as reset:
            for cid in (self.a, self.a, self.b):
                self.ctrl._track_delivery(self.dialogs[cid], failure)
            reset.assert_not_called()
            self.ctrl._track_delivery({**self.dialogs[self.b], "native_conversation_id":"boss-conv-c003"}, failure)
            reset.assert_called_once()
            self.assertEqual(self.boss.sent_batches, [])

    def test_repeat_manual_renews_but_history_and_auto_do_not(self):
        d = self.dialogs[self.a]
        observe = lambda: self.ctrl._observe_manual_turn(d, lambda text, mid: mid == "auto")
        d["all_messages"].append(dict(native_id="old", role="recruiter", text="旧消息",
                                      sent_at="2026-12-01T00:00:00Z"))
        observe()
        self.assertFalse(self.ctrl.manual_cooling(d))
        d["all_messages"].append(dict(native_id="auto", role="recruiter", text="自动回复"))
        observe()
        self.assertFalse(self.ctrl.manual_cooling(d))
        for mid in ("human1", "human2"):
            d["all_messages"].append(dict(native_id=mid, role="recruiter", text="等一下"))
            observe()
            self.now += 20
            observe()
            self.assertTrue(self.ctrl.manual_cooling(d))
            self.assertFalse(self.ctrl.manual_cooling({**d, "native_account_id":"other"}))
        self.now += 10
        self.assertFalse(self.ctrl.manual_cooling(d))


class Task1AutoExchangeTests(unittest.TestCase):
    def test_exchange_trigger_rules_fallback_unknown_and_wechat_guidance(self):
        # Fallback reply triggers
        self.assertEqual(ear.evaluate_exchange_trigger("这块我先确认一下", {"needs_verification": True}), (True, "fallback_reply"))
        # Unknown question / salesperson handoff triggers
        self.assertEqual(ear.evaluate_exchange_trigger("这个细节我让业务员联系您详细说明", {}), (True, "unknown_question"))
        self.assertEqual(ear.evaluate_exchange_trigger("具体安排我先跟经理核实一下，核实好再回复您", {}), (True, "unknown_question"))
        self.assertEqual(ear.evaluate_exchange_trigger("普通话术", {"rag_miss": True}), (True, "unknown_question"))
        # WeChat guidance phrases (dual guard: structured + keywords)
        for phrase in (
            "方便的话加微聊一下",
            "可以加微信我把定位发您",
            "要不咱们换微信沟通",
            "方便留个微信号吗",
            "加个绿泡泡发微信给您",
            "方便发定位和资料给您参考",
            "加个vx详细说",
        ):
            triggered, reason = ear.evaluate_exchange_trigger(phrase, {})
            self.assertTrue(triggered, f"Expected trigger for: {phrase}")
            self.assertEqual(reason, "wechat_guidance")
        self.assertEqual(ear.evaluate_exchange_trigger("好的", {"wechat_guided": True}), (True, "wechat_guidance"))
        # Non-guidance & contact-received ack must NOT trigger
        self.assertEqual(ear.evaluate_exchange_trigger("这个岗位白班为主，包吃住", {}), (False, ""))
        self.assertEqual(ear.evaluate_exchange_trigger("收到，那我们在v上继续联系", {}), (False, ""))

    def test_candidate_says_over_limit_gets_closing_without_exchange(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conv_id = "boss-conv-ladder001"
            dlg = _make_dialog(
                conv_id,
                "甲示例",
                "装配普工",
                [{"id": "r1", "role": "recruiter", "text": "您方便说下大概年龄吗？", "kind": "text"},
                 {"id": "r2", "role": "recruiter", "text": "方便加个微信？发您岗位详情看看", "kind": "text"},
                 {"id": "r3", "role": "system", "text": "请求交换微信已发送", "kind": "system"},
                 {"id": "m1", "role": "candidate", "text": "我超了", "kind": "text"}],
            )
            row = {
                "conversation_id": conv_id,
                "native_conversation_id": conv_id,
                "candidate_name": "甲示例",
                "job_title": "装配普工",
                "is_unread": True,
                "is_selected": False,
                "unread_count": 1,
                "date": "17:42",
                "preview": "我超了",
            }
            boss = _ScriptedBossAdapter([[row]], {conv_id: dlg})
            def _kb(*args, **kwargs):
                self.fail("closing should not request a knowledge fallback")

            platform = _FakePlatform(kb_responder=_kb)
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3"),
                platform_client=platform,
                config_provider=_make_provider(root),
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                sleep_fn=lambda _s: None,
            )

            result = ctrl.process_unread_round(trigger="test")
            self.assertEqual(result["replied_count"], 1, result)
            self.assertFalse(result["outcomes"][0]["needs_verification"])
            self.assertIn("祝您一切顺利", result["outcomes"][0]["reply_text"])
            self.assertEqual(boss.exchange_calls, [])

    def test_auto_reply_triggers_exchange_ladder_wechat_phone_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conv_id = "boss-conv-ladder001"
            dlg = _make_dialog(
                conv_id,
                "甲示例",
                "装配普工",
                [{"id": "m1", "role": "candidate", "text": "这个厂区体检费报销吗？", "kind": "text"}],
            )
            row = {
                "conversation_id": conv_id,
                "native_conversation_id": conv_id,
                "candidate_name": "甲示例",
                "job_title": "装配普工",
                "is_unread": True,
                "is_selected": False,
                "unread_count": 1,
                "date": "17:42",
                "preview": "这个厂区体检费报销吗？",
            }
            boss = _ScriptedBossAdapter([[row]], {conv_id: dlg})
            kb_stage = {"idx": 0}

            def _kb(_q, **_kw):
                idx = kb_stage["idx"]
                kb_stage["idx"] += 1
                if idx == 0:
                    # 1st turn: fallback reply (needs_verification=True) -> WeChat
                    return {"needs_verification": True, "sources": []}
                if idx == 1:
                    # 2nd turn: WeChat guidance phrase -> Phone
                    return {"reply": "方便的话加个绿泡泡，方便发定位和资料给您", "sources": [{"visibility": "public"}], "needs_verification": False}
                # 3rd turn: unknown/salesperson wording -> Resume
                return {"reply": "这块我先跟经理确认清楚后再给您答复", "sources": [], "needs_verification": False}

            platform = _FakePlatform(kb_responder=_kb)
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3"),
                platform_client=platform,
                config_provider=_make_provider(root),
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                sleep_fn=lambda _s: None,
            )

            # Turn 1 -> wechat
            r1 = ctrl.process_unread_round(trigger="test")
            self.assertEqual(r1["replied_count"], 1)
            self.assertEqual(r1["outcomes"][0]["exchange"]["kind"], "wechat")
            self.assertTrue(r1["outcomes"][0]["exchange"]["ok"])

            # Turn 2 -> phone
            boss.dialogs_by_conv[conv_id]["messages"].append(
                {"id": "m2", "role": "candidate", "text": "发个地址看看", "kind": "text"}
            )
            r2 = ctrl.process_unread_round(trigger="test")
            self.assertEqual(r2["replied_count"], 1)
            self.assertEqual(r2["outcomes"][0]["exchange"]["kind"], "phone")
            self.assertTrue(r2["outcomes"][0]["exchange"]["ok"])

            # Turn 3 -> resume
            boss.dialogs_by_conv[conv_id]["messages"].append(
                {"id": "m3", "role": "candidate", "text": "夜班补贴怎么算", "kind": "text"}
            )
            r3 = ctrl.process_unread_round(trigger="test")
            self.assertEqual(r3["replied_count"], 1)
            self.assertEqual(r3["outcomes"][0]["exchange"]["kind"], "resume")
            self.assertTrue(r3["outcomes"][0]["exchange"]["ok"])

            # Turn 4 -> exhausted, no more clicks
            boss.dialogs_by_conv[conv_id]["messages"].append(
                {"id": "m4", "role": "candidate", "text": "还有加班吗", "kind": "text"}
            )
            r4 = ctrl.process_unread_round(trigger="test")
            self.assertEqual(r4["replied_count"], 1)
            self.assertEqual(r4["outcomes"][0]["exchange"]["state"], "exhausted")
            self.assertEqual(boss.exchange_calls, [(conv_id, "wechat"), (conv_id, "phone"), (conv_id, "resume")])

    def test_disabled_wechat_auto_escalates_to_phone_and_logs_errors_explicitly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conv_id = "boss-conv-esc001"
            dlg = _make_dialog(
                conv_id,
                "乙示例",
                "装配普工",
                [{"id": "m1", "role": "candidate", "text": "有班车吗", "kind": "text"}],
            )
            boss = _ScriptedBossAdapter([[]], {conv_id: dlg})
            boss.current_conv_id = conv_id
            boss.exchange_behavior["wechat"] = {
                "ok": False,
                "state": "disabled",
                "disabled": True,
                "reason": "toolbar_target_disabled",
            }
            logs: list[tuple[str, str]] = []
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3"),
                platform_client=_FakePlatform(),
                config_provider=_make_provider(root),
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                on_log=lambda lvl, msg: logs.append((lvl, msg)),
                sleep_fn=lambda _s: None,
            )

            ex = ctrl.maybe_request_contact_exchange(
                dialog=dlg,
                conv_id=conv_id,
                reply_text="可以加微信发定位和资料给您",
                gen_result={},
                candidate_name="乙示例",
                job_title="装配普工",
                native_identity=be._chat_native_expectations(dlg),
            )
            self.assertTrue(ex["ok"])
            self.assertEqual(ex["kind"], "phone")
            self.assertEqual(boss.exchange_calls, [(conv_id, "wechat"), (conv_id, "phone")])

            # Now simulate explicit failure on resume (no silent swallow)
            boss.exchange_behavior["resume"] = {
                "ok": False,
                "state": "error",
                "reason": "exchange_confirm_unavailable:resume",
            }
            ex2 = ctrl.maybe_request_contact_exchange(
                dialog=dlg,
                conv_id=conv_id,
                reply_text="这块我先跟经理核实一下",
                gen_result={"needs_verification": True},
                candidate_name="乙示例",
                job_title="装配普工",
                native_identity=be._chat_native_expectations(dlg),
            )
            self.assertFalse(ex2["ok"])
            self.assertEqual(ex2["state"], "error")
            self.assertEqual(ex2["reason"], "exchange_confirm_unavailable:resume")
            self.assertTrue(any(lvl == "warning" and "失败" in msg for lvl, msg in logs))

    def test_uia_exchange_button_extraction_excludes_bubbles_and_confirms_modal(self):
        modal_state = {"open": False, "confirmed": False}

        def _click_wechat():
            modal_state["open"] = True

        def _click_confirm():
            modal_state["confirmed"] = True
            modal_state["open"] = False

        def _build_doc():
            walker = Walker()
            toolbar_wx = Node(
                be.CT_BUTTON,
                name="换微信 12",
                class_name="btn-exchange-wechat",
                bounds={"x": 620, "y": 44, "width": 76, "height": 28},
            )
            toolbar_wx.GetCurrentPattern = lambda pid: _FakeInvokePattern(_click_wechat) if pid == be.PAT_INVOKE else None
            toolbar_phone = Node(
                be.CT_BUTTON,
                name="换电话",
                class_name="btn-exchange-phone disabled",
                bounds={"x": 530, "y": 44, "width": 70, "height": 28},
            )
            bubble_wx = Node(
                be.CT_GROUP,
                class_name="message-item item-friend",
                bounds={"x": 420, "y": 240, "width": 200, "height": 40},
                children=[
                    Node(be.CT_TEXT, name="换微信", bounds={"x": 430, "y": 248, "width": 80, "height": 20}),
                ],
            )
            children = [
                Node(be.CT_TEXT, name="丙示例", class_name="name-box", bounds={"x": 420, "y": 40, "width": 90, "height": 28}),
                Node(be.CT_TEXT, name="装配普工", class_name="position-name", bounds={"x": 420, "y": 72, "width": 120, "height": 24}),
                toolbar_phone,
                toolbar_wx,
                bubble_wx,
                Node(be.CT_EDIT, class_name="boss-chat-editor-input", bounds={"x": 400, "y": 640, "width": 600, "height": 100}),
            ]
            if modal_state["open"]:
                confirm_btn = Node(
                    be.CT_BUTTON,
                    name="确定",
                    bounds={"x": 650, "y": 430, "width": 70, "height": 32},
                )
                confirm_btn.GetCurrentPattern = lambda pid: _FakeInvokePattern(_click_confirm) if pid == be.PAT_INVOKE else None
                children.append(
                    Node(
                        be.CT_GROUP,
                        class_name="boss-dialog-modal",
                        bounds={"x": 480, "y": 320, "width": 300, "height": 160},
                        children=[
                            Node(be.CT_TEXT, name="确定与对方交换微信吗？", bounds={"x": 510, "y": 350, "width": 220, "height": 28}),
                            confirm_btn,
                        ],
                    )
                )
            doc = walker.link(Node(be.CT_DOCUMENT, children=children, bounds={"x": 0, "y": 0, "width": 1100, "height": 800}))
            return doc, walker

        doc0, walker0 = _build_doc()
        buttons = be.extract_chat_exchange_buttons(doc0, walker=walker0)
        self.assertIn("wechat", buttons)
        self.assertTrue(buttons["wechat"]["enabled"])
        self.assertEqual(buttons["wechat"]["label"], "换微信 12")
        self.assertIn("phone", buttons)
        self.assertFalse(buttons["phone"]["enabled"])  # class="disabled" detected!

        adapter = be.BossElectronAdapter()
        adapter._sleep = lambda _s: None
        adapter._resolve_walker = lambda w=None: _build_doc()[1]

        def _fake_find_doc():
            d, _ = _build_doc()
            return d

        adapter._find_chat_document = _fake_find_doc
        adapter.read_bound_native_account_id = lambda: "acc-001"
        selected_rows = [{
            "is_selected": True,
            "conversation_id": "boss-conv-modal1",
            "native_conversation_id": "boss-conv-modal1",
            "candidate_name": "丙示例",
            "job_title": "装配普工",
        }]
        with patch.object(be, "extract_chat_conversations", return_value=selected_rows):
            res = adapter.request_chat_exchange("wechat", confirm_timeout_s=1.0, poll_interval_s=0.05)
        self.assertTrue(res["ok"])
        self.assertEqual(res["state"], "exchange_sent")
        self.assertTrue(res["confirmed_dialog"])
        self.assertTrue(modal_state["confirmed"])
        self.assertFalse(modal_state["open"])


class Task2FullHistoryAndUploadTests(unittest.TestCase):
    def test_scroll_up_full_history_chronological_merge_preserves_repeated_turns(self):
        # 3 overlapping frames (bottom -> mid -> top), with "好的" appearing legitimately twice at different turns
        pages = [
            # pct=0.0 (oldest)
            [
                {"id": "a1", "role": "candidate", "text": "您好，工资怎么算", "kind": "text", "sent_at_text": "昨天 10:00"},
                {"id": "a2", "role": "recruiter", "text": "24元每小时", "kind": "text", "sent_at_text": "昨天 10:01"},
                {"id": "a3", "role": "candidate", "text": "好的", "kind": "text", "sent_at_text": "昨天 10:02"},
            ],
            # pct=50.0 (middle, overlaps a3)
            [
                {"id": "b1", "role": "candidate", "text": "好的", "kind": "text", "sent_at_text": "昨天 10:02"},
                {"id": "b2", "role": "recruiter", "text": "包吃住，白班为主", "kind": "text", "sent_at_text": "昨天 10:05"},
                {"id": "b3", "role": "candidate", "text": "什么时候面试", "kind": "text", "sent_at_text": "昨天 10:06"},
            ],
            # pct=100.0 (latest/bottom, overlaps b3 and has a SECOND distinct "好的")
            [
                {"id": "c1", "role": "candidate", "text": "什么时候面试", "kind": "text", "sent_at_text": "昨天 10:06"},
                {"id": "c2", "role": "recruiter", "text": "明天上午10点", "kind": "text", "sent_at_text": "今天 09:00"},
                {"id": "c3", "role": "candidate", "text": "好的", "kind": "text", "sent_at_text": "今天 09:05"},
            ],
        ]
        scroller = _FakeScrollPattern(initial_percent=100.0, scrollable=True)

        class _TranscriptNode:
            def GetCurrentPattern(self, pid):
                return scroller if pid == be.PAT_SCROLL else None

        transcript_node = _TranscriptNode()
        adapter = be.BossElectronAdapter()
        adapter._sleep = lambda _s: None

        def _read_cur(**_kw):
            pct = scroller.CurrentVerticalScrollPercent
            idx = 0 if pct <= 10.0 else (1 if pct <= 60.0 else 2)
            dlg = _make_dialog("boss-conv-scroll1", "丁示例", "装配普工", pages[idx])
            dlg["_transcript_node"] = transcript_node
            return dlg

        adapter.read_current_chat_dialog = _read_cur
        full = adapter.read_full_chat_dialog(max_scroll_steps=6, scroll_pause_s=0.0)
        self.assertTrue(full["ok"])
        self.assertTrue(full["history_scrolled"])
        texts = [m["text"] for m in full["messages"]]
        self.assertEqual(
            texts,
            ["您好，工资怎么算", "24元每小时", "好的", "包吃住，白班为主", "什么时候面试", "明天上午10点", "好的"],
        )
        # Verify scroll position was restored to bottom (100.0)
        self.assertEqual(scroller.CurrentVerticalScrollPercent, 100.0)

    def test_extract_multi_type_messages_roles_timestamps_and_exact_name(self):
        observed = datetime(2026, 12, 18, 17, 50, 0, tzinfo=CN_TZ)
        walker = Walker()
        nodes = [
            Node(be.CT_GROUP, class_name="ui-dropmenu-label", automation_id="bossAccountId=acc-001"),
            Node(be.CT_TEXT, name="林示例", class_name="name-box", bounds={"x": 420, "y": 40, "width": 120, "height": 28}),
            Node(be.CT_TEXT, name="装配普工", class_name="position-name", bounds={"x": 420, "y": 72, "width": 140, "height": 24}),
            Node(
                be.CT_LIST,
                class_name="chat-message-list",
                bounds={"x": 400, "y": 120, "width": 660, "height": 480},
                children=[
                    Node(be.CT_TEXT, name="星期三 09:15", bounds={"x": 650, "y": 130, "width": 120, "height": 20}),
                    Node(be.CT_GROUP, class_name="message-item item-friend", name="您好，包住吗", bounds={"x": 420, "y": 160, "width": 200, "height": 34}),
                    Node(be.CT_GROUP, class_name="message-item item-myself", name="包住的", bounds={"x": 780, "y": 210, "width": 180, "height": 34}),
                    Node(be.CT_GROUP, class_name="message-item item-friend resume-card", name="林示例_附件简历.pdf", bounds={"x": 420, "y": 260, "width": 240, "height": 60}),
                    Node(be.CT_GROUP, class_name="message-item item-system", name="请求交换微信", bounds={"x": 540, "y": 340, "width": 200, "height": 32}),
                    Node(be.CT_GROUP, class_name="message-item item-system", name="交换电话已发送", bounds={"x": 540, "y": 390, "width": 200, "height": 32}),
                    Node(be.CT_GROUP, class_name="message-item item-system", name="该职位是集招职位", bounds={"x": 540, "y": 440, "width": 200, "height": 32}),
                ],
            ),
            Node(be.CT_EDIT, class_name="boss-chat-editor-input", bounds={"x": 400, "y": 640, "width": 600, "height": 100}),
        ]
        doc = walker.link(Node(be.CT_DOCUMENT, children=nodes, bounds={"x": 0, "y": 0, "width": 1100, "height": 800}))
        selected = [{
            "is_selected": True,
            "conversation_id": "boss-conv-multi1",
            "native_conversation_id": "boss-conv-multi1",
            "candidate_name": "林示例",
            "job_title": "装配普工",
        }]
        with patch.object(be, "extract_chat_conversations", return_value=selected):
            dlg = be.extract_current_chat_dialog(doc, walker=walker, observed_at=observed)

        self.assertTrue(dlg["ok"])
        self.assertEqual(dlg["candidate_name"], "林示例")
        self.assertEqual(dlg["source_candidate_name"], "林示例")
        self.assertFalse(dlg["source_name_masked"])
        all_msgs = dlg["all_messages"]
        self.assertEqual(len(all_msgs), 6)
        self.assertEqual([m["role"] for m in all_msgs], ["candidate", "recruiter", "candidate", "system", "system", "system"])
        self.assertEqual([m["kind"] for m in all_msgs], ["text", "text", "attachment", "contact_exchange", "contact_exchange", "system"])
        self.assertEqual([m["card_type"] for m in all_msgs[2:]], ["resume", "wechat_exchange", "phone_exchange", "system_notice"])
        # Verify weekday separator timestamp resolved accurately (2026-12-18 is Friday -> 星期三 is 2026-12-16)
        self.assertEqual(all_msgs[0]["sent_at_text"], "星期三 09:15")
        self.assertTrue(str(all_msgs[0]["sent_at"]).startswith("2026-12-16T09:15:00"))
        self.assertFalse(ear.confirmed_wechat_for_resume(dlg))

        # Replaying identical words as chat text vs. a result card must not grant the same access.
        for css, body, allowed in (
            ("item-friend", "微", False),
            ("item-myself", "方便加个微吗", False),
            ("item-system", "请求交换微信已发送", False),
            ("item-friend", "已完成交换微信", False),
            ("item-system", "已完成交换微信", True),
            ("item-friend", "复制微信号", False),
            ("item-friend exchange-card", "复制微信号", True),
        ):
            with self.subTest(css=css, body=body):
                row = Node(be.CT_GROUP, class_name="message-item " + css, name=body,
                           bounds={"x": 420, "y": 180, "width": 230, "height": 35})
                chat = Node(be.CT_LIST, class_name="chat-message-list", children=[row],
                            bounds={"x": 400, "y": 120, "width": 660, "height": 480})
                frame = walker.link(Node(be.CT_DOCUMENT, children=nodes[:3] + [chat, nodes[-1]],
                                         bounds={"x": 0, "y": 0, "width": 1100, "height": 800}))
                with patch.object(be, "extract_chat_conversations", return_value=selected):
                    live = be.extract_current_chat_dialog(frame, walker=walker, observed_at=observed)
                self.assertTrue(live["ok"])
                self.assertEqual(ear.confirmed_wechat_for_resume(live), allowed)

    def test_unconditional_upload_when_human_replied_or_skipped_and_deterministic_dedup_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conv_id = "boss-conv-uncond1"
            all_msgs = [
                {"id": "1", "role": "candidate", "kind": "text", "text": "工资多少", "sent_at_text": "17:10", "sent_at": "2026-12-18T17:10:00+08:00"},
                {"id": "2", "role": "recruiter", "kind": "text", "text": "人工已回复：6500", "sent_at_text": "17:12", "sent_at": "2026-12-18T17:12:00+08:00"},
                {"id": "3", "role": "candidate", "kind": "attachment", "card_type": "resume", "text": "", "card_text": "王示例简历.pdf", "sent_at_text": "17:13"},
            ]
            dlg = _make_dialog(
                conv_id,
                "王示例",
                "装配普工",
                all_msgs[:2],
                all_messages=all_msgs,
            )
            row = {
                "conversation_id": conv_id,
                "native_conversation_id": conv_id,
                "candidate_name": "王示例",
                "job_title": "装配普工",
                "is_unread": True,
                "is_selected": False,
                "unread_count": 1,
                "date": "17:13",
                "preview": "人工已回复：6500",
            }
            boss = _ScriptedBossAdapter([[row]], {conv_id: dlg})
            platform = _FakePlatform()
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3"),
                platform_client=platform,
                config_provider=_make_provider(root),
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                sleep_fn=lambda _s: None,
            )

            # Round 1: human already replied -> skipped reply, BUT MUST unconditionally upload full history!
            r1 = ctrl.process_unread_round(trigger="test")
            self.assertEqual(r1["replied_count"], 0)
            self.assertEqual(r1["outcomes"][0]["action"], "skipped")
            self.assertEqual(len(platform.chat_ingests), 1)
            ingest1 = platform.chat_ingests[0]
            self.assertEqual(ingest1["candidate_name"], "王示例")
            self.assertEqual(len(ingest1["messages"]), 3)
            self.assertIn("[简历卡片]", ingest1["messages"][2]["content"])

            # Round 2: re-open same dialog -> deterministic client_message_id guarantees server idempotent dedup!
            ctrl.process_unread_round(trigger="test")
            self.assertEqual(len(platform.chat_ingests), 2)
            ids1 = [m["client_message_id"] for m in platform.chat_ingests[0]["messages"]]
            ids2 = [m["client_message_id"] for m in platform.chat_ingests[1]["messages"]]
            self.assertEqual(ids1, ids2)

    def test_upload_failure_enqueues_to_dpapi_retry_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = PlatformClient(
                base_url="https://platform.example.test",
                retry_queue_path=root / "retry.json",
                cipher=InMemoryMockCipher(),
                in_memory=True,
            )
            client._access_token = "tok-sample"
            client._user = {"id": 9, "role": "recruiter", "is_active": True}

            def _fail_net(*_a, **_kw):
                raise PlatformClientError("network_down", code="network_error", retryable=True)

            dlg = _make_dialog(
                "boss-conv-retry1",
                "赵示例",
                "装配普工",
                [{"id": "1", "role": "candidate", "text": "还在招吗", "kind": "text"}],
            )
            boss = _ScriptedBossAdapter([[]], {"boss-conv-retry1": dlg})
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3"),
                platform_client=client,
                config_provider=_make_provider(root),
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                sleep_fn=lambda _s: None,
            )
            with patch.object(client, "_request_json", side_effect=_fail_net):
                sync_res = ctrl.sync_opened_dialog_history(dlg, trigger="test_offline")
            self.assertTrue(sync_res["ingest_called"])
            self.assertTrue(sync_res["ingest_queued"])
            self.assertEqual(client.pending_queue_size, 1)


class Task3FollowUpEngineTests(unittest.TestCase):
    @staticmethod
    def _dialogue(*turns):
        return [{"id": f"m{n}", "kind": "text", "role": "candidate" if s.startswith("C") else "recruiter",
                 "text": s[1:]} for n, s in enumerate(turns)]

    def test_mismatch_survives_acknowledgments_until_candidate_reopens(self):
        turns = ("C可以做兼职吗", "R是做一段时间吗", "C长期兼职可以吗", "R要做长期的",
                 "C你们晚上五点到下班的兼职有吗", "R要选班次的呀，那不太行啊",
                 "R我们这个是白班，夜班他都要上的，不能选一个时间段这样", "C哦", "R嗯嗯")
        for suffix in ((), ("C好的，谢谢",), ("C哦？", "R收到"), ("R还有什么顾虑吗？",),
                       ("C我不想上夜班", "R好的"), ("C不能接受轮班",), ("C嗯", "R好") * 6):
            with self.subTest(suffix=suffix):
                msgs = self._dialogue(*turns, *suffix)
                msgs.extend([{"role": "system", "text": "还招吗"},
                             {"role": "candidate", "kind": "contact_exchange", "text": "还招吗"}])
                self.assertEqual(fr.check_peer_read_followup_guard(
                    messages=msgs, sent_record=None, today_date="2027-01-01", turn_fp="turn"),
                    (False, "shift_mismatch"))
        for inquiry in ("那还有别的岗位吗", "还招人不", "现在能接受倒班了", "工资多少", "我想报名", "白班可以吗？"):
            with self.subTest(inquiry=inquiry):
                for reply in [(), ("R可以来面试",)]:
                    self.assertEqual(fr.followup_context_reason(self._dialogue(*turns, "C" + inquiry, *reply)), "")
        again = (*turns, "C还有别的岗位吗", "R有个白班岗位", "C那我不考虑了", "R好的")
        self.assertEqual(fr.followup_context_reason(self._dialogue(*again)), "candidate_declined")

    def test_context_distinguishes_conflicts_from_routine_questions(self):
        for reason, turns in (
            ("candidate_declined", ("C不考虑了，谢谢", "R好", "C嗯")),
            ("candidate_declined", ("R加微信发详情吗", "C不感兴趣", "R再见")),
            ("candidate_hired", ("C我已经找到工作了", "R好的", "C收到")),
            ("contact_refused", ("C别再联系我了", "R好的", "C嗯")),
            ("shift_mismatch", ("C上班时间对不上", "R好的")),
            ("requirements_mismatch", ("C薪资不符合我的要求", "R好的")),
            ("", ("C我找到了地址", "R好的")),
            ("work_type_mismatch", ("C兼职可以吗", "R只招全职", "C好吧")),
            ("shift_mismatch", ("C我只能做白班", "R必须倒班", "C哦")),
            ("shift_mismatch", ("R这个岗必须上夜班", "C我不能上夜班", "R明白了")),
            ("shift_mismatch", ("C能固定晚班吗", "R不能选班次", "C谢谢")),
            ("", ("C要倒班吗", "R需要倒班", "C哦", "R嗯嗯")),
            ("", ("C可以只上白班吗", "R可以固定白班")),
            ("", ("C我不能上夜班", "R没有夜班")),
            ("", ("C班次不合适的话可以换吗", "R可以商量")),
            ("", ("C我还没找到工作", "R可以来面试")),
            ("", ("C不去夜班可以吗", "R可以的")),
            ("", ("R要加微信吗", "C不用了，谢谢", "R嗯")),
            ("", ("C可以做兼职吗", "R可以", "C好的", "R嗯嗯")),
            ("", ("C我不考虑了", "R好的", "C还有其他岗吗")),
        ):
            with self.subTest(turns=turns):
                self.assertEqual(fr.followup_context_reason(self._dialogue(*turns)), reason)

    def test_prior_denial_needs_both_question_and_answer_and_allows_new_inquiries(self):
        history = ("C我下个月满十八，没满可以应聘吗？", "R那不行的哦", "C好的", "R嗯嗯")
        nudge = ("R还在考虑吗？", "R方便的话加个微", "C我还没满，你之前不是说不行吗？")
        for turns in (history, history + nudge, history[1:] + nudge, history + nudge + ("R嗯",)):
            with self.subTest(turns=turns):
                self.assertEqual(fr.followup_context_reason(self._dialogue(*turns)), "requirements_mismatch")
        for turns in (("C年龄要求多少", "R我问下"), ("C没经验能做吗", "R可以的"),
                      ("C可以停车吗", "R那不行的哦"), ("C明天能面试吗", "R那不行"),
                      ("R你好", "C你不是说不行吗"), history + ("C有其他岗吗", "C之前不是说不行吗"), ("C应届生可以吗", "R如果不能到岗那不行"),
                      history + ("C现在可以面试吗？",), history + nudge + ("C有其他岗位吗？",),
                      history + ("C你不是说不行吗？那还招别的岗位吗？",)):
            with self.subTest(turns=turns):
                self.assertEqual(fr.followup_context_reason(self._dialogue(*turns)), "")
        for text in ("你不是说不行吗？还有其他岗位吗？", "为什么之前不是说不行吗", "你不是说不行吗？\n现在可以面试吗？"):
            self.assertFalse(ear.already_declined_in_dialog(self._dialogue(*history), text))
        self.assertFalse(ear.already_declined_in_dialog(self._dialogue("R你好"), nudge[-1][1:]))

    def test_internal_pause_survives_restart_and_skips_only_outbound(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "followup.json"
            cid = "boss-conv-internalpause001"
            row = dict(conversation_id=cid, native_conversation_id=cid, candidate_name="甲示例",
                       job_title="装配普工", date="09:15", followup_state="peer_read_unreplied",
                       preview="[已读] 嗯嗯", is_unread=False, is_selected=False)
            history = ("C没经验能报名吗", "R那不行的哦", "C好的", "R嗯嗯")
            dlg = _make_dialog(cid, "甲示例", "装配普工", self._dialogue(*history))
            boss = _ScriptedBossAdapter([[row]], {cid: dlg})
            platform = _FakePlatform()
            provider = _make_provider(root)
            monitor = am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3")
            auto = ear.ElectronAutoReplyController(
                boss_adapter=boss, anomaly_monitor=monitor, platform_client=platform, config_provider=provider,
                reply_db_path=root / "reply.sqlite3", reply_prefs_root=root, sleep_fn=lambda _: None)

            def controller():
                return fr.FollowUpController(
                    boss_adapter=boss, anomaly_monitor=monitor, platform_client=platform, config_provider=provider,
                    auto_reply_controller=auto, state_path=path,
                    clock_fn=lambda: datetime(2026, 12, 20, 10, 30, tzinfo=CN_TZ), sleep_fn=lambda _: None)

            first = controller()
            owner = platform.reply_session_stamp()[0]
            auto.sync_opened_dialog_history(dlg, name_owner=owner, trigger="post_reply")
            self.assertEqual(first.state_store.paused_reason(owner, row), "requirements_mismatch")
            self.assertNotIn(cid, path.read_text(encoding="utf-8"))
            self.assertNotIn("甲示例", path.read_text(encoding="utf-8"))
            ctrl = controller()
            self.assertFalse(ctrl.state_store.paused_reason("other", row))
            self.assertFalse(ctrl.state_store.paused_reason(owner, dict(row, job_title="另一岗位")))
            self.assertFalse(ctrl.state_store.paused_reason(owner, dict(row, native_conversation_id="other")))
            self.assertFalse(ctrl.state_store.paused_reason(owner, dict(row, native_conversation_id="")))
            auto.sync_opened_dialog_history(dict(dlg, messages=self._dialogue("C好的", "R嗯嗯")), name_owner=owner)
            res = ctrl.run_once(trigger="manual")
            self.assertEqual(res["outcomes"][0]["reason"], "requirements_mismatch", res)
            self.assertFalse(boss.opened_conv_ids or boss.sent_batches or boss.exchange_calls)

            incoming = dict(row, followup_state="we_unreplied", is_unread=True, unread_count=1, preview="现在还招吗？")
            fresh = _make_dialog(cid, "甲示例", "装配普工", self._dialogue(*history, "C现在还招吗？"))
            boss = _ScriptedBossAdapter([[incoming]], {cid: fresh})
            auto.boss = boss
            ctrl = controller()
            with patch.object(auto, "_execute_dialog_reply", return_value={"ok": True, "action": "replied"}) as reply:
                result = ctrl.run_once(trigger="manual")
                self.assertTrue(result["ok"], result)
                reply.assert_called_once()
            self.assertIn(cid, boss.opened_conv_ids)
            self.assertFalse(fr.FollowUpStateStore(path).paused_reason(owner, row))

    def test_denial_reminder_skips_unread_generation_and_exchange(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cid = "boss-conv-reminder001"
            turns = ("R那不行的哦", "C好的", "R嗯嗯", "R还在考虑的话，是担心哪方面？",
                     "R方便的话加个微", "C我没满十八你那边不是说不行吗")
            dlg = _make_dialog(cid, "甲示例", "装配普工", self._dialogue(*turns))
            row = dict(conversation_id=cid, native_conversation_id=cid, candidate_name="甲示例",
                       job_title="装配普工", is_unread=True, is_selected=False, unread_count=1,
                       date="13:40", preview=turns[-1][1:])
            boss = _ScriptedBossAdapter([[row]], {cid: dlg})
            platform = _FakePlatform()
            auto = ear.ElectronAutoReplyController(
                boss_adapter=boss, anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3"),
                platform_client=platform, config_provider=_make_provider(root), reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root, sleep_fn=lambda _: None)
            with patch.object(platform, "query_knowledge") as generate:
                res = auto.process_unread_round(trigger="test")
                self.assertEqual(res["outcomes"][0]["reason"], "previous_denial_reminder", res)
                generate.assert_not_called()
            self.assertFalse(boss.sent_batches or boss.exchange_calls)

    def test_context_skip_is_archived_and_explained_without_generation_or_exchange(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = [
                ("甲", "peer_read_unreplied", ("C晚上五点到下班的兼职有吗", "R要选班次的呀，那不太行啊",
                                              "R不能选一个时间段", "C哦", "R嗯嗯"), "shift_mismatch"),
                ("乙", "we_unreplied", ("C不考虑了", "R好的", "C谢谢"), "candidate_declined"),
                ("丙", "peer_read_unreplied", ("C只上白班可以吗", "R必须倒班", "C哦"), "shift_mismatch"),
                ("丁", "peer_read_unreplied", ("C虚18可以吗？我下个月满18", "R那不行的哦", "C好的", "R嗯嗯"),
                 "requirements_mismatch"),
                ("戊", "we_unreplied", ("R那不行的哦", "C好的", "R嗯嗯", "R还在考虑吗", "C你不是说不行吗"),
                 "requirements_mismatch"),
            ]
            rows, dialogs = [], {}
            for n, (name, mode, turns, _) in enumerate(data):
                cid = f"test-context-{n}"
                rows.append(dict(conversation_id=cid, native_conversation_id=cid, candidate_name=name,
                                 job_title="装配普工", date="09:15", followup_state=mode, is_unread=False,
                                 preview="[已读] 嗯嗯" if mode == "peer_read_unreplied" else "谢谢", is_selected=False))
                dialogs[cid] = _make_dialog(cid, name, "装配普工", self._dialogue(*turns))
            boss = _ScriptedBossAdapter([rows], dialogs)
            platform = _FakePlatform()
            provider = _make_provider(root)
            monitor = am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3")
            auto = ear.ElectronAutoReplyController(
                boss_adapter=boss, anomaly_monitor=monitor, platform_client=platform, config_provider=provider,
                reply_db_path=root / "reply.sqlite3", reply_prefs_root=root, sleep_fn=lambda _: None)
            logs = []
            ctrl = fr.FollowUpController(
                boss_adapter=boss, anomaly_monitor=monitor, platform_client=platform, config_provider=provider,
                auto_reply_controller=auto, state_path=root / "followup.json",
                on_log=lambda _, msg: logs.append(msg),
                clock_fn=lambda: datetime(2026, 12, 20, 10, 30, tzinfo=CN_TZ), sleep_fn=lambda _: None)
            with patch.object(ctrl, "_generate_peer_read_followup_reply") as generate, \
                    patch.object(auto, "_execute_dialog_reply") as pending:
                res = ctrl.run_once(trigger="manual")
                self.assertTrue(res["ok"], res)
                generate.assert_not_called()
                pending.assert_not_called()
            self.assertEqual(res["stats"]["skipped"], len(data))
            self.assertEqual(len(platform.chat_ingests), len(data))
            self.assertFalse(boss.sent_batches or boss.exchange_calls)
            self.assertEqual([o["reason"] for o in res["outcomes"]], [row[-1] for row in data])
            self.assertEqual(res["context_skips"][res["outcomes"][0]["reason_text"]], 2)
            self.assertEqual(res["context_skips"][res["outcomes"][1]["reason_text"]], 1)
            self.assertEqual(sum("跳过跟进：班次不匹配" in s for s in logs), 2)
            self.assertFalse(any("晚上五点" in s for s in logs))

    def test_three_state_row_parsing_and_all_date_formats(self):
        now = datetime(2026, 12, 18, 17, 50, 0, tzinfo=CN_TZ)  # Friday

        # Three exact BOSS UI row forms from spec
        r_read = be.parse_chat_contact_row_texts(["甲示例", "装配普工", "17:42", "[已读]", "备注一下临时工"])
        self.assertEqual(r_read["followup_state"], "peer_read_unreplied")
        self.assertEqual(r_read["delivery_prefix"], "[已读]")

        r_sent = be.parse_chat_contact_row_texts(["乙示例", "操作普工", "17:30", "[送达]", "我们随时联系"])
        self.assertEqual(r_sent["followup_state"], "sent_unread")
        self.assertEqual(r_sent["delivery_prefix"], "[送达]")

        r_we = be.parse_chat_contact_row_texts(["丙示例", "装配普工", "17:10", "没有"])
        self.assertEqual(r_we["followup_state"], "we_unreplied")
        self.assertEqual(r_we["delivery_prefix"], "")

        # Weekday date token accepted by row parser too
        r_wk = be.parse_chat_contact_row_texts(["丁示例", "装配普工", "星期三", "[已读] 您好"])
        self.assertIsNotNone(r_wk)
        self.assertEqual(r_wk["date"], "星期三")
        self.assertEqual(r_wk["followup_state"], "peer_read_unreplied")

        # Date range boundary checks
        self.assertTrue(be.is_chat_list_date_in_range("17:42", "today", observed_at=now)[0])
        self.assertFalse(be.is_chat_list_date_in_range("昨天", "today", observed_at=now)[0])
        self.assertTrue(be.is_chat_list_date_in_range("昨天", "recent_3d", observed_at=now)[0])
        self.assertTrue(be.is_chat_list_date_in_range("星期三", "recent_3d", observed_at=now)[0])  # 2 days ago
        self.assertFalse(be.is_chat_list_date_in_range("星期二", "recent_3d", observed_at=now)[0])  # 3 days ago
        self.assertTrue(be.is_chat_list_date_in_range("12月16日", "recent_3d", observed_at=now)[0])
        self.assertFalse(be.is_chat_list_date_in_range("2026-12-10", "recent_3d", observed_at=now)[0])
        self.assertTrue(be.is_chat_list_date_in_range("2026-12-10", "all", observed_at=now)[0])

    def test_followup_run_once_three_states_date_boundary_backfill_dedup_and_anti_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = datetime(2026, 12, 18, 17, 50, 0, tzinfo=CN_TZ)
            pages = [
                [
                    {
                        "conversation_id": "boss-conv-pinned",
                        "native_conversation_id": "boss-conv-pinned",
                        "candidate_name": "置顶示例",
                        "job_title": "装配普工",
                        "date": "11月01日",
                        "preview": "[已读] 很早以前",
                        "followup_state": "peer_read_unreplied",
                        "is_pinned": True,
                        "is_unread": False,
                        "is_selected": False,
                    },
                    {
                        "conversation_id": "boss-conv-we",
                        "native_conversation_id": "boss-conv-we",
                        "candidate_name": "甲示例",
                        "job_title": "装配普工",
                        "date": "17:45",
                        "preview": "请问工资怎么算？",
                        "followup_state": "we_unreplied",
                        "is_unread": False,
                        "is_selected": False,
                    },
                    {
                        "conversation_id": "boss-conv-read",
                        "native_conversation_id": "boss-conv-read",
                        "candidate_name": "乙示例",
                        "job_title": "装配普工",
                        "date": "17:30",
                        "preview": "[已读] 岗位包吃住，白班为主",
                        "followup_state": "peer_read_unreplied",
                        "is_unread": False,
                        "is_selected": False,
                    },
                ],
                [
                    {
                        "conversation_id": "boss-conv-sent",
                        "native_conversation_id": "boss-conv-sent",
                        "candidate_name": "丙示例",
                        "job_title": "装配普工",
                        "date": "17:20",
                        "preview": "[送达] 我们随时联系",
                        "followup_state": "sent_unread",
                        "is_unread": False,
                        "is_selected": False,
                    },
                    {
                        "conversation_id": "boss-conv-old",
                        "native_conversation_id": "boss-conv-old",
                        "candidate_name": "昨日示例",
                        "job_title": "装配普工",
                        "date": "昨天",
                        "preview": "还在招吗",
                        "followup_state": "we_unreplied",
                        "is_unread": False,
                        "is_selected": False,
                    },
                ],
            ]
            dialogs = {
                "boss-conv-we": _make_dialog(
                    "boss-conv-we", "甲示例", "装配普工",
                    [{"id": "w1", "role": "candidate", "text": "请问工资怎么算？", "kind": "text"}],
                ),
                "boss-conv-read": _make_dialog(
                    "boss-conv-read", "乙示例", "装配普工",
                    [
                        {"id": "r1", "role": "candidate", "text": "这个岗位怎么样", "kind": "text"},
                        {"id": "r2", "role": "recruiter", "text": "岗位包吃住，白班为主", "kind": "text"},
                    ],
                ),
                "boss-conv-sent": _make_dialog(
                    "boss-conv-sent", "丙示例", "装配普工",
                    [
                        {"id": "s1", "role": "recruiter", "text": "手机App聊过：我们随时联系", "kind": "text"},
                    ],
                ),
            }
            boss = _ScriptedBossAdapter(pages, dialogs)
            platform = _FakePlatform(
                kb_responder=lambda q, **_kw: {
                    "reply": "时薪24元，可以加微信我把定位和资料发您",
                    "sources": [{"visibility": "public"}],
                    "needs_verification": False,
                }
            )
            monitor = am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3")
            provider = _make_provider(root)
            auto_reply = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=platform,
                config_provider=provider,
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                sleep_fn=lambda _s: None,
            )
            events: list[tuple[str, dict]] = []
            ctrl = fr.FollowUpController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=platform,
                config_provider=provider,
                auto_reply_controller=auto_reply,
                state_path=root / "followup_state.json",
                on_event=lambda name, payload: events.append((name, payload)),
                clock_fn=lambda: now,
                sleep_fn=lambda _s: None,
            )

            pages[0].insert(1, dict(pages[0][1], conversation_id="boss-conv-unmapped",
                                    native_conversation_id="boss-conv-unmapped", job_title="未映射岗位",
                                    candidate_name="留红点", is_unread=True))
            # Run 1 (date_range="today")
            res1 = ctrl.run_once(trigger="manual")
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["state"], "completed")
            st1 = res1["stats"]
            self.assertNotIn("boss-conv-unmapped", boss.opened_conv_ids)
            self.assertTrue(pages[0][1]["is_unread"])
            self.assertEqual(st1["in_range"], 4)  # pinned skipped, yesterday excluded from in_range!
            self.assertEqual(st1["replied_we_unreplied"], 1)
            self.assertEqual(st1["replied_peer_read"], 1)
            self.assertEqual(st1["skipped_sent_unread"], 1)
            self.assertEqual(st1["backfilled_sent_unread"], 0)
            self.assertEqual(st1["exchange_succeeded"], 2)  # both we_unreplied + peer_read triggered WeChat exchange!
            # [送达] NEVER opened and NEVER received a reply!
            sent_cids = [cid for cid, _ in boss.sent_batches]
            self.assertIn("boss-conv-we", sent_cids)
            self.assertIn("boss-conv-read", sent_cids)
            self.assertNotIn("boss-conv-sent", sent_cids)
            self.assertNotIn("boss-conv-sent", boss.opened_conv_ids)
            self.assertNotIn("boss-conv-old", boss.opened_conv_ids)
            # Only opened dialogs (甲示例 & 乙示例) uploaded to cloud; [送达] skipped with zero clicks!
            uploaded_names = {rec["candidate_name"] for rec in platform.chat_ingests}
            self.assertEqual(uploaded_names, {"甲示例", "乙示例"})
            # Progress events emitted
            self.assertTrue(any(ev == "event.followup_progress" for ev, _ in events))

            # Run 2 on same day: [送达] still skipped with zero clicks; [已读] skipped via same-day guardrail!
            opened_before = len(boss.opened_conv_ids)
            sent_before = len(boss.sent_batches)
            res2 = ctrl.run_once(trigger="manual")
            self.assertEqual(res2["stats"]["skipped_sent_unread"], 1)
            self.assertEqual(res2["stats"]["replied_peer_read"], 0)
            self.assertEqual(len(boss.sent_batches), sent_before)
            self.assertNotIn("boss-conv-sent", boss.opened_conv_ids[opened_before:])

            # Even if [送达] preview changes on mobile BOSS App, [送达] stays zero-click skipped!
            pages[1][0]["preview"] = "[送达] 明天几点方便过来"
            pages[1][0]["date"] = "17:55"
            opened_before2 = len(boss.opened_conv_ids)
            res3 = ctrl.run_once(trigger="manual")
            self.assertEqual(res3["stats"]["skipped_sent_unread"], 1)
            self.assertNotIn("boss-conv-sent", boss.opened_conv_ids[opened_before2:])

    def test_peer_read_guardrails_decline_and_consecutive_nudge(self):
        # Declined candidate
        ok, reason = fr.check_peer_read_followup_guard(
            messages=[
                {"role": "candidate", "text": "不用了，我已经找到工作了"},
                {"role": "recruiter", "text": "好的祝顺利"},
            ],
            sent_record=None,
            today_date="2026-12-18",
            turn_fp="fp1",
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "candidate_declined")

        # Two consecutive recruiter messages where last is already a nudge
        ok2, reason2 = fr.check_peer_read_followup_guard(
            messages=[
                {"role": "candidate", "text": "包住吗"},
                {"role": "recruiter", "text": "包住的"},
                {"role": "recruiter", "text": "您好，刚才给您发的消息有看到吗？方便加个微信聊"},
            ],
            sent_record=None,
            today_date="2026-12-18",
            turn_fp="fp2",
        )
        self.assertFalse(ok2)
        self.assertEqual(reason2, "consecutive_followup_guard")

    def test_closing_farewell_detection_and_anti_false_positive_boundaries(self):
        # 1) Exact screenshot scenario: candidate "我今年47岁了。" + recruiter "好的不好意思" / "打扰您了"
        screenshot_msgs = [
            {"role": "recruiter", "text": "图和岗位详情单发您，您先看看再细聊"},
            {"role": "candidate", "text": "我今年47岁了。"},
            {"role": "recruiter", "text": "好的不好意思"},
            {"role": "recruiter", "text": "打扰您了"},
        ]
        self.assertTrue(fr.is_closing_farewell_dialogue(screenshot_msgs))
        ok, reason = fr.check_peer_read_followup_guard(
            messages=screenshot_msgs,
            sent_record=None,
            today_date="2026-12-20",
            turn_fp="fp-screenshot",
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "closing_farewell_dialogue")

        # 2) Positive closing remarks across all three categories
        for closing_text in (
            "打扰了",
            "不打扰您了",
            "就不打扰了",
            "打扰到您了",
            "不好意思打扰",
            "祝您工作顺利",
            "祝您找到满意的工作",
            "有合适的再联系您",
            "暂不合适",
            "暂时不太合适",
            "年龄超出岗位要求了",
            "以后有机会再合作",
            "感谢您的回复，先不打扰",
        ):
            self.assertTrue(
                fr.is_recruiter_closing_message(closing_text),
                f"Expected closing remark to match: {closing_text}",
            )
            self.assertTrue(
                fr.is_closing_farewell_dialogue(
                    [
                        {"role": "candidate", "text": "了解"},
                        {"role": "recruiter", "text": closing_text},
                    ]
                ),
                f"Expected dialogue to close on: {closing_text}",
            )

        # 3) Negative cases: polite openers / continuation / questions MUST NOT be skipped!
        for opener_text in (
            "打扰一下，方便发份简历吗",
            "抱歉打扰一下，方便加个微信吗？",
            "不好意思刚看到",
            "不好意思刚看到消息，我们白班包吃住",
            "抱歉久等了",
            "不好意思久等了，岗位还在招",
            "您觉得这个岗位哪里不太合适吗？",
        ):
            self.assertFalse(
                fr.is_recruiter_closing_message(opener_text),
                f"Must NOT treat opener/question as closing: {opener_text}",
            )
            ok_open, reason_open = fr.check_peer_read_followup_guard(
                messages=[
                    {"role": "candidate", "text": "在吗"},
                    {"role": "recruiter", "text": opener_text},
                ],
                sent_record=None,
                today_date="2026-12-20",
                turn_fp="fp-open",
            )
            self.assertTrue(ok_open, f"Opener must stay allowed ({opener_text}), got {reason_open}")

        # 4) Candidate replied AFTER recruiter's closing remark -> MUST NOT skip!
        reopened_msgs = [
            {"role": "candidate", "text": "我今年47岁了。"},
            {"role": "recruiter", "text": "好的不好意思"},
            {"role": "recruiter", "text": "打扰您了"},
            {"role": "candidate", "text": "那还有别的岗位吗"},
        ]
        self.assertFalse(fr.is_closing_farewell_dialogue(reopened_msgs))
        ok_reopen, reason_reopen = fr.check_peer_read_followup_guard(
            messages=reopened_msgs,
            sent_record=None,
            today_date="2026-12-20",
            turn_fp="fp-reopen",
        )
        self.assertTrue(ok_reopen)
        self.assertEqual(reason_reopen, "ok")

    def test_followup_run_once_archives_then_skips_closing_farewell_and_replies_to_reopened_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = datetime(2026, 12, 20, 10, 30, 0, tzinfo=CN_TZ)
            pages = [
                [
                    {
                        "conversation_id": "boss-conv-farewell",
                        "native_conversation_id": "boss-conv-farewell",
                        "candidate_name": "甲告别",
                        "job_title": "装配普工",
                        "date": "00:17",
                        "preview": "[已读] 打扰您了",
                        "followup_state": "peer_read_unreplied",
                        "is_unread": False,
                        "is_selected": False,
                    },
                    {
                        "conversation_id": "boss-conv-reopened",
                        "native_conversation_id": "boss-conv-reopened",
                        "candidate_name": "乙追问",
                        "job_title": "装配普工",
                        "date": "09:15",
                        "preview": "那还有别的岗位吗",
                        "followup_state": "we_unreplied",
                        "is_unread": False,
                        "is_selected": False,
                    },
                ]
            ]
            dialogs = {
                "boss-conv-farewell": _make_dialog(
                    "boss-conv-farewell",
                    "甲告别",
                    "装配普工",
                    [
                        {"id": "f1", "role": "candidate", "text": "我今年47岁了。", "kind": "text"},
                        {"id": "f2", "role": "recruiter", "text": "好的不好意思", "kind": "text"},
                        {"id": "f3", "role": "recruiter", "text": "打扰您了", "kind": "text"},
                    ],
                ),
                "boss-conv-reopened": _make_dialog(
                    "boss-conv-reopened",
                    "乙追问",
                    "装配普工",
                    [
                        {"id": "r1", "role": "candidate", "text": "我今年47岁了。", "kind": "text"},
                        {"id": "r2", "role": "recruiter", "text": "打扰您了", "kind": "text"},
                        {"id": "r3", "role": "candidate", "text": "那还有别的岗位吗", "kind": "text"},
                    ],
                ),
            }
            boss = _ScriptedBossAdapter(pages, dialogs)
            platform = _FakePlatform()
            monitor = am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3")
            provider = _make_provider(root)
            auto_reply = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=platform,
                config_provider=provider,
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                sleep_fn=lambda _s: None,
            )
            logs: list[str] = []
            ctrl = fr.FollowUpController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=platform,
                config_provider=provider,
                auto_reply_controller=auto_reply,
                state_path=root / "followup_state.json",
                on_log=lambda _lvl, msg: logs.append(msg),
                clock_fn=lambda: now,
                sleep_fn=lambda _s: None,
            )

            res = ctrl.run_once(trigger="manual")
            self.assertTrue(res["ok"])
            self.assertEqual(res["stats"]["skipped"], 1)
            self.assertEqual(res["stats"]["replied_peer_read"], 0)
            self.assertEqual(res["stats"]["replied_we_unreplied"], 1)

            # Farewell candidate's full chat history WAS archived, but NO reply and NO WeChat exchange sent!
            uploaded_names = {rec["candidate_name"] for rec in platform.chat_ingests}
            self.assertIn("甲告别", uploaded_names)
            self.assertIn("乙追问", uploaded_names)
            sent_cids = [cid for cid, _ in boss.sent_batches]
            self.assertNotIn("boss-conv-farewell", sent_cids)
            self.assertIn("boss-conv-reopened", sent_cids)
            exchange_cids = [cid for cid, _ in boss.exchange_calls]
            self.assertNotIn("boss-conv-farewell", exchange_cids)
            self.assertTrue(any("跳过跟进：已礼貌结束沟通" in line for line in logs))

    def test_followup_graceful_stop_and_captcha_freeze(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = datetime(2026, 12, 18, 17, 50, 0, tzinfo=CN_TZ)
            rows = [
                {
                    "conversation_id": "boss-conv-stop1",
                    "native_conversation_id": "boss-conv-stop1",
                    "candidate_name": "停示例1",
                    "job_title": "装配普工",
                    "date": "17:45",
                    "preview": "[已读] 你好",
                    "followup_state": "peer_read_unreplied",
                    "is_unread": False,
                    "is_selected": False,
                },
                {
                    "conversation_id": "boss-conv-stop2",
                    "native_conversation_id": "boss-conv-stop2",
                    "candidate_name": "停示例2",
                    "job_title": "装配普工",
                    "date": "17:40",
                    "preview": "[已读] 你好2",
                    "followup_state": "peer_read_unreplied",
                    "is_unread": False,
                    "is_selected": False,
                },
            ]
            dialogs = {
                "boss-conv-stop1": _make_dialog("boss-conv-stop1", "停示例1", "装配普工", [{"id": "1", "role": "recruiter", "text": "你好", "kind": "text"}]),
                "boss-conv-stop2": _make_dialog("boss-conv-stop2", "停示例2", "装配普工", [{"id": "2", "role": "recruiter", "text": "你好2", "kind": "text"}]),
            }
            boss = _ScriptedBossAdapter([rows], dialogs)
            monitor = am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3")
            provider = _make_provider(root)
            auto_reply = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=_FakePlatform(),
                config_provider=provider,
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                sleep_fn=lambda _s: None,
            )
            ctrl = fr.FollowUpController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=_FakePlatform(),
                config_provider=provider,
                auto_reply_controller=auto_reply,
                state_path=root / "followup_state.json",
                clock_fn=lambda: now,
                sleep_fn=lambda _s: None,
            )

            # A) Graceful cancellation mid-run stops before 2nd row
            cancel_ev = threading.Event()
            boss.on_open_hook = lambda cid: cancel_ev.set() if cid == "boss-conv-stop1" else None
            res_stop = ctrl.run_once(cancel_event=cancel_ev)
            self.assertEqual(res_stop["state"], "stopped")
            self.assertEqual(boss.opened_conv_ids, ["boss-conv-stop1"])

            # B) CAPTCHA freezes immediately with zero bypass
            boss.on_open_hook = None
            boss.security_alert_active = True
            res_frozen = ctrl.run_once()
            self.assertEqual(res_frozen["state"], "frozen")
            self.assertIn("anomaly:", res_frozen["stop_reason"])


class Task4SchedulingAndIPCTests(unittest.TestCase):
    def _make_server(self, tmp: Path, boss=None, platform=None, loop_factory=None) -> SidecarServer:
        b = boss or _ScriptedBossAdapter([[]], {})
        p = platform or _FakePlatform()
        return SidecarServer(
            bearer_token=TEST_TOKEN,
            provider=_make_provider(tmp),
            boss_adapter=b,
            platform_client=p,
            db_path=tmp / "ledger.sqlite3",
            reply_db_path=tmp / "reply.sqlite3",
            reply_prefs_root=tmp,
            loop_factory=loop_factory,
        )

    def test_followup_config_ipc_validation_and_compat_across_existing_ipcs(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = self._make_server(Path(tmp))
            try:
                # Defaults
                cfg0 = server._rpc_followup_config_get({})
                self.assertTrue(cfg0["ok"])
                self.assertEqual(cfg0["date_range"], "today")
                self.assertTrue(cfg0["reply_peer_read_unreplied"])
                self.assertTrue(cfg0["reply_we_unreplied"])
                self.assertFalse(cfg0["followup_before_greeting"])
                self.assertTrue(cfg0["followup_after_greeting"])
                server._rpc_followup_config_save({"followup_before_greeting": True})
                self.assertTrue(server._rpc_followup_config_get({})["followup_before_greeting"])
                self.assertFalse(cfg0["followup_at_time_enabled"])
                self.assertEqual(cfg0["followup_at_time"], "18:00")

                # Save & reload via followup.config.save
                saved = server._rpc_followup_config_save({
                    "date_range": "recent_3d",
                    "reply_peer_read_unreplied": False,
                    "reply_we_unreplied": True,
                    "followup_after_greeting": False,
                    "followup_at_time_enabled": True,
                    "followup_at_time": "19:30",
                })
                self.assertEqual(saved["date_range"], "recent_3d")
                self.assertFalse(saved["reply_peer_read_unreplied"])
                self.assertFalse(saved["followup_after_greeting"])
                self.assertTrue(saved["followup_at_time_enabled"])
                self.assertEqual(saved["followup_at_time"], "19:30")

                # Exposed on platform.job_configs.get and config.get
                jc = server._rpc_platform_job_configs_get({})
                self.assertFalse(jc["followup_after_greeting"])
                self.assertTrue(jc["followup_at_time_enabled"])
                self.assertEqual(jc["followup_at_time"], "19:30")
                self.assertEqual(jc["followup_config"]["date_range"], "recent_3d")

                full_cfg = server._rpc_config_get({})
                self.assertEqual(full_cfg["followup"]["followup_at_time"], "19:30")

                # Save scheduling options via platform.job_configs.save
                jc2 = server._rpc_platform_job_configs_save({
                    "followup_after_greeting": True,
                    "followup_at_time": "09:05",
                })
                self.assertTrue(jc2["followup_after_greeting"])
                self.assertEqual(jc2["followup_at_time"], "09:05")

                # Strict validation rejects invalid date_range and invalid HH:MM
                with self.assertRaises(ValueError):
                    server._rpc_followup_config_save({"date_range": "last_year"})
                for bad_time in ("24:00", "18:60", "9:00", "18:00:00", "invalid", ""):
                    with self.assertRaises(ValueError):
                        server._rpc_followup_config_save({"followup_at_time": bad_time})
            finally:
                server.shutdown(timeout_seconds=0.3)

    def test_after_greeting_completion_triggers_followup_automatically(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            done_event = threading.Event()
            triggers: list[str] = []

            class _FakeCompletedLoop:
                def __init__(self, **kw):
                    self.config = kw.get("config")

                def run(self):
                    return {"state": "completed", "stop_reason": "target_reached", "stats": {"viewed": 5, "sent": 5}}

            server = self._make_server(root, loop_factory=_FakeCompletedLoop)
            try:
                orig_start = server.followup_controller.start

                def _spy_start(*, overrides=None, trigger="manual", on_finished=None, elapsed_before=None):
                    self.assertEqual(elapsed_before, 0)
                    triggers.append(trigger)
                    done_event.set()
                    return {"ok": True, "state": "running", "trigger": trigger}

                server.followup_controller.start = _spy_start
                import contextlib
                import uuid

                def _insert_run_row() -> str:
                    import run_admission

                    rid = uuid.uuid4().hex[:12]
                    now_iso = datetime.now(CN_TZ).replace(microsecond=0).isoformat()
                    with contextlib.closing(server._open_ledger()) as db, db:
                        db.execute(
                            """INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, min_score, admission_build_id)
                               VALUES (?, ?, ?, 5, 'cloud:201', 'hash-test', 70, ?)""",
                            (rid, now_iso, now_iso, run_admission.BUILD_ID),
                        )
                    return rid

                run_id = _insert_run_row()
                server._active_run_id = run_id
                fake_loop = _FakeCompletedLoop(config=type("C", (), {"auto_reply_enabled": False})())
                server._run_loop_worker(run_id, fake_loop)
                self.assertTrue(done_event.wait(timeout=1.0))
                self.assertEqual(triggers, ["after_greeting"])

                # When followup_after_greeting=False, must NOT trigger
                triggers.clear()
                server._rpc_followup_config_save({"followup_after_greeting": False})
                run_id2 = _insert_run_row()
                server._active_run_id = run_id2
                server._run_loop_worker(run_id2, fake_loop)
                self.assertEqual(triggers, [])
            finally:
                server.shutdown(timeout_seconds=0.3)

    def test_daily_scheduled_trigger_dedup_and_busy_queuing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            boss = _ScriptedBossAdapter([[]], {})
            monitor = am.AnomalyMonitor(boss_adapter=boss, db_path=root / "ledger.sqlite3")
            provider = _make_provider(root)
            auto_reply = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=_FakePlatform(),
                config_provider=provider,
                reply_db_path=root / "reply.sqlite3",
                reply_prefs_root=root,
                sleep_fn=lambda _s: None,
            )
            busy_state = {"busy": True}
            started_triggers: list[str] = []
            ctrl = fr.FollowUpController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=_FakePlatform(),
                config_provider=provider,
                auto_reply_controller=auto_reply,
                state_path=root / "followup_state.json",
                is_busy_fn=lambda: busy_state["busy"],
                sleep_fn=lambda _s: None,
            )
            ctrl.start = lambda *, overrides=None, trigger="manual", on_finished=None: (
                started_triggers.append(trigger) or {"ok": True, "state": "running", "trigger": trigger}
            )
            ctrl.save_config({
                "followup_at_time_enabled": True,
                "followup_at_time": "18:00",
            })

            # 17:59 -> before time
            r_early = ctrl.check_scheduled_trigger(now_dt=datetime(2026, 12, 18, 17, 59, tzinfo=CN_TZ))
            self.assertFalse(r_early["triggered"])
            self.assertEqual(r_early["reason"], "before_scheduled_time")

            # 18:00 while busy -> safely queued, never steals UI!
            r_busy = ctrl.check_scheduled_trigger(now_dt=datetime(2026, 12, 18, 18, 0, tzinfo=CN_TZ))
            self.assertFalse(r_busy["triggered"])
            self.assertTrue(r_busy["queued"])
            self.assertTrue(ctrl.status()["scheduler"]["pending_scheduled"])
            self.assertEqual(started_triggers, [])

            # Busy ends -> idle boundary immediately drains queued scheduled run once!
            busy_state["busy"] = False
            drained = ctrl.on_hosting_idle_boundary(now_dt=datetime(2026, 12, 18, 18, 2, tzinfo=CN_TZ))
            self.assertTrue(drained)
            self.assertEqual(started_triggers, ["scheduled"])
            self.assertEqual(ctrl.status()["scheduler"]["last_scheduled_date"], "2026-12-18")
            self.assertFalse(ctrl.status()["scheduler"]["pending_scheduled"])

            # 18:10 same day -> dedup blocks repeat trigger!
            r_dup = ctrl.check_scheduled_trigger(now_dt=datetime(2026, 12, 18, 18, 10, tzinfo=CN_TZ))
            self.assertFalse(r_dup["triggered"])
            self.assertEqual(r_dup["reason"], "already_triggered_today")
            self.assertEqual(len(started_triggers), 1)

            # Next day 18:00 -> triggers again!
            r_next = ctrl.check_scheduled_trigger(now_dt=datetime(2026, 12, 19, 18, 0, tzinfo=CN_TZ))
            self.assertTrue(r_next["triggered"])
            self.assertEqual(len(started_triggers), 2)

    def test_followup_start_stop_status_ipc_on_sidecar_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            boss = _ScriptedBossAdapter([[]], {})
            server = self._make_server(root, boss=boss)
            try:
                st0 = server._rpc_followup_status({})
                self.assertTrue(st0["ok"])
                self.assertEqual(st0["state"], "idle")

                # The completed status precedes the worker's last progress broadcast.
                # Keep a reference until its final SQLite reads have finished on Windows.
                workers = []
                run_once = server.followup_controller.run_once
                def tracked_run(**kwargs):
                    workers.append(threading.current_thread())
                    return run_once(**kwargs)
                server.followup_controller.run_once = tracked_run
                started = server._rpc_followup_start({"date_range": "today"})
                self.assertTrue(started["ok"])
                # Wait briefly for empty list run to complete
                deadline = time.time() + 2.0
                while server._rpc_followup_status({})["state"] == "running" and time.time() < deadline:
                    time.sleep(0.02)
                st1 = server._rpc_followup_status({})
                self.assertEqual(st1["state"], "completed")
                self.assertEqual(len(workers), 1)
                workers[0].join(timeout=3)
                self.assertFalse(workers[0].is_alive())

                stopped = server._rpc_followup_stop({})
                self.assertTrue(stopped["ok"])
            finally:
                server.shutdown(timeout_seconds=3.0)


if __name__ == "__main__":
    unittest.main()
