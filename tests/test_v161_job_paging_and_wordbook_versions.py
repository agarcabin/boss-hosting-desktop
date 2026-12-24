"""1.6.1-beta.1 regression: real wordbook version labels and paged BOSS job reading."""
from __future__ import annotations

import contextlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

import job_paging  # noqa: E402
import platform_client  # noqa: E402
from adapters import boss_electron as be  # noqa: E402


# --------------------------------------------------------------------------- wordbook version labels
class TestRealWordbookVersionLabel(unittest.TestCase):
    def test_normalize_matches_web_labels(self) -> None:
        norm = platform_client.normalize_wordbook_version_label
        self.assertEqual(norm("v1.2"), "v1.2")
        self.assertEqual(norm("v1.0@示例姓名"), "v1.0")
        self.assertEqual(norm("v1.1@系统生成"), "v1.1")
        self.assertEqual(norm("1.3"), "v1.3")
        self.assertEqual(norm("v1.12"), "v2.2")  # web carries tenths >= 10 into the major part
        # Integer revision counters are never display labels.
        for bad in ("v2", "2", "", None, "draft", "v2/legacy"):
            self.assertEqual(norm(bad), "", bad)

    def test_extract_meta_never_synthesises_integer_version(self) -> None:
        extract = platform_client._extract_wordbook_version_meta
        pub, label = extract({"published_version": 2, "version_label": "v1.1@示例"})
        self.assertEqual((pub, label), (2, "v1.1"))
        # Revision counter only -> website legacy fallback, never ``v2``.
        self.assertEqual(extract({"published_version": 2}), (2, "v1.0"))
        self.assertEqual(extract({"version": 2}), (2, "v1.0"))
        # A previously cached bare ``v2`` is treated as malformed.
        self.assertEqual(extract({"published_version": 2, "version_label": "v2"}), (2, "v1.0"))
        # active_version / lexicon_version still resolve; nothing at all stays empty.
        self.assertEqual(extract({"published_version": 5, "active_version": "1.4@张三"})[1], "v1.4")
        self.assertEqual(extract({}), (1, ""))

    def test_catalog_badges_use_real_label_not_revision(self) -> None:
        client = platform_client.PlatformClient("https://platform.example.invalid/platform", in_memory=True)
        client._access_token = "tok_demo"
        client._user = {"id": 1, "username": "demo", "role": "recruiter"}

        def fake_request(method, path, **_kw):
            if path == "/selector/catalog":
                return {"items": [{"company_id": 1, "jobs": [
                    {"job_id": 10, "title": "甲", "wordbook": {"id": 84, "version": 2, "version_label": "v1.1@示例"}},
                    {"job_id": 11, "title": "乙", "wordbook": {"id": 85, "version": 2}},
                ]}]}
            return {"items": [{"wordbook_id": 85, "effective_source": "local_override"}]}

        client._request_json = fake_request
        cat = client.get_selector_catalog()
        books = [j["wordbook"] for j in cat["items"][0]["jobs"]]
        self.assertEqual(books[0]["version_label"], "v1.1")
        self.assertEqual(books[1].get("version_label"), None)  # missing label: UI falls back to v1.0, never v2
        self.assertEqual(books[1]["effective_source"], "personal_override")

    def test_personal_draft_display_label_has_no_raw_integer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = platform_client.PlatformClient("https://platform.example.invalid/platform", in_memory=True)
            client._access_token = "tok_demo"
            client._user = {"id": 1, "username": "demo", "role": "recruiter"}
            md = (
                "# 数控工\n## 一、列表卡片\n### 1. 初筛词库\n普工\n### 2. 否决词库\n经理\n"
                "## 二、电子简历\n### 1. 初筛词库\n普工\n### 2. 减分词库\n餐饮\n"
                "## 三、其他配置\n- 单简历查看时间（为期望平均值）：10 秒\n- 查看十人后休息：5 秒\n"
                "- 同事几天以上可打招呼：4 天\n- 三句招呼（关闭为单句）：关\n- AI优缺点判断：关\n"
            )
            client._request_json = Mock(return_value={"items": [{
                "wordbook_id": 84, "job_id": 266, "title": "数控工词库",
                "effective_source": "local_override",
                "published_version": 3, "version_label": "v1.2@示例",
                "override_base_version": 2, "has_newer_team_version": True,
                "effective_markdown": md,
            }]})
            wb = client.fetch_effective_wordbook_markdown(job_id=266, cache_dir=Path(tmp) / "wb")
            self.assertEqual(wb["version_label"], "v1.2")
            self.assertEqual(wb["override_base_version_label"], "")
            self.assertIn("个人草稿", wb["display_label"])
            for raw in ("v2", "v3", "基 v"):
                self.assertNotIn(raw, wb["display_label"])

            # Base revision label resolved from the web version history when available.
            client._request_json = Mock(return_value={"items": [{
                "wordbook_id": 84, "job_id": 266, "title": "数控工词库",
                "effective_source": "local_override", "published_version": 3,
                "version_label": "v1.2", "override_base_version": 2,
                "versions": [{"version": 2, "version_label": "v1.1@示例"}],
                "effective_markdown": md,
            }]})
            wb2 = client.fetch_effective_wordbook_markdown(job_id=266, cache_dir=Path(tmp) / "wb2")
            self.assertEqual(wb2["override_base_version_label"], "v1.1")
            self.assertIn("基 v1.1", wb2["display_label"])

    def test_cached_legacy_integer_labels_are_dropped_on_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wordbook_versions.json"
            path.write_text(json.dumps({
                "wb:1": {"published_version": 2, "version_label": "v2", "updated_at": "x"},
                "wb:2": {"published_version": 2, "version_label": "v1.1@示例", "updated_at": "x"},
            }), encoding="utf-8")
            client = platform_client.PlatformClient(
                "https://platform.example.invalid/platform", in_memory=True, wordbook_versions_path=path,
            )
            self.assertEqual(client._wordbook_versions["wb:1"]["version_label"], "")
            self.assertEqual(client._wordbook_versions["wb:2"]["version_label"], "v1.1")


