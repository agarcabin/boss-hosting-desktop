import unittest
from pathlib import Path

import uia3_engine as engine


class Uia3EngineTests(unittest.TestCase):
    def test_engine_has_no_msaa_or_uia2(self):
        source = (Path(__file__).resolve().parents[1] / "engine" / "uia3_engine.py").read_text(encoding="utf-8")
        self.assertNotIn("AccessibleObjectFromWindow", source)
        self.assertNotIn("UIAutomationClient", source.replace("comtypes.gen.UIAutomationClient", ""))
        self.assertNotIn("msaa-navigation", source)
        self.assertIn("GetCurrentPattern", source)
        self.assertIn("IUIAutomationLegacyIAccessiblePattern", source)

    def test_fnmatch_like(self):
        self.assertTrue(engine.fnmatch_like("app://-/index.html", "app://*/index.html*"))
        self.assertTrue(engine.fnmatch_like("https://www.zhipin.com/web/chat/recommend", "https://www.zhipin.com/web/chat/recommend*"))
        self.assertFalse(engine.fnmatch_like("https://example.com", "https://www.zhipin.com*"))

    def test_filter_label(self):
        self.assertTrue(engine.boss_filter_label("筛选"))
        self.assertTrue(engine.boss_filter_label("筛选条件 3"))
        self.assertTrue(engine.boss_filter_label("筛选（2）"))
        self.assertFalse(engine.boss_filter_label("筛选结果"))

    def test_date_regex(self):
        self.assertEqual(engine.DATE_RE.findall("今天 10:30 向 Ta 发起沟通"), ["今天 10:30"])
        self.assertEqual(engine.DATE_RE.findall("2026-11-27 09:15"), ["2026-11-27 09:15"])
        self.assertEqual(engine.DATE_RE.findall("11月27日"), ["11月27日"])
        self.assertEqual(engine.DATE_RE.findall("向 Ta 发起沟通"), [])


if __name__ == "__main__":
    unittest.main()
