import unittest

import recruiting_rules


class FastPathReviewSwitchTests(unittest.TestCase):
    def rules(self, **config):
        return {
            "ai_pros_cons": False,
            "hr_job_config": {
                "ai_total_review": False,
                "overall_review": False,
                "overall_review_on_pass": False,
                **config,
            },
        }

    def test_fast_path_requires_all_reviews_closed(self):
        self.assertTrue(recruiting_rules.direct_fast_scoring_enabled(self.rules()))
        for switch in (
            "ai_total_review",
            "overall_review",
            "overall_review_on_pass",
        ):
            with self.subTest(switch=switch):
                self.assertFalse(
                    recruiting_rules.direct_fast_scoring_enabled(
                        self.rules(**{switch: True})
                    )
                )

    def test_profile_level_summary_switch_disables_fast_path(self):
        rules = self.rules()
        rules["ai_pros_cons"] = True
        self.assertFalse(recruiting_rules.direct_fast_scoring_enabled(rules))


if __name__ == "__main__":
    unittest.main()
