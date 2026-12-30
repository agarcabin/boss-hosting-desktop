import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import anomaly_monitor as am
from electron_auto_reply import ElectronAutoReplyController, mask_candidate_alias
from electron_greeting_loop import ElectronGreetingLoop, _card_matches_resume, _card_visit_key, _confirmed_resume_identity
from hosting_sidecar.server import SidecarServer
from test_beta5_coworker_display_reply_force import _FakePlatformForReply, _make_test_provider
from test_beta6_codex_15_findings import _MockUiaNode
from test_beta11_auto_reply_identity import _IdentityReplyBoss, _row_item
from test_beta13_dialog_identity import _FakeClock


class NativeIdentityTests(unittest.TestCase):
    def test_account_scan_stops_at_embedded_documents(self):
        def document(children):
            root = SimpleNamespace(CurrentControlType=be.CT_DOCUMENT, children=children)
            return SimpleNamespace(is_offscreen=False, element=root)

        def account(value):
            return SimpleNamespace(CurrentControlType=be.CT_BUTTON, CurrentClassName="ui-dropmenu-label",
                                   CurrentAutomationId=f"boss-account-id:{value}", CurrentIsOffscreen=False)

        embedded = document([account("fixture-foreign")])
        host = document([embedded.element])
        shell = document([host.element])
        self.assertEqual(be._extract_boss_account_id([shell, host], None), "")
        host.element.children.append(account("fixture-owner"))
        self.assertEqual(be._extract_boss_account_id([shell, host], None), "fixture-owner")

    def test_account_scan_checks_visibility_only_for_account_controls(self):
        class Node:
            def __init__(self, css, account, offscreen=False):
                self.CurrentClassName = css
                self.CurrentAutomationId = f"boss-account-id:{account}"
                self.offscreen = offscreen
                self.visibility_reads = 0

            @property
            def CurrentIsOffscreen(self):
                self.visibility_reads += 1
                return self.offscreen

        unrelated = Node("ordinary-control", "unrelated")
        hidden = Node("ui-dropmenu-label", "hidden", offscreen=True)
        current = Node("profile ui-dropmenu-label", "current")
        doc = SimpleNamespace(is_offscreen=False, element=SimpleNamespace(children=[unrelated, hidden, current]))

        self.assertEqual(be._extract_boss_account_id([doc], None), "current")
        self.assertEqual(unrelated.visibility_reads, 0)
        self.assertEqual(hidden.visibility_reads, 1)
        self.assertEqual(current.visibility_reads, 1)

        other = Node("ui-dropmenu-label", "other")
        shell = SimpleNamespace(is_offscreen=False, element=SimpleNamespace(children=[other]))
        self.assertEqual(be._extract_boss_account_id([doc, shell], None), "")
        self.assertEqual(other.visibility_reads, 1)

    def test_equal_display_evidence_does_not_override_candidate_id(self):
        card = be.RecommendCard(
            0, 0, None, None, "", False, False, {}, ["测试甲", "28岁", "合成测试公司"],
            native_geek_id="geek-a",
        )
        other = copy.copy(card)
        other.native_geek_id = "geek-b"
        overlay = be.ResumeOverlay(
            None, "", {},
            candidate_name="测试甲", resume_anchor_id="synthetic-anchor",
            body_anchors=["合成测试公司"], native_geek_id="geek-b",
        )
        self.assertNotEqual(_card_visit_key(card), _card_visit_key(other))
        self.assertFalse(_card_matches_resume(card, overlay))
        expected = copy.copy(overlay)
        expected.native_geek_id = "geek-a"
        self.assertFalse(_confirmed_resume_identity(expected, overlay))

    def test_native_id_links_a_masked_card_to_the_source_name(self):
        card = be.RecommendCard(
            0, 0, None, None, "", False, False, {}, ["Q***", "28岁", "合成测试公司"],
            native_geek_id="geek-a",
        )
        overlay = be.ResumeOverlay(None, "", {}, candidate_name="Quen Synthetic", native_geek_id="geek-a")
        self.assertTrue(_card_matches_resume(card, overlay))

    def test_log_alias_preserves_exact_boss_names(self):
        for name in ("Quen Zee", "欧阳测试", "测试·标记", "Тест Имя", "테스트 이름", "試験名", "王先生", "张*"):
            with self.subTest(name=name):
                self.assertEqual(mask_candidate_alias(name), name)

    def test_english_name_without_native_id_requires_stable_facts(self):
        source = be.RecommendCard(
            0, 0, None, None, "", False, False, {}, ["Quen Synthetic", "28岁", "合成测试公司"],
        )
        updated = copy.copy(source)
        updated.texts = [*source.texts, "刚刚活跃"]
        self.assertEqual(_card_visit_key(source), _card_visit_key(updated))
        overlay = be.ResumeOverlay(
            None, "", {}, candidate_name="Quen Synthetic", body_anchors=["合成测试公司"],
        )
        self.assertTrue(_card_matches_resume(source, overlay))
        updated.texts = ["Quen Synthetic", "32岁", "合成测试公司"]
        self.assertNotEqual(_card_visit_key(source), _card_visit_key(updated))

    def test_reacquire_checks_the_original_id_even_when_only_one_card_is_visible(self):
        source = be.RecommendCard(
            0, 0, None, None, "", False, False, {}, ["Q***", "28岁", "合成测试公司"],
            native_geek_id="geek-a", native_account_id="synthetic-account",
        )
        different_candidate = copy.copy(source)
        different_candidate.native_geek_id = "geek-b"
        different_account = copy.copy(source)
        different_account.native_account_id = "replacement-account"
        ambiguous = copy.copy(source)
        ambiguous.native_identity_conflict = True
        unrelated = copy.copy(source)
        unrelated.texts = ["Quen Synthetic", "28岁", "合成测试公司"]
        scenarios = (
            ([different_candidate], False),
            ([different_account], False),
            ([source, source], False),
            ([ambiguous], False),
            ([unrelated], True),
        )
        for cards, should_open in scenarios:
            with self.subTest(cards=cards):
                clock = _FakeClock()
                boss = Mock()
                boss.extract_resume_overlay.return_value = None
                boss.extract_recommend_cards.return_value = cards
                boss.read_bound_native_account_id.return_value = source.native_account_id
                loop = object.__new__(ElectronGreetingLoop)
                loop.boss = boss
                loop.config = SimpleNamespace(poll_interval_s=0.1)
                loop._pre_action_gate = Mock()
                loop._monotonic, loop._sleep = clock.monotonic, clock.sleep
                loop._last_processed_overlay_sig = ""
                loop._last_processed_overlay = None
                loop._wait_for_overlay_ready = Mock(return_value=object())
                with patch.object(be, "assert_safe_card_open_target"):
                    result = loop._open_resume_overlay(source)
                self.assertEqual(result is not None, should_open)
                self.assertEqual(boss.dispatch_action_once.call_count, int(should_open))

    def test_chat_switch_blocks_writes_submits_and_receipts(self):
        for phase in ("before_write", "before_submit", "at_submit_gate", "receipt", "next_segment"):
            for identity_key in ("native_account_id", "native_conversation_id", "native_candidate_id", "native_geek_id"):
                with self.subTest(phase=phase, identity=identity_key):
                    self._assert_chat_switch(phase, identity_key)

    def test_model_return_keeps_native_identity_from_before_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            boss = _IdentityReplyBoss([])
            boss.open_chat_conversation(_row_item())
            original_ids = {
                "native_account_id": "original-account", "native_conversation_id": "original-thread",
                "native_candidate_id": "original-candidate", "native_geek_id": "original-geek",
            }
            boss.current.update(original_ids)
            platform = _FakePlatformForReply()
            controller = ElectronAutoReplyController(
                boss_adapter=boss, anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
                platform_client=platform, config_provider=_make_test_provider(root),
                reply_db_path=root / "reply.sqlite3", reply_prefs_root=root,
            )
            clock = _FakeClock()
            adapter = be.BossElectronAdapter(
                backend=SimpleNamespace(), sleep_fn=clock.sleep, monotonic_fn=clock.monotonic,
            )
            adapter.read_current_chat_dialog = boss.read_current_chat_dialog
            adapter.detect_state = boss.detect_state
            adapter_results = []

            def send_checked(*args, **kwargs):
                result = adapter.send_chat_reply_segments(*args, **kwargs)
                adapter_results.append(dict(result))
                return result

            boss.send_chat_reply_segments = Mock(side_effect=send_checked)

            def generate(_request):
                boss.current.update({key: f"replacement-{key}" for key in original_ids})
                return {"action": "reply", "text": "合成答复", "segments": ["合成答复"]}

            with (
                patch.object(controller, "_build_cloud_engine",
                             return_value=(SimpleNamespace(generate=generate), lambda: None)),
                patch.object(adapter, "_write_chat_editor_text") as writer,
                patch.object(be, "_invoke_chat_submit") as sender,
            ):
                result = controller.force_reply_current_dialog()
            self.assertFalse(result["ok"])
            # The forced reply surfaces the more specific adapter diagnosis.
            self.assertEqual([r["reason"] for r in adapter_results], ["conversation_changed_before_send"])
            self.assertEqual(adapter_results[0]["detail_reason"], "conversation_account_mismatch")
            self.assertEqual(result["reason"], "conversation_account_mismatch")
            sent_kwargs = boss.send_chat_reply_segments.call_args.kwargs
            self.assertTrue(all(sent_kwargs[key] == value for key, value in be._chat_native_expectations(original_ids).items()))
            writer.assert_not_called()
            sender.assert_not_called()

    def _assert_chat_switch(self, phase, identity_key):
        clock = _FakeClock()
        adapter = be.BossElectronAdapter(backend=SimpleNamespace(), sleep_fn=clock.sleep, monotonic_fn=clock.monotonic)
        original = {
            "ok": True, "candidate_name": "Quen Synthetic", "job_title": "Fixture Job",
            "conversation_id": "conv-fixture",
            "native_account_id": "account-original", "native_conversation_id": "thread-original",
            "native_candidate_id": "candidate-original", "native_geek_id": "geek-original",
            "editor_element": _MockUiaNode(be.CT_EDIT), "send_button": _MockUiaNode(be.CT_BUTTON),
        }
        state = {"draft": "", "switched": phase == "before_write", "gate_checks": 0}
        messages = []
        receipt = Mock()

        def read_dialog():
            dialog = dict(original, draft=state["draft"], messages=list(messages))
            if state["switched"]:
                dialog[identity_key] = "replacement-id"
            return dialog

        def write(_element, text):
            state["draft"] = text
            state["switched"] = phase == "before_submit"
            return True

        def submit(_element):
            messages.append({"role": "recruiter", "text": state["draft"]})
            state["draft"] = ""
            state["switched"] = phase == "receipt"

        def archive_receipt(*args):
            receipt(*args)
            state["switched"] = phase == "next_segment"

        def detect_state(**_kwargs):
            state["gate_checks"] += 1
            if phase == "at_submit_gate" and state["gate_checks"] == 3:
                state["switched"] = True
            return {"state": "workbench_ready"}

        with (
            patch.object(adapter, "detect_state", side_effect=detect_state),
            patch.object(adapter, "read_current_chat_dialog", side_effect=read_dialog),
            patch.object(adapter, "_write_chat_editor_text", side_effect=write) as writer,
            patch.object(be, "_invoke_chat_submit", side_effect=submit) as sender,
        ):
            result = adapter.send_chat_reply_segments(
                ["Fixture reply 1", "Fixture reply 2"],
                expected_candidate_name=original["candidate_name"], expected_job_title=original["job_title"],
                expected_conversation_id=original["conversation_id"],
                on_archive_receipt=archive_receipt, **be._chat_native_expectations(original),
            )
        self.assertFalse(result["ok"])
        self.assertEqual(writer.call_count, int(phase != "before_write"))
        self.assertEqual(sender.call_count, int(phase in ("receipt", "next_segment")))
        self.assertEqual(receipt.call_count, int(phase == "next_segment"))
        self.assertEqual(result["sent_texts"], ["Fixture reply 1"] if phase == "next_segment" else [])

    def test_source_names_stay_in_business_preview_and_out_of_events_copy_and_export(self):
        names = ("Quen Zee", "欧阳标记", "测试·标记", "Тест Имя", "테스트 이름", "試験名")
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"BOSS_HOSTING_DESKTOP_STATE_DIR": tmp, "BOSS_HOSTING_REPLY_STATE_DIR": tmp}
        ):
            root = Path(tmp)
            server = SidecarServer(bearer_token="a" * 64, auto_start_monitor=False)
            with patch.object(server, "emit_event") as events:
                for name in names:
                    boss = _IdentityReplyBoss([])
                    boss.open_chat_conversation(_row_item(candidate_name=name))
                    boss.current["native_account_id"] = "boss-fixture"
                    boss.read_bound_native_account_id = lambda: "boss-fixture"
                    platform = _FakePlatformForReply()
                    platform.candidate_name_scope = lambda: "synthetic-owner"
                    controller = ElectronAutoReplyController(
                        boss_adapter=boss, anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
                        platform_client=platform, config_provider=_make_test_provider(root),
                        reply_db_path=root / "reply.sqlite3", reply_prefs_root=root,
                        on_log=lambda level, message: server.log(level, "auto_reply", message),
                    )
                    cloud = SimpleNamespace(generate=lambda _request: {
                        "action": "reply", "text": f"{name}，合成预览",
                        "segments": [f"{name}，合成预览"],
                    })
                    with patch.object(controller, "_build_cloud_engine", return_value=(cloud, lambda: None)):
                        result = controller.force_reply_current_dialog(preview_only=True)
                        platform.candidate_name_scope = lambda: ""
                        other_account = controller.force_reply_current_dialog(preview_only=True)
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(result["candidate_name"], name)
                    self.assertIn(name, result["reply_text"])
                    self.assertEqual(other_account["candidate_name"], "")
                    self.assertEqual(boss.sent_batches, [])
                event_text = json.dumps([call.args for call in events.call_args_list], ensure_ascii=False)
            copy_text = server._rpc_logs_copy_text({})["text"]
            out_file = root / "synthetic.log"
            self.assertTrue(server._rpc_logs_export({"output_path": str(out_file)})["ok"])
            for output in (event_text, copy_text, out_file.read_text(encoding="utf-8")):
                self.assertIn("已生成", output)
                for name in names:
                    self.assertIn(name, output)
