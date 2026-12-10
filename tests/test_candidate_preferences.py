import unittest

import candidate_preferences
import hr_job
import preferred_locations


class CandidatePreferenceTests(unittest.TestCase):
    def test_intent_matches_and_removes_vip_ocr_noise(self):
        text = "BOSS牛人分析器\n求职意\nVIP专享\n愿强"
        result = candidate_preferences.evaluate_intent(True, ["较强", "强"], text)
        self.assertEqual(result["state"], "match")
        self.assertEqual(result["observed"], "强")

    def test_intent_rejects_unlisted_value(self):
        result = candidate_preferences.evaluate_intent(
            True, ["较强", "强"], "求职意愿：一般"
        )
        self.assertEqual(result["state"], "mismatch")

    def test_intent_threshold_accepts_equal_or_stronger_level(self):
        thresholds = {
            "一般": ("一般", "较强", "强", "很强"),
            "较强": ("较强", "强", "很强"),
            "强": ("强", "很强"),
            "很强": ("很强",),
        }
        levels = ("一般", "较强", "强", "很强")
        for threshold, accepted in thresholds.items():
            for value in levels:
                with self.subTest(threshold=threshold, value=value):
                    result = candidate_preferences.evaluate_intent(
                        True, [threshold], f"求职意愿：{value}"
                    )
                    expected = "match" if value in accepted else "mismatch"
                    self.assertEqual(result["state"], expected)

    def test_intent_multiple_values_use_lowest_configured_threshold(self):
        for value in ("较强", "强", "很强"):
            with self.subTest(value=value):
                result = candidate_preferences.evaluate_intent(
                    True, ["较强", "强"], f"求职意愿：{value}"
                )
                self.assertEqual(result["state"], "match")

    def test_intent_unknown_without_value(self):
        result = candidate_preferences.evaluate_intent(
            True, ["较强", "强"], "BOSS牛人分析器\n偏好工作地点：温州"
        )
        self.assertEqual(result["state"], "unknown")

    def test_communication_rate_passes_at_or_above_threshold(self):
        self.assertEqual(
            candidate_preferences.evaluate_communication_boss(
                True, 80, "pass", "沟通率：85%"
            )["state"],
            "match",
        )
        self.assertEqual(
            candidate_preferences.evaluate_communication_boss(
                True, 80, "pass", "沟通率：80%"
            )["state"],
            "match",
        )
        self.assertEqual(
            candidate_preferences.evaluate_communication_boss(
                True, 80, "pass", "沟通率：75%"
            )["state"],
            "mismatch",
        )

    def test_communication_rate_handles_ocr_line_breaks(self):
        result = candidate_preferences.evaluate_communication_boss(
            True, 80, "pass", "沟\n通\n率\n90%"
        )
        self.assertEqual(result["state"], "match")
        self.assertEqual(result["observed"], 90)

    def test_communication_rate_unknown_policy(self):
        text = "BOSS牛人分析器\n偏好工作地点：温州"
        self.assertEqual(
            candidate_preferences.evaluate_communication_boss(
                True, 80, "pass", text
            )["state"],
            "absent",
        )
        self.assertEqual(
            candidate_preferences.evaluate_communication_boss(
                True, 80, "skip", text
            )["state"],
            "unknown",
        )

    def test_communication_rate_conflict(self):
        text = "沟通率：90%\n沟通率：70%"
        self.assertEqual(
            candidate_preferences.evaluate_communication_boss(
                True, 80, "skip", text
            )["state"],
            "unknown",
        )
        self.assertEqual(
            candidate_preferences.evaluate_communication_boss(
                True, 80, "pass", text
            )["state"],
            "absent",
        )

    def test_actual_boss_analyzer_text(self):
        text = (
            "牛人4分钟前浏览过职位，其通常活跃时间为2-6pm。"
            "求职意愿强，沟通Boss超过98%的同类牛人。"
            "受欢迎程度高，被沟通次数超过98%的同类牛人。"
            "更喜欢500-999人规模的公司，偏好工作地点乐清市。"
            "查看全部8项分析"
        )
        self.assertEqual(
            candidate_preferences.evaluate_intent(
                True, ["较强", "强"], text
            )["observed"],
            "强",
        )
        rate = candidate_preferences.evaluate_communication_boss(
            True, 90, "pass", text
        )
        self.assertEqual(rate["state"], "match")
        self.assertEqual(rate["observed"], 98)
        place = preferred_locations.from_resume_ocr(text)
        self.assertEqual(place["state"], "present")
        self.assertEqual(place["text"], "乐清市")

    def test_communication_boss_split_digits_across_lines(self):
        result = candidate_preferences.evaluate_communication_boss(
            True, 5, "pass", "沟通Boss超过1\n0%的同类牛人"
        )
        self.assertEqual(result["state"], "match")
        self.assertEqual(result["observed"], 10)


