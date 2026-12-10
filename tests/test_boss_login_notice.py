"""Regression checks for the BOSS login-notice dismissal boundary."""
from __future__ import annotations

from pathlib import Path
import unittest

import uia3_engine

ENGINE = Path(__file__).resolve().parents[1] / "engine"


class BossLoginNoticeTests(unittest.TestCase):
    def test_uia3_engine_contains_login_notice_dismissal_logic(self):
        self.assertTrue(callable(uia3_engine.login_notice_candidates))
        self.assertTrue(callable(uia3_engine.dismiss_login_notice))
        self.assertEqual(uia3_engine.CONFIRM_NAMES, {"确定", "确认", "OK"})

    def test_migrated_ps1_entry_points_dismiss_login_notice(self):
        for name in (
            "workflow-uia.ps1",
            "guarded-uia-action.ps1",
            "probe-boss-window.ps1",
            "ensure-recommendation.ps1",
            "capture-card.ps1",
            "resume_capture.ps1",
            "read-coworker-progress.ps1",
            "uia-query.ps1",
        ):
            text = (ENGINE / name).read_text(encoding="utf-8-sig")
            self.assertIn("Dismiss-BossLoginNotice", text, name)


if __name__ == "__main__":
    unittest.main()
