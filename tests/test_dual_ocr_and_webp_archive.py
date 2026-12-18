from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from adapters import boss_electron as be
import electron_greeting_loop as egl
import resume_ocr


def _synthetic_bgra(width: int = 1000, height: int = 600) -> bytes:
    return b"\x30\x50\x70\xff" * (width * height)


def _canvas_overlay() -> be.ResumeOverlay:
    return be.ResumeOverlay(
        dialog_element=object(),
        dialog_automation_id="boss-dynamic-dialog-dual-ocr",
        dialog_bounds={"x": 80, "y": 40, "width": 1200, "height": 680},
        resume_doc_element=object(),
        resume_doc_url="https://www.zhipin.com/web/frame/c-resume/",
        resume_doc_bounds={"x": 100, "y": 50, "width": 1000, "height": 600},
        resume_canvas_element=object(),
        resume_canvas_bounds={"x": 100, "y": 50, "width": 1000, "height": 600},
        resume_anchor_id="canvas-anchor-1",
        greeting_button=object(),
        greeting_button_name="打招呼",
    )


def _sample_card() -> be.RecommendCard:
    return be.RecommendCard(
        row_index=0,
        card_index=0,
        element=object(),
        action_button=object(),
        action_name="打招呼",
        greeted=False,
        is_offscreen=False,
        bounds={"x": 100, "y": 100, "width": 400, "height": 180},
        texts=["样例甲", "30岁", "本科", "5年", "产线装配工"],
    )


