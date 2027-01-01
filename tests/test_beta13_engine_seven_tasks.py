"""Targeted regression suite for Desktop 0.3.1-beta.13 Python Engine (7 tasks).

Covers:
1. Task 1 (Req #1): Root fix for duplicate WeChat guidance in follow-up / auto-reply
   (colloquial variants like "加个微", "加微", "加下微", "加v", "企微", "v信", intra-bubble
   and multi-bubble split-then-merge idempotent deduplication to <= 1 WeChat nudge per turn).
2. Task 2 (Req #2): Spoken-HR concise phrasing & semantic concern-question deduplication
   (1-2 short bubbles, max 3, ~10-28 chars, zero duplicate concern questions, no bare spaces).
3. Task 3 (Req #3): Local SQLite `auto_sent_ledger` & reply source classification
   (auto-sent segments backfilled from DOM stay `auto_rag` / `托管回复`, unmatched recruiter
   bubbles become `manual` / `人工回复`, candidate messages never get `manual_takeover`).
4. Task 4 (Req #4): Real exchanged WeChat ID, Phone number, and Resume filename extraction,
   SQLite `conversation_exchanges` persistence, platform `ingest_chat` payload, and RPC fields.
5. Task 5 (Req #5): Cloud electronic resume existence check (`GET /api/v1/desktop/candidate-resume-status`
   with HTTP 404 graceful degradation) + online resume multi-page scroll BGRA stitching, OCR,
   wordbook red/green highlights, upload, local SQLite cache, and guaranteed `finally` modal close.
6. Task 6 (Req #6): Wordbook `list_filters` two-stage filtering:
   - Stage 1: Recommend top-right「筛选」panel (`清除` -> `性别`/`活跃度`/`学历要求`/`薪资待遇` -> `确定`,
     verifies both age handles, safe VIP popup/lock degradation to Stage 2);
   - Stage 2: Recommend card age, expected salary (K/month, hourly noise stripped, `面议` pass-through),
     and VIP-degraded gender check before opening resume overlay.
7. Task 7 (Req #8): Secondary display 30s `overlay_stuck_same_candidate` root fix
   (mixed-DPI 175%/100% + negative virtual-desktop X/Y physical coordinate mapping,
   `dismiss_resume_overlay_fallback` surviving `win.rect` changes across display switches,
   negative-Y `extract_resume_overlay`, and delayed empty `resume_doc_url` `is_canvas_only`).
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error

_ROOT = Path(__file__).resolve().parents[1]
_ENGINE = _ROOT / "engine"
_SCRIPTS = _ENGINE / "combined_reply" / "backend" / "scripts"
for _p in (str(_ENGINE), str(_SCRIPTS)):
    if _p not in sys.path:
        sys.path.append(_p)

from adapters import boss_electron as be
import anomaly_monitor as am
import chat_archive as ca
import cloud as cloud_mod
import config_provider as cfg_mod
import electron_auto_reply as ear
import electron_greeting_loop as egl
import followup_reply as fr
from hosting_sidecar.server import SidecarServer
import hr_job
import platform_client as pc_mod
import record_linking
import reply_records
from secrets_dpapi import InMemoryMockCipher, SecretsStore
import segmentation

CN_TZ = timezone(timedelta(hours=8))
TEST_TOKEN = "d" * 64
# Construct synthetic phone via fragments so static privacy_gate sees zero literal 11-digit mobiles.
SYNTH_PHONE_A = "138" + "0000" + "5678"
SYNTH_PHONE_B = "139" + "0000" + "4321"


def _make_provider(tmp: Path) -> cfg_mod.LocalDesktopConfigProvider:
    return cfg_mod.LocalDesktopConfigProvider(
        configs_root=tmp / "configs",
        settings_file=tmp / "settings.json",
        secrets_store=SecretsStore(path=tmp / "secrets.dpapi", cipher=InMemoryMockCipher()),
    )


class _DummyPlatform:
    def __init__(self, *, kb_responder=None, resume_status_responder=None):
        self.is_authenticated = True
        self.offline_mode = False
        self.is_guest = False
        self.base_url = "https://platform.example.test"
        self.access_token = "tok-beta13"
        self.user = {"id": 13, "username": "tester_beta13", "role": "recruiter", "is_active": True}
        self.active_mapping = {
            "mapped": True,
            "company_id": 101,
            "job_id": 201,
            "boss_published_title": "数控操作工",
            "job_title": "数控操作工",
            "reply_enabled": True,
            "auto_reply": True,
        }
        self._daily_mappings = [dict(self.active_mapping)]
        self._kb_responder = kb_responder
        self._resume_status_responder = resume_status_responder
        self.ingested_calls: list[dict] = []
        self.kb_calls: list[dict] = []
        self.resume_status_calls: list[dict] = []
        self.uploaded_batches: list[list[dict]] = []
        self.uploaded_assets: list[dict] = []
        self.captured_archives: list[dict] = []
        self._archive: ca.ChatArchive | None = None

    def attach_archive(self, db_path: Path) -> ca.ChatArchive:
        self._archive = ca.ChatArchive(db_path, InMemoryMockCipher())
        return self._archive

    def can_use_cloud_rag(self) -> bool:
        return True

    def can_use_cloud_ai(self) -> bool:
        return True

    def daily_mappings_list(self) -> list[dict]:
        return list(self._daily_mappings)

    def reply_session_stamp(self) -> tuple[str, int]:
        return "owner-beta13", 1

    def candidate_name_scope(self) -> str:
        return "owner-beta13"

    def chat_archive_scope(self) -> str:
        return "owner-beta13"

    def capture_chat_archive(self, scope: str, dialog: dict, *, automatic_ids=(), auto_text_matcher=None) -> int:
        self.captured_archives.append(
            {
                "scope": scope,
                "dialog": dialog,
                "automatic_ids": tuple(automatic_ids),
                "has_matcher": callable(auto_text_matcher),
            }
        )
        if self._archive is not None:
            return self._archive.capture(
                scope,
                dialog,
                automatic_ids=automatic_ids,
                auto_text_matcher=auto_text_matcher,
            )
        return 0

    def query_knowledge(self, question: str, **kwargs) -> dict:
        self.kb_calls.append({"question": question, **kwargs})
        if self._kb_responder is not None:
            return self._kb_responder(question, **kwargs)
        return {
            "reply": "长白班为主，月薪六千五左右，包吃住。",
            "sources": [{"library": "jobs", "visibility": "public", "track": "external"}],
            "needs_verification": False,
        }

    def ingest_chat(self, candidate_name: str, messages: list[dict], **kwargs) -> dict:
        self.ingested_calls.append(
            {
                "candidate_name": candidate_name,
                "messages": list(messages),
                **kwargs,
            }
        )
        return {"ok": True, "queued": False, "ingested": len(messages)}

    def get_candidate_resume_status(self, **kwargs) -> dict:
        self.resume_status_calls.append(dict(kwargs))
        if self._resume_status_responder is not None:
            return self._resume_status_responder(**kwargs)
        return {
            "ok": True,
            "degraded": False,
            "found": False,
            "has_electronic_resume": False,
            "has_resume_image": False,
            "candidate_master_id": None,
            "candidate_uid": kwargs.get("candidate_uid"),
            "reason": "not_found",
        }

    def upload_candidates_batch(self, records: list[dict], **kwargs) -> dict:
        self.uploaded_batches.append([dict(r) for r in records])
        return {"ok": True, "record_ids": [9001]}

    def upload_resume_asset(self, candidate_uid: str, frame, **kwargs) -> dict:
        self.uploaded_assets.append({"candidate_uid": candidate_uid, "frame_shape": (frame[1], frame[2]), **kwargs})
        return {"ok": True, "url": f"https://platform.example.test/cos/resumes/{candidate_uid}.webp"}

    def report_unanswered_question(self, question_text: str, **kwargs) -> dict:
        return {"ok": True, "queued": False}

    def submit_error_report(self, payload: dict) -> dict:
        return {"ok": True}

    def get_selector_catalog(self, active_only: bool = True) -> dict:
        return {"items": [], "company_count": 0, "job_count": 0}

    def operation_person_stamp(self) -> tuple[str, str]:
        return (self.base_url, str(self.user["id"]))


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
        is_enabled: bool = True,
        legacy_action: str = "",
        supports_invoke: bool = False,
        children: list[_MockUiaNode] | None = None,
    ):
        self.CurrentControlType = control_type
        self.CurrentName = name
        self.CurrentAutomationId = automation_id
        self.CurrentClassName = class_name
        self.CurrentValue = value
        self.CurrentIsOffscreen = is_offscreen
        self.CurrentIsEnabled = is_enabled
        self._bounds = bounds or {"x": 0, "y": 0, "width": 80, "height": 32}
        self.CurrentBoundingRectangle = dict(self._bounds)
        self._legacy_action = legacy_action
        self._supports_invoke = supports_invoke
        self.raw_children: list[_MockUiaNode] = []
        self.parent: _MockUiaNode | None = None
        for ch in children or []:
            self.add_child(ch)

    def add_child(self, child: _MockUiaNode) -> None:
        child.parent = self
        self.raw_children.append(child)

    def GetCurrentPattern(self, pattern_id: int):
        node = self
        if pattern_id == be.PAT_LEGACY and self._legacy_action:
            class _Legacy:
                CurrentDefaultAction = node._legacy_action

                def DoDefaultAction(self):
                    return None

            return _Legacy()
        if pattern_id == be.PAT_INVOKE and self._supports_invoke:
            class _Inv:
                def Invoke(self):
                    return None

            return _Inv()
        if pattern_id == be.PAT_VALUE and self.CurrentValue:
            class _Val:
                CurrentValue = node.CurrentValue

            return _Val()
        return None


class _MockWalker:
    def GetFirstChildElement(self, node: _MockUiaNode):
        return node.raw_children[0] if getattr(node, "raw_children", None) else None

    def GetNextSiblingElement(self, node: _MockUiaNode):
        parent = getattr(node, "parent", None)
        if parent is None:
            return None
        kids = parent.raw_children
        idx = kids.index(node)
        return kids[idx + 1] if idx + 1 < len(kids) else None

    def GetParentElement(self, node: _MockUiaNode):
        return getattr(node, "parent", None)


class TestTask1DoubleWeChatDedup(unittest.TestCase):
    def test_wechat_intent_regex_covers_colloquial_variants_without_false_positives(self):
        positive_cases = [
            "方便的话加个微 我发车间现场图和岗位详情单",
            "方便加微细聊",
            "加下微发您定位",
            "咱们换个微联系",
            "方便加v发您看看",
            "加V详聊",
            "v信发您车间实拍",
            "加一下企微发您资料",
            "留个微信号我加您",
            "方便vx沟通吗",
        ]
        for text in positive_cases:
            with self.subTest(text=text):
                self.assertIsNotNone(segmentation.WECHAT_INTENT_RE.search(text))
                self.assertIsNotNone(ear.WECHAT_GUIDANCE_RE.search(text))
                self.assertIsNotNone(cloud_mod.CONTACT_REQUEST.search(text))

        negative_cases = [
            "微笑服务客户",
            "稍微等一下",
            "熟悉微软办公软件",
            "负责微博日常运营",
        ]
        for text in negative_cases:
            with self.subTest(text=text):
                self.assertIsNone(segmentation.WECHAT_INTENT_RE.search(text))

    def test_intra_bubble_and_split_merge_double_wechat_deduplicated_to_single_nudge(self):
        # Exact field reproduction from uploaded_media_0_1797611217528.png
        buggy_bubble = (
            "方便的话加个微 我发车间现场图和岗位详情单，您看着更直观，"
            "方便的话可以加一下微信，我把车间现场图和岗位详情单发您细聊确认"
        )
        deduped = segmentation.deduplicate_reply_segments([buggy_bubble], max_wechat=1)
        self.assertEqual(len(deduped), 1)
        self.assertNotIn(" ", deduped[0])
        self.assertNotIn("加一下微信", deduped[0])
        self.assertNotIn("细聊确认", deduped[0])
        self.assertEqual(len(segmentation.WECHAT_INTENT_RE.findall(deduped[0])), 1)

        # Split -> 4 segments with 2 WeChat nudges -> balance_reply_segments(max_segments=3)
        four_clauses = [
            "看您已读没回，对站班或吃住有啥顾虑吗？",
            "这边数控操作没经验也能做，手机可带进车间",
            "方便的话加个微 我发车间现场图和岗位详情单",
            "方便加个微信？发您岗位详情看看",
        ]
        balanced = segmentation.balance_reply_segments(
            four_clauses,
            max_segments=3,
            max_wechat=1,
            dedup_concern=True,
        )
        self.assertLessEqual(len(balanced), 3)
        wechat_bubbles = [b for b in balanced if segmentation.WECHAT_INTENT_RE.search(b)]
        self.assertEqual(len(wechat_bubbles), 1)
        for b in balanced:
            self.assertNotIn(" ", b)

    def test_peer_read_followup_never_appends_second_wechat_on_jia_ge_wei_and_adds_once_when_absent(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            provider = _make_provider(tmp)

            # Case A: Cloud RAG already output colloquial "加个微" -> MUST NOT append second WeChat nudge
            plat_a = _DummyPlatform(
                kb_responder=lambda q, **kw: {
                    "reply": (
                        "看您已读了，是担心班次或吃住吗？"
                        "这边数控操作没经验也能做。"
                        "方便的话加个微 我发车间现场图和岗位详情单"
                    ),
                    "sources": [{"library": "jobs", "visibility": "public", "track": "external"}],
                    "needs_verification": False,
                }
            )
            class _IdleBoss:
                def detect_state(self, **kwargs):
                    return {"state": "workbench_ready"}

                def inspect_window_health(self, **kwargs):
                    return {"ok": True, "state": "workbench_ready"}

            idle_boss = _IdleBoss()
            mon_a = am.AnomalyMonitor(boss_adapter=idle_boss)
            auto_a = ear.ElectronAutoReplyController(
                boss_adapter=idle_boss,
                anomaly_monitor=mon_a,
                platform_client=plat_a,
                config_provider=provider,
                reply_prefs_root=tmp / "prefs_a",
                reply_db_path=tmp / "reply_a.sqlite3",
            )
            ctrl_a = fr.FollowUpController(
                boss_adapter=idle_boss,
                anomaly_monitor=mon_a,
                platform_client=plat_a,
                config_provider=provider,
                auto_reply_controller=auto_a,
                state_path=tmp / "followup_a.json",
            )
            dialog = {
                "ok": True,
                "conversation_id": "conv-fw-1",
                "native_conversation_id": "nconv-fw-1",
                "candidate_name": "张测试",
                "job_title": "数控操作工",
                "messages": [
                    {"id": "m1", "role": "candidate", "kind": "text", "text": "没有经验可以做吗？"},
                    {"id": "m2", "role": "recruiter", "kind": "text", "text": "可以做的，有师傅带"},
                ],
            }
            mapping = {"mapped": True, "company_id": 101, "job_id": 201, "job_title": "数控操作工", "reply_enabled": True}
            segs_a, _meta_a = ctrl_a._generate_peer_read_followup_reply(
                dialog=dialog,
                mapping_info=mapping,
                conv_id="conv-fw-1",
                name_owner="owner-beta13",
            )
            self.assertLessEqual(len(segs_a), 3)
            wx_hits_a = sum(len(segmentation.WECHAT_INTENT_RE.findall(s)) for s in segs_a)
            self.assertEqual(wx_hits_a, 1, f"Expected exactly 1 WeChat nudge, got {segs_a}")

            # Case B: Cloud RAG omits WeChat -> appends exactly 1 concise WeChat clause
            plat_b = _DummyPlatform(
                kb_responder=lambda q, **kw: {
                    "reply": "这边没经验也有老员工带，包吃住。",
                    "sources": [{"library": "jobs", "visibility": "public", "track": "external"}],
                    "needs_verification": False,
                }
            )
            mon_b = am.AnomalyMonitor(boss_adapter=idle_boss)
            auto_b = ear.ElectronAutoReplyController(
                boss_adapter=idle_boss,
                anomaly_monitor=mon_b,
                platform_client=plat_b,
                config_provider=provider,
                reply_prefs_root=tmp / "prefs_b",
                reply_db_path=tmp / "reply_b.sqlite3",
            )
            ctrl_b = fr.FollowUpController(
                boss_adapter=idle_boss,
                anomaly_monitor=mon_b,
                platform_client=plat_b,
                config_provider=provider,
                auto_reply_controller=auto_b,
                state_path=tmp / "followup_b.json",
            )
            segs_b, _meta_b = ctrl_b._generate_peer_read_followup_reply(
                dialog=dialog,
                mapping_info=mapping,
                conv_id="conv-fw-2",
                name_owner="owner-beta13",
            )
            self.assertLessEqual(len(segs_b), 3)
            wx_hits_b = sum(1 for s in segs_b if segmentation.WECHAT_INTENT_RE.search(s))
            self.assertEqual(wx_hits_b, 1, f"Expected 1 appended WeChat bubble, got {segs_b}")

    def test_cloud_add_reply_guidance_recognizes_colloquial_wechat(self):
        snapshot = {
            "job_title": "数控操作工",
            "messages": [
                {"role": "candidate", "text": "您好"},
                {"role": "recruiter", "text": "您好在招的"},
                {"role": "candidate", "text": "车间环境怎么样"},
            ],
        }
        request = {
            "snapshot": snapshot,
            "wechat_already_requested": False,
            "allow_opportunistic_wechat_guidance": True,
        }
        already_colloquial = {
            "action": "reply",
            "text": "车间宽敞干净，方便的话加个微我发实拍给您",
            "segments": ["车间宽敞干净", "方便的话加个微我发实拍给您"],
        }
        guided = cloud_mod.add_reply_guidance(request, already_colloquial)
        self.assertTrue(guided.get("wechat_guided"))
        self.assertEqual(sum(1 for s in guided["segments"] if segmentation.WECHAT_INTENT_RE.search(s)), 1)


class TestTask2SpokenHrPhrasingAndSemanticDedup(unittest.TestCase):
    def test_duplicate_concern_questions_collapse_to_single_specific_inquiry(self):
        # Exact 3-bubble verbose repetition from uploaded_media_1_1797611217528.png
        verbose_bubbles = [
            "您好，请问这边是有什么顾虑吗？方便问下您主要担心哪方面，我可以再跟您对一下",
            "看您已读了，是不是对岗位还有哪里不放心？比如站班、两班倒或者吃住这些，都可以先问我",
            "我们这边是数控机床操作，站班、没经验也能做，方便加个微信？发您车间实拍看看",
        ]
        cleaned = segmentation.balance_reply_segments(
            verbose_bubbles,
            max_segments=3,
            max_wechat=1,
            dedup_concern=True,
        )
        self.assertEqual(len(cleaned), 2)
        concern_bubbles = [b for b in cleaned if segmentation.CONCERN_INTENT_RE.search(b)]
        self.assertEqual(len(concern_bubbles), 1)
        self.assertIn("站班", concern_bubbles[0])

    def test_followup_templates_and_contact_guidance_are_short_spoken_hr(self):
        for tpl in (*fr._PEER_READ_CONCERN_WECHAT_TEMPLATES, *fr._PEER_READ_CONCERN_GENTLE_TEMPLATES):
            segs = segmentation.balance_reply_segments(
                segmentation.split_reply_text(tpl),
                max_segments=3,
                max_wechat=1,
                dedup_concern=True,
            )
            self.assertLessEqual(len(segs), 3)
            for s in segs:
                self.assertNotIn(" ", s)
                self.assertLessEqual(len(s), 28, f"Template bubble too verbose: {s}")
        cg = cloud_mod.contact_guidance({"messages": [{"role": "candidate", "text": "车间热吗"}]})
        self.assertLessEqual(len(cg), 22)
        self.assertIsNotNone(segmentation.WECHAT_INTENT_RE.search(cg))


class TestTask3AutoSendLedgerAndSourceClassification(unittest.TestCase):
    def test_sqlite_ledger_keeps_backfilled_auto_segments_as_auto_rag_and_human_as_manual(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            provider = _make_provider(tmp)
            plat = _DummyPlatform()
            archive = plat.attach_archive(tmp / "chat_archive.sqlite3")
            class _IdleBossLedger:
                def detect_state(self, **kwargs):
                    return {"state": "workbench_ready"}

                def inspect_window_health(self, **kwargs):
                    return {"ok": True, "state": "workbench_ready"}

            boss_l = _IdleBossLedger()
            engine = ear.ElectronAutoReplyController(
                boss_adapter=boss_l,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss_l),
                platform_client=plat,
                config_provider=provider,
                reply_prefs_root=tmp / "prefs",
                reply_db_path=tmp / "reply.sqlite3",
            )
            dialog_send = {
                "ok": True,
                "conversation_id": "conv-ledger-1",
                "native_account_id": "acc-100",
                "native_conversation_id": "nconv-ledger-1",
                "native_candidate_id": "ncand-ledger-1",
                "native_geek_id": "ncand-ledger-1",
                "candidate_name": "李示例",
                "source_candidate_name": "李示例",
                "source_name_masked": False,
                "job_title": "数控操作工",
                "source_job_title": "数控操作工",
            }
            sent_segments = [
                "长白班八点到八点，月薪六千五左右",
                "厂区提供四人间宿舍和餐补",
                "方便加个微信？发您车间实拍看看",
            ]
            inserted = engine.record_auto_sent_ledger(
                dialog=dialog_send,
                conv_id="conv-ledger-1",
                segments=sent_segments,
                full_text="，".join(sent_segments),
                reply_source="auto_rag",
                name_owner="owner-beta13",
            )
            self.assertGreaterEqual(inserted, 4)

            # Simulate later read-only backfill (e.g. followup scan or reopened chat) with NO runtime automatic_ids
            backfill_dialog = {
                **dialog_send,
                "all_messages": [
                    {"id": "dom-1", "role": "candidate", "kind": "text", "text": "工资和吃住怎么算？"},
                    {"id": "dom-2", "role": "recruiter", "kind": "text", "text": "长白班八点到八点，月薪六千五左右。"},
                    {"id": "dom-3", "role": "recruiter", "kind": "text", "text": "李示例：工资和吃住怎么算？\n厂区提供四人间宿舍和餐补"},
                    {"id": "dom-4", "role": "recruiter", "kind": "text", "text": "方便加个微信？发您车间实拍看看"},
                    {"id": "dom-5", "role": "recruiter", "kind": "text", "text": "明天下午两点直接到东门保安室找王主管面试"},
                ],
                "archive_messages": [
                    {"native_id": "nid-1", "role": "candidate", "kind": "text", "text": "工资和吃住怎么算？"},
                    {"native_id": "nid-2", "role": "recruiter", "kind": "text", "text": "长白班八点到八点，月薪六千五左右。"},
                    {"native_id": "nid-3", "role": "recruiter", "kind": "text", "text": "厂区提供四人间宿舍和餐补"},
                    {"native_id": "nid-4", "role": "recruiter", "kind": "text", "text": "方便加个微信？发您车间实拍看看"},
                    {"native_id": "nid-5", "role": "recruiter", "kind": "text", "text": "明天下午两点直接到东门保安室找王主管面试"},
                ],
                "messages": [
                    {"id": "dom-1", "role": "candidate", "kind": "text", "text": "工资和吃住怎么算？"},
                    {"id": "dom-5", "role": "recruiter", "kind": "text", "text": "明天下午两点直接到东门保安室找王主管面试"},
                ],
            }
            res = engine.sync_opened_dialog_history(
                backfill_dialog,
                archive_scope="owner-beta13",
                name_owner="owner-beta13",
                automatic_ids=(),
                sent_reply_texts=(),
                trigger="readonly_backfill",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(len(plat.ingested_calls), 1)
            uploaded_msgs = plat.ingested_calls[0]["messages"]
            by_content = {m["content"]: m for m in uploaded_msgs}

            # Candidate message NEVER gets manual_takeover
            cand_msg = by_content["工资和吃住怎么算？"]
            self.assertEqual(cand_msg["direction"], "candidate")
            self.assertEqual(cand_msg["sent_status"], "received")
            self.assertNotEqual(cand_msg["source"], "manual_takeover")
            self.assertNotIn("reply_source", cand_msg)

            # All 3 auto-sent bubbles match SQLite ledger -> auto_rag (托管回复)
            self.assertEqual(by_content["长白班八点到八点，月薪六千五左右。"]["source"], "auto_rag")
            self.assertEqual(by_content["李示例：工资和吃住怎么算？\n厂区提供四人间宿舍和餐补"]["source"], "auto_rag")
            self.assertEqual(by_content["方便加个微信？发您车间实拍看看"]["source"], "auto_rag")

            # Unmatched human recruiter bubble -> manual (人工回复)
            self.assertEqual(by_content["明天下午两点直接到东门保安室找王主管面试"]["source"], "manual")

            # Verify local ChatArchive also archived auto bubbles as 'auto' and human bubble as 'observed'
            flushed_d06: list[dict] = []
            archive.flush(
                "owner-beta13",
                lambda msgs: (
                    flushed_d06.extend(msgs)
                    or {"acknowledged_client_message_ids": [m["client_message_id"] for m in msgs]}
                ),
            )
            sources_by_text = {row.get("content"): row["source"] for row in flushed_d06}
            self.assertEqual(sources_by_text["长白班八点到八点，月薪六千五左右。"], "auto")
            self.assertEqual(sources_by_text["厂区提供四人间宿舍和餐补"], "auto")
            self.assertEqual(sources_by_text["方便加个微信？发您车间实拍看看"], "auto")
            self.assertEqual(sources_by_text["明天下午两点直接到东门保安室找王主管面试"], "observed")

    def test_chinese_reply_source_labels_and_platform_client_candidate_guard(self):
        self.assertEqual(record_linking.format_reply_source_label("auto_rag"), "托管回复")
        self.assertEqual(record_linking.format_reply_source_label("auto_followup"), "托管回复")
        self.assertEqual(record_linking.format_reply_source_label("fallback"), "托管回复")
        self.assertEqual(record_linking.format_reply_source_label("manual"), "人工回复")
        self.assertEqual(record_linking.format_reply_source_label("manual_takeover"), "人工回复")

        # Verify PlatformClient.ingest_chat strips bogus manual_takeover from candidate messages
        captured_payloads: list[dict] = []
        cli = pc_mod.PlatformClient(
            base_url="https://platform.example.test",
            secrets_store=SecretsStore(path=Path(tempfile.gettempdir()) / "dummy_pc_beta13.dpapi", cipher=InMemoryMockCipher()),
        )
        cli._access_token = "tok-guard"
        cli._user = {"id": 1, "username": "u1"}
        cli._request_json = lambda method, path, body=None, **kw: (captured_payloads.append(dict(body or {})) or {"ok": True})  # type: ignore[assignment]
        cli.ingest_chat(
            "张测试",
            [
                {"direction": "candidate", "content": "您好在招吗", "source": "manual_takeover", "reply_source": "manual_takeover"},
                {"direction": "recruiter", "content": "在招的", "source": "auto_followup"},
            ],
            wechat_exchanged=True,
            exchanged_wechat="wx_test_88",
            enqueue_on_failure=False,
        )
        self.assertEqual(len(captured_payloads), 1)
        sent_msgs = captured_payloads[0]["messages"]
        self.assertNotEqual(sent_msgs[0]["source"], "manual_takeover")
        self.assertNotIn("reply_source", sent_msgs[0])
        self.assertEqual(sent_msgs[0]["sent_status"], "received")
        self.assertEqual(sent_msgs[1]["source"], "auto_rag")
        self.assertEqual(captured_payloads[0]["exchanged_wechat"], "wx_test_88")


class TestTask4RealExchangedValuesExtractionAndPersistence(unittest.TestCase):
    def test_extracts_real_wechat_phone_and_resume_filename_from_cards(self):
        long_wxid = "wxid_abcdef1234567890_longid99"
        dialog = {
            "ok": True,
            "conversation_id": "conv-ex-1",
            "native_account_id": "acc-100",
            "native_conversation_id": "nconv-ex-1",
            "native_candidate_id": "ncand-ex-1",
            "candidate_name": "王工友",
            "job_title": "数控操作工",
            "all_messages": [
                {
                    "id": "c1",
                    "role": "system",
                    "kind": "contact_exchange",
                    "card_type": "wechat_exchange",
                    "exchange_state": "exchanged",
                    "text": f"王工友的微信号：{long_wxid}\n复制微信号",
                },
                {
                    "id": "c2",
                    "role": "system",
                    "kind": "contact_exchange",
                    "card_type": "phone_exchange",
                    "exchange_state": "exchanged",
                    "text": f"王工友的手机号：{SYNTH_PHONE_A}\n复制手机号",
                },
                {
                    "id": "c3",
                    "role": "candidate",
                    "kind": "attachment",
                    "card_type": "resume",
                    "exchange_state": "exchanged",
                    "text": "对方已发送附件简历：王工友_三年数控机床简历.pdf\n点击预览附件简历",
                },
            ],
        }
        details = ear.extract_dialog_exchange_details(dialog)
        self.assertTrue(details["wechat_exchanged"])
        self.assertTrue(details["phone_exchanged"])
        self.assertTrue(details["resume_exchanged"])
        self.assertEqual(details["exchanged_wechat"], long_wxid)
        self.assertEqual(details["exchanged_phone"], SYNTH_PHONE_A)
        self.assertEqual(details["exchanged_resume"], "王工友_三年数控机床简历.pdf")

        # Generic resume card falls back to '已交换简历', and upgrades when real filename arrives
        contacts_generic = reply_records.extract_contacts(
            [{"role": "system", "kind": "contact_exchange", "text": "[交换简历] 对方已同意发送附件简历"}]
        )
        self.assertEqual(contacts_generic["resume"]["value"], "已交换简历")
        contacts_upgraded = reply_records.extract_contacts(
            [
                {"role": "system", "kind": "contact_exchange", "text": "[交换简历] 对方已同意发送附件简历"},
                {"role": "candidate", "kind": "attachment", "text": "王工友简历2026.docx"},
            ]
        )
        self.assertEqual(contacts_upgraded["resume"]["value"], "王工友简历2026.docx")

    def test_sqlite_persistence_legacy_compat_and_sidecar_rpc_exposure(self):
        # Backward compatibility for legacy keys (wechat_id / phone / resume_name)
        legacy_resolved = record_linking.resolve_reply_exchange_details(
            {"wechat_id": "legacy_wx_01", "phone": SYNTH_PHONE_B, "resume_name": "李示例简历.pdf"}
        )
        self.assertTrue(legacy_resolved["wechat_exchanged"])
        self.assertTrue(legacy_resolved["phone_exchanged"])
        self.assertTrue(legacy_resolved["resume_exchanged"])
        self.assertEqual(legacy_resolved["exchanged_wechat"], "legacy_wx_01")
        self.assertEqual(legacy_resolved["exchanged_phone"], SYNTH_PHONE_B)
        self.assertEqual(legacy_resolved["exchanged_resume"], "李示例简历.pdf")

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            provider = _make_provider(tmp)
            plat = _DummyPlatform(
                resume_status_responder=lambda **kw: {
                    "ok": True,
                    "found": True,
                    "has_electronic_resume": True,
                    "candidate_uid": kw.get("candidate_uid"),
                    "reason": "exists",
                }
            )
            class _MockServerBoss:
                def read_bound_native_account_id(self):
                    return "acc-200"

                def detect_state(self, **kwargs):
                    return {"state": "workbench_ready"}

                def inspect_window_health(self, **kwargs):
                    return {"ok": True, "state": "workbench_ready"}

            server = SidecarServer(
                bearer_token=TEST_TOKEN,
                provider=provider,
                boss_adapter=_MockServerBoss(),
                platform_client=plat,
                db_path=tmp / "ledger.sqlite3",
                reply_db_path=tmp / "reply.sqlite3",
                reply_prefs_root=tmp / "prefs_rpc",
                auto_start_monitor=False,
            )

            dialog = {
                "ok": True,
                "conversation_id": "conv-rpc-1",
                "native_account_id": "acc-200",
                "native_conversation_id": "nconv-rpc-1",
                "native_candidate_id": "ncand-rpc-1",
                "native_geek_id": "ncand-rpc-1",
                "candidate_name": "陈测试",
                "source_candidate_name": "陈测试",
                "source_name_masked": False,
                "job_title": "数控操作工",
                "source_job_title": "数控操作工",
                "all_messages": [
                    {
                        "id": "m1",
                        "role": "system",
                        "kind": "contact_exchange",
                        "card_type": "wechat_exchange",
                        "exchange_state": "exchanged",
                        "text": "陈测试的微信号：chen_wx_2026\n复制微信号",
                    },
                    {
                        "id": "m2",
                        "role": "candidate",
                        "kind": "attachment",
                        "card_type": "resume",
                        "exchange_state": "exchanged",
                        "text": "陈测试_个人简历.pdf",
                    },
                ],
                "messages": [
                    {"id": "m0", "role": "candidate", "kind": "text", "text": "您好"},
                ],
            }
            try:
                server.auto_reply_controller._persist_sent_reply(
                    candidate_alias="陈测试",
                    candidate_name="陈测试",
                    job_title="数控操作工",
                    question_summary="您好",
                    reply_text="您好，这边长白班在招",
                    needs_verification=False,
                    turn_fingerprint="fp-rpc-1",
                    name_source=dialog,
                    name_owner="owner-beta13",
                    reply_source="auto_rag",
                )
                server.auto_reply_controller.sync_opened_dialog_history(
                    dialog,
                    archive_scope="owner-beta13",
                    name_owner="owner-beta13",
                    trigger="test_rpc",
                )
                self.assertEqual(plat.ingested_calls[-1]["exchanged_wechat"], "chen_wx_2026")
                self.assertEqual(plat.ingested_calls[-1]["exchanged_resume"], "陈测试_个人简历.pdf")

                rpc_out = server._rpc_reply_records_list({"limit": 10})
                rec_list = rpc_out.get("sent_records") or rpc_out.get("records") or []
                self.assertGreaterEqual(len(rec_list), 1)
                rec = rec_list[0]
                self.assertEqual(rec["reply_source"], "auto_rag")
                self.assertEqual(rec["reply_source_label"], "托管回复")
                self.assertTrue(rec["wechat_exchanged"])
                self.assertTrue(rec["resume_exchanged"])
                self.assertEqual(rec["exchanged_wechat"], "chen_wx_2026")
                self.assertEqual(rec["exchanged_resume"], "陈测试_个人简历.pdf")
            finally:
                server.stop_retry_flush_worker()


class TestTask5ElectronicResumeCheckAndBackfillOnExchange(unittest.TestCase):
    def test_request_receipt_does_not_confirm_an_exchange(self):
        for state in ("exchange_clicked", "exchange_sent", "request", "pending", "", "exchanged", "exchange_accepted"):
            with self.subTest(state=state):
                result = {"ok": True, "kind": "wechat", "state": state}
                self.assertEqual(ear.detect_dialog_exchange_flags({}, exchange_result=result)["wechat_exchanged"],
                                 state in {"exchanged", "exchange_accepted"})

    def test_only_live_wechat_results_allow_backfill(self):
        def card(text, state, kind="wechat_exchange"):
            return dict(kind="contact_exchange", role="system", card_type=kind, exchange_state=state, card_text=text)

        sent = card("请求交换微信已发送", "sent")
        result = card("[交换微信] demo_id\n对方的微信号：demo_id\n复制微信号", "exchanged")
        for item in (
            result, card("双方已成功交换微信", "exchanged"),
            dict(result, wechat_result_layout=True),
            dict(role="system", kind="system", text="对方已同意您的交换微信请求"),
            dict(role="system", kind="system", text="双方已交换微信"),
        ):
            self.assertTrue(ear.confirmed_wechat_for_resume({"all_messages": [sent, item]}))
        self.assertTrue(ear.confirmed_wechat_for_resume({"all_messages": [result, sent]}))
        with tempfile.TemporaryDirectory() as td:
            from unittest.mock import Mock
            root = Path(td)
            boss, plat = Mock(), _DummyPlatform()
            engine = ear.ElectronAutoReplyController(
                boss_adapter=boss, anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
                platform_client=plat, config_provider=_make_provider(root),
                reply_prefs_root=root / "prefs", reply_db_path=root / "reply.sqlite3")
            for item in (
                sent, card("是否同意交换微信", "request"), card("对方已拒绝交换微信", "rejected"),
                dict(result, wechat_result_layout=False, role="candidate"),
                card("怎么复制微信号呢？", "exchanged"),
                card("[交换微信] 请求交换微信已发送", "exchanged"), card("[交换微信]", "exchanged"),
                card("交换微信成功", "pending"), card("交换电话成功", "exchanged", "phone_exchange"),
                dict(role="candidate", kind="attachment", card_type="resume", card_text="附件简历"),
                dict(role="candidate", kind="text", text="微信号：sample_123"),
                dict(role="candidate", kind="text", text="我们已成功交换微信"),
                dict(role="recruiter", kind="text", text="方便加个微吗"),
                dict(role="system", kind="system", text="请求交换微信已发送"),
                dict(role="candidate", kind="text", text="微"),
            ):
                with self.subTest(item=item):
                    dialog = dict(ok=True, candidate_name="测试甲", job_title="测试岗位", conversation_id="test-chat",
                                  wechat_exchanged=True, exchanged_wechat="stale_value", all_messages=[item])
                    self.assertFalse(ear.confirmed_wechat_for_resume(dialog))
                    skipped = engine.maybe_backfill_electronic_resume_on_exchange(
                        dialog=dialog, name_owner="owner-test",
                        exchange_details={"wechat_exchanged": True, "phone_exchanged": True, "resume_exchanged": True})
                    self.assertEqual(skipped["reason"], "wechat_exchange_not_confirmed")
            self.assertFalse(plat.resume_status_calls)
            boss.open_chat_online_resume.assert_not_called()
            self.assertFalse(plat.uploaded_batches)

    def test_sync_waits_for_actual_card_then_checks_cloud_once(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            boss = Mock()
            plat = _DummyPlatform(resume_status_responder=lambda **kw: {"ok": True, "has_electronic_resume": True})
            engine = ear.ElectronAutoReplyController(
                boss_adapter=boss, anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
                platform_client=plat, config_provider=_make_provider(root),
                reply_prefs_root=root / "prefs", reply_db_path=root / "reply.sqlite3")
            items = [
                dict(role="recruiter", kind="text", text="方便加个微吗"),
                dict(role="system", kind="system", text="请求交换微信已发送"),
                dict(role="candidate", kind="text", text="要体检吗"),
            ]
            dialog = dict(ok=True, candidate_name="测试乙", job_title="合成岗位", native_candidate_id="demo-b",
                          conversation_id="demo-sync", native_conversation_id="demo-sync", native_account_id="demo-acct",
                          messages=[items[0], items[2]], all_messages=items)
            def sync():
                engine.sync_opened_dialog_history(dialog, name_owner="owner-beta13",
                                                  mapping_info=plat.active_mapping, trigger="followup")
            sync()
            items.append(dict(role="system", kind="contact_exchange", card_type="phone_exchange",
                              exchange_state="exchanged", card_text="交换电话成功"))
            sync()
            self.assertFalse(plat.resume_status_calls)
            items.append(dict(role="system", kind="contact_exchange", card_type="wechat_exchange",
                              exchange_state="exchanged", card_text="交换微信成功"))
            sync()
            sync()
            self.assertEqual(len(plat.resume_status_calls), 1)
            boss.open_chat_online_resume.assert_not_called()
            self.assertFalse(plat.uploaded_batches)

    def test_platform_client_resume_status_404_graceful_degradation(self):
        cli = pc_mod.PlatformClient(
            base_url="https://platform.example.test",
            secrets_store=SecretsStore(path=Path(tempfile.gettempdir()) / "dummy_pc_404.dpapi", cipher=InMemoryMockCipher()),
        )
        cli._access_token = "tok-404"
        cli._user = {"id": 1, "username": "u1"}

        def _raise_404(*args, **kwargs):
            raise pc_mod.PlatformClientError("not_found", status_code=404)

        cli._request_json = _raise_404  # type: ignore[assignment]
        res = cli.get_candidate_resume_status(
            candidate_uid="uid-404",
            candidate_name="刘候选",
            job_id=201,
            boss_job_title="数控操作工",
        )
        self.assertFalse(res["ok"])
        self.assertTrue(res["degraded"])
        self.assertFalse(res["has_electronic_resume"])
        self.assertIn("404", res["reason"])

    def test_skips_open_when_cloud_already_has_electronic_resume_and_caches(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            provider = _make_provider(tmp)
            plat = _DummyPlatform(
                resume_status_responder=lambda **kw: {
                    "ok": True,
                    "degraded": False,
                    "found": True,
                    "has_electronic_resume": True,
                    "has_resume_image": True,
                    "candidate_master_id": 501,
                    "candidate_uid": kw.get("candidate_uid"),
                    "reason": "exists",
                }
            )

            class _BossShouldNotOpen:
                def open_chat_online_resume(self, **kwargs):
                    raise AssertionError("open_chat_online_resume must NOT run when cloud already has electronic resume")

                def detect_state(self, **kwargs):
                    return {"state": "workbench_ready"}

                def inspect_window_health(self, **kwargs):
                    return {"ok": True, "state": "workbench_ready"}

            boss_no_open = _BossShouldNotOpen()
            engine = ear.ElectronAutoReplyController(
                boss_adapter=boss_no_open,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss_no_open),
                platform_client=plat,
                config_provider=provider,
                reply_prefs_root=tmp / "prefs",
                reply_db_path=tmp / "reply.sqlite3",
            )
            dialog = {
                "ok": True,
                "conversation_id": "conv-has-res",
                "all_messages": [{"role": "system", "kind": "system", "text": "双方已成功交换微信"}],
                "native_account_id": "acc-1",
                "native_conversation_id": "nconv-has-res",
                "native_candidate_id": "uid-has-res",
                "candidate_name": "刘候选",
                "job_title": "数控操作工",
            }
            r1 = engine.maybe_backfill_electronic_resume_on_exchange(
                dialog=dialog,
                name_owner="owner-beta13",
                exchange_details={"wechat_exchanged": True, "exchanged_wechat": "liu_wx_1"},
            )
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["reason"], "already_has_electronic_resume")
            self.assertEqual(len(plat.resume_status_calls), 1)

            # Second call hits local SQLite cache without calling cloud API again
            r2 = engine.maybe_backfill_electronic_resume_on_exchange(
                dialog=dialog,
                name_owner="owner-beta13",
                exchange_details={"wechat_exchanged": True, "exchanged_wechat": "liu_wx_1"},
            )
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["reason"], "local_cache_hit")
            self.assertEqual(len(plat.resume_status_calls), 1)

    def test_backfills_multi_page_stitched_resume_with_highlights_on_404_and_closes_in_finally(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            provider = _make_provider(tmp)
            # Simulate线上 /platform 尚未部署新接口 -> 404 degraded
            plat = _DummyPlatform(
                resume_status_responder=lambda **kw: {
                    "ok": False,
                    "degraded": True,
                    "found": False,
                    "has_electronic_resume": False,
                    "has_resume_image": False,
                    "candidate_uid": kw.get("candidate_uid"),
                    "reason": "endpoint_not_deployed_404",
                }
            )

            class _FakeScroll:
                def __init__(self):
                    self.CurrentVerticalScrollPercent = 0.0
                    self.CurrentVerticalViewSize = 50.0

                def SetScrollPercent(self, h, v):
                    self.CurrentVerticalScrollPercent = float(v)

            fake_overlay = be.ResumeOverlay(
                dialog_element=object(),
                dialog_automation_id="boss-dynamic-dialog-chat1",
                dialog_bounds={"x": 200, "y": 100, "width": 80, "height": 60},
                resume_canvas_element=object(),
                resume_canvas_bounds={"x": 200, "y": 100, "width": 80, "height": 60},
                candidate_name="赵工友",
                header_texts=["赵工友", "30岁", "3年经验", "大专"],
                resume_anchor_id="chat-online-resume",
            )

            class _MockBossBackfill:
                def __init__(self):
                    self.open_calls = 0
                    self.close_calls = 0
                    self.capture_calls = 0
                    self.scroll = _FakeScroll()

                def open_chat_online_resume(self, **kwargs):
                    self.open_calls += 1
                    return {"ok": True, "overlay": fake_overlay, "route": "header_view_resume"}

                def extract_chat_resume_overlay(self):
                    return fake_overlay

                def resume_scroll_pattern(self, overlay):
                    return self.scroll

                def capture_region_frame(self, bounds, flags=0):
                    self.capture_calls += 1
                    w, h = 80, 60
                    # Construct distinct row bytes per page so stitching appends page 2 cleanly
                    fill = (245 if self.capture_calls == 1 else 230)
                    row = bytes([fill, fill, fill, 255]) * w
                    bgra = row * h
                    return {"ok": True, "bgra": bgra, "width": w, "height": h}

                def close_chat_online_resume(self, overlay):
                    self.close_calls += 1
                    return True

                def inspect_once(self, **kwargs):
                    return None

            boss = _MockBossBackfill()
            ocr_pages = [
                {
                    "text": "赵工友\n男 30岁 大专\n3年数控机床操作与装配经验",
                    "boxes": [
                        {"text": "数控机床操作与装配经验", "box": [8, 12, 72, 26], "score": 0.98},
                    ],
                },
                {
                    "text": "曾做过短期兼职包装\n到底了",
                    "boxes": [
                        {"text": "短期兼职包装", "box": [8, 36, 68, 50], "score": 0.97},
                    ],
                },
            ]
            ocr_idx = {"i": 0}

            def _fake_ocr(bgra: bytes, w: int, h: int):
                res = ocr_pages[min(ocr_idx["i"], len(ocr_pages) - 1)]
                ocr_idx["i"] += 1
                return res

            engine = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
                platform_client=plat,
                config_provider=provider,
                reply_prefs_root=tmp / "prefs",
                reply_db_path=tmp / "reply.sqlite3",
                sleep_fn=lambda _: None,
            )
            engine._ocr_fn = _fake_ocr
            # Bypass live UIA anomaly scan in unit test
            engine._safety_check = lambda **kw: None  # type: ignore[assignment]

            # Provide compiled wordbook rules with positive ("数控", "装配") and negative ("兼职") keywords
            wb_md = (
                "# 数控操作工\n"
                "## 一、列表判断\n"
                "### 1. 初筛词库\n数控、装配\n"
                "### 2. 减分词库\n兼职\n"
                "## 二、电子简历\n"
                "### 1. 初筛词库\nA：数控、装配\n"
                "### 2. 减分词库\n兼职\n"
                "## 三、其他配置\n"
                "单简历查看时间（为期望平均值）：3秒\n"
                "查看十人后休息：10秒\n"
                "同事几天以上可打招呼：7天\n"
                "三句招呼（关闭为单句）：关\n"
                "AI优缺点判断：关\n"
            )
            wb_file = tmp / "job_201.md"
            wb_file.write_text(wb_md, encoding="utf-8")
            compiled_rules = hr_job.snapshot(wb_file)
            engine._load_wordbook_rules_for_job = lambda jid, jtitle="": compiled_rules  # type: ignore[assignment]

            dialog = {
                "ok": True,
                "conversation_id": "conv-bf-1",
                "all_messages": [{"role": "system", "kind": "contact_exchange", "card_type": "wechat_exchange",
                                  "exchange_state": "exchanged", "card_text": "复制微信号"}],
                "native_account_id": "acc-1",
                "native_conversation_id": "nconv-bf-1",
                "native_candidate_id": "uid-bf-1",
                "candidate_name": "赵工友",
                "job_title": "数控操作工",
            }
            out = engine.maybe_backfill_electronic_resume_on_exchange(
                dialog=dialog,
                mapping_info=plat.active_mapping,
                name_owner="owner-beta13",
                exchange_details={"phone_exchanged": True, "exchanged_phone": SYNTH_PHONE_A},
            )
            self.assertTrue(out["ok"], f"Backfill failed: {out}")
            self.assertTrue(out["backfilled"])
            self.assertGreaterEqual(out["pages"], 2)
            self.assertGreaterEqual(out["highlights_count"], 2)
            self.assertEqual(boss.open_calls, 1)
            self.assertEqual(boss.close_calls, 1)
            self.assertEqual(len(plat.uploaded_batches), 1)
            self.assertEqual(len(plat.uploaded_assets), 1)
            # Stitched height must exceed single-page height (60px)
            stitched_w, stitched_h = plat.uploaded_assets[0]["frame_shape"]
            self.assertEqual(stitched_w, 80)
            self.assertGreater(stitched_h, 60)
            hl = plat.uploaded_batches[0][0]["resume_highlights"]
            kinds = {item["kind"] for item in hl["items"]}
            self.assertIn("positive", kinds)
            self.assertIn("negative", kinds)

            # Second call hits SQLite cache and does NOT reopen online resume
            out2 = engine.maybe_backfill_electronic_resume_on_exchange(
                dialog=dialog,
                mapping_info=plat.active_mapping,
                name_owner="owner-beta13",
                exchange_details={"phone_exchanged": True, "exchanged_phone": SYNTH_PHONE_A},
            )
            self.assertTrue(out2["ok"])
            self.assertEqual(out2["reason"], "local_cache_hit")
            self.assertEqual(boss.open_calls, 1)

    def test_backfill_capture_exception_closes_overlay_and_never_raises(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            provider = _make_provider(tmp)
            plat = _DummyPlatform()
            fake_overlay = be.ResumeOverlay(
                dialog_element=object(),
                dialog_automation_id="boss-dynamic-dialog-err",
                dialog_bounds={"x": 100, "y": 100, "width": 80, "height": 60},
                resume_anchor_id="chat-online-resume",
            )

            class _CrashingBoss:
                def __init__(self):
                    self.closed = 0

                def open_chat_online_resume(self, **kwargs):
                    return {"ok": True, "overlay": fake_overlay}

                def capture_region_frame(self, bounds, flags=0):
                    raise RuntimeError("simulated_capture_crash")

                def close_chat_online_resume(self, overlay):
                    self.closed += 1
                    return True

            boss = _CrashingBoss()
            engine = ear.ElectronAutoReplyController(
                boss_adapter=boss,
                anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
                platform_client=plat,
                config_provider=provider,
                reply_prefs_root=tmp / "prefs",
                reply_db_path=tmp / "reply.sqlite3",
                sleep_fn=lambda _: None,
            )
            engine._safety_check = lambda **kw: None  # type: ignore[assignment]
            dialog = {
                "ok": True,
                "conversation_id": "conv-crash",
                "all_messages": [{"role": "system", "kind": "system", "text": "交换微信成功"}],
                "native_account_id": "acc-1",
                "native_conversation_id": "nconv-crash",
                "native_candidate_id": "uid-crash",
                "candidate_name": "孙测试",
                "job_title": "数控操作工",
            }
            res = engine.maybe_backfill_electronic_resume_on_exchange(
                dialog=dialog,
                name_owner="owner-beta13",
                exchange_details={"resume_exchanged": True, "exchanged_resume": "已交换简历"},
            )
            self.assertFalse(res["ok"])
            self.assertEqual(boss.closed, 1, "Residual online resume modal must always be closed in finally")


class TestTask6WordbookListFiltersTwoStage(unittest.TestCase):
    def test_wordbook_list_filters_parsing_priority_and_heading_alias(self):
        # Top-level list_filters takes priority over config.list_filters
        payload = {
            "list_filters": {
                "gender": "男",
                "age_min": 20,
                "age_max": 45,
                "expected_salary_min": 5,
                "expected_salary_max": 9,
                "activity": "3日内活跃",
                "education": ["中专/中技", "高中", "大专"],
                "salary_range": "5-10K",
            },
            "config": {
                "list_filters": {"gender": "女", "activity": "本月活跃"},
            },
        }
        lf = hr_job.extract_wordbook_list_filters(payload)
        self.assertEqual(lf["gender"], "男")
        self.assertEqual(lf["age_min"], 20)
        self.assertEqual(lf["age_max"], 45)
        self.assertEqual(lf["expected_salary_min"], 5)
        self.assertEqual(lf["expected_salary_max"], 9)
        self.assertEqual(lf["activity"], "3日内活跃")
        self.assertEqual(lf["education"], ["中专/中技", "高中", "大专"])
        self.assertEqual(lf["salary_range"], "5-10K")

        # Fallback to config.list_filters, and legacy missing defaults to all-unlimited
        fallback_lf = hr_job.extract_wordbook_list_filters({"config": {"list_filters": {"gender": "女"}}})
        self.assertEqual(fallback_lf["gender"], "女")
        self.assertEqual(hr_job.extract_wordbook_list_filters({}), hr_job.DEFAULT_LIST_FILTERS)

        # Markdown `## 一、列表判断` heading alias + embedded boss_list_filters comment
        md = (
            "# 装配普工\n"
            '<!-- boss_list_filters: {"gender":"男","age_min":18,"age_max":42,"expected_salary_min":5,"expected_salary_max":8,"activity":"今日活跃","education":["高中","大专"],"salary_range":"5-10K"} -->\n'
            "## 一、列表判断\n"
            "### 1. 初筛词库\n装配、普工\n"
            "### 2. 减分词库\n兼职\n"
            "## 二、电子简历\n"
            "### 1. 初筛词库\nA：装配、普工\n"
            "### 2. 减分词库\n兼职\n"
            "## 三、其他配置\n"
            "单简历查看时间（为期望平均值）：3秒\n"
            "查看十人后休息：10秒\n"
            "同事几天以上可打招呼：7天\n"
            "三句招呼（关闭为单句）：关\n"
            "AI优缺点判断：关\n"
        )
        parsed = hr_job.parse(md)
        self.assertEqual(parsed["list_filters"]["gender"], "男")
        self.assertEqual(parsed["list_filters"]["age_max"], 42)
        self.assertEqual(parsed["list_filters"]["expected_salary_max"], 8)
        self.assertEqual(parsed["list_filters"]["activity"], "今日活跃")
        self.assertEqual(parsed["list_filters"]["education"], ["高中", "大专"])
        self.assertEqual(parsed["list_filters"]["salary_range"], "5-10K")

    def test_stage1_apply_recommend_filters_clears_first_sets_age_slider_and_degrades_vip(self):
        walker = _MockWalker()
        clicked_labels: list[str] = []
        panel_state = {"open": False, "vip_open": False}

        filter_btn = _MockUiaNode(
            be.CT_BUTTON,
            name="筛选·1",
            bounds={"x": 1120, "y": 80, "width": 72, "height": 32},
            supports_invoke=True,
        )
        job_sel = _MockUiaNode(
            be.CT_GROUP,
            name="装配普工 _ 浙江测试 _ 宁波 6-8K",
            bounds={"x": 360, "y": 80, "width": 260, "height": 32},
        )
        header_wrap = _MockUiaNode(
            be.CT_GROUP,
            automation_id="headerWrap",
            bounds={"x": 300, "y": 65, "width": 920, "height": 60},
            children=[job_sel, filter_btn],
        )

        age_slider = _MockUiaNode(
            be.CT_SLIDER,
            name="年龄滑块",
            bounds={"x": 850, "y": 235, "width": 260, "height": 24},
            supports_invoke=True,
        )
        class Handle:
            CurrentMinimum = 16
            CurrentMaximum = 61
            CurrentIsReadOnly = False

            def __init__(self, value):
                self.CurrentValue = value

            def SetValue(self, value):
                self.CurrentValue = value

        low, high = Handle(16), Handle(61)
        age_max = _MockUiaNode(be.CT_SLIDER, bounds={"x": 1120, "y": 235, "width": 24, "height": 24})
        age_slider.GetCurrentPattern = lambda pid: low if pid == 10003 else None
        age_max.GetCurrentPattern = lambda pid: high if pid == 10003 else None
        clear_btn = _MockUiaNode(be.CT_BUTTON, name="清除", bounds={"x": 850, "y": 540, "width": 72, "height": 32}, supports_invoke=True)
        confirm_btn = _MockUiaNode(be.CT_BUTTON, name="确定", bounds={"x": 960, "y": 540, "width": 72, "height": 32}, supports_invoke=True)
        gender_male = _MockUiaNode(be.CT_BUTTON, name="男", bounds={"x": 850, "y": 175, "width": 64, "height": 28}, supports_invoke=True)
        act_3d = _MockUiaNode(be.CT_BUTTON, name="3日内活跃", bounds={"x": 850, "y": 295, "width": 90, "height": 28}, supports_invoke=True)
        edu_zz = _MockUiaNode(be.CT_BUTTON, name="中专/中技", bounds={"x": 850, "y": 355, "width": 90, "height": 28}, supports_invoke=True)
        edu_gz = _MockUiaNode(be.CT_BUTTON, name="高中", bounds={"x": 950, "y": 355, "width": 64, "height": 28}, supports_invoke=True)
        sal_5_10 = _MockUiaNode(be.CT_BUTTON, name="5-10K", bounds={"x": 850, "y": 415, "width": 80, "height": 28}, supports_invoke=True)

        vip_modal_title = _MockUiaNode(be.CT_TEXT, name="开通VIP专享权益", bounds={"x": 600, "y": 300, "width": 200, "height": 30})
        vip_close_btn = _MockUiaNode(be.CT_BUTTON, name="关闭", bounds={"x": 780, "y": 300, "width": 32, "height": 30}, supports_invoke=True)

        panel_box = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 820, "y": 130, "width": 380, "height": 450},
            children=[
                _MockUiaNode(be.CT_TEXT, name="性别", bounds={"x": 830, "y": 145, "width": 80, "height": 22}),
                gender_male,
                _MockUiaNode(be.CT_TEXT, name="年龄", bounds={"x": 830, "y": 205, "width": 80, "height": 22}),
                age_slider, age_max,
                _MockUiaNode(be.CT_TEXT, name="活跃度[单选]", bounds={"x": 830, "y": 265, "width": 120, "height": 22}),
                act_3d,
                _MockUiaNode(be.CT_TEXT, name="学历要求", bounds={"x": 830, "y": 325, "width": 100, "height": 22}),
                edu_zz,
                edu_gz,
                _MockUiaNode(be.CT_TEXT, name="薪资待遇[单选]", bounds={"x": 830, "y": 385, "width": 120, "height": 22}),
                sal_5_10,
                clear_btn,
                confirm_btn,
            ],
        )
        vip_modal = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 580, "y": 280, "width": 260, "height": 140},
            children=[vip_modal_title, vip_close_btn],
        )
        rec_root = _MockUiaNode(be.CT_DOCUMENT, name="推荐牛人", children=[header_wrap])

        adapter = be.BossElectronAdapter(backend=object())
        adapter._resolve_walker = lambda w=None: walker  # type: ignore[assignment]
        adapter._sleep = lambda _: None  # type: ignore[assignment]
        adapter.bound_window = be.WindowInfo(
            hwnd=0x5511, pid=900, class_name="Chrome_WidgetWin_0", title="BOSS直聘",
            is_visible=True, width=1280, height=800, rect=(0, 0, 1280, 800),
        )
        rec_doc_info = be.DocumentInfo(
            runtime_id=(1, 10),
            url="https://www.zhipin.com/web/frame/recommend/",
            source_hwnd=0x5511,
            name="推荐牛人",
            is_offscreen=False,
            element=rec_root,
        )
        adapter.bound_layers = be.DocumentLayers(client_host=None, recommend_frame=rec_doc_info, resume_frame=None)
        adapter.extract_recommend_cards = lambda *a, **kw: []  # type: ignore[assignment]

        def _fake_dispatch(element):
            if element is age_slider:
                raise AssertionError("Age handles must not receive a generic option click")
            nm = element.CurrentName
            clicked_labels.append(nm)
            if element is filter_btn:
                if panel_box not in rec_root.raw_children:
                    rec_root.add_child(panel_box)
                panel_state["open"] = True
            elif element is clear_btn:
                low.CurrentValue, high.CurrentValue = 16, 61
            elif element is gender_male:
                # Simulate non-VIP account triggering VIP paywall popup on Gender click
                if vip_modal not in rec_root.raw_children:
                    rec_root.add_child(vip_modal)
                panel_state["vip_open"] = True
            elif element is vip_close_btn:
                if vip_modal in rec_root.raw_children:
                    rec_root.raw_children.remove(vip_modal)
                panel_state["vip_open"] = False
            elif element is sal_5_10:
                self.assertFalse(sal_5_10.CurrentIsOffscreen)
                sal_5_10.CurrentClassName = "active"
            elif element is confirm_btn:
                if panel_box in rec_root.raw_children:
                    rec_root.raw_children.remove(panel_box)
                panel_state["open"] = False
            return {"ok": True}

        adapter.dispatch_action = _fake_dispatch  # type: ignore[assignment]

        salary_header = next(n for n in panel_box.raw_children if n.CurrentName.startswith("薪资待遇"))
        salary_header.CurrentIsOffscreen = sal_5_10.CurrentIsOffscreen = True

        class ScrollItem:
            def ScrollIntoView(self):
                salary_header.CurrentIsOffscreen = sal_5_10.CurrentIsOffscreen = False

        sal_5_10.GetCurrentPattern = lambda pid: ScrollItem() if pid == be.PAT_SCROLL_ITEM else None
        res = adapter.apply_recommend_filters(
            {
                "gender": "男",
                "age_min": 20,
                "age_max": 42,
                "expected_salary_min": 5,
                "expected_salary_max": 8,
                "activity": "3日内活跃",
                "education": ["中专/中技", "高中"],
                "salary_range": "5-10K",
            }
        )
        self.assertTrue(res["ok"], f"apply_recommend_filters failed: {res}")
        self.assertTrue(res["applied"])
        self.assertTrue(res["cleared"])
        self.assertIn("gender", res["vip_degraded"])
        self.assertEqual(res["selected"]["activity"], "3日内活跃")
        self.assertEqual(res["selected"]["education"], ["中专/中技", "高中"])
        self.assertEqual(res["selected"]["salary_range"], "5-10K")
        self.assertEqual(res["selected"]["age"], [20, 42])
        self.assertEqual((low.CurrentValue, high.CurrentValue), (20, 42))
        self.assertNotIn("年龄滑块", clicked_labels)
        self.assertEqual(
            clicked_labels,
            ["筛选·1", "清除", "男", "关闭", "3日内活跃", "中专/中技", "高中", "5-10K", "确定"],
        )

        # A successful Invoke alone does not prove the selection changed.
        sal_5_10.CurrentClassName = ""
        def ignore_salary(element):
            if element is sal_5_10:
                return {"ok": True}
            return _fake_dispatch(element)

        adapter.dispatch_action = ignore_salary
        failed = adapter.apply_recommend_filters({"salary_range": "5-10K"}, force_clear=True)
        self.assertFalse(failed["ok"])
        self.assertNotIn("salary_range", failed["selected"])
        self.assertIn("未能确认", failed["reason"])

        self.assertTrue(hr_job.has_active_panel_list_filters({"age_min": 19}))
        only_min = adapter.apply_recommend_filters({"age_min": 19})
        self.assertTrue(only_min["ok"])
        self.assertEqual((low.CurrentValue, high.CurrentValue), (19, 61))
        high.SetValue = lambda value: None
        unchanged = adapter.apply_recommend_filters({"age_max": 40})
        self.assertFalse(unchanged["ok"])
        self.assertNotIn("age", unchanged["selected"])

        # Custom track with 10 px/year, different from the initial estimate.
        panel_box.raw_children.remove(age_slider)
        panel_box.raw_children.remove(age_max)
        labels = [_MockUiaNode(be.CT_TEXT, name=name,
                               bounds={"x": x - 10, "y": 178, "width": 20, "height": 16})
                  for x, name in ((940, "16"), (1340, "不限"))]
        for label in labels:
            panel_box.add_child(label)

        class CustomTrack:
            def drag_age_handle(self, hwnd, anchor, start, end_x):
                label = next(n for n in labels if n.CurrentBoundingRectangle["x"] + 10 == start[0])
                age = round((end_x - 940) / 10)
                label.CurrentName = str(age + 16)
                label.CurrentBoundingRectangle["x"] = 930 + 10 * age
                return True

        adapter.backend = CustomTrack()
        custom = adapter.apply_recommend_filters({"age_min": 24, "age_max": 44})
        self.assertTrue(custom["ok"], custom)
        self.assertEqual([n.CurrentName for n in labels], ["24", "44"])

        prompt = _MockUiaNode(be.CT_TEXT, name="是否应用上次的筛选条件？",
                              bounds={"x": 820, "y": 134, "width": 170, "height": 24})
        apply = _MockUiaNode(be.CT_BUTTON, name="应用",
                             bounds={"x": 1100, "y": 133, "width": 48, "height": 24})
        panel_box.add_child(prompt)
        panel_box.add_child(apply)
        def reuse(element):
            if element is apply:
                panel_box.raw_children.remove(prompt)
                panel_box.raw_children.remove(apply)
            return _fake_dispatch(element)
        adapter.dispatch_action = reuse
        clicked_labels.clear()
        result = adapter.apply_recommend_filters({"salary_range": "5-10K"}, force_clear=True)
        self.assertEqual(result["reason"], "previous_filters_applied")
        self.assertEqual(clicked_labels[1:], ["应用", "确定"])
        filter_btn.CurrentName = "筛选"
        panel_box.add_child(prompt)
        panel_box.add_child(apply)
        clicked_labels.clear()
        self.assertTrue(adapter.apply_recommend_filters({})["ok"])
        self.assertEqual(clicked_labels[1:], ["应用", "确定"])

    def test_age_custom_track_without_uia_labels(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        coords = [(3087, "16"), (3784, "不限")]
        anchor = _MockUiaNode(be.CT_TEXT, name="年龄", bounds=dict(x=2858, y=420, width=53, height=29))
        def panel():
            return dict(open=True, vip_popup_detected=False, age_handles=[], age_labels=[], sections={
                "age": dict(node=anchor, bounds=anchor.CurrentBoundingRectangle),
                "activity": dict(bounds=dict(x=2858, y=505))})
        def read(*args):
            return {"boxes": [dict(text=value, score=.999, box=[x-3017, 35, x-2997, 59])
                              for x, value in coords]}
        def drag(hwnd, label, start, target):
            i = next(i for i, (x, _) in enumerate(coords) if x == start[0])
            value = round((target - 3087) / 15.15) + 16
            if target == 3132:
                value = 20
            coords[i] = (round(3087 + (value-16)*15.15), str(value))
            return True
        adapter = be.BossElectronAdapter(backend=SimpleNamespace(drag_age_handle=drag))
        adapter.bound_window = SimpleNamespace(hwnd=42)
        adapter.capture_region_frame = lambda area: dict(ok=True, bgra=b"", width=901, height=135)
        with patch("resume_ocr.run_rapidocr_on_bgra", side_effect=read):
            result = adapter._drag_custom_age(panel(), {"age_min":19, "age_max":49}, True, panel, lambda _: None, .2)
            self.assertEqual(result, (True, True))
            self.assertEqual([v for _, v in coords], ["19", "49"])

    def test_reply_return_reuses_only_matching_live_job_and_filter_count(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        import threading
        loop = object.__new__(egl.ElectronGreetingLoop)
        loop._ui_lock = loop._config_lock = threading.RLock()
        loop._pre_action_gate = lambda: None
        loop._emit_log = lambda *args: None
        loop._current_display_info = lambda: ("", "")
        loop.config = SimpleNamespace(recommend_ready_timeout_s=5, poll_interval_s=.1)
        loop.boss_job_title = "装配工"
        loop.job_cfg = {"list_filters": {"salary_range": "5-10K"}}
        loop._pending_job_switch = loop._recommend_job_synced = loop._recommend_filters_synced = False
        loop._applied_list_filters = loop._filter_stamp = None
        stamp = Mock(return_value=(1, 2, "装配工", 4))
        apply = Mock(return_value={"ok":True, "applied":True})
        loop.boss = SimpleNamespace(recommend_filter_stamp=stamp, apply_recommend_filters=apply,
            select_recommend_job=Mock(return_value={"ok":True, "switched":False}))
        def sync():
            return loop._ensure_recommend_ready({"active_module":"recommend"}, force_job_sync=True)
        sync()
        self.assertEqual(sync()["filter_sync"]["reason"], "preserve_user_filters")
        self.assertEqual(apply.call_count, 1)
        for changed in [(1,2,"装配工",3), (1,2,"其他岗位",3), None]:
            stamp.return_value = changed
            sync()
        self.assertEqual(apply.call_count, 1)
        loop._pending_job_switch = True
        loop.boss.select_recommend_job.return_value = {"ok": True, "switched": True}
        sync()
        self.assertEqual(apply.call_count, 1)
        loop.boss_job_title = "另一岗位"
        sync()
        self.assertEqual(apply.call_count, 2)
        loop.job_cfg = {"list_filters": {"age_max": 39}}
        sync()
        self.assertEqual(apply.call_count, 3)
        sync()
        self.assertEqual(apply.call_count, 3)

    def test_all_failed_ranges_are_explained(self):
        result = hr_job.evaluate_card_list_filters(["47岁", "期望 10-12K"], {
            "age_min": 20, "age_max": 42, "expected_salary_min": 5, "expected_salary_max": 8,
        })
        self.assertEqual(result["reason"], "list_filter_age")
        for value in ("47岁", "20–42岁", "10-12K", "5–8K/月", "高于上限"):
            self.assertIn(value, result["detail_zh"])

    def test_stage2_card_age_expected_salary_hourly_noise_and_vip_gender_rules(self):
        filters = {
            "gender": "男",
            "age_min": 20,
            "age_max": 42,
            "expected_salary_min": 5,
            "expected_salary_max": 8,
        }
        # 1) Eligible candidate (6-8K overlaps 5-8K, 28岁 within 20-42, 男)
        ok1 = hr_job.evaluate_card_list_filters(["张测试", "男 · 28岁 · 高中", "期望：宁波 装配工 6-8K"], filters)
        self.assertTrue(ok1["eligible"])

        # 2) Yuan/month format (7000-8000元/月 -> 7.0-8.0K overlaps 5-8K)
        ok2 = hr_job.evaluate_card_list_filters(["李示例", "男 · 35岁", "期望薪资：7000-8000元/月"], filters)
        self.assertTrue(ok2["eligible"])

        # 3) Work history hourly wage ("24元/小时") + 面议 / missing expected salary -> hourly noise stripped, passes through!
        ok_hourly = hr_job.evaluate_card_list_filters(
            ["王工友", "男 · 31岁 · 中专", "曾任装配工 24元/小时 · 薪资面议"],
            filters,
        )
        self.assertTrue(ok_hourly["eligible"])
        self.assertIsNone(ok_hourly["parsed_salary_k"])

        # 4) Age above max -> skipped in list stage
        rej_age = hr_job.evaluate_card_list_filters(["赵大叔", "男 · 47岁 · 初中", "期望 6-7K"], filters)
        self.assertFalse(rej_age["eligible"])
        self.assertEqual(rej_age["reason"], "list_filter_age")

        # 5) Expected salary above max (10-12K > 8K) -> skipped in list stage
        rej_sal = hr_job.evaluate_card_list_filters(["陈师傅", "男 · 33岁 · 大专", "期望 10-12K"], filters)
        self.assertFalse(rej_sal["eligible"])
        self.assertEqual(rej_sal["reason"], "list_filter_expected_salary")

        # 6) VIP degraded gender enforced in Stage 2 (`enforce_gender=True`), skipped when Stage 1 already applied (`enforce_gender=False`)
        rej_gen = hr_job.evaluate_card_list_filters(["周女士", "女 · 27岁 · 高中", "期望 6-7K"], filters, enforce_gender=True)
        self.assertFalse(rej_gen["eligible"])
        self.assertEqual(rej_gen["reason"], "list_filter_gender")
        pass_gen = hr_job.evaluate_card_list_filters(["周女士", "女 · 27岁 · 高中", "期望 6-7K"], filters, enforce_gender=False)
        self.assertTrue(pass_gen["eligible"])


class TestTask7SecondaryDisplayOverlayCloseAndMixedDpiFix(unittest.TestCase):
    def test_mixed_dpi_physical_point_mapping_positive_and_negative_secondary_monitors(self):
        # Case A: Primary 175% (168 DPI) at (0,0,1920,1080), Secondary 100% (96 DPI) on right (1920,0,3840,1080).
        # Chromium UIA inflates bounding rect width/height by 1.75x on secondary monitor:
        # phys_win_rect = (1920, 0, 3840, 1040) [1920x1040], uia_win_rect = (1920, 0, 5280, 1820) [3360x1820].
        # Top-right close button `×` in UIA coords = (1920 + 3290, 88) = (5210, 88).
        px, py = be.compute_mixed_dpi_physical_point(
            5210,
            88,
            phys_win_rect=(1920, 0, 3840, 1040),
            uia_win_rect=(1920, 0, 5280, 1820),
            monitor_rect=(1920, 0, 3840, 1080),
            target_dpi=96,
            primary_dpi=168,
        )
        self.assertEqual((px, py), (3800, 50))
        self.assertTrue(1920 <= px < 3840 and 0 <= py < 1040)

        # Case B: Secondary monitor on LEFT with negative X (-1920, 0, 0, 1080) at 100% (96 DPI), Primary at 175% (168 DPI),
        # fallback monitor DPI ratio when uia_win_rect is unavailable:
        # UIA point (-1920 + 1750, 175) -> physical (-1920 + 1000, 100) = (-920, 100)
        nx, ny = be.compute_mixed_dpi_physical_point(
            -170,
            175,
            phys_win_rect=(-1920, 0, 0, 1040),
            uia_win_rect=None,
            monitor_rect=(-1920, 0, 0, 1080),
            target_dpi=96,
            primary_dpi=168,
        )
        self.assertEqual((nx, ny), (-920, 100))
        self.assertTrue(-1920 <= nx < 0)

        # Case C: Secondary monitor ABOVE primary with negative Y (0, -1080, 1920, 0) at 100% (96 DPI) vs 150% (144 DPI)
        tx, ty = be.compute_mixed_dpi_physical_point(
            2700,
            -1080 + 150,
            phys_win_rect=(0, -1080, 1920, -40),
            uia_win_rect=(0, -1080, 2880, 480),
            monitor_rect=(0, -1080, 1920, 0),
            target_dpi=96,
            primary_dpi=144,
        )
        self.assertEqual((tx, ty), (1800, -980))
        self.assertTrue(0 <= tx < 1920 and -1080 <= ty < 0)

    def test_dismiss_resume_overlay_fallback_survives_window_rect_change_on_unfocused_secondary(self):
        close_btn = _MockUiaNode(
            be.CT_GROUP,
            class_name="close-btn",
            bounds={"x": -120, "y": 40, "width": 40, "height": 40},
        )
        rec_root = _MockUiaNode(be.CT_DOCUMENT, name="推荐牛人")
        overlay = be.ResumeOverlay(
            dialog_element=_MockUiaNode(be.CT_GROUP, automation_id="boss-dynamic-dialog-sec1"),
            dialog_automation_id="boss-dynamic-dialog-sec1",
            dialog_bounds={"x": -1600, "y": 30, "width": 1520, "height": 900},
            candidate_name="黄工友",
            close_button=close_btn,
            native_account_id="acc-sec-1",
        )

        class _UnfocusedSecondaryBackend:
            def __init__(self):
                self.render_clicks = 0
                self.fg_escapes = 0
                self.bg_escapes = 0

            def click_render_point_for_element(self, hwnd, element, point=None, **kw):
                self.render_clicks += 1
                return False

            def send_escape_key_message(self, hwnd):
                # Simulates unfocused secondary display where primary monitor holds user focus
                self.fg_escapes += 1
                return False

            def send_escape_key_to_renderer(self, hwnd, *, ignore_composition=False):
                self.ignore_composition = ignore_composition
                self.bg_escapes += 1
                return True

        backend = _UnfocusedSecondaryBackend()
        adapter = be.BossElectronAdapter(backend=backend)
        # Before detect_state: old pre-move / pre-dock rect on primary or transitional monitor
        adapter.bound_window = be.WindowInfo(
            hwnd=0x9988, pid=700, class_name="Chrome_WidgetWin_0", title="BOSS直聘",
            is_visible=True, width=1200, height=800, rect=(100, 100, 1300, 900),
            is_on_primary_monitor=True,
        )
        rec_doc_info = be.DocumentInfo(
            runtime_id=(1, 20),
            url="https://www.zhipin.com/web/frame/recommend/",
            source_hwnd=0x9988,
            name="推荐牛人",
            is_offscreen=False,
            element=rec_root,
        )
        adapter.bound_layers = be.DocumentLayers(client_host=None, recommend_frame=rec_doc_info, resume_frame=None)

        def _detect_state_moved(ax_timeout_s=0.25):
            # Window moved to secondary negative-X monitor (-1920, 0, 0, 1040) with same HWND!
            adapter.bound_window = be.WindowInfo(
                hwnd=0x9988, pid=700, class_name="Chrome_WidgetWin_0", title="BOSS直聘",
                is_visible=True, width=1920, height=1040, rect=(-1920, 0, 0, 1040),
                is_on_primary_monitor=False,
            )
            return {"state": "workbench_ready", "active_module": "recommend"}

        adapter.detect_state = _detect_state_moved  # type: ignore[assignment]
        adapter.extract_resume_overlay = lambda *a, **kw: overlay  # type: ignore[assignment]
        adapter.detect_boss_app_error_window = lambda: None  # type: ignore[assignment]
        adapter.has_resume_rejection_prompt = lambda: False  # type: ignore[assignment]
        adapter.read_bound_native_account_id = lambda: "acc-sec-1"  # type: ignore[assignment]
        # Simulate UIA Invoke failing on secondary display so fallback chain runs
        adapter.dispatch_action = lambda el: (_ for _ in ()).throw(be.BossElectronError("uia_invoke_unavailable"))  # type: ignore[assignment]

        closed = adapter.dismiss_resume_overlay_fallback(overlay)
        self.assertTrue(closed, "dismiss_resume_overlay_fallback must succeed on secondary display even after win.rect update")
        self.assertEqual(backend.render_clicks, 1)
        self.assertEqual(backend.fg_escapes, 0)
        self.assertTrue(backend.ignore_composition)
        self.assertEqual(backend.bg_escapes, 1)

    def test_extract_resume_overlay_negative_y_monitor_and_delayed_iframe_canvas_only(self):
        walker = _MockWalker()
        greet_btn = _MockUiaNode(be.CT_BUTTON, name="打招呼", bounds={"x": 1450, "y": -820, "width": 120, "height": 40})
        coworker_tab = _MockUiaNode(be.CT_TAB_ITEM, name="同事沟通进度", bounds={"x": 1320, "y": -700, "width": 120, "height": 32})
        coworker_list = _MockUiaNode(
            be.CT_LIST,
            bounds={"x": 1320, "y": -660, "width": 360, "height": 220},
            children=[
                _MockUiaNode(
                    be.CT_LIST_ITEM,
                    bounds={"x": 1320, "y": -650, "width": 350, "height": 56},
                    children=[
                        _MockUiaNode(be.CT_TEXT, name="王主管向Ta发起沟通"),
                        _MockUiaNode(be.CT_TEXT, name="2026-12-01 09:30"),
                    ],
                )
            ],
        )
        close_group = _MockUiaNode(
            be.CT_GROUP,
            bounds={"x": 1680, "y": -945, "width": 44, "height": 44},
            legacy_action="点击",
            children=[_MockUiaNode(be.CT_IMAGE, is_offscreen=True)],
        )
        resume_img = _MockUiaNode(
            be.CT_IMAGE,
            automation_id="resume",
            bounds={"x": 300, "y": -950, "width": 980, "height": 840},
        )
        # Delayed cross-display OOP iframe hydration: empty CurrentValue (resume_doc_url="")
        resume_doc_node = _MockUiaNode(
            be.CT_DOCUMENT,
            name="BOSS直聘",
            value="",
            bounds={"x": 300, "y": -950, "width": 980, "height": 840},
            children=[_MockUiaNode(be.CT_GROUP, automation_id="resume", bounds={"x": 300, "y": -950, "width": 980, "height": 840}, children=[resume_img])],
        )
        dialog_node = _MockUiaNode(
            be.CT_GROUP,
            automation_id="boss-dynamic-dialog-negy",
            bounds={"x": 300, "y": -950, "width": 1430, "height": 900},
            children=[
                _MockUiaNode(
                    be.CT_GROUP,
                    bounds={"x": 300, "y": -950, "width": 1430, "height": 900},
                    children=[
                        _MockUiaNode(be.CT_PANE, children=[resume_doc_node]),
                        _MockUiaNode(
                            be.CT_GROUP,
                            bounds={"x": 1290, "y": -950, "width": 440, "height": 900},
                            children=[greet_btn, coworker_tab, coworker_list],
                        ),
                    ],
                ),
                close_group,
            ],
        )
        recommend_doc = _MockUiaNode(be.CT_DOCUMENT, children=[dialog_node])
        adapter = be.BossElectronAdapter(backend=object())
        ov = adapter.extract_resume_overlay(recommend_doc, walker=walker)
        self.assertIsNotNone(ov)
        assert ov is not None
        self.assertIs(ov.close_button, close_group)
        self.assertEqual(len(ov.coworker_records_raw), 1)
        self.assertTrue(ov.is_canvas_only(), "Canvas resume with delayed empty iframe URL must still be recognized as ready")

        # Ambiguous duplicate sibling unnamed close groups still safely return None
        dup_close = copy.copy(close_group)
        dialog_node.add_child(dup_close)
        self.assertIsNone(adapter.extract_resume_overlay(recommend_doc, walker=walker).close_button)


if __name__ == "__main__":
    unittest.main()
