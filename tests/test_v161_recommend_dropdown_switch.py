"""1.6.1-beta.1: recommend-page job switching with an already-open / unreadable dropdown.

Synthetic job names only.  Covers: expanded dropdown recognised without re-clicking the selector,
geometry-mismatch (mixed DPI) popover read through its own anchors, bounded extraction time, and
12+ jobs switched by wheel-paging the open dropdown on main and secondary displays.
"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
for p in (str(REPO_ROOT / "engine"), str(REPO_ROOT), str(REPO_ROOT / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

from adapters import boss_electron as be  # noqa: E402
from test_beta19_recommend_job_switch import (  # noqa: E402
    _FakeEl,
    _FakeWalker,
    _build_realistic_recommend_tree,
    _wire_tree,
)


def _job(i: int) -> str:
    return f"合成岗位{'甲乙丙丁戊己庚辛壬癸子丑寅卯'[i]} _ 合成企业 _ 示例城 {5000 + i * 100}-{6000 + i * 100}元/月"


def _popover(labels: list[str], *, item_width: int = 801, item_x: int = 3306, with_anchors: bool = True) -> _FakeEl:
    items = [
        _FakeEl(
            control_type=be.CT_LIST_ITEM,
            bounds=(item_x, 215 + i * 42, item_width, 40),
            default_action="点击",
            children=[_FakeEl(control_type=be.CT_TEXT, name=lbl, bounds=(item_x + 20, 222 + i * 42, item_width - 40, 26))],
        )
        for i, lbl in enumerate(labels)
    ]
    kids: list[_FakeEl] = []
    if with_anchors:
        kids.append(_FakeEl(control_type=be.CT_EDIT if hasattr(be, "CT_EDIT") else be.CT_TEXT,
                            name="请输入职位名称", bounds=(3306, 165, 801, 40)))
    kids.append(_FakeEl(control_type=be.CT_LIST, bounds=(3306, 215, 801, 42 * max(1, len(items))),
                        default_action="点击祖先实体", children=items))
    if with_anchors:
        kids.append(_FakeEl(control_type=be.CT_TEXT, name="调整顺序", bounds=(3365, 215 + 42 * 6 + 4, 104, 29)))
    return _FakeEl(control_type=be.CT_GROUP, bounds=(3286, 155, 830, 340), default_action="点击祖先实体", children=kids)


class _Harness:
    """A fake recommend page whose dropdown shows a sliding window of ``jobs``."""

    def __init__(self, jobs: list[str], *, current: str, open_: bool, window: int = 6,
                 item_width: int = 801, wheel: bool = True) -> None:
        self.jobs = jobs
        self.window = window
        self.offset = 0
        self.current = current
        self.open = open_
        self.item_width = item_width
        self.selector_clicks = 0
        self.option_clicks = 0
        self.wheel_calls = 0
        self.escape_calls = 0
        walker = _FakeWalker()
        self.walker = walker

        def _esc(*_a, **_k):
            self.escape_calls += 1
            self.open = False
            self.refresh()
            return True

        def _wheel(_hwnd, _x, _y, delta=-120, notches=3):
            self.wheel_calls += 1
            self.offset = max(0, min(max(0, len(self.jobs) - self.window), self.offset + (3 if delta < 0 else -3)))
            self.refresh()
            return {"ok": True, "posted": notches}

        backend = SimpleNamespace(send_escape_key_to_renderer=_esc)
        if wheel:
            backend.scroll_render_point_wheel = _wheel
        self.adapter = be.BossElectronAdapter(backend=backend)
        a = self.adapter
        a._sleep = lambda _s: None
        clock = [10.0]

        def _mono():
            clock[0] += 0.05
            return clock[0]

        a._monotonic = _mono
        a._resolve_walker = lambda _w=None: walker
        a.bound_window = SimpleNamespace(hwnd=4132604, bounds={"x": 2560, "y": 0, "width": 1895, "height": 1516})
        self.refresh()
        a.detect_state = lambda **_kw: (self.refresh() or {"state": "workbench_ready"})
        a.extract_recommend_cards = lambda *_a, **_kw: [SimpleNamespace(texts=["合成候选人", self.current])]
        a.dispatch_action = self._dispatch

    def refresh(self) -> dict:
        doc_el, _, _sel = _build_realistic_recommend_tree(
            current_title=self.current, dropdown_open=False, dropdown_labels=[], include_banner=False,
        )
        if self.open:
            visible = self.jobs[self.offset:self.offset + self.window]
            doc_el._children.append(_popover(visible, item_width=self.item_width))
            _wire_tree(doc_el)
        doc = be.DocumentInfo(runtime_id=(1, 2, 3), url="https://www.zhipin.com/web/frame/recommend/",
                              source_hwnd=4132604, name="推荐牛人", element=doc_el)
        self.adapter.bound_layers = SimpleNamespace(recommend_frame=doc, client_host=None, resume_frame=None)
        self.adapter.bound_documents = [doc]
        return {"state": "workbench_ready"}

    def _dispatch(self, el):
        ct = el.CurrentControlType
        width = el.CurrentBoundingRectangle.right - el.CurrentBoundingRectangle.left
        if ct == be.CT_GROUP and width == 830:
            self.selector_clicks += 1
            self.open = not self.open  # a real click toggles
            self.refresh()
        elif ct == be.CT_LIST_ITEM:
            names = [c.CurrentName for c in el._children if c.CurrentControlType == be.CT_TEXT]
            if names:
                self.option_clicks += 1
                self.current = names[0]
                self.open = False
                self.refresh()
        return {"ok": True}


class RecommendDropdownSwitchTests(unittest.TestCase):
    def test_wider_right_aligned_menu_and_text_only_rows(self):
        for scale, origin in [(1, 0), (1.5, -3840), (2, 2560)]:
            def box(x, y, w, h):
                return (origin + round(x * scale), round(y * scale), round(w * scale), round(h * scale))
            selector = _FakeEl(control_type=be.CT_GROUP, bounds=box(537, 46, 582, 67))
            row = _FakeEl(control_type=be.CT_LIST_ITEM, default_action="点击",
                          name=_job(1), bounds=box(116, 370, 985, 80))
            search = _FakeEl(control_type=be.CT_TEXT, name="请输入职位名称", bounds=box(138, 136, 948, 63))
            footer = _FakeEl(control_type=be.CT_TEXT, name="调整顺序", bounds=box(140, 636, 120, 32))
            doc = _wire_tree(_FakeEl(control_type=be.CT_DOCUMENT, children=[selector, search, row, footer]))
            walker = _FakeWalker()
            choices = be.extract_recommend_job_dropdown_options(doc, walker=walker, job_selector=selector)
            self.assertEqual([c["label"] for c in choices], [_job(1)])
            row.CurrentControlType = be.CT_TEXT
            row.CurrentBoundingRectangle = _FakeEl(control_type=be.CT_TEXT, bounds=box(138, 396, 710, 28)).CurrentBoundingRectangle
            hint = be.detect_recommend_job_dropdown_open([doc], walker=walker)
            choices = be.extract_open_dropdown_options_by_anchor([doc], hint, walker=walker, job_selector=selector)
            self.assertEqual([c["label"] for c in choices], [_job(1)])

    def test_silent_option_rebinds_anchor_before_background_click(self):
        jobs = [_job(i) for i in range(3)]
        h = _Harness(jobs, current=jobs[0], open_=True, item_width=300)
        first = []
        h.adapter.dispatch_action = lambda el: first.append(el)
        def click(el, **kw):
            self.assertTrue(kw["renderer_only"])
            self.assertIsNot(el, first[0])
            h._dispatch(el)
            return True, "verified_renderer"
        h.adapter._click_element_bounds_safe = click
        res = h.adapter.select_recommend_job("合成岗位乙", wait_cards_timeout_s=3, max_attempts=1)
        self.assertTrue(res["ok"], res)
        self.assertEqual(h.current, jobs[1])

    def test_disappeared_option_is_not_clicked_and_empty_header_is_not_success(self):
        jobs = [_job(i) for i in range(3)]
        h = _Harness(jobs, current=jobs[0], open_=True)
        def disappear(el):
            h.open = False
            h.refresh()
        h.adapter.dispatch_action = disappear
        clicks = []
        h.adapter._click_element_bounds_safe = lambda el, **_kw: (clicks.append(el), "stale")
        result = h.adapter.select_recommend_job("合成岗位乙", wait_cards_timeout_s=2, max_attempts=1)
        self.assertFalse(result["ok"])
        self.assertEqual(clicks, [])

    def test_empty_header_cannot_confirm_a_switch(self):
        h = _Harness([_job(0), _job(1)], current=_job(0), open_=True)
        header = h.adapter._extract_live_recommend_header
        def read_header(*args, **kwargs):
            value = header(*args, **kwargs)
            if h.option_clicks:
                value["current_job_title"] = ""
            return value
        h.adapter._extract_live_recommend_header = read_header
        result = h.adapter.select_recommend_job("合成岗位乙", wait_cards_timeout_s=2, max_attempts=1)
        self.assertFalse(result["ok"])
        self.assertIn("job_switch_not_confirmed", result["reason"])

    def test_unavailable_renderer_never_falls_back_to_foreground_click(self):
        h = _Harness([_job(0), _job(1)], current=_job(0), open_=True)
        doc = h.adapter.bound_layers.recommend_frame.element
        selector = be.extract_recommend_header(doc, walker=h.walker)["job_selector"]
        clicks = []
        h.adapter.backend.click_render_point_for_element = lambda *_a, **_kw: False
        h.adapter.backend.click_element_point = lambda *_a, **_kw: clicks.append(1)
        ok, reason = h.adapter._click_element_bounds_safe(selector, walker=h.walker, renderer_only=True)
        self.assertFalse(ok)
        self.assertEqual(reason, "renderer_unavailable")
        self.assertEqual(clicks, [])

    def test_preserve_maximized_only_on_same_visible_window(self):
        for before, after, count in [(True, False, 1), (False, False, 0), (True, None, 0), (True, True, 0)]:
            h = _Harness([_job(0), _job(1)], current=_job(0), open_=True)
            states = iter([before, after])
            calls = []
            h.adapter.backend.visible_zoom_state = lambda hwnd: next(states)
            h.adapter.backend.maximize_window = calls.append
            res = h.adapter.select_recommend_job("合成岗位乙", max_attempts=1)
            self.assertTrue(res["ok"], res)
            self.assertEqual(len(calls), count)

    def test_already_open_dropdown_is_used_without_toggling_it_closed(self) -> None:
        jobs = [_job(i) for i in range(6)]
        h = _Harness(jobs, current="已切走的旧岗位 _ 合成企业 _ 示例城 1000元/月", open_=True)
        res = h.adapter.select_recommend_job("合成岗位丁", wait_cards_timeout_s=1.5, poll_interval_s=0.05, max_attempts=1)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["switched"])
        self.assertEqual(h.selector_clicks, 0, "an open dropdown must never be clicked closed")
        self.assertEqual(res["open_route"], "already_open")
        self.assertEqual(h.option_clicks, 1)
        self.assertLess(res["elapsed_s"], 10.0)

    def test_open_but_unreadable_dropdown_is_read_by_anchors(self) -> None:
        jobs = [_job(i) for i in range(5)]
        # Narrow items fail the selector-relative width filter (mixed DPI / secondary display).
        h = _Harness(jobs, current="已切走的旧岗位 _ 合成企业 _ 示例城 1000元/月", open_=True, item_width=300)
        doc_el = h.adapter.bound_layers.recommend_frame.element
        sel = be.extract_recommend_header(doc_el, walker=h.walker)["job_selector"]
        std = be.extract_recommend_job_dropdown_options(doc_el, walker=h.walker, job_selector=sel)
        self.assertEqual(std, [], "premise: the standard reader sees nothing")
        res = h.adapter.select_recommend_job("合成岗位丙", wait_cards_timeout_s=1.5, poll_interval_s=0.05, max_attempts=1)
        self.assertTrue(res["ok"], res)
        self.assertEqual(h.selector_clicks, 0)
        self.assertEqual(res["open_route"], "already_open_anchor")
        self.assertEqual(h.option_clicks, 1)

    def test_closed_dropdown_opens_once_then_switches(self) -> None:
        jobs = [_job(i) for i in range(5)]
        h = _Harness(jobs, current=jobs[0], open_=False)
        res = h.adapter.select_recommend_job("合成岗位丁", wait_cards_timeout_s=1.5, poll_interval_s=0.05, max_attempts=1)
        self.assertTrue(res["ok"], res)
        self.assertEqual(h.selector_clicks, 1)
        self.assertEqual(h.option_clicks, 1)

    def test_twelve_plus_jobs_target_below_first_screen_is_paged_to(self) -> None:
        jobs = [_job(i) for i in range(14)]
        for already_open in (False, True):  # both the freshly opened and the already-open dropdown
            h = _Harness(jobs, current=jobs[0], open_=already_open)
            res = h.adapter.select_recommend_job(
                "合成岗位寅", wait_cards_timeout_s=1.5, poll_interval_s=0.05, max_attempts=1,
            )
            self.assertTrue(res["ok"], (already_open, res))
            self.assertTrue(res["switched"])
            self.assertIn("合成岗位寅", res["current_job_title"])
            self.assertGreaterEqual(h.wheel_calls, 1)
            self.assertEqual(h.selector_clicks, 0 if already_open else 1)
            self.assertLess(h.wheel_calls, 12)

    def test_missing_target_ends_quickly_and_closes_dropdown_with_escape(self) -> None:
        jobs = [_job(i) for i in range(14)]
        h = _Harness(jobs, current=jobs[0], open_=True)
        res = h.adapter.select_recommend_job("完全不存在的合成岗位", wait_cards_timeout_s=1.0, poll_interval_s=0.05, max_attempts=1)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "target_job_not_in_dropdown")
        self.assertEqual(h.escape_calls, 1)
        self.assertLessEqual(h.wheel_calls, 12)

    def test_extraction_is_time_bounded(self) -> None:
        h = _Harness([_job(i) for i in range(6)], current=_job(0), open_=True)
        doc_el = h.adapter.bound_layers.recommend_frame.element
        started = time.monotonic()
        out = be.extract_recommend_job_dropdown_options(doc_el, walker=h.walker, deadline=time.monotonic() - 1.0)
        self.assertEqual(out, [])
        hint = be.detect_recommend_job_dropdown_open([doc_el], walker=h.walker, deadline=time.monotonic() - 1.0)
        self.assertFalse(hint["open"])
        self.assertLess(time.monotonic() - started, 1.0)
        # Without a deadline the open popover is recognised through its anchors.
        self.assertTrue(be.detect_recommend_job_dropdown_open([doc_el], walker=h.walker)["open"])

    def test_closed_page_is_not_reported_open(self) -> None:
        h = _Harness([_job(i) for i in range(6)], current=_job(0), open_=False)
        doc_el = h.adapter.bound_layers.recommend_frame.element
        self.assertFalse(be.detect_recommend_job_dropdown_open([doc_el], walker=h.walker)["open"])


if __name__ == "__main__":
    unittest.main()
