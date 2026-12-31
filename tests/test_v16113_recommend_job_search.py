"""Synthetic recommendation menu tests. No input, native window or network."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from recommend_job_search import inspect_job_popup, search_job
from test_beta19_recommend_job_switch import _FakeEl, _FakeWalker, _wire_tree


TITLE = "合成测试工种甲乙丙"
FIRST = "示例工种 _ 示例企业 _ 示例城 5-7K"
TARGET = TITLE + " _ 示例企业 _ 示例城 5-7K"


def node(ct, name="", box=(0, 0, 10, 10), children=()):
    return _FakeEl(control_type=ct, name=name, bounds=box, children=list(children), offscreen=True)


class Menu:
    def __init__(self, scaled=False):
        if scaled:
            selector = (2373, 63, 559, 45)
            self.box = (2434, 126, 476, 45)
            footer = (2444, 465, 90, 20)
        else:
            selector = (1923, 50, 423, 37)
            self.box = (1908, 100, 420, 37)
            footer = (1929, 387, 60, 17)
        self.selector = node(be.CT_GROUP, box=selector)
        self.edit = node(be.CT_EDIT, "请输入职位名称", self.box)
        self.pattern = SimpleNamespace(CurrentValue="", CurrentIsReadOnly=False, SetValue=Mock(side_effect=self.write))
        self.edit.GetCurrentPattern = lambda pid: self.pattern if pid == be.PAT_VALUE else None
        self.wrapper = node(be.CT_GROUP, children=[self.edit])
        self.menu = node(be.CT_LIST)
        self.footer = node(be.CT_TEXT, "调整顺序", footer)
        self.popup = node(be.CT_GROUP)
        self.root = node(be.CT_DOCUMENT, children=[self.selector, self.popup])
        self.bound_layers = SimpleNamespace(recommend_frame=SimpleNamespace(element=self.root))
        self.results = [TARGET]
        self.guard = Mock(return_value=True)
        self._sleep = Mock()
        self._resolve_walker = _FakeWalker
        self._noactivate_scope = nullcontext
        self._extract_live_recommend_header = Mock(return_value=dict(job_selector=self.selector,
                                                                     current_job_title=FIRST))
        self.display([FIRST], filtered=False)

    def display(self, labels, *, filtered=True):
        x, y, w, h = self.box
        if filtered and y == 100:
            x, w = x + 39, w - 39
        self.edit.CurrentBoundingRectangle = SimpleNamespace(left=x, top=y, right=x+w, bottom=y+h)
        self.menu._children = []
        for i, label in enumerate(labels):
            top = y + h + 10 + i * 45
            # UIA exposes highlighted and unhighlighted fragments in nonvisual order.
            parts = [node(be.CT_TEXT, label[7:], (x+115, top+5, w-120, 20)),
                     node(be.CT_TEXT, label[:7], (x+10, top+5, 100, 20))]
            self.menu._children.append(node(be.CT_LIST_ITEM, box=(x, top, w, 40), children=parts))
        self.popup._children = [self.wrapper, self.menu] + ([] if filtered else [self.footer])
        _wire_tree(self.root)

    def write(self, value):
        self.pattern.CurrentValue = value
        self.display(self.results if value else [FIRST], filtered=bool(value))

    def search(self, target=TITLE, **kwargs):
        return search_job(self, target, guard=self.guard, **kwargs)

    @property
    def writes(self):
        return [c.args[0] for c in self.pattern.SetValue.call_args_list]


class RecommendationSearch(unittest.TestCase):
    def setUp(self):
        scope = patch("recommend_job_search.focus_guard.self_input_scope", nullcontext)
        scope.start()
        self.addCleanup(scope.stop)

    def test_offscreen_menu_is_read_only_until_search_and_can_use_shifted_edit(self):
        for scaled in (False, True):
            with self.subTest(scaled=scaled):
                a = Menu(scaled)
                hint = inspect_job_popup(a)
                self.assertTrue(hint["open"])
                self.assertEqual(hint["options"][0]["label"], FIRST)
                self.assertFalse(a.writes)
                result = a.search()
                self.assertEqual(result["status"], "matched", result)
                option = result["option"]
                self.assertEqual(option["title"], TITLE)
                self.assertEqual(option["label"], TARGET)
                self.assertIs(option["element"], a.menu._children[0])
                self.assertTrue(option["bounds"]["width"] > 300)
                self.assertEqual(a.writes, [TITLE[:7]])
                self.assertTrue(result["clear"]())
                self.assertFalse(result["clear"]())
                self.assertEqual(a.writes, [TITLE[:7], ""])

    def test_only_unique_full_title_and_matching_company_city(self):
        a = Menu()
        a.results = [TARGET.replace(TITLE, TITLE+"增补"), TARGET]
        self.assertEqual(a.search(TARGET)["status"], "matched")
        for options, evidence in (([TARGET, TARGET], {}), ([TARGET], dict(company="其他公司")),
                                  ([TARGET], dict(city="其他城")),
                                  ([TARGET.replace(TITLE, TITLE+"（已关闭）")], {}),
                                  ([TARGET.replace(TITLE, TITLE[:7]+"…")], {})):
            with self.subTest(options=options, evidence=evidence):
                a = Menu()
                a.results = options
                res = a.search(**evidence)
                self.assertEqual(res["status"], "blocked", res)
                self.assertEqual(a.writes, [TITLE[:7], ""])

    def test_stable_single_result_clipping_only_the_company(self):
        clipped = TARGET.replace("示例企业", "合成示例企业...")
        a = Menu()
        a.results = [clipped]
        self.assertEqual(a.search()["status"], "matched")
        self.assertEqual(a.writes, [TITLE[:7]])
        self.assertGreaterEqual(a._sleep.call_count, 2)
        for labels, kwargs in (([clipped], dict(company="合成示例企业")),
                               ([clipped], dict(city="其他市")), ([clipped, TARGET], {}),
                               ([clipped.replace("示例城", "示例城…")], {})):
            a = Menu()
            a.results = labels
            self.assertEqual(a.search(**kwargs)["status"], "blocked")

    def test_company_clipped_beside_distinct_longer_titles(self):
        title = "合成操作员"
        exact = TARGET.replace(TITLE, title).replace("示例企业", "合成示例企业...")
        longer = TARGET.replace(TITLE, title + "/正式岗")
        a = Menu()
        a.results = [longer, exact]
        result = a.search(title)
        self.assertEqual(result["status"], "matched", result)
        self.assertEqual(result["option"]["label"], exact)
        self.assertGreaterEqual(a._sleep.call_count, 2)
        for other in (exact, longer.replace("/正式岗", "…"), longer.replace("/正式岗", "（已关闭）"),
                      longer.replace("/正式岗", " 竞"), longer.replace("/正式岗", "")):
            with self.subTest(other=other):
                a = Menu()
                a.results = [exact, other]
                self.assertEqual(a.search(title)["status"], "blocked")

    def test_clipped_row_with_unstable_siblings_is_not_selected(self):
        a = Menu()
        exact = TARGET.replace("示例企业", "合成示例企业...")
        def change_results(_):
            if a.pattern.CurrentValue:
                sibling = TARGET.replace(TITLE, TITLE + str(a._sleep.call_count))
                a.display([sibling, exact])
        a._sleep.side_effect = change_results
        self.assertEqual(a.search()["status"], "blocked")
        self.assertEqual(a.writes, [TITLE[:7], ""])

    def test_transient_incomplete_result_does_not_clear_query(self):
        a = Menu()
        a.results = [TITLE]
        a._sleep.side_effect = lambda _: a.display([TARGET]) if a._sleep.call_count == 2 else None
        self.assertEqual(a.search()["status"], "matched")
        self.assertEqual(a.writes, [TITLE[:7]])

    def test_no_match_restores_only_owned_text_and_a_live_list(self):
        for results in ([], [TARGET.replace(TITLE, TITLE+"乙")]):
            a = Menu()
            a.results = results
            res = a.search()
            self.assertEqual(res["status"], "fallback", res)
            self.assertEqual(a.writes, [TITLE[:7], ""])
            self.assertIsNotNone(inspect_job_popup(a)["order"])

    def test_existing_or_late_user_text_is_never_changed(self):
        a = Menu()
        a.pattern.CurrentValue = "已有"
        self.assertEqual(a.search()["status"], "blocked")
        self.assertEqual(a.writes, [])
        a = Menu()
        a._sleep.side_effect = lambda _: setattr(a.pattern, "CurrentValue", "手动更改")
        self.assertEqual(a.search()["status"], "blocked")
        self.assertEqual(a.writes, [TITLE[:7]])
        a = Menu()
        res = a.search()
        a.pattern.CurrentValue = "外部"
        self.assertFalse(res["clear"]())
        self.assertEqual(a.writes, [TITLE[:7]])

    def test_conflicting_edit_structure_and_geometry_are_not_actionable(self):
        for reason in ("extra_edit", "extra_list", "footer", "selector", "out_of_bounds"):
            with self.subTest(reason=reason):
                a = Menu()
                if reason == "extra_edit":
                    a.popup._children.append(node(be.CT_EDIT, "无关控件"))
                elif reason == "extra_list":
                    a.popup._children.append(node(be.CT_LIST))
                elif reason == "footer":
                    a.popup._children.pop()
                elif reason == "selector":
                    a.selector.CurrentBoundingRectangle.left = 5
                else:
                    a.edit.CurrentBoundingRectangle.top = 1
                _wire_tree(a.root)
                self.assertIsNone(inspect_job_popup(a))
                expected = "blocked" if reason in ("extra_edit", "extra_list") else "fallback"
                self.assertEqual(a.search()["status"], expected)
                self.assertEqual(a.writes, [])

    def test_guard_or_edit_identity_change_does_not_clear_another_input(self):
        for reason in ("guard", "frame", "edit"):
            with self.subTest(reason=reason):
                a = Menu()
                def change(_):
                    if reason == "guard":
                        a.guard.return_value = False
                    elif reason == "frame":
                        a.bound_layers.recommend_frame = SimpleNamespace(element=a.root)
                    else:
                        replacement = node(be.CT_EDIT, "请输入职位名称", a.box)
                        replacement.GetCurrentPattern = a.edit.GetCurrentPattern
                        a.wrapper._children = [replacement]
                        _wire_tree(a.root)
                a._sleep.side_effect = change
                self.assertEqual(a.search()["status"], "blocked")
                self.assertEqual(a.writes, [TITLE[:7]])

    def test_restoration_failure_cannot_fall_back_to_scrolling(self):
        a = Menu()
        a.results = []
        def no_clear(value):
            if value:
                a.write(value)
        a.pattern.SetValue.side_effect = no_clear
        self.assertEqual(a.search()["status"], "blocked")
        self.assertEqual(a.writes, [TITLE[:7], ""])

    def test_no_coordinates_or_keyboard_fallback_for_readonly_control(self):
        a = Menu()
        a.pattern.CurrentIsReadOnly = True
        self.assertEqual(a.search()["status"], "fallback")
        self.assertEqual(a.writes, [])


    def test_legacy_edit_without_pattern_or_intermediate_parent_never_writes(self):
        for missing in ("pattern", "parent"):
            for existing in ("", "此前已输入"):
                with self.subTest(missing=missing, existing=existing):
                    a = Menu()
                    a.pattern.CurrentValue = existing
                    if missing == "pattern":
                        a.edit.GetCurrentPattern = Mock(side_effect=RuntimeError("unavailable"))
                        a.edit.GetCurrentPropertyValue = Mock(return_value=existing)
                    else:
                        a.popup._children[0] = a.edit
                        _wire_tree(a.root)
                    result = a.search()
                    if existing:
                        self.assertEqual(result["status"], "blocked")
                    else:
                        self.assertEqual(result, {"status": "fallback", "reason": "no_search"})
                    self.assertFalse(a.writes)

    def test_ambiguous_initial_rows_must_not_be_hidden_by_a_new_search(self):
        a = Menu()
        a.display([TARGET, TARGET.replace("示例企业", "另一企业")], filtered=False)
        self.assertEqual(a.search()["status"], "blocked")
        self.assertFalse(a.writes)
        a = Menu()
        a.results = [TARGET, TARGET.replace(TITLE, TITLE[:7]+"…")]
        self.assertEqual(a.search()["status"], "blocked")
        self.assertEqual(a.writes, [TITLE[:7], ""])

    def test_natural_underscore_and_foreign_company_never_match_on_a_prefix(self):
        a = Menu()
        title = "示例_甲班"
        a.results = [TARGET.replace(TITLE, title)]
        self.assertEqual(a.search(title)["status"], "matched")
        self.assertEqual(a.writes, [title])
        a = Menu()
        self.assertEqual(a.search(TARGET.replace("示例城", "其他城"))["status"], "blocked")

    def test_a_write_error_or_last_moment_edit_never_authorizes_deletion(self):
        a = Menu()
        a.pattern.SetValue.side_effect = RuntimeError("write_unconfirmed")
        self.assertEqual(a.search()["status"], "blocked")
        self.assertEqual(a.writes, [TITLE[:7]])
        a = Menu()
        def intervening_edit():
            a.pattern.CurrentValue = "用户编辑"
            return nullcontext()
        a._noactivate_scope = intervening_edit
        self.assertEqual(a.search()["status"], "blocked")
        self.assertEqual(a.writes, [])

    def test_stale_filtered_list_cannot_be_scrolled_after_clearing(self):
        a = Menu()
        a.results = [TARGET.replace(TITLE, TITLE+"其他")]
        def stale(value):
            a.write(value)
            if not value:
                a.display(a.results, filtered=False)
        a.pattern.SetValue.side_effect = stale
        self.assertEqual(a.search()["status"], "blocked")
        self.assertEqual(a.writes, [TITLE[:7], ""])
