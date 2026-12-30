"""Offline job management snapshots. No BOSS, display, or sidecar lifecycle calls."""
import unittest
from unittest.mock import Mock, patch

from tests.test_boss_scraper_and_performance import _Node, _TreeWalker, be
from tests.test_v1614_jobs_dashboard import adapter_for
import job_paging as paging


def text(value, **kwargs):
    return _Node(be.CT_TEXT, name=value, **kwargs)


def parse(title, company, counts, *, explicit=False, hidden=False, known_company=False):
    fields = []
    if title:
        fields.append(text(title, cls="job-name" if explicit else "", offscreen=hidden))
    if company:
        fields.append(text(company, cls="company-name" if known_company else ""))
    fields.extend(text(v) for v in ("示例市", "经验不限", "中专/中技", "5-6K", "全职"))
    for value, label in zip(counts, ("看过我", "沟通过", "感兴趣")):
        fields.extend([text(str(value)), text(label)])
    fields.extend([text("开放中"), text("编辑")])
    root = _Node(be.CT_GROUP, cls="job-item-container", children=fields)
    matched, tokens, titles = be._is_job_card_candidate(root, walker=_TreeWalker(root))
    return be.parse_boss_published_job_card(tokens, title_candidates=titles) if matched else None


def scan(first, second):
    pages = iter([paging.PageObservation(first, scrollable=True),
                  paging.PageObservation(first, scrollable=True),
                  paging.PageObservation(second, scrollable=True, at_bottom=True)])
    return paging.PagedJobReader(
        observe=lambda: next(pages), scroll_to_top=lambda: True, scroll_next=lambda _: True,
        merge=be.merge_boss_published_jobs, sleep=lambda _: None,
        config=paging.PagingConfig(stable_reads=1),
    ).read()


class PublishedTitleTests(unittest.TestCase):
    def test_overlap_keeps_four_titles_and_all_three_counts(self):
        titles = ["数据采集员", "检验员", "短期检验员", "临时工"]
        counts = [(34,29,0), (23,29,0), (203,17,0), (801,112,6)]
        for company in ("示例企业...", "示例企业…", "示例企业"):
            rows = [parse(title, company if i == 0 else "示例工厂", counts[i])
                    for i, title in enumerate(titles)]
            fragment = parse("", company, counts[0])
            result = scan(rows[:3], [fragment, *rows[1:]])
            self.assertEqual(result.subtitle_fragments, 1)
            self.assertEqual([j["title"] for j in result.jobs], titles)
            self.assertEqual([(j["viewed_me_count"], j["chatted_count"], j["interested_count"])
                              for j in result.jobs], counts)
            self.assertIsNotNone(paging._confirmed_job_set(dict(source="job_management", jobs=result.jobs)))

    def test_hidden_title_or_company_class_never_supplies_title(self):
        counts = (34, 29, 0)
        self.assertIsNone(parse("采集员", "示例企业...", counts, explicit=True, hidden=True))
        self.assertIsNone(parse("", "示例企业...", counts, known_company=True))
        self.assertEqual(parse("采集员", "示例企业...", counts, known_company=True)["title"], "采集员")

    def test_missing_company_and_variable_counters_do_not_block_confirmation(self):
        rows = [parse("采集员", name, (i,2,0)) for i, name in
                enumerate(["示例企业...", "", "示例企业甲"], 4)]
        self.assertEqual(len(be.merge_boss_published_jobs(rows, [])), 1)
        fetch = Mock(side_effect=[dict(ok=True, source_counts={}, source="job_management", jobs=[j])
                                  for j in rows[:2]])
        with patch("job_paging.time.sleep"):
            result = paging.fetch_with_retries(fetch, confirm=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["jobs"][0]["viewed_me_count"], 5)

    def test_no_merge_for_different_ids_or_conflicting_metrics(self):
        a = parse("采集员", "示例企业...", (34,29,0))
        f = parse("", "示例企业...", (34,29,0))
        self.assertFalse(paging._leading_subtitle([a], [dict(f, chatted_count=0)]))
        self.assertFalse(paging._leading_subtitle([a], [dict(f, metrics_complete=False)]))
        self.assertFalse(paging._leading_subtitle([dict(a, boss_job_id="a")], [dict(f, boss_job_id="b")]))
        rows = be.merge_boss_published_jobs([dict(a,boss_job_id="a"), dict(a,boss_job_id="b")], [])
        self.assertEqual(len(rows), 2)

    def test_real_clipped_title_is_valid_without_second_slow_scan(self):
        adapter = adapter_for(["示例岗位…"])
        def slow(*args, **kwargs):
            adapter._sleep(43)
            kwargs["paging_meta"].update(complete=True)
            return [dict(title="示例岗位…", status="active")]
        adapter._read_job_list_paged = Mock(side_effect=slow)
        result = adapter.fetch_published_jobs(confirm_management=True)
        self.assertEqual(adapter._read_job_list_paged.call_count, 1)
        self.assertEqual(paging._confirmed_job_set(result)[0][1], "示例岗位…")
