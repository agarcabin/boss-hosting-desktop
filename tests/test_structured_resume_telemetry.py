from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from resume_image import encode_review_image
from resume_parser import REVIEW_CONFIDENCE, parse_resume_profile
import state_paths


_CAPTURED = datetime(2026, 12, 12, 15, tzinfo=timezone(timedelta(hours=8)))


class ResumeProfileTests(unittest.TestCase):
    def test_overlay_assisted_resume_with_compact_ocr_sections(self):
        ocr = "\n".join((
            "求职期望", "普工/操作工 ｜ 宁波 ｜ ６－８Ｋ", "个人优势：熟悉装配和巡检，可配合调班。",
            "工 作 经 历", "示例甲工厂 装配工 2021.03-2024.02 (2年11个月)", "负责样件装配、设备点检。",
            "示例乙公司 质检员 2024.03-至今", "维护工位检查清单。",
            "教育经历", "示例职业学院 机电一体化 大专 2018.09-2021.06",
        ))
        profile = parse_resume_profile(
            candidate_name="示*", header_texts=["男 · ３１岁 · 5年经验 · 大专", "刚刚活跃"],
            card_texts=["示* 29岁"], ocr_text=ocr, decision="sent", decision_reason="规则通过",
            rule_score=82, hit_keywords=["装配"], deduct_keywords=["短期工"], captured_at=_CAPTURED,
            coworker_result={"reason_zh": "同事沟通已超过 7 天", "records": [{"greeting_at": "2026-11-30 08:00"}]},
        )
        self.assertEqual((profile["schema_version"], profile["candidate_name"], profile["age"]), (1, "示*", 31))
        self.assertEqual((profile["gender"], profile["work_years"], profile["education"]), ("男", "5年", "大专"))
        self.assertEqual(profile["active_status"], "刚刚活跃")
        self.assertEqual((profile["expected_position"], profile["expected_city"], profile["expected_salary"]), ("普工/操作工", "宁波", "6-8K"))
        self.assertEqual(profile["personal_advantage"], "熟悉装配和巡检,可配合调班。")
        self.assertEqual(profile["work_experiences"], [
            {"company": "示例甲工厂", "title": "装配工", "period": "2021.03-2024.02", "duration": "2年11个月", "summary": "负责样件装配、设备点检。"},
            {"company": "示例乙公司", "title": "质检员", "period": "2024.03-至今", "duration": "", "summary": "维护工位检查清单。"},
        ])
        self.assertEqual(profile["education_experiences"], [{"school": "示例职业学院", "major": "机电一体化", "degree": "大专", "period": "2018.09-2021.06"}])
        self.assertEqual(profile["coworker_progress"], {"summary": "同事沟通已超过 7 天", "records": [{"greeting_at": "2026-11-30 08:00"}]})
        self.assertEqual(profile["hit_keywords"], ["装配"])
        self.assertEqual(profile["deduct_keywords"], ["短期工"])
        self.assertEqual(profile["rule_score"], 82)
        self.assertEqual(profile["decision"], "sent")
        self.assertEqual(profile["decision_reason"], "规则通过")
        self.assertEqual(profile["ocr_text"], ocr)
        self.assertEqual(profile["captured_at"], "2026-12-12T15:00:00+08:00")
        self.assertGreater(profile["parse_confidence"], 0.8)

    def test_labeled_format_date_before_company_and_split_education(self):
        profile = parse_resume_profile(ocr_text="\n".join((
            "姓名：示例乙", "性别：女", "年龄：27", "工作年限：4年", "学历：本科", "本周活跃",
            "期望职位：检验员 期望城市：合肥 期望薪资：7K-9K",
            "工作经验", "2022年8月 至 现在", "示例制造公司", "岗位：检验员", "工作内容：负责首件检验。",
            "教育背景", "学校：示例学院", "专业：机械设计", "学历：本科", "就读时间：2018.09-2022.06",
        )), captured_at=_CAPTURED)
        self.assertEqual((profile["candidate_name"], profile["gender"], profile["age"], profile["work_years"]), ("示例乙", "女", 27, "4年"))
        self.assertEqual((profile["expected_position"], profile["expected_city"], profile["expected_salary"]), ("检验员", "合肥", "7K-9K"))
        self.assertEqual(profile["work_experiences"][0]["period"], "2022年8月 至 现在")
        self.assertEqual(profile["work_experiences"][0]["company"], "示例制造公司")
        self.assertEqual(profile["work_experiences"][0]["title"], "检验员")
        self.assertEqual(profile["education_experiences"][0]["major"], "机械设计")

    def test_short_ocr_even_with_complete_header_is_low_confidence(self):
        profile = parse_resume_profile(candidate_name="示*", header_texts=["男·28岁·5年·本科"], ocr_text="装配", captured_at=_CAPTURED)
        self.assertLess(profile["parse_confidence"], REVIEW_CONFIDENCE)
        self.assertEqual(profile["coworker_progress"], {"summary": "", "records": []})
        self.assertEqual(parse_resume_profile(ocr_text=None, header_texts=[None], captured_at=_CAPTURED)["parse_confidence"], 0)

    def test_long_ocr_profile_fits_compact_utf8_budget(self):
        profile = parse_resume_profile(
            ocr_text="示* 男 28岁 3年 大专\n个人优势\n" + "样件检验经验，熟悉交接流程。" * 800,
            captured_at=_CAPTURED,
        )
        size = len(json.dumps(profile, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        self.assertLessEqual(size, 4096)
        self.assertTrue(profile["ocr_text"].startswith("示*"))
        self.assertEqual(profile["candidate_name"], "示*")


class ReviewScreenshotTests(unittest.TestCase):
    def test_one_webp_at_most_1200_pixels_and_jpeg_fallback(self):
        frame = (b"\x20\x40\x60\xff" * (1800 * 39), 1800, 39)
        raw, mime, ext = encode_review_image(*frame)
        self.assertEqual((mime, ext), ("image/webp", "webp"))
        with Image.open(BytesIO(raw)) as image:
            self.assertEqual(image.size, (1200, 26))

        save = Image.Image.save

        def without_webp(image, output, fmt, **options):
            if fmt == "WEBP":
                raise OSError("WebP codec unavailable")
            return save(image, output, fmt, **options)

        with patch.object(Image.Image, "save", without_webp):
            raw, mime, ext = encode_review_image(*frame)
        self.assertEqual((mime, ext), ("image/jpeg", "jpg"))
        with Image.open(BytesIO(raw)) as image:
            self.assertEqual(image.size, (1200, 26))

    def test_cleanup_only_removes_app_images_strictly_older_than_seven_days(self):
        now = _CAPTURED.timestamp()
        cutoff = now - 7 * 24 * 60 * 60
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {state_paths.STATE_DIR_ENV: tmp}):
            cache = state_paths.resume_capture_cache_dir()
            old_run = cache / "boss-ocr-abc123"
            fresh_run = cache / "boss-ocr-abc124"
            other = cache / "user-output"
            for folder in (old_run, fresh_run, other):
                folder.mkdir(parents=True)
            original = old_run / "resume-crop.png"
            marked = old_run / "resume-crop-marked.png"
            ledger = old_run / "ledger.sqlite3"
            fresh = fresh_run / "resume-crop.png"
            external = other / "resume-crop.png"
            root_image = Path(tmp) / "resume-crop.png"
            for path in (original, marked, ledger, fresh, external, root_image):
                path.write_bytes(b"synthetic")
                at = cutoff if path == fresh else cutoff - 2
                os.utime(path, (at, at))
            self.assertEqual(state_paths.prune_resume_capture_cache(now=now), 2)
            self.assertFalse(original.exists())
            self.assertFalse(marked.exists())
            self.assertTrue(all(p.exists() for p in (ledger, fresh, external, root_image)))
