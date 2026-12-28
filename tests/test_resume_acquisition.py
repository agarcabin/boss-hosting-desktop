import os
import sqlite3
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from electron_greeting_loop import ElectronGreetingLoop, _LoopHalt, _confirmed_resume_identity
from resume_acquisition import Evidence, attempt_counts, inspect_text, record_attempt


def overlay(index, *, name="样例甲"):
    bounds = dict(x=0, y=0, width=20, height=20)
    return be.ResumeOverlay(
        object(), "fixture", bounds, resume_canvas_bounds=bounds, candidate_name=name,
        body_anchors=[f"合成样本工厂{index}"], resume_anchor_id="recycled-runtime-id",
    )


def _capture_loop(boss):
    loop = ElectronGreetingLoop.__new__(ElectronGreetingLoop)
    loop.boss = boss
    loop.config = SimpleNamespace(poll_interval_s=0.01)
    loop._run_id = "synthetic-run"
    loop._pre_action_gate = Mock()
    loop._interruptible_sleep = Mock()
    loop._ocr_fn = Mock(return_value="")
    loop._freeze_run_with_reason = Mock()
    loop._ensure_alert_pushed = Mock()
    return loop


def _mock_capture_boss(current):
    boss = Mock(spec=[
        "detect_state", "extract_resume_overlay", "capture_region_frame", "is_on_secondary_display",
        "read_resume_accessibility", "resume_scroll_pattern", "dispatch_action", "dispatch_action_once",
    ])
    boss.extract_resume_overlay.return_value = deepcopy(current)
    boss.capture_region_frame.return_value = {"ok": True, "bgra": b"fixture", "width": 20, "height": 20}
    boss.read_resume_accessibility.return_value = []
    boss.resume_scroll_pattern.return_value = None
    return boss


def resume_lines(index):
    return [
        "样例甲", "本科", "求职期望: 样件检查",
        "个人优势", "能够记录合成样件的检查结论。",
        "工作经历", f"公司: 合成样本工厂{index}", "职位: 样件检查", "时间: 2021.01-2022.01",
        "公司: 合成工厂乙", "职位: 样件交接", "时间: 2022.02-2023.02",
        *[f"工作内容: 样例段落{number}，包含独立工序的检查与复核。" for number in range(80)],
        "教育经历", "学校: 合成学院", "专业: 样件工程", "牛人分析器",
    ]