class DualOcrModuleTests(unittest.TestCase):
    def tearDown(self) -> None:
        resume_ocr.reset_rapidocr_engine_cache()

    def test_rapidocr_consumes_bgra_in_memory_and_strips_left_toc(self) -> None:
        captured_shape = []

        def fake_engine(bgr):
            captured_shape.append(bgr.shape)
            return [
                # Left-margin TOC jump labels (right <= 160px) should be stripped when main body exists
                ([[20, 40], [110, 40], [110, 62], [20, 62]], "个人优势", 0.98),
                ([[20, 90], [110, 90], [110, 112], [20, 112]], "工作经历", 0.99),
                # Main resume content (x >= 220px) in out-of-order boxes to verify reading order
                ([[220, 140], [580, 140], [580, 165], [220, 165]], "熟悉装配与质检，可配合调班。", 0.97),
                ([[220, 40], [320, 40], [320, 66], [220, 66]], "样例甲", 0.99),
                ([[340, 42], [520, 42], [520, 66], [340, 66]], "30岁 5年 本科", 0.96),
                ([[220, 100], [340, 100], [340, 125], [220, 125]], "个人优势", 0.99),
            ]

        res = resume_ocr.run_rapidocr_on_bgra(_synthetic_bgra(1000, 600), 1000, 600, engine=fake_engine)
        self.assertTrue(res["ok"])
        self.assertEqual(res["engine"], "rapidocr")
        self.assertEqual(captured_shape, [(600, 1000, 3)])
        lines = res["text"].splitlines()
        self.assertEqual(lines[0], "样例甲 30岁 5年 本科")
        self.assertEqual(lines[1], "个人优势")
        self.assertEqual(lines[2], "熟悉装配与质检，可配合调班。")

    def test_dual_ocr_prefers_rapidocr_and_falls_back_to_winrt(self) -> None:
        winrt_mock = Mock(return_value={"ok": True, "engine": "winrt", "text": "样例甲 30岁"})
        res_ok = resume_ocr.run_dual_ocr_on_bgra(
            _synthetic_bgra(16, 16),
            16,
            16,
            rapidocr_fn=lambda b, w, h: {"ok": True, "engine": "rapidocr", "text": "样例甲 30岁 本科"},
            winrt_fn=winrt_mock,
        )
        self.assertEqual(res_ok["engine"], "rapidocr")
        self.assertTrue(res_ok["fallback_available"])
        winrt_mock.assert_not_called()

        res_fb = resume_ocr.run_dual_ocr_on_bgra(
            _synthetic_bgra(16, 16),
            16,
            16,
            rapidocr_fn=lambda b, w, h: {"ok": False, "reason": "rapidocr_unavailable"},
            winrt_fn=winrt_mock,
        )
        self.assertEqual(res_fb["engine"], "winrt")
        self.assertTrue(res_fb["fallback_used"])
        self.assertFalse(res_fb["fallback_available"])
        self.assertEqual(res_fb["primary_error"], "rapidocr_unavailable")
        winrt_mock.assert_called_once()

    def test_complementary_winrt_fallback_recovers_partial_rapidocr_and_attaches_frame(self) -> None:
        current = _canvas_overlay()
        card = _sample_card()
        bgra = _synthetic_bgra(20, 20)
        boss = Mock(spec=[
            "extract_resume_overlay", "capture_region_frame", "is_on_secondary_display",
            "read_resume_accessibility", "resume_scroll_pattern",
        ])
        boss.extract_resume_overlay.side_effect = lambda *_, **__: deepcopy(current)
        boss.capture_region_frame.return_value = {"ok": True, "bgra": bgra, "width": 20, "height": 20}
        boss.resume_scroll_pattern.return_value = None

        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.boss = boss
        loop.config = SimpleNamespace(poll_interval_s=0.01)
        loop._run_id = "dual-ocr-test"
        loop._pre_action_gate = Mock()
        loop._interruptible_sleep = Mock()
        loop._freeze_run_with_reason = Mock()
        loop._ensure_alert_pushed = Mock()
        # RapidOCR returns a short incomplete snippet with fallback_available=True
        loop._ocr_fn = Mock(return_value={
            "ok": True,
            "engine": "rapidocr",
            "text": "样例甲\n仅标题",
            "fallback_available": True,
        })
        # WinRT fallback recovers the complete resume text on the same captured frame
        full_text = "\n".join((
            "样例甲",
            "30岁 · 5年 · 本科",
            "求职期望: 产线装配工 宁波 6-8K",
            "个人优势",
            "熟悉产线装配、检验与设备点检，具备五年一线制造经验，工作踏实稳定。",
            "工作经历",
            "示例制造厂 产线装配工 2021.03-2025.03",
            "牛人分析器",
        ))
        loop._fallback_ocr_fn = Mock(return_value={"ok": True, "engine": "winrt", "text": full_text})

        ev = loop._capture_and_ocr_resume(current, expected_card=card)
        self.assertEqual(ev.status, "complete")
        self.assertEqual(ev.capture_frame, (bgra, 20, 20))
        boss.read_resume_accessibility.assert_not_called()
        loop._ocr_fn.assert_called_once()
        loop._fallback_ocr_fn.assert_called_once()

    def test_identity_mismatch_never_attaches_capture_frame(self) -> None:
        current = _canvas_overlay()
        card = _sample_card()
        bgra = _synthetic_bgra(20, 20)
        boss = Mock(spec=[
            "extract_resume_overlay", "capture_region_frame", "is_on_secondary_display",
            "read_resume_accessibility", "resume_scroll_pattern",
        ])
        boss.extract_resume_overlay.side_effect = lambda *_, **__: deepcopy(current)
        boss.capture_region_frame.return_value = {"ok": True, "bgra": bgra, "width": 20, "height": 20}
        boss.resume_scroll_pattern.return_value = None

        loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
        loop.boss = boss
        loop.config = SimpleNamespace(poll_interval_s=0.01)
        loop._run_id = "dual-ocr-mismatch"
        loop._pre_action_gate = Mock()
        loop._interruptible_sleep = Mock()
        loop._freeze_run_with_reason = Mock()
        loop._ensure_alert_pushed = Mock()
        loop._ocr_fn = Mock(return_value={
            "ok": True,
            "engine": "rapidocr",
            "text": "样例乙\n48岁 · 10年 · 高中\n个人优势\n仓库搬运经验丰富。\n工作经历\n示例物流公司 搬运工\n牛人分析器",
            "fallback_available": False,
        })
        loop._fallback_ocr_fn = None

        ev = loop._capture_and_ocr_resume(current, expected_card=card)
        self.assertEqual((ev.status, ev.stage, ev.reason), ("unknown", "identity", "resume_ocr_card_mismatch"))
        self.assertIsNone(ev.capture_frame)

    def test_rapidocr_warmup_async_reports_resident_status(self) -> None:
        observed = []
        fake_engine = object()
        orig_loader = resume_ocr._load_rapidocr_engine

        def _fake_load():
            with resume_ocr._RAPIDOCR_LOCK:
                resume_ocr._RAPIDOCR_LOAD_ATTEMPTED = True
                resume_ocr._RAPIDOCR_ENGINE = fake_engine
                resume_ocr._RAPIDOCR_ENGINE_NAME = "rapidocr_onnxruntime"
                resume_ocr._RAPIDOCR_LOAD_ERROR = ""
            return fake_engine, "rapidocr_onnxruntime", ""

        resume_ocr._load_rapidocr_engine = _fake_load
        try:
            thread = resume_ocr.warmup_rapidocr_async(on_ready=observed.append)
            thread.join(timeout=3.0)
            self.assertEqual(len(observed), 1)
            self.assertTrue(observed[0]["ready"])
            self.assertEqual(observed[0]["backend"], "rapidocr_onnxruntime")
            self.assertTrue(resume_ocr.rapidocr_status()["ready"])
        finally:
            resume_ocr._load_rapidocr_engine = orig_loader


if __name__ == "__main__":
    unittest.main()
