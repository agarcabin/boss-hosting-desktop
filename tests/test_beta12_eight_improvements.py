"""Targeted regression suite for 0.3.1-beta.12 (Item #131 eight improvements).

Covers:
1. Balanced DP smart reply segmentation (>3 clauses -> 2-3 balanced bubbles, preserves ？/！,
   no bare spaces) + per-segment recruiter message ingest in Cloud._dispatch_chat_ingest &
   commit_deferred_side_effects.
2. Self-check native fetch overlay starts immediately at Step 1 (`boss_proc`) and stays active
   until self-check finishes/fails without premature shutdown from inner fetch_published_jobs.
3. Idle/background automatic yesterday-performance scraping is completely disabled while explicit
   manual RPC `boss.sync_yesterday_performance` still works.
4. Follow-up reply copy & WeChat exchange distinction:
   - `peer_read_unreplied`: asks about concerns + contextual job supplement + WeChat nudge +
     proactively requests WeChat exchange (skipped if WeChat already exchanged);
   - `we_unreplied`: normal Q&A reply (never uses concern-inquiry nudge) + opportunistic WeChat guidance.
5. Contact exchange tags (`wechat_exchanged` / `phone_exchanged` / `resume_exchanged`) detection,
   persistence, legacy backfill, and IPC exposure.
6. Safe bidirectional linking between greeted candidates and replied conversations (exact UID first,
   safe unmasked exact name fallback within same account, blocks masked names & duplicate ambiguity).
7. Fix agree-WeChat misread bug: exchange request cards (`我想要和您交换微信，您是否同意\\n拒绝\\n同意`)
   and exchanged result cards (`[交换微信] ...` / `的微信号` / `复制微信号`) are NEVER sent to RAG;
   newly exchanged WeChat cards trigger varied natural ask-candidate-to-add-us reply pool once and
   mark `wechat_exchanged=True`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

_ROOT = Path(__file__).resolve().parents[1]
_ENGINE = _ROOT / "engine"
_SCRIPTS = _ENGINE / "combined_reply" / "backend" / "scripts"
for _p in (str(_ENGINE), str(_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters import boss_electron as be
import anomaly_monitor as am
import cloud as cloud_mod
import config_provider as cfg_mod
import electron_auto_reply as ear
import followup_reply as fr
from hosting_sidecar.server import SidecarServer
import record_linking
import reply_records
from secrets_dpapi import InMemoryMockCipher, SecretsStore
import segmentation

CN_TZ = timezone(timedelta(hours=8))
TEST_TOKEN = "b" * 64


def _make_provider(tmp: Path) -> cfg_mod.LocalDesktopConfigProvider:
    return cfg_mod.LocalDesktopConfigProvider(
        configs_root=tmp / "configs",
        settings_file=tmp / "settings.json",
        secrets_store=SecretsStore(path=tmp / "secrets.dpapi", cipher=InMemoryMockCipher()),
    )


class _DummyPlatform:
    def __init__(self, *, kb_responder=None):
        self.is_authenticated = True
        self.offline_mode = False
        self.is_guest = False
        self.base_url = "https://platform.example.test"
        self.access_token = "tok-beta12"
        self.user = {"id": 12, "username": "tester_beta12", "role": "recruiter", "is_active": True}
        self.active_mapping = {
            "mapped": True,
            "company_id": 101,
            "job_id": 201,
            "boss_published_title": "装配普工",
            "job_title": "装配普工",
            "reply_enabled": True,
            "auto_reply": True,
        }
        self._daily_mappings = [dict(self.active_mapping)]
        self._kb_responder = kb_responder
        self.ingested_calls: list[dict] = []
        self.kb_calls: list[dict] = []
        self.unanswered_calls: list[dict] = []
        self.perf_ingests: list[dict] = []

    def can_use_cloud_rag(self) -> bool:
        return True

    def can_use_cloud_ai(self) -> bool:
        return True

    def daily_mappings_list(self) -> list[dict]:
        return list(self._daily_mappings)

    def reply_session_stamp(self) -> tuple[str, int]:
        return "owner-beta12", 1

    def candidate_name_scope(self) -> str:
        return "owner-beta12"

    def chat_archive_scope(self) -> str:
        return ""

    def query_knowledge(self, question: str, **kwargs) -> dict:
        self.kb_calls.append({"question": question, **kwargs})
        if self._kb_responder is not None:
            return self._kb_responder(question, **kwargs)
        return {
            "reply": "白班为主，月薪6000左右，厂区提供宿舍和餐补。",
            "sources": [{"library": "jobs", "visibility": "public", "track": "external"}],
            "needs_verification": False,
        }

    def ingest_chat(self, candidate_name: str, messages: list[dict], **kwargs) -> dict:
        self.ingested_calls.append({
            "candidate_name": candidate_name,
            "messages": list(messages),
            **kwargs,
        })
        return {"ok": True, "queued": False, "ingested": len(messages)}

    def report_unanswered_question(self, question_text: str, **kwargs) -> dict:
        self.unanswered_calls.append({"question_text": question_text, **kwargs})
        return {"ok": True, "queued": False}

    def ingest_daily_performance(self, **kwargs) -> dict:
        self.perf_ingests.append(dict(kwargs))
        return {"ok": True}

    def submit_error_report(self, payload: dict) -> dict:
        return {"ok": True}

    def operation_person_stamp(self) -> tuple[str, str]:
        return (self.base_url, str(self.user["id"]))

    def get_selector_catalog(self, active_only: bool = True) -> dict:
        return {"items": [], "company_count": 0, "job_count": 0}


class TestReq1SegmentationAndSplitIngest(unittest.TestCase):
    def test_split_preserves_question_and_exclamation_tone(self):
        parts = segmentation.split_reply_text("您好！这个岗位目前在招。月薪6000到7500。您方便加微信吗？")
        self.assertEqual(parts[0], "您好！")
        self.assertEqual(parts[-1], "您方便加微信吗？")
        self.assertEqual(len(parts), 4)

    def test_balance_reply_segments_avoids_tiny_heads_and_bare_spaces(self):
        clauses = [
            "好的",
            "这边是长白班",
            "每天工作十小时左右",
            "月薪综合六千五到七千五",
            "厂区提供四人间宿舍和餐补",
            "方便加个微信我把现场图发您看看吗？",
        ]
        balanced = segmentation.balance_reply_segments(clauses, max_segments=3)
        self.assertEqual(len(balanced), 3)
        # Never join clauses with bare spaces
        for seg in balanced:
            self.assertNotIn(" ", seg)
        # Balanced proportions: first bubble shouldn't be just 2 chars while last is giant
        self.assertGreaterEqual(len(balanced[0]), 8)
        self.assertLessEqual(max(len(s) for s in balanced) / max(1, min(len(s) for s in balanced)), 3.0)
        self.assertTrue(balanced[-1].endswith("？"))

    def test_join_reply_clauses_respects_question_mark_and_comma(self):
        merged = segmentation.join_reply_clauses(["您之前做过装配吗？", "没做过也有老员工带", "上手很快"])
        self.assertEqual(merged, "您之前做过装配吗？没做过也有老员工带，上手很快")
        self.assertNotIn(" ", merged)

    def test_dispatch_and_commit_ingest_upload_per_segment(self):
        plat = _DummyPlatform()
        cli = cloud_mod.Cloud({"reply_identity": "hr-sim"}, platform_client=plat)
        snapshot = {
            "conversation_id": "conv-seg-1",
            "candidate_name": "张测试",
            "candidate_uid": "uid-seg-1",
            "job_title": "装配普工",
            "messages": [{"id": "m1", "role": "candidate", "text": "工资和宿舍怎么样"}],
        }
        gen_result = {
            "action": "reply",
            "text": "月薪六千五左右 宿舍四人间有空调 方便加个微信发您照片",
            "segments": ["月薪六千五左右", "宿舍四人间有空调", "方便加个微信发您照片"],
            "deferred_platform_effects": {
                "question": "工资和宿舍怎么样",
                "snapshot": snapshot,
                "dialogue": snapshot["messages"],
                "job_id": 201,
                "company_id": 101,
                "reply_source": "auto_rag",
                "report_unanswered": False,
                "ingest_chat": True,
            },
        }
        committed = cli.commit_deferred_side_effects(
            gen_result,
            sent_reply_text="月薪六千五左右 宿舍四人间有空调 方便加个微信发您照片",
            sent_reply_segments=["月薪六千五左右", "宿舍四人间有空调", "方便加个微信发您照片"],
        )
        self.assertTrue(committed)
        cli.flush_platform_hooks(timeout=2.0)
        self.assertEqual(len(plat.ingested_calls), 1)
        msgs = plat.ingested_calls[0]["messages"]
        rec_msgs = [m for m in msgs if m["direction"] == "recruiter"]
        self.assertEqual(len(rec_msgs), 3)
        self.assertEqual([m["content"] for m in rec_msgs], ["月薪六千五左右", "宿舍四人间有空调", "方便加个微信发您照片"])
        self.assertEqual(plat.ingested_calls[0]["candidate_uid"], "uid-seg-1")


class TestReq2OverlayTimingAndReq3NoIdlePerfScrape(unittest.TestCase):
    def test_self_check_starts_overlay_on_step1_and_never_schedules_idle_perf_scrape(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            provider = _make_provider(tmp)
            plat = _DummyPlatform()

            class _MockBoss:
                def self_check(self, include_screenshot=True):
                    return {
                        "state": "workbench_ready",
                        "healthy": True,
                        "main_process_count": 1,
                        "document_count": 1,
                        "window": {"hwnd": 778899, "x": 100, "y": 80, "width": 1200, "height": 800},
                        "screenshot_check": {"ok": True},
                        "blocking_issues": [],
                    }

                def list_display_monitors(self):
                    return [{"is_primary": True, "width": 1920, "height": 1080}]

                def fetch_published_jobs(self, allow_navigation=True, include_closed=False):
                    return {
                        "ok": True,
                        "code": "ok",
                        "source": "job_management",
                        "sources": ["job_management"],
                        "account_label": "测试账号",
                        "jobs": [{"key": "j1", "title": "装配普工", "status": "active", "status_label": "开放中"}],
                        "total_count": 1,
                    }

                def collect_daily_performance(self, **kwargs):
                    raise AssertionError("idle/self-check must never call collect_daily_performance automatically")

                def detect_state(self, **kwargs):
                    return {"state": "workbench_ready"}

                def inspect_window_health(self, **kwargs):
                    return {"ok": True, "state": "workbench_ready"}

            events: list[tuple[str, dict]] = []
            server = SidecarServer(
                bearer_token=TEST_TOKEN,
                provider=provider,
                boss_adapter=_MockBoss(),
                platform_client=plat,
                db_path=tmp / "ledger.sqlite3",
                reply_db_path=tmp / "reply.sqlite3",
                auto_start_monitor=False,
            )
            server.emit_event = lambda m, p: events.append((m, dict(p)))
            server._bg_perf_auto_schedule = True  # Even if toggled, idle auto-schedule stays disabled
            try:
                report = server._rpc_system_self_check({"include_screenshot": True, "fetch_jobs": True, "check_updates": False})
                self.assertTrue(report.get("ok"))
                self.assertNotIn("yesterday_performance_scheduled", report)
                self.assertFalse(server.schedule_background_yesterday_performance_sync(delay_seconds=0.0, force=True))

                fetch_events = [p for m, p in events if m == "event.boss_jobs_fetch_state"]
                self.assertGreaterEqual(len(fetch_events), 2)
                self.assertEqual(fetch_events[0]["phase"], "started")
                self.assertEqual(fetch_events[0]["step_id"], "boss_proc")
                self.assertEqual(fetch_events[0]["source"], "self_check")
                # Only ONE finished event at the very end of self-check (not prematurely after inner fetch_jobs)
                finished_events = [e for e in fetch_events if e["phase"] == "finished"]
                self.assertEqual(len(finished_events), 1)
                self.assertEqual(fetch_events[-1]["phase"], "finished")
            finally:
                server.stop_retry_flush_worker()


class TestReq5FollowupDistinction(unittest.TestCase):
    def test_peer_read_followup_asks_concerns_supplements_context_and_requests_wechat(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            provider = _make_provider(tmp)
            plat = _DummyPlatform(
                kb_responder=lambda q, **kw: {
                    "reply": "白班十小时，提供四人间宿舍和餐补。",
                    "sources": [{"library": "jobs", "visibility": "public", "track": "external"}],
                    "needs_verification": False,
                }
            )
            sent_batches: list[list[str]] = []
            exchange_calls: list[str] = []

            class _FakeBoss:
                def send_chat_reply_segments(self, segments, **kwargs):
                    sent_batches.append(list(segments))
                    return {"ok": True, "sent_texts": list(segments)}

                def request_chat_exchange(self, kind, **kwargs):
                    exchange_calls.append(kind)
                    return {"ok": True, "state": "exchange_sent", "kind": kind, "reason": "exchange_confirmed"}

                def read_current_chat_dialog(self, **kwargs):
                    return {"ok": True, "conversation_id": "conv-pr-1", "candidate_name": "张测试", "job_title": "装配普工", "messages": []}

                def detect_state(self, **kwargs):
                    return {"state": "workbench_ready"}

                def inspect_window_health(self, **kwargs):
                    return {"ok": True, "state": "workbench_ready"}

            boss = _FakeBoss()
            monitor = am.AnomalyMonitor(boss_adapter=boss)
            auto_reply = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=plat,
                config_provider=provider,
                reply_prefs_root=tmp / "prefs",
                reply_db_path=tmp / "reply.db",
            )
            followup = fr.FollowUpController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=plat,
                config_provider=provider,
                auto_reply_controller=auto_reply,
                state_path=tmp / "followup.json",
            )
            dialog = {
                "ok": True,
                "conversation_id": "conv-pr-1",
                "selected_row_id": "conv-pr-1",
                "native_conversation_id": "native-pr-1",
                "native_account_id": "acc-1",
                "candidate_name": "张测试",
                "job_title": "装配普工",
                "messages": [
                    {"id": "m1", "role": "candidate", "text": "您好，这个岗位包住吗？", "kind": "text"},
                    {"id": "m2", "role": "recruiter", "text": "您好，厂区提供免费宿舍。", "kind": "text"},
                ],
                "all_messages": [
                    {"id": "m1", "role": "candidate", "text": "您好，这个岗位包住吗？", "kind": "text"},
                    {"id": "m2", "role": "recruiter", "text": "您好，厂区提供免费宿舍。", "kind": "text"},
                ],
            }
            res = followup._execute_peer_read_followup(
                dialog=dialog,
                mapping_info=plat.active_mapping,
                target_row={"conversation_id": "conv-pr-1"},
                today_date="2026-12-18",
                now_iso="2026-12-18T12:00:00+08:00",
                archive_scope="",
                name_owner="owner-beta12",
                run_id="f-run-1",
                cancel_check_fn=lambda: None,
                operation_session=None,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["action"], "replied_peer_read")
            self.assertEqual(len(sent_batches), 1)
            sent_text = " ".join(sent_batches[0])
            # Must ask about concerns AND guide to WeChat
            self.assertRegex(sent_text, r"顾虑|担心")
            self.assertRegex(sent_text, r"微信")
            # Must proactively trigger WeChat exchange
            self.assertEqual(exchange_calls, ["wechat"])
            # Compatible with standard /api/v1/knowledge/query (received contextual prompt via question)
            self.assertTrue(any("顾虑" in c["question"] for c in plat.kb_calls))

            # If WeChat was ALREADY exchanged, skip requesting WeChat again
            exchange_calls.clear()
            dialog_with_wx = {
                **dialog,
                "conversation_id": "conv-pr-2",
                "selected_row_id": "conv-pr-2",
                "native_conversation_id": "native-pr-2",
                "all_messages": [
                    *dialog["all_messages"],
                    {
                        "id": "wx1",
                        "role": "system",
                        "kind": "contact_exchange",
                        "card_type": "wechat_exchange",
                        "exchange_state": "exchanged",
                        "card_text": "[交换微信] TESTWX123456\n张测试的微信号:\nTESTWX123456\n复制微信号",
                    },
                ],
            }
            res2 = followup._execute_peer_read_followup(
                dialog=dialog_with_wx,
                mapping_info=plat.active_mapping,
                target_row={"conversation_id": "conv-pr-2"},
                today_date="2026-12-18",
                now_iso="2026-12-18T12:05:00+08:00",
                archive_scope="",
                name_owner="owner-beta12",
                run_id="f-run-2",
                cancel_check_fn=lambda: None,
                operation_session=None,
            )
            self.assertTrue(res2["ok"])
            self.assertEqual(exchange_calls, [])

    def test_we_unreplied_uses_normal_reply_with_opportunistic_wechat_guidance(self):
        plat = _DummyPlatform()
        cli = cloud_mod.Cloud({"reply_identity": "hr-sim"}, platform_client=plat)
        req = {
            "conversation_id": "conv-we-1",
            "snapshot": {
                "conversation_id": "conv-we-1",
                "candidate_name": "李测试",
                "job_id": "201",
                "job_title": "装配普工",
                "platform_job_id": 201,
                "platform_company_id": 101,
                "messages": [
                    {"id": "m1", "role": "candidate", "text": "您好，这个岗位在招吗"},
                    {"id": "m2", "role": "recruiter", "text": "在招的"},
                    {"id": "m3", "role": "candidate", "text": "工资和排班怎么样"},
                ],
            },
            "force_reply": False,
            "preview_only": True,
            "defer_side_effects": True,
            "allow_active_mapping_fallback": False,
            "platform_job_id": 201,
            "platform_company_id": 101,
            "wechat_already_requested": False,
            "allow_opportunistic_wechat_guidance": True,
        }
        res = cli._generate_via_platform_knowledge(req)
        self.assertEqual(res["action"], "reply")
        self.assertNotIn("有什么顾虑", res["text"])
        self.assertTrue(res.get("wechat_guided"))
        self.assertRegex(res["text"], r"微信")


class TestReq6ExchangeBadgesAndReq7SafeLinking(unittest.TestCase):
    def test_detect_exchange_flags_covers_all_three_channels_and_ignores_pending_request(self):
        synthetic_phone = "138" + "0000" + "1234"
        pending_only_dialog = {
            "all_messages": [
                {
                    "role": "candidate",
                    "kind": "contact_exchange",
                    "card_type": "wechat_exchange",
                    "exchange_state": "request",
                    "card_text": "我想要和您交换微信，您是否同意\n拒绝\n同意",
                }
            ]
        }
        f_pending = ear.detect_dialog_exchange_flags(pending_only_dialog)
        self.assertFalse(f_pending["wechat_exchanged"])
        self.assertFalse(f_pending["phone_exchanged"])
        self.assertFalse(f_pending["resume_exchanged"])

        exchanged_dialog = {
            "all_messages": [
                {
                    "role": "system",
                    "kind": "contact_exchange",
                    "card_type": "wechat_exchange",
                    "exchange_state": "exchanged",
                    "card_text": "[交换微信] TESTWX123456\n张测试的微信号:\nTESTWX123456\n复制微信号",
                },
                {
                    "role": "system",
                    "kind": "contact_exchange",
                    "card_type": "phone_exchange",
                    "exchange_state": "exchanged",
                    "card_text": f"[交换电话] {synthetic_phone}\n张测试的手机号:\n{synthetic_phone}\n复制手机号",
                },
                {
                    "role": "candidate",
                    "kind": "attachment",
                    "card_type": "resume",
                    "card_text": "附件简历_张测试.pdf",
                },
            ]
        }
        f_all = ear.detect_dialog_exchange_flags(exchanged_dialog)
        self.assertTrue(f_all["wechat_exchanged"])
        self.assertTrue(f_all["phone_exchanged"])
        self.assertTrue(f_all["resume_exchanged"])

    def test_safe_bidirectional_linking_uid_first_and_blocks_masked_or_ambiguous_names(self):
        greetings = [
            {
                "id": "g-uid",
                "run_id": "r1",
                "timestamp": "2026-12-18T09:00:00+08:00",
                "candidate_uid": "uid-exact-1",
                "candidate_name": "王*",
                "job_title": "装配普工",
                "decision": "sent",
                "score": 85,
                "resume_summary": "三年工厂经验",
            },
            {
                "id": "g-name-ok",
                "run_id": "r1",
                "timestamp": "2026-12-18T09:10:00+08:00",
                "candidate_name": "张测试",
                "job_title": "质检员",
                "decision": "sent",
                "score": 90,
                "resume_summary": "质检经验丰富",
            },
            # Masked name without matching UID -> must NEVER link by name
            {
                "id": "g-masked",
                "run_id": "r1",
                "timestamp": "2026-12-18T09:20:00+08:00",
                "candidate_name": "陈**",
                "job_title": "仓管员",
                "decision": "sent",
                "score": 78,
            },
            # Ambiguous duplicate name with two distinct candidate_uids -> must NEVER mis-link
            {
                "id": "g-dup-1",
                "run_id": "r1",
                "timestamp": "2026-12-18T09:30:00+08:00",
                "candidate_uid": "uid-dup-a",
                "candidate_name": "李重名",
                "job_title": "普工",
                "decision": "sent",
                "score": 80,
            },
            {
                "id": "g-dup-2",
                "run_id": "r1",
                "timestamp": "2026-12-18T09:35:00+08:00",
                "candidate_uid": "uid-dup-b",
                "candidate_name": "李重名",
                "job_title": "普工",
                "decision": "sent",
                "score": 82,
            },
        ]
        replies = [
            {
                "id": "rep-uid",
                "candidate_uid": "uid-exact-1",
                "candidate_name": "王*",
                "job_title": "装配普工",
                "wechat_exchanged": True,
            },
            {
                "id": "rep-name-ok",
                "candidate_name": "张测试",
                "job_title": "质检员",
                "phone_exchanged": True,
                "resume_exchanged": True,
            },
            {
                "id": "rep-masked",
                "candidate_name": "陈**",
                "job_title": "仓管员",
            },
            {
                "id": "rep-dup",
                "candidate_name": "李重名",
                "job_title": "普工",
            },
        ]
        rep_links, greet_links = record_linking.link_greetings_and_replies(greetings, replies)

        # 1) Exact UID match succeeds even if name is masked
        self.assertIn("rep-uid", rep_links)
        self.assertTrue(rep_links["rep-uid"]["greeted"])
        self.assertEqual(rep_links["rep-uid"]["greet_score"], 85)
        self.assertTrue(greet_links["g-uid"]["replied"])
        self.assertTrue(greet_links["g-uid"]["wechat_exchanged"])

        # 2) Exact unmasked name + same job fallback succeeds
        self.assertIn("rep-name-ok", rep_links)
        self.assertEqual(rep_links["rep-name-ok"]["greet_job_title"], "质检员")
        self.assertTrue(greet_links["g-name-ok"]["replied"])
        self.assertTrue(greet_links["g-name-ok"]["phone_exchanged"])
        self.assertTrue(greet_links["g-name-ok"]["resume_exchanged"])

        # 3) Masked name without UID MUST NOT link
        self.assertNotIn("rep-masked", rep_links)
        self.assertNotIn("g-masked", greet_links)

        # 4) Ambiguous duplicate name with distinct UIDs MUST NOT link
        self.assertNotIn("rep-dup", rep_links)
        self.assertNotIn("g-dup-1", greet_links)
        self.assertNotIn("g-dup-2", greet_links)


class TestReq8AgreeWeChatCardNoOfCourseAgree(unittest.TestCase):
    def test_exchange_request_and_result_cards_classified_and_never_sent_to_rag(self):
        result_card = "[交换微信] TESTWX123456\n张测试的微信号： TESTWX123456\n张测试的微信号:\nTESTWX123456\n复制微信号"
        request_card = "我想要和您交换微信，您是否同意\n拒绝\n同意"

        is_ex1, ctype1, state1 = be.classify_exchange_card_text(result_card)
        self.assertTrue(is_ex1)
        self.assertEqual(ctype1, "wechat_exchange")
        self.assertEqual(state1, "exchanged")

        is_ex2, ctype2, state2 = be.classify_exchange_card_text(request_card)
        self.assertTrue(is_ex2)
        self.assertEqual(ctype2, "wechat_exchange")
        self.assertEqual(state2, "request")

        self.assertTrue(cloud_mod.is_contact_card(request_card))
        self.assertTrue(cloud_mod.is_contact_card(result_card))
        self.assertEqual(
            ear.extract_latest_candidate_question([{"role": "candidate", "text": request_card, "kind": "text"}]),
            "",
        )

    def test_agreed_wechat_card_followed_by_lingering_request_sends_natural_ask_to_add_once(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            provider = _make_provider(tmp)
            plat = _DummyPlatform()
            sent_batches: list[list[str]] = []

            class _FakeBoss:
                def send_chat_reply_segments(self, segments, **kwargs):
                    sent_batches.append(list(segments))
                    return {"ok": True, "sent_texts": list(segments)}

                def read_current_chat_dialog(self, **kwargs):
                    return {"ok": True, "conversation_id": "conv-wx-8", "candidate_name": "张测试", "job_title": "装配普工", "messages": []}

                def detect_state(self, **kwargs):
                    return {"state": "workbench_ready"}

                def inspect_window_health(self, **kwargs):
                    return {"ok": True, "state": "workbench_ready"}

            boss = _FakeBoss()
            monitor = am.AnomalyMonitor(boss_adapter=boss)
            ctrl = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=monitor,
                platform_client=plat,
                config_provider=provider,
                reply_prefs_root=tmp / "prefs",
                reply_db_path=tmp / "reply.db",
            )

            # Real bug repro: result card appears BEFORE lingering request card in UIA order
            dialog = {
                "ok": True,
                "conversation_id": "conv-wx-8",
                "selected_row_id": "conv-wx-8",
                "native_conversation_id": "native-wx-8",
                "native_account_id": "acc-1",
                "candidate_name": "张测试",
                "job_title": "装配普工",
                "messages": [
                    {"id": "m1", "role": "candidate", "text": "您好，这个岗位还招吗", "kind": "text"},
                    {"id": "m2", "role": "recruiter", "text": "在招的", "kind": "text"},
                    # Even if a legacy parser leaked the request card into messages, defense-in-depth blocks it
                    {"id": "m3", "role": "candidate", "text": "我想要和您交换微信，您是否同意\n拒绝\n同意", "kind": "text"},
                ],
                "all_messages": [
                    {"id": "m1", "role": "candidate", "text": "您好，这个岗位还招吗", "kind": "text"},
                    {"id": "m2", "role": "recruiter", "text": "在招的", "kind": "text"},
                    {
                        "id": "card-res",
                        "sent_at": ctrl._clock().isoformat(),
                        "sent_time_state": "source_message",
                        "sent_at_precision": "second",
                        "role": "system",
                        "kind": "contact_exchange",
                        "card_type": "wechat_exchange",
                        "exchange_state": "exchanged",
                        "card_text": "[交换微信] TESTWX123456\n张测试的微信号： TESTWX123456\n复制微信号",
                    },
                    {
                        "id": "card-req",
                        "native_id": "request-8",
                        "role": "candidate",
                        "kind": "contact_exchange",
                        "card_type": "wechat_exchange",
                        "exchange_state": "request",
                        "card_text": "我想要和您交换微信，您是否同意\n拒绝\n同意",
                    },
                ],
            }

            dialog["all_messages"].insert(2, dict(dialog["all_messages"][-1]))
            res = ctrl._execute_dialog_reply(
                dialog,
                plat.active_mapping,
                force=False,
                preview_only=False,
                name_owner="owner-beta12",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["action"], "replied")
            self.assertEqual(res["reason"], "wechat_exchanged_ack")
            self.assertTrue(res["wechat_exchanged"])
            # RAG MUST NOT have been called at all!
            self.assertEqual(len(plat.kb_calls), 0)
            self.assertEqual(len(sent_batches), 1)
            sent_msg = sent_batches[0][0]
            self.assertIn(sent_msg, ear.WECHAT_EXCHANGED_ACK_POOL)
            self.assertNotIn("当然同意", sent_msg)
            self.assertNotIn("我这边加您", sent_msg)
            self.assertRegex(sent_msg, r"主动加|加一下我|顺手加")

            # Persisted sent_replies must record wechat_exchanged = True
            prefs = ctrl._open_preferences()
            sent_rows = prefs.data.get("sent_replies") or []
            self.assertEqual(len(sent_rows), 1)
            self.assertTrue(sent_rows[0]["wechat_exchanged"])

            # Second poll on the same dialog must NOT spam the ack again!
            res_second = ctrl._execute_dialog_reply(
                dialog,
                plat.active_mapping,
                force=False,
                preview_only=False,
                name_owner="owner-beta12",
            )
            self.assertEqual(res_second["action"], "skipped")
            self.assertEqual(len(sent_batches), 1)
            self.assertEqual(len(plat.kb_calls), 0)


if __name__ == "__main__":
    unittest.main()
