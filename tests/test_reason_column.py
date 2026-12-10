import unittest

import hit_summary


class ReasonColumnTests(unittest.TestCase):
    def test_sent_candidate_uses_hit_words(self):
        eligibility = {"hits": [{"word": "普工"}, {"word": "操作工"}]}
        self.assertEqual(
            hit_summary.reason("greet", eligibility, sent=True),
            "命中词：普工、操作工",
        )

    def test_location_mismatch(self):
        eligibility = {
            "trigger": "location_mismatch",
            "location_decision": {
                "state": "mismatch",
                "observed": "鹿城区",
                "matched": [],
            },
        }
        self.assertEqual(
            hit_summary.reason("skip", eligibility),
            "地点不符：现居鹿城区，未命中岗位地点清单",
        )

    def test_coworker_skip(self):
        eligibility = {"trigger": "coworker_skip"}
        coworker = {
            "action": "skip",
            "first_greeting_at": "2026-11-23 19:54",
        }
        self.assertEqual(
            hit_summary.reason("skip", eligibility, coworker=coworker),
            "沟通率：7 天内同事已沟通（2026-11-23 19:54）",
        )

    def test_intent_and_communication(self):
        intent = {
            "intent_decision": {
                "state": "below_threshold",
                "reason": "求职意愿一般",
            }
        }
        self.assertEqual(
            hit_summary.reason("skip", intent),
            "求职意愿：求职意愿一般",
        )
        communication = {
            "communication_boss_decision": {
                "state": "below_threshold",
                "reason": "沟通率 20%",
            }
        }
        self.assertEqual(
            hit_summary.reason("skip", communication),
            "沟通率：沟通率 20%",
        )

    def test_negative_penalty(self):
        eligibility = {
            "negative_hits": [{"word": "餐饮"}, {"word": "工程师"}],
            "negative_penalty": 20,
        }
        self.assertEqual(
            hit_summary.reason("skip", eligibility),
            "减分：餐饮、工程师（-20）",
        )

    def test_ai_review_and_prefilter(self):
        ai = {
            "trigger": "ai_overall_review",
            "ai_review_reason": "无装配经验",
        }
        self.assertEqual(
            hit_summary.reason("skip", ai),
            "AI 综合判断：无装配经验",
        )
        prefilter = {"trigger": "list_prefilter", "readable": True}
        self.assertEqual(
            hit_summary.reason("skip", prefilter),
            "列表预筛：未命中岗位关键词",
        )


if __name__ == "__main__":
    unittest.main()