# --------------------------------------------------------------------------- paging engine
def _job(i: int, city: str = "城区") -> dict:
    return {"title": f"示例岗位{chr(0x4E00 + i)}", "company": "示例公司", "city": city, "salary": f"{3 + i}-{4 + i}K",
            "experience": "", "status": "active", "status_label": "开放中"}


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class _FakeScrollList:
    """A scrollable list showing ``view`` of ``jobs`` according to a UIA-style percent."""

    def __init__(self, jobs: list[dict], view: int, start_percent: float = 0.0) -> None:
        self.jobs = jobs
        self.view = view
        self.percent = start_percent
        self.set_calls: list[float] = []

    @property
    def CurrentVerticalScrollPercent(self) -> float:  # noqa: N802
        return self.percent

    @property
    def CurrentVerticallyScrollable(self) -> bool:  # noqa: N802
        return len(self.jobs) > self.view

    @property
    def CurrentVerticalViewSize(self) -> float:  # noqa: N802
        return min(100.0, 100.0 * self.view / max(1, len(self.jobs)))

    def SetScrollPercent(self, _h: float, value: float) -> None:  # noqa: N802
        self.percent = max(0.0, min(100.0, float(value)))
        self.set_calls.append(self.percent)

    def visible(self) -> list[dict]:
        span = max(0, len(self.jobs) - self.view)
        off = int(round(self.percent / 100.0 * span))
        return [dict(j) for j in self.jobs[off:off + self.view]]


def _run_adapter_read(fake: _FakeScrollList, *, scrollable: bool = True, unsafe_after: int | None = None):
    clock = _FakeClock()
    adapter = be.BossElectronAdapter.__new__(be.BossElectronAdapter)
    adapter._sleep = clock.sleep
    adapter._monotonic = clock.monotonic
    doc = be.DocumentInfo(runtime_id=(1,), url="https://example.invalid/web/frame/job/list", source_hwnd=1, element=object())
    adapter.discover_documents = lambda hwnd, timeout_s=0.25: [doc]
    reads = {"n": 0}

    def fake_extract(_el, walker=None, doc_url="", card_sink=None):
        reads["n"] += 1
        cards = fake.visible()
        if card_sink is not None:
            card_sink.extend((object(), False) for _ in cards)
        return cards

    def unsafe(_docs):
        return unsafe_after is not None and reads["n"] > unsafe_after

    meta: dict = {}
    with patch.object(be, "extract_published_jobs_from_document", fake_extract), \
            patch.object(be, "_performance_scroller", lambda *_a: fake if scrollable else None), \
            patch.object(be, "uia_observation", lambda _b: contextlib.nullcontext()):
        jobs = adapter._read_job_list_paged(
            doc, walker=None, win=Mock(hwnd=1), allow_navigation=True, is_unsafe=unsafe, paging_meta=meta,
        )
    return jobs, meta, clock, reads["n"]