class ResumeAcquisitionTests(unittest.TestCase):
    def test_native_reader_distinguishes_buttons_names_and_msaa_text(self):
        root = Mock()
        root.GetCurrentPattern.return_value = SimpleNamespace(
            DocumentRange=SimpleNamespace(GetText=lambda limit: "样例甲\n个人优势\n样件复核")
        )
        current = overlay(1)
        current.resume_doc_element = root
        current.resume_doc_url = "https://www.zhipin.com/web/frame/c-resume/"
        controls = [
            SimpleNamespace(CurrentControlType=be.CT_BUTTON, CurrentName="下一位"),
            SimpleNamespace(CurrentControlType=be.CT_TEXT, CurrentName="个人优势"),
            SimpleNamespace(
                CurrentControlType=be.CT_TEXT, CurrentName="",
                GetCurrentPattern=lambda _: SimpleNamespace(CurrentName="样件复核", CurrentValue=""),
            ),
        ]
        adapter = be.BossElectronAdapter.__new__(be.BossElectronAdapter)
        adapter._resolve_walker = Mock()
        with patch.object(be, "iter_raw_descendants", return_value=controls) as walk:
            native = adapter.read_resume_accessibility(current, accept_text=lambda text: "个人优势" in text)
            self.assertEqual(native, [("uia_text", "样例甲\n个人优势\n样件复核", True)])
            walk.assert_not_called()
            samples = adapter.read_resume_accessibility(current, accept_text=lambda text: False)
            walk.assert_called_once()
        self.assertEqual(samples, [
            ("uia_text", "样例甲\n个人优势\n样件复核", True),
            ("uia_name", "个人优势", False),
            ("uia_name+msaa", "个人优势\n样件复核", False),
        ])

    def test_synthetic_matrix(self):
        size = int(os.environ.get("RESUME_SYNTHETIC_CASES", 36))
        counts = {}
        for index in range(size):
            kind = index % 6
            current = overlay(index)
            lines = resume_lines(index)
            loop = ElectronGreetingLoop.__new__(ElectronGreetingLoop)
            loop.boss = Mock(spec=["detect_state", "extract_resume_overlay", "capture_region_frame", "is_on_secondary_display",
                                   "read_resume_accessibility", "resume_scroll_pattern"])
            loop.boss.extract_resume_overlay.return_value = deepcopy(current)
            loop.boss.capture_region_frame.return_value = {"ok": True, "bgra": b"fixture", "width": 20, "height": 20}
            loop.boss.read_resume_accessibility.return_value = []
            loop.boss.resume_scroll_pattern.return_value = None
            loop.config = SimpleNamespace(poll_interval_s=0.01, open_overlay_timeout_s=0.2)
            loop._run_id = "synthetic-run"
            loop._pre_action_gate = Mock()
            loop._interruptible_sleep = Mock()
            loop._ocr_fn = Mock(return_value="\n".join(lines))
            loop._freeze_run_with_reason = Mock()
            loop._ensure_alert_pushed = Mock()
            with self.subTest(index=index, kind=kind):
                if kind == 0:
                    loop.boss.read_resume_accessibility.return_value = [("uia_text", "\n".join(lines), True)]
                    self.assertEqual(len(inspect_text("\n".join(lines), "uia_text", covered=True,
                                                      candidate_name="样例甲").fields), 5)
                    result = loop._capture_and_ocr_resume(current)
                    self.assertEqual(result.status, "complete")
                    self.assertEqual(result.fields["work_experiences"], "uia_text")
                    loop._ocr_fn.assert_not_called()
                elif kind == 1:
                    loop.boss.read_resume_accessibility.return_value = [("msaa", "打招呼\n下一位", False)]
                    loop._ocr_fn.return_value = "\n".join(lines[:7])
                    result = loop._capture_and_ocr_resume(current)
                    self.assertEqual((result.status, result.stage), ("partial", "parse"))
                elif kind == 2:
                    class Scroll:
                        CurrentVerticalScrollPercent = 0
                        CurrentVerticalViewSize = 100

                        def SetScrollPercent(self, horizontal, vertical):
                            self.CurrentVerticalScrollPercent = vertical

                    loop.boss.resume_scroll_pattern.return_value = Scroll()
                    loop._ocr_fn.side_effect = ["\n".join(page) for page in (lines[:35], lines[30:68], lines[63:])]
                    result = loop._capture_and_ocr_resume(current)
                    self.assertEqual((result.status, result.fields["education_experiences"]), ("complete", "ocr"))
                    self.assertEqual(result.text.count("样例段落"), 80)
                elif kind == 3:
                    loop._ocr_fn.side_effect = lambda *_: self._switch_candidate(loop, lines, index)
                    result = loop._capture_and_ocr_resume(current)
                    self.assertEqual((result.status, result.stage, result.fields, result.text),
                                     ("unknown", "identity", {}, ""))
                elif kind == 4:
                    frame = bytes(20 * 20 * 4)
                    health = be.assess_frame_health(be.compute_luma_stats_from_bgra(frame, 20, 20))
                    self.assertFalse(health.ok)
                    loop.boss.capture_region_frame.return_value = {"ok": health.ok}
                    loop.anomaly_monitor = Mock(_on_alert=None)
                    loop.anomaly_monitor.report_capture_failure.return_value = SimpleNamespace(
                        alert=Mock(to_dict=Mock(return_value={"code": "capture_black_frame"})), frozen=False,
                    )
                    with self.assertRaisesRegex(_LoopHalt, "capture_black_frame"):
                        loop._capture_and_ocr_resume(current)
                    loop._freeze_run_with_reason.assert_called_once()
                    loop._ocr_fn.assert_not_called()
                else:
                    # Deadline creation, start/read/elapsed of sample one,
                    # then start/read of the second (expired) sample.
                    ticks = iter([0, 0.01, 0.04, 0.04, 0.3, 0.3])
                    loop._monotonic = lambda: next(ticks)
                    loop._sleep = Mock()
                    self.assertIsNone(loop._wait_for_overlay_ready(reject_overlay=current))
                    self.assertEqual(loop._last_open_failure_reason, "overlay_stuck_same_candidate")
                counts[kind] = counts.get(kind, 0) + 1
        print(f"synthetic resume cases by scenario: {counts}, total={size}")

    @staticmethod
    def _switch_candidate(loop, lines, index):
        changed = overlay(index + 100)
        loop.boss.extract_resume_overlay.return_value = changed
        return "\n".join(lines)

    def test_identity_requires_distinguishing_evidence(self):
        first = overlay(1)
        self.assertFalse(_confirmed_resume_identity(first, overlay(2)))
        first.body_anchors = []
        self.assertFalse(_confirmed_resume_identity(first, deepcopy(first)))

    def test_native_reader_rejects_unscoped_resume_document_and_requires_unique_scroll(self):
        adapter = be.BossElectronAdapter.__new__(be.BossElectronAdapter)
        adapter._resolve_walker = Mock(return_value=None)
        current = overlay(1)
        current.resume_doc_element = Mock()
        current.resume_doc_url = "https://www.zhipin.com/web/client/index"
        self.assertEqual(adapter.read_resume_accessibility(current), [])
        self.assertIsNone(adapter.resume_scroll_pattern(current))

        current.resume_doc_url = "https://www.zhipin.com/web/frame/c-resume/"
        scroll = SimpleNamespace(
            CurrentVerticallyScrollable=True, SetScrollPercent=Mock(),
        )
        container = SimpleNamespace(
            CurrentClassName="resume-detail-wrap",
            GetCurrentPattern=lambda pattern_id: scroll if pattern_id == be.PAT_SCROLL else None,
        )
        with patch.object(be, "iter_raw_descendants", return_value=[container]):
            self.assertIs(adapter.resume_scroll_pattern(current), scroll)
        with patch.object(be, "iter_raw_descendants", return_value=[container, container]):
            self.assertIsNone(adapter.resume_scroll_pattern(current))

    def test_inspect_text_requires_coverage_footer_header_and_sections(self):
        full = "\n".join(resume_lines(1))
        complete = inspect_text(full, "uia_text", covered=True, candidate_name="样例甲")
        self.assertEqual((complete.status, complete.stage), ("complete", None))
        self.assertEqual(len(complete.fields), 5)
        missing_coverage = inspect_text(full, "uia_text", covered=False, candidate_name="样例甲")
        self.assertEqual(
            (missing_coverage.status, missing_coverage.stage, missing_coverage.reason),
            ("partial", "parse", "resume_coverage_or_fields_insufficient"),
        )
        wrong_name = inspect_text(full, "uia_text", covered=True, candidate_name="样例乙")
        self.assertEqual(wrong_name.status, "partial")
        empty_section = "\n".join((
            "样例甲", "本科", "求职期望: 样件检查", "个人优势", "能够记录合成样件的检查结论。",
            "工作经历", "牛人分析器",
        ))
        empty_result = inspect_text(empty_section, "uia_text", covered=True, candidate_name="样例甲")
        self.assertEqual((empty_result.status, empty_result.stage), ("partial", "parse"))
        unreadable = inspect_text("样例甲\n仅标题", "uia_text", covered=True, candidate_name="样例甲")
        self.assertEqual(
            (unreadable.status, unreadable.stage, unreadable.reason, unreadable.fields),
            ("failed", "parse", "resume_fields_unreadable", {}),
        )

    def test_identity_is_rechecked_after_native_read_before_capture_and_after_capture(self):
        current = overlay(1)
        changed = overlay(9)
        scenarios = (
            ([deepcopy(current), changed], "resume_identity_changed_after_uia", 0),
            ([deepcopy(current), deepcopy(current), changed], "resume_identity_changed_before_capture", 0),
            ([deepcopy(current), deepcopy(current), deepcopy(current), changed],
             "resume_identity_changed_after_capture", 1),
        )
        for extracts, reason, captures in scenarios:
            with self.subTest(reason=reason):
                boss = _mock_capture_boss(current)
                boss.extract_resume_overlay.side_effect = extracts
                loop = _capture_loop(boss)
                result = loop._capture_and_ocr_resume(current)
                self.assertEqual(
                    (result.status, result.stage, result.reason, result.fields, result.text),
                    ("unknown", "identity", reason, {}, ""),
                )
                self.assertEqual(boss.capture_region_frame.call_count, captures)
                loop._ocr_fn.assert_not_called()

    def test_ocr_empty_payload_and_exception_are_parse_stage(self):
        current = overlay(1)
        boss = _mock_capture_boss(current)
        loop = _capture_loop(boss)
        no_footer = "\n".join(line for line in resume_lines(1) if line != "牛人分析器")
        loop._ocr_fn.side_effect = [
            "", {"ok": False, "reason": "resume_ocr_failed"}, RuntimeError("boom"), no_footer,
        ]
        expected = (
            ("failed", "parse", "ocr_empty_text"),
            ("failed", "parse", "resume_ocr_failed"),
            ("failed", "parse", "resume_ocr_failed"),
            ("partial", "parse", "resume_coverage_or_fields_insufficient"),
        )
        for status, stage, reason in expected:
            with self.subTest(reason=reason):
                result = loop._capture_and_ocr_resume(current)
                self.assertEqual((result.status, result.stage, result.reason), (status, stage, reason))

    def test_scroll_requires_start_at_top_before_capture(self):
        class StuckScroll:
            CurrentVerticalScrollPercent = 30
            CurrentVerticalViewSize = 50

            def SetScrollPercent(self, _horizontal, _vertical):
                pass

        current = overlay(1)
        boss = _mock_capture_boss(current)
        boss.resume_scroll_pattern.return_value = StuckScroll()
        loop = _capture_loop(boss)
        result = loop._capture_and_ocr_resume(current)
        self.assertEqual(
            (result.status, result.stage, result.reason), ("failed", "capture", "resume_scroll_top_unconfirmed"),
        )
        boss.capture_region_frame.assert_not_called()
        loop._ocr_fn.assert_not_called()

    def test_next_button_and_greeting_receipt_require_confirmed_identity(self):
        current = overlay(1)
        current.next_button = object()
        changed = overlay(9)
        loop = ElectronGreetingLoop.__new__(ElectronGreetingLoop)
        loop.boss = Mock()
        loop.boss.extract_resume_overlay.return_value = changed
        loop.boss.dispatch_action = Mock()
        loop.boss.dispatch_action_once = Mock()
        loop._pre_action_gate = Mock()
        self.assertIsNone(loop._advance_overlay_to_next_candidate(current))
        loop.boss.dispatch_action.assert_not_called()
        loop.boss.dispatch_action_once.assert_not_called()

        loop.config = SimpleNamespace(receipt_timeout_s=0.2)
        loop._monotonic = Mock(return_value=0.0)
        loop.boss.detect_state = Mock()
        self.assertEqual(
            loop._verify_greeting_receipt(current),
            ("unknown", "greeting_receipt_identity_unconfirmed"),
        )

    def test_attempt_and_retry_group_denominators(self):
        with sqlite3.connect(":memory:") as db:
            for attempt, group, evidence in (
                ("a", "g1", Evidence("failed", "open")),
                ("b", "g1", Evidence("complete", fields={"age": "uia_text"})),
                ("b", "g1", Evidence("failed", "capture")),
                ("c", "g2", Evidence("unknown", "identity")),
                ("d", "g3", Evidence("partial", "parse")),
            ):
                record_attempt(db, attempt_id=attempt, retry_group_id=group, evidence=evidence)
            self.assertEqual(attempt_counts(db), dict(complete=1, partial=1, failed=1, unknown=1))
            self.assertEqual(attempt_counts(db, by_retry_group=True), dict(complete=1, partial=1, failed=0, unknown=1))
            rows = list(db.execute(
                "SELECT attempt_id, retry_group_id, status, error_stage, reason, field_sources "
                "FROM resume_attempts ORDER BY rowid"
            ))
            self.assertEqual(len(rows), 4)
            self.assertEqual(tuple(rows[0]), ("a", "g1", "failed", "open", "", "{}"))
            self.assertEqual(tuple(rows[1]), ("b", "g1", "complete", None, "", '{"age": "uia_text"}'))
            self.assertEqual(tuple(rows[3][:5]), ("d", "g3", "partial", "parse", ""))


if __name__ == "__main__":
    unittest.main()
