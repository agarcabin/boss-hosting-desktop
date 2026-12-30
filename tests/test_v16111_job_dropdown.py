"""Real dropdown parser on a synthetic, virtualized BOSS Data menu. No desktop access."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from adapters import boss_electron as be
from test_beta19_recommend_job_switch import _FakeEl as Node, _FakeWalker, _wire_tree


class Menu:
    def __init__(self, view=4, *, size=12, total=True, opened=True, start=0, pattern=None, footer=False):
        self.walker = _FakeWalker()
        self.view, self.size, self.offset = view, size, start
        self.labels = [f"合成生产岗位{i:02d}" for i in range(size)]
        self.open, self.total, self.footer = opened, total, footer
        self.mode = pattern
        self.moves = []
        self.toggles = 0
        self.pattern = SimpleNamespace(CurrentVerticallyScrollable=True,
                                       CurrentVerticalViewSize=25., SetScrollPercent=self.scroll)
        self.root = Node(control_type=be.CT_DOCUMENT, bounds=(-1800, 0, 1600, 900))
        self.doc = be.DocumentInfo(runtime_id=(1,), source_hwnd=82,
                                   url="https://www.zhipin.com/web/client/data-recruit", element=self.root)
        self.backend = SimpleNamespace(scroll_render_point_wheel=Mock(side_effect=self.wheel),
                                       verify_popup_row=Mock(return_value=True))
        self.adapter = be.BossElectronAdapter(backend=self.backend, sleep_fn=lambda _: None)
        self.adapter.bound_window = SimpleNamespace(hwnd=82)
        self.adapter.dispatch_action = Mock(side_effect=self.toggle)
        self.adapter.bound_layers = SimpleNamespace(resume_frame=None)
        self.refresh()

    def refresh(self):
        self.trigger = Node(control_type=be.CT_BUTTON, name="全部职位", bounds=(-1100, 80, 260, 45))
        self.root._children = [self.trigger]
        self.pattern.CurrentVerticalScrollPercent = self.offset * 100. / max(1, self.size-self.view)
        if self.open:
            rows = [Node(control_type=be.CT_LIST_ITEM, name=title, bounds=(-1100, 185+i*38, 260, 36),
                         automation_id=f"job_id=job{i+self.offset}")
                    for i, title in enumerate(self.labels[self.offset:self.offset+self.view])]
            listing = Node(control_type=be.CT_LIST, children=rows, bounds=(-1100, 180, 260, self.view*38 + 6))
            if self.mode:
                listing.GetCurrentPattern = lambda n: self.pattern if n == be.PAT_SCROLL else None
            children = [listing]
            if self.offset == 0:
                children.append(Node(control_type=be.CT_TEXT, name="全部职位", bounds=(-1100, 130, 260, 25)))
            if self.total:
                children.append(Node(control_type=be.CT_TEXT, name=f"共{self.size}个职位",
                                     bounds=(-1100, 155, 260, 25)))
            if self.footer and self.offset + self.view >= self.size:
                children.append(Node(control_type=be.CT_TEXT, name="没有更多了",
                                     bounds=(-1100, 195+self.view*38, 260, 24)))
            self.menu = Node(control_type=be.CT_GROUP, children=children, bounds=(-1100, 130, 260, 450))
            self.menu.CurrentClassName = "ui-select-dropdown"
            self.root._children.append(self.menu)
        _wire_tree(self.root)

    def toggle(self, node):
        if node is not self.trigger:
            raise AssertionError("unrelated UI action")
        self.open = not self.open
        self.toggles += 1
        self.refresh()

    def wheel(self, hwnd, x, y, *, delta, notches):
        if hwnd != 82 or not -1100 < x < -840 or not 185 < y < 185+self.view*38 or notches != 1:
            raise AssertionError("wheel outside active menu")
        step = max(1, self.view-1)
        self.offset = min(self.size-self.view, max(0, self.offset + (step if delta < 0 else -step)))
        self.refresh()
        return {"ok": True, "posted": notches}

    def scroll(self, horizontal, vertical):
        self.moves.append((horizontal, vertical))
        if self.mode == "stale":
            raise RuntimeError("provider unavailable")
        if self.mode == "frozen":
            return
        self.offset = 0 if vertical == 0 else min(self.size-self.view, self.offset+max(1, self.view-1))
        self.refresh()
        if self.mode == "delivered":
            raise RuntimeError("uncertain delivery")

    def read(self):
        meta = {}
        rows = self.adapter._read_data_recruit_dropdown_jobs(self.doc, walker=self.walker, paging_meta=meta)
        return rows, meta

    def page(self, **options):
        meta = {}
        pairs = be._extract_data_recruit_dropdown_elements(self.root, walker=self.walker, keep_duplicates=True)
        rows = self.adapter._page_data_recruit_dropdown(
            self.doc, pairs, [j for j, _ in pairs], walker=self.walker, paging_meta=meta, **options)
        return rows, meta


class JobDropdownTests(unittest.TestCase):
    def test_first_screen_one_to_five_collects_all_twelve_with_overlaps(self):
        for view in (1, 2, 3, 4, 5):
            for opened in (True, False):
                with self.subTest(view=view, opened=opened):
                    menu = Menu(view, opened=opened)
                    rows, meta = menu.read()
                    self.assertEqual([j["title"] for j in rows], menu.labels, meta)
                    self.assertTrue(meta["complete"], meta)
                    self.assertGreater(meta["wheel_scrolls"], 0)
                    self.assertEqual(menu.backend.verify_popup_row.call_count, meta["wheel_scrolls"])
                    self.assertEqual(menu.toggles, 0 if opened else 2)
                    self.assertEqual(menu.open, opened)

    def test_wheel_only_discovery_rewinds_menu_remembering_last_position(self):
        menu = Menu(view=4, start=8)
        rows, meta = menu.read()
        self.assertTrue(meta["complete"], meta)
        self.assertEqual(menu.backend.scroll_render_point_wheel.call_args_list[0].kwargs["delta"], 120)
        self.assertEqual([r["title"] for r in rows], menu.labels)

    def test_scroll_pattern_rewinds_then_reaches_real_end_without_wheel(self):
        menu = Menu(start=6, total=False, pattern="working")
        rows, meta = menu.read()
        self.assertEqual(menu.moves[0], (-1., 0.))
        self.assertEqual([r["title"] for r in rows], menu.labels)
        self.assertTrue(meta["complete"], meta)
        menu.backend.scroll_render_point_wheel.assert_not_called()

    def test_broken_or_stuck_scroll_pattern_falls_back_to_verified_wheel(self):
        for mode in ("stale", "frozen"):
            with self.subTest(mode=mode):
                menu = Menu(3, pattern=mode)
                rows, meta = menu.read()
                self.assertEqual([r["title"] for r in rows], menu.labels)
                self.assertEqual(meta["pattern_scrolls"], 1)
                self.assertGreater(meta["wheel_scrolls"], 0)
                self.assertTrue(meta["complete"])

    def test_error_after_movement_is_observed_before_switching_to_wheel(self):
        menu = Menu(4, pattern="delivered")
        rows, meta = menu.read()
        self.assertEqual([r["title"] for r in rows], menu.labels)
        self.assertEqual(meta["pattern_scrolls"], 1)
        self.assertEqual(menu.backend.scroll_render_point_wheel.call_count, 2)
        self.assertTrue(meta["complete"])

    def test_unverified_hit_and_changed_window_never_roll_or_toggle(self):
        for outcome in ("blocked", "window_changed", "resume"):
            with self.subTest(outcome=outcome):
                menu = Menu(4, opened=False)
                def verify(*args):
                    if outcome == "window_changed":
                        menu.adapter.bound_window.hwnd += 1
                    if outcome == "resume":
                        menu.adapter.bound_layers.resume_frame = SimpleNamespace(is_offscreen=False)
                    return outcome != "blocked"
                menu.backend.verify_popup_row.side_effect = verify
                rows, meta = menu.read()
                self.assertFalse(meta["complete"])
                self.assertTrue(meta["blocked"])
                self.assertEqual(menu.toggles, 1)
                self.assertEqual(len(rows), 4)
                menu.backend.scroll_render_point_wheel.assert_not_called()

    def test_frozen_four_is_partial_even_after_successful_post(self):
        menu = Menu()
        menu.backend.scroll_render_point_wheel.side_effect = lambda *a, **kw: {"ok": True, "posted": 1}
        rows, meta = menu.read()
        self.assertEqual(len(rows), 4)
        self.assertEqual(meta["expected_rows"], 12)
        self.assertFalse(meta["complete"])
        self.assertEqual(meta["reason"], "unchanged")
        menu.backend.scroll_render_point_wheel.assert_called_once()

    def test_no_total_needs_real_visible_end_and_contiguous_coverage(self):
        for marker in (True, False):
            menu = Menu(total=False, footer=marker)
            rows, meta = menu.read()
            self.assertEqual([j["title"] for j in rows], menu.labels)
            self.assertEqual(meta["complete"], marker, meta)
            self.assertEqual(meta["reason"], "end" if marker else "unchanged")

    def test_real_bottom_with_missing_middle_is_partial(self):
        menu = Menu(total=False, footer=True)
        def jump(*args, **kwargs):
            menu.offset = 8
            menu.refresh()
            return {"ok": True}
        menu.backend.scroll_render_point_wheel.side_effect = jump
        rows, meta = menu.read()
        self.assertEqual(len(rows), 8)
        self.assertFalse(meta["complete"])

    def test_duplicate_titles_with_distinct_native_ids_survive_overlap(self):
        menu = Menu()
        menu.labels[1] = menu.labels[2]
        menu.refresh()
        rows, meta = menu.read()
        self.assertTrue(meta["complete"], meta)
        self.assertEqual(len({row["boss_job_id"] for row in rows}), 12)

    def test_closed_first_page_is_only_a_scroll_anchor_not_a_published_title(self):
        menu = Menu()
        menu.labels[:4] = [label + "（已关闭）" for label in menu.labels[:4]]
        menu.refresh()
        rows, meta = menu.read()
        self.assertTrue(meta["complete"], meta)
        self.assertEqual([row["title"] for row in rows], menu.labels[4:])
        self.assertEqual(meta["count"], 8)

    def test_no_wheel_api_keeps_visible_rows_as_partial(self):
        menu = Menu()
        del menu.backend.scroll_render_point_wheel
        rows, meta = menu.read()
        self.assertEqual(len(rows), 4)
        self.assertFalse(meta["blocked"] or meta["complete"])
        self.assertEqual(meta["reason"], "wheel_unavailable")

    def test_unmoved_rows_at_reported_100_percent_are_not_proof_of_end(self):
        menu = Menu(total=False, pattern="frozen")
        menu.pattern.SetScrollPercent = lambda *_: setattr(menu.pattern, "CurrentVerticalScrollPercent", 100.)
        menu.backend.scroll_render_point_wheel.side_effect = lambda *a, **kw: {"ok": True}
        rows, meta = menu.read()
        self.assertEqual(len(rows), 4)
        self.assertFalse(meta["complete"], meta)
        menu.backend.scroll_render_point_wheel.assert_called_once()

    def test_command_guard_loss_after_scroll_stops_before_next_action(self):
        menu = Menu()
        read = Mock(side_effect=[menu.root, None, menu.root])
        _, meta = menu.page(read_document=read)
        self.assertTrue(meta["blocked"], meta)
        self.assertEqual(read.call_count, 2)
        menu.backend.scroll_render_point_wheel.assert_called_once()

    def test_page_limit_never_counts_as_end(self):
        menu = Menu()
        rows, meta = menu.page(max_pages=1)
        self.assertEqual(len(rows), 7)
        self.assertFalse(meta["complete"])
        self.assertEqual(meta["reason"], "page_limit")

    def test_target_reacquired_by_id_from_later_page_without_clicking(self):
        menu = Menu()
        _, meta = menu.page(read_document=lambda: menu.root, target={"boss_job_id": "job9"})
        self.assertEqual(meta["reason"], "target_found")
        self.assertEqual(meta["matched_element"].CurrentName, menu.labels[9])
        menu.adapter.dispatch_action.assert_not_called()

    def test_top_only_and_cancelled_document(self):
        menu = Menu(start=7)
        menu.page(read_document=lambda: menu.root, top_only=True)
        self.assertEqual(menu.offset, 0)
        menu.backend.scroll_render_point_wheel.reset_mock()
        _, meta = menu.page(read_document=lambda: None)
        self.assertTrue(meta["blocked"])
        menu.backend.scroll_render_point_wheel.assert_not_called()


if __name__ == "__main__":
    unittest.main()