class TestPagedJobReadingEngine(unittest.TestCase):
    def test_two_jobs_fast_path_no_scroll_no_wait(self) -> None:
        fake = _FakeScrollList([_job(0), _job(1)], view=6, start_percent=0.0)
        jobs, meta, clock, reads = _run_adapter_read(fake, scrollable=False)
        self.assertEqual([j["title"] for j in jobs], [_job(0)["title"], _job(1)["title"]])
        self.assertEqual(meta["reason"], "single_page")
        self.assertEqual(fake.set_calls, [])
        self.assertEqual(clock.sleeps, [])
        self.assertLessEqual(reads, 2)

    def test_six_jobs_second_page_is_read(self) -> None:
        fake = _FakeScrollList([_job(i) for i in range(6)], view=4, start_percent=55.0)
        jobs, meta, _clock, _ = _run_adapter_read(fake)
        self.assertEqual([j["title"] for j in jobs], [_job(i)["title"] for i in range(6)])
        self.assertTrue(meta["complete"])
        self.assertEqual(meta["reason"], "bottom")
        self.assertEqual(fake.percent, 55.0, "scroll position is restored afterwards")

    def test_twelve_and_thirty_jobs_keep_order_without_duplicates(self) -> None:
        for total, view in ((12, 5), (30, 6)):
            fake = _FakeScrollList([_job(i) for i in range(total)], view=view, start_percent=100.0)
            jobs, meta, clock, _ = _run_adapter_read(fake)
            self.assertEqual([j["title"] for j in jobs], [_job(i)["title"] for i in range(total)], total)
            self.assertEqual(len({j["title"] for j in jobs}), total)
            self.assertTrue(meta["complete"], total)
            self.assertLess(meta["pages"], 20, "viewport-sized steps, not one job at a time")
            self.assertLess(sum(clock.sleeps), 20.0, "elastic pacing keeps 30 jobs quick")
            self.assertEqual(fake.set_calls[0], 0.0, "always starts from the top")

    def test_same_title_in_different_cities_is_not_merged(self) -> None:
        jobs_in = [_job(0, "甲城"), _job(1), _job(2), _job(3), _job(0, "乙城"), _job(5), _job(6), _job(7)]
        for j in jobs_in[:1] + jobs_in[4:5]:
            j["title"] = "同名岗位"
        fake = _FakeScrollList(jobs_in, view=4)
        jobs, _meta, _c, _ = _run_adapter_read(fake)
        self.assertEqual(sum(1 for j in jobs if j["title"] == "同名岗位"), 2)
        self.assertEqual(len(jobs), 8)

    def test_blocked_by_boss_anomaly_discards_partial_result(self) -> None:
        fake = _FakeScrollList([_job(i) for i in range(20)], view=5)
        jobs, meta, _c, _ = _run_adapter_read(fake, unsafe_after=3)
        self.assertEqual(jobs, [])
        self.assertFalse(meta["complete"])

    def test_bottom_stagnation_and_time_budget_terminate(self) -> None:
        clock = _FakeClock()
        page = [_job(0), _job(1)]
        reader = job_paging.PagedJobReader(
            observe=lambda: job_paging.PageObservation(jobs=[dict(j) for j in page], position=10.0, scrollable=True),
            scroll_to_top=lambda: True,
            scroll_next=lambda _o: True,  # claims to move but nothing ever changes
            merge=be.merge_boss_published_jobs,
            sleep=clock.sleep, monotonic=clock.monotonic,
        )
        res = reader.read()
        self.assertEqual(res.reason, "stagnant")
        self.assertEqual(len(res.jobs), 2)
        self.assertLessEqual(res.pages, 4)

        # Endless list: the wall-clock budget stops it with an incomplete flag.
        clock2 = _FakeClock()
        counter = {"i": 0}

        def endless() -> job_paging.PageObservation:
            counter["i"] += 1
            return job_paging.PageObservation(jobs=[_job(counter["i"] % 20_000)], position=counter["i"] / 100.0, scrollable=True)

        res2 = job_paging.PagedJobReader(
            observe=endless, scroll_to_top=lambda: True, scroll_next=lambda _o: True,
            merge=be.merge_boss_published_jobs, sleep=clock2.sleep, monotonic=clock2.monotonic,
            config=job_paging.PagingConfig(total_budget_s=3.0, max_pages=10_000, max_jobs=10_000),
        ).read()
        self.assertEqual(res2.reason, "time")
        self.assertFalse(res2.complete)

    def test_job_cap_is_generous_and_adaptive_settle_is_short(self) -> None:
        cfg = job_paging.PagingConfig()
        self.assertGreaterEqual(cfg.max_jobs, 100)
        self.assertGreaterEqual(cfg.max_pages, 60)
        clock = _FakeClock()
        seq = iter([[_job(0)], [_job(0), _job(1)], [_job(0), _job(1)], [_job(0), _job(1)]])
        last = {"v": []}

        def observe() -> job_paging.PageObservation:
            last["v"] = next(seq, last["v"])
            return job_paging.PageObservation(jobs=[dict(j) for j in last["v"]], position=None, scrollable=False)

        res = job_paging.PagedJobReader(
            observe=observe, scroll_to_top=lambda: True, scroll_next=lambda _o: False,
            merge=be.merge_boss_published_jobs, sleep=clock.sleep, monotonic=clock.monotonic,
        ).read()
        self.assertEqual(len(res.jobs), 1)  # non-scrollable fast path reads exactly once
        self.assertEqual(clock.sleeps, [])

    def test_data_dropdown_paging_collects_all_options(self) -> None:
        jobs = [_job(i) for i in range(12)]
        state = {"off": 0}
        view = 6

        def visible():
            return [(dict(j), f"node{idx}") for idx, j in enumerate(jobs[state["off"]:state["off"] + view])]

        def wheel(_hwnd, _x, _y, delta=-120, notches=3):
            state["off"] = min(len(jobs) - view, state["off"] + 3)
            return {"ok": True, "posted": notches}

        clock = _FakeClock()
        adapter = be.BossElectronAdapter.__new__(be.BossElectronAdapter)
        adapter._sleep = clock.sleep
        adapter._monotonic = clock.monotonic
        adapter.bound_window = Mock(hwnd=1)
        adapter.backend = Mock(scroll_render_point_wheel=wheel)
        first = visible()
        with patch.object(be, "_extract_data_recruit_dropdown_elements", lambda *_a, **_k: visible()), \
                patch.object(be, "_element_bounds", lambda _n: {"x": 10, "y": 100, "width": 120, "height": 24}):
            out = adapter._page_data_recruit_dropdown(
                Mock(element=object()), first, [j for j, _n in first], walker=None,
            )
        self.assertEqual([j["title"] for j in out], [_job(i)["title"] for i in range(12)])
        # Four options never trigger any wheel traffic.
        adapter.backend = Mock(scroll_render_point_wheel=Mock())
        few = visible()[:4]
        again = adapter._page_data_recruit_dropdown(Mock(element=object()), few, [j for j, _n in few])
        self.assertEqual(len(again), 4)
        adapter.backend.scroll_render_point_wheel.assert_not_called()


