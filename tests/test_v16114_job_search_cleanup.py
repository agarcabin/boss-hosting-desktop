"""Local value-pattern and renderer timing cases. No real window or user input."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from recommend_job_search import cleanup_search
from test_v16113_recommend_job_search import Menu, TARGET, TITLE


class JobSearchCleanup(TestCase):
    def setUp(self):
        mock_input = patch("recommend_job_search.focus_guard.self_input_scope", nullcontext)
        mock_input.start()
        self.addCleanup(mock_input.stop)
        self.a = Menu(scaled=True)
        self.a.bound_window = SimpleNamespace(hwnd=70, pid=7)
        self.a.bound_layers.recommend_frame.runtime_id = (1, 2, 3)
        self.a.popup.GetRuntimeId = lambda: (1, 2, 4)
        self.a.edit.GetRuntimeId = lambda: (1, 2, 5)
        self.term = TITLE[:7]

    def test_search_catches_a_delayed_value_without_falling_through_to_wheel(self):
        a = self.a
        def late(_):
            if a._sleep.call_count == 4:
                a.write(self.term)
        a._sleep.side_effect = late
        a.pattern.SetValue.side_effect = lambda term: None
        self.assertEqual(a.search()["status"], "matched")
        self.assertEqual(a.writes, [self.term])

    def test_old_unfiltered_tree_is_not_proof_of_cleanup(self):
        a = self.a
        a.pattern.SetValue.side_effect = lambda _: None
        result = a.search()
        self.assertEqual(result, {"status": "blocked", "reason": "restore_unverified"})
        self.assertEqual(a.writes, [self.term])

    def test_delayed_filter_after_clear_requires_another_confirmed_clear(self):
        a = self.a
        a.results = []
        events = []
        def late(_):
            if len(a.writes) == 2:
                events.append(a.pattern.CurrentValue)
                if len(events) == 2:
                    a.write(self.term)
        a._sleep.side_effect = late
        self.assertEqual(a.search(), {"status": "fallback", "reason": "no_result"})
        self.assertEqual(a.writes, [self.term, "", ""])
        self.assertEqual(a.pattern.CurrentValue, "")

    def test_rebound_document_timeout_success_and_exception_cleanup_before_scope_exit(self):
        for outcome in ("timeout", "success", "exception", "late_replay"):
            with self.subTest(outcome=outcome):
                a = Menu(scaled=True)
                a.bound_layers.recommend_frame.runtime_id = (10, 20)
                def switch(*args, **kwargs):
                    if outcome == "late_replay":
                        a.results = []
                        self.assertEqual(a.search()["status"], "fallback")
                        a.write(self.term)
                    else:
                        self.assertEqual(a.search()["status"], "matched")
                    # detect_state replaces the Python wrapper on every poll.
                    a.bound_layers.recommend_frame = SimpleNamespace(runtime_id=(10, 20), element=a.root)
                    if outcome == "success":
                        a._extract_live_recommend_header.return_value["current_job_title"] = TARGET
                    if outcome == "exception":
                        raise RuntimeError("scan stopped")
                    return {"ok": outcome == "success"}
                a._select_recommend_job_guarded = switch
                if outcome == "exception":
                    with self.assertRaisesRegex(RuntimeError, "scan stopped"):
                        be.BossElectronAdapter.select_recommend_job(a, TITLE)
                else:
                    result = be.BossElectronAdapter.select_recommend_job(a, TITLE)
                    self.assertEqual(result["popup_cleanup"], "cleared")
                self.assertEqual(a.pattern.CurrentValue, "")
                self.assertEqual(a.writes, [self.term, ""] + ([""] if outcome == "late_replay" else []))

    def test_hidden_popup_may_reuse_same_live_edit_without_reopening_it(self):
        a = self.a
        self.assertEqual(a.search()["status"], "matched")
        a.root._children.remove(a.popup)
        a.root._children[0]._next_sibling = None
        self.assertEqual(cleanup_search(a, a.guard, final=True), "closed")
        self.assertEqual(a.writes, [self.term])
        a.root._children.append(a.popup)
        a.write(self.term)
        self.assertEqual(cleanup_search(a, a.guard, final=True), "cleared")
        self.assertEqual(a.writes, [self.term, ""])
        a.write(self.term)
        self.assertEqual(cleanup_search(a, a.guard, final=True), "none")
        self.assertEqual(a.writes, [self.term, ""])

    def test_expired_hidden_menu_does_not_block_a_later_switch(self):
        a = self.a
        self.assertEqual(a.search()["status"], "matched")
        a._owned_job_query.expires = 0
        self.assertEqual(cleanup_search(a, a.guard, final=True), "none")
        self.assertEqual(a.writes, [self.term])
        self.assertEqual(a.search()["reason"], "existing_input")

    def test_never_clear_other_inputs_even_when_the_term_is_identical(self):
        for reason in ("window", "document", "edit", "popup", "job", "resume", "guard",
                       "input", "expired", "manual_focus"):
            with self.subTest(reason=reason):
                a = self.a
                self.assertEqual(a.search()["status"], "matched")
                if reason == "window":
                    a.bound_window.pid = 8
                elif reason == "document":
                    a.bound_layers.recommend_frame.runtime_id = (2, 4, 6)
                elif reason == "edit":
                    a.edit.GetRuntimeId = lambda: (4, 7, 9)
                elif reason == "popup":
                    a.popup.GetRuntimeId = lambda: (5, 8, 10)
                elif reason == "job":
                    a._extract_live_recommend_header.return_value["current_job_title"] = "其他工种"
                elif reason == "resume":
                    a.bound_layers.resume_frame = Mock()
                elif reason == "guard":
                    a.guard.return_value = False
                elif reason == "input":
                    a.write("手动输入")
                elif reason == "expired":
                    a._owned_job_query.expires = 0
                else:
                    a.edit.CurrentHasKeyboardFocus = True
                self.assertNotEqual(cleanup_search(a, a.guard, final=True), "cleared")
                self.assertEqual(a.writes, [self.term])
                self.assertIsNone(a._owned_job_query)
                self.a = Menu()
                self.a.bound_window = SimpleNamespace(hwnd=70, pid=7)