class HrJobIntentConfigTests(unittest.TestCase):
    def base(self):
        return """# 测试岗位

## 一、列表卡片

### 1. 初筛词库

普工

### 2. 否决词库

销售

## 二、电子简历

### 1. 初筛词库

普工

### 2. 减分词库

销售

### 3. 误判复诊

开

## 三、其他配置

单简历查看时间（为期望平均值）：30 秒

查看十人后休息：30 秒

同事几天以上可打招呼：3 天

三句招呼（关闭为单句）：关

AI优缺点判断：关

减分至合格线后AI整体复盘：关

过及格线就进行AI整体复盘：关

偏好地点筛选：关
"""

    def test_new_fields_parse(self):
        config = hr_job.parse(
            self.base()
            + "\n求职意愿筛选：较强、强\n"
            + "\n无牛人分析器处理：放弃\n"
            + "\n沟通Boss门槛：80\n"
            + "\n沟通Boss未知处理：放弃\n"
        )
        self.assertTrue(config["intent_filter_enabled"])
        self.assertEqual(config["intent_preferences"], ["较强", "强"])
        self.assertEqual(config["analyzer_absent_policy"], "skip")
        self.assertTrue(config["communication_boss_filter_enabled"])
        self.assertEqual(config["communication_boss_minimum"], 80.0)
        self.assertEqual(config["communication_boss_unknown_policy"], "skip")

    def test_old_fields_default_off(self):
        config = hr_job.parse(self.base())
        self.assertFalse(config["intent_filter_enabled"])
        self.assertEqual(config["intent_preferences"], [])
        self.assertEqual(config["analyzer_absent_policy"], "pass")
        self.assertFalse(config["communication_boss_filter_enabled"])
        self.assertEqual(config["communication_boss_minimum"], 0.0)
        self.assertEqual(config["communication_boss_unknown_policy"], "pass")

    def test_zero_percent_disables_boss_gate(self):
        config = hr_job.parse(self.base() + "\n沟通Boss门槛：0%\n")
        self.assertFalse(config["communication_boss_filter_enabled"])
        self.assertEqual(config["communication_boss_minimum"], 0.0)
        spaced = hr_job.parse(self.base() + "\n沟通Boss门槛：0 %\n")
        self.assertFalse(spaced["communication_boss_filter_enabled"])

    def rules(self, **overrides):
        config = hr_job.parse(
            self.base()
            + "\n求职意愿筛选：较强、强\n"
            + "\n无牛人分析器处理：符合\n"
            + "\n沟通Boss门槛：80\n"
            + "\n沟通Boss未知处理：放弃\n"
        )
        config.update(overrides.pop("job_config", {}))
        rules = dict(
            hr_job_config=config,
            current_rules=1,
            review_policy_version=151,
        )
        rules.update(overrides)
        return rules

    def payload(self, text):
        return {
            "keyword_text": text,
            "read_complete": True,
            "resume_evidence": {},
        }

    def test_assessment_gates_on_intent_and_rate(self):
        rules = self.rules()
        result = hr_job.assessment(
            rules,
            self.payload("BOSS牛人分析器\n求职意愿：较强\n沟通率：85%\n普工"),
        )
        self.assertTrue(result["eligible"])
        self.assertEqual(result["intent_decision"]["state"], "match")
        self.assertEqual(result["communication_boss_decision"]["state"], "match")

        low = hr_job.assessment(
            rules,
            self.payload("BOSS牛人分析器\n求职意愿：较强\n沟通率：75%\n普工"),
        )
        self.assertFalse(low["eligible"])
        self.assertEqual(low["trigger"], "communication_boss_mismatch")

        wrong_intent = hr_job.assessment(
            rules,
            self.payload("BOSS牛人分析器\n求职意愿：一般\n沟通率：85%\n普工"),
        )
        self.assertFalse(wrong_intent["eligible"])
        self.assertEqual(wrong_intent["trigger"], "intent_mismatch")

    def test_assessment_unknown_rate_policy(self):
        rules = self.rules()
        text = "BOSS牛人分析器\n求职意愿：较强\n普工"
        skipped = hr_job.assessment(rules, self.payload(text))
        self.assertFalse(skipped["eligible"])
        self.assertEqual(skipped["trigger"], "communication_boss_unknown")

        passed = hr_job.assessment(
            self.rules(job_config={"communication_boss_unknown_policy": "pass"}),
            self.payload(text),
        )
        self.assertTrue(passed["eligible"])
        self.assertEqual(
            passed["communication_boss_decision"]["state"], "absent"
        )


if __name__ == "__main__":
    unittest.main()