class TestWheelFallbackPaging(unittest.TestCase):
    def _read(self, total: int, view: int):
        jobs_all = [_job(i) for i in range(total)]
        state = {"off": 2 if total > view else 0, "calls": 0}

        def visible():
            return [dict(j) for j in jobs_all[state["off"]:state["off"] + view]]

        def wheel(_hwnd, _x, _y, delta=-120, notches=3):
            state["calls"] += 1
            step = notches if delta < 0 else -notches
            state["off"] = max(0, min(max(0, total - view), state["off"] + step))
            return {"ok": True}

        clock = _FakeClock()
        adapter = be.BossElectronAdapter.__new__(be.BossElectronAdapter)
        adapter._sleep = clock.sleep
        adapter._monotonic = clock.monotonic
        adapter.backend = Mock(scroll_render_point_wheel=wheel)
        doc = be.DocumentInfo(runtime_id=(1,), url="https://example.invalid/web/frame/job/list", source_hwnd=1, element=object())
        adapter.discover_documents = lambda hwnd, timeout_s=0.25: [doc]

        def fake_extract(_el, walker=None, doc_url="", card_sink=None):
            cards = visible()
            if card_sink is not None:
                card_sink.extend((object(), False) for _ in cards)
            return cards

        meta: dict = {}
        with patch.object(be, "extract_published_jobs_from_document", fake_extract), \
                patch.object(be, "_performance_scroller", lambda *_a: None), \
                patch.object(be, "_element_bounds", lambda node: {
                    "x": 10, "y": 200, "width": 300,
                    "height": 90 * (1 + view - min(total, view)) if node is doc.element else 90,
                }), \
                patch.object(be, "uia_observation", lambda _b: contextlib.nullcontext()):
            jobs = adapter._read_job_list_paged(
                doc, walker=None, win=Mock(hwnd=1), allow_navigation=True, is_unsafe=lambda _d: False, paging_meta=meta,
            )
        return jobs, meta, state, clock

    def test_wheel_fallback_reads_whole_list_from_the_top(self) -> None:
        jobs, meta, _state, clock = self._read(total=14, view=5)
        self.assertEqual([j["title"] for j in jobs], [_job(i)["title"] for i in range(14)])
        self.assertTrue(meta["complete"])
        self.assertLess(sum(clock.sleeps), 20.0)

    def test_small_viewport_never_skips_a_card(self) -> None:
        for view in (1, 2, 3):
            jobs, meta, state, _ = self._read(total=6, view=view)
            self.assertEqual([j["title"] for j in jobs], [_job(i)["title"] for i in range(6)])
            self.assertTrue(meta["complete"])
            self.assertGreater(state["calls"], 0)

    def test_short_visible_list_never_touches_the_wheel(self) -> None:
        jobs, meta, state, clock = self._read(total=3, view=5)
        self.assertEqual(len(jobs), 3)
        self.assertEqual(meta["reason"], "single_page")
        self.assertEqual(state["calls"], 0)
        self.assertEqual(clock.sleeps, [])


