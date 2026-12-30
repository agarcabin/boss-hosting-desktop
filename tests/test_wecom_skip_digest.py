import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from scripts.wecom_skip_digest import render


END = datetime(2026, 12, 27, tzinfo=timezone(timedelta(hours=8))).timestamp()


def report(uid=11, name="测试甲", **kwargs):
    data = dict(reporter_user_id=uid, reporter_display_name=name, reporter_username="demo",
                code="missing_job_title", client_host="private-device", app_version="1.6.41")
    return SimpleNamespace(**{**data, **kwargs})


class DigestTests(unittest.TestCase):
    def test_same_device_is_split_by_reporter_and_name_changes_do_not_split_counts(self):
        text = render([report(name="旧名称"), report(12), report()], END)
        self.assertIn("12-26 23:30 至 12-27 00:00", text)
        self.assertIn("| 用户 | 异常 | 版本 | 设备 | 上报次数 |", text)
        self.assertIn("| 测试甲（ID 11） | 会话缺少职位 | v1.6.41 |", text)
        self.assertIn("| 测试甲（ID 12） |", text)
        self.assertEqual([s.split("|")[-2].strip() for s in text.splitlines() if s.startswith("| 测试")],
                         ["2 次", "1 次"])
        self.assertNotIn("private-device", text)
        self.assertNotIn("demo", text)

    def test_fallback_and_markdown(self):
        text = render([report(None, ""), report(17, "", reporter_username=""),
                       report(None, "", reporter_username=""), report(19, "甲|\n@所有人**[链接](https://invalid)")], END)
        for name in ("demo", "用户 ID 17", "用户未知"):
            self.assertIn("| " + name + " |", text)
        self.assertNotIn("@", text)
        self.assertNotIn("https:", text)
        self.assertTrue(all(s.count("|") == 6 for s in text.splitlines() if s.startswith("|")))

    def test_exclusions_and_bound(self):
        self.assertEqual(render([report(code=c) for c in ("message_recalled", "human_draft_present", "other")], END), "")
        text = render([report(i, "测"*128, code="reply_receipt_unconfirmed") for i in range(13)], END)
        self.assertIn("另有 1 组", text)
        self.assertLess(len(text.encode()), 4096)
