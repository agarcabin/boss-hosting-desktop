"""Displayed job names may end with ellipses. Never guess the omitted suffix."""
import unittest
from unittest.mock import patch

from tests.test_v1682_partial_jobs import real_adapter, import_result
from tests.test_v1638_job_ocr import row, box, visual_adapter
from adapters import boss_electron as be
from job_ocr import parse_page, VisualReadError
from job_paging import complete_title


class DisplayedTitles(unittest.TestCase):
    def test_one_uia_read_no_enrichment_or_retry(self):
        for title in ("示例岗位...", "示例岗位…", "示例岗位．．．", "示例…岗位"):
            with self.subTest(title=title):
                a = real_adapter([title], 1)
                with patch.object(be, "_published_job_id", return_value="published-A"), \
                        patch.object(a, "_read_job_list_paged", wraps=a._read_job_list_paged) as read, \
                        patch.object(a, "_read_data_recruit_dropdown_jobs") as enrich:
                    r = a.fetch_published_jobs(fast=True)
                self.assertEqual(read.call_count, 1)
                enrich.assert_not_called()
                _, worker, result = import_result(r, "self_check")
                self.assertEqual(worker.call_count, 1)
                self.assertFalse(result["partial"])
                self.assertEqual(result["jobs"][0]["title"], title)
                self.assertEqual(result["jobs"][0]["boss_job_id"], "published-A")

    def test_ocr_keeps_visible_name(self):
        for title in ("示例岗位...", "示例岗位…", "示例岗位．．．", "示例...岗位"):
            a = visual_adapter()
            page = parse_page(row(title) + [box("共1个职位",100,250,120)], 370)
            with patch("job_ocr.recognize",return_value=page) as recognize:
                r = a.fetch_published_jobs(fast=True,visual_fallback=True)
            self.assertTrue(r["management_confirmed"])
            self.assertEqual(r["jobs"][0]["title"],title)
            self.assertEqual(recognize.call_count,1)

    def test_punctuation_only_is_not_a_job(self):
        for name in ("...", "…", "．．．", " …... "):
            self.assertFalse(complete_title({"title":name}))
            with self.assertRaises(VisualReadError):
                parse_page(row(name),300)

    def test_two_ids_same_title_are_distinct(self):
        rows = [dict(title="示例岗位...",boss_job_id=v) for v in ("a","b")]
        merged = be.merge_boss_published_jobs(rows,[])
        self.assertEqual([r["key"] for r in merged],["boss-id:a","boss-id:b"])

    def test_primary_shared_prefix_does_not_collapse_two_cards(self):
        titles=["示例生产操作岗位...", "示例生产操作岗位夜班"]
        merged=be.merge_boss_published_jobs([dict(title=t) for t in titles],[])
        self.assertEqual([r["title"] for r in merged],titles)

    def test_ocr_cannot_disambiguate_equal_names(self):
        with self.assertRaisesRegex(VisualReadError,"duplicate_titles"):
            parse_page(row("示例岗位...")+row("示例岗位...",300),540)