class TestPagingTimeoutBudgets(unittest.TestCase):
    def test_rust_and_ts_budgets_exceed_job_paging_needs(self) -> None:
        rs = (ROOT / "apps/desktop/src-tauri/src/sidecar.rs").read_text(encoding="utf-8-sig")
        self.assertIn("JOB_PAGING_RPC_TIMEOUT_SECS: u64 = 360", rs)
        ts = (ROOT / "apps/desktop/src/lib/ipc.ts").read_text(encoding="utf-8-sig")
        self.assertIn("JOB_PAGING_RPC_TIMEOUT_MS = 360_000", ts)
        overlay = (ROOT / "apps/desktop/src-tauri/src/fetch_overlay.rs").read_text(encoding="utf-8-sig")
        self.assertIn("OVERLAY_SAFETY_TIMEOUT_MS: u64 = 360_000", overlay)
        self.assertGreater(be.BossElectronAdapter.fetch_published_jobs.__code__.co_argcount, 0)
        # Both entry points funnel through the same adapter method (no second job reader).
        server = (ENGINE / "hosting_sidecar/server.py").read_text(encoding="utf-8-sig")
        self.assertEqual(server.count("options = dict(allow_navigation=allow_nav, include_closed=include_closed)"), 1)
        self.assertEqual(server.count("return fetch_fn(**options)"), 1)
        self.assertEqual(server.count("return isolated_fetch(**options, on_trace="), 1)
        self.assertIn("result = fetch_with_retries(\n                        fetch_once,", server)
        self.assertIn("self._rpc_boss_fetch_published_jobs(", server)


if __name__ == "__main__":
    unittest.main()
