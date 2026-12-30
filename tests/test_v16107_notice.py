import unittest
from test_hosting_notices import NoticeTests as _Notices


class SwitchTests(unittest.TestCase):
    setUp = _Notices.setUp
    events = _Notices.events
    begin = _Notices.begin

    def test_disabled_by_default_and_isolated(self):
        self.assertFalse(self.n.preferences("a")["job_switch_enabled"])
        self.begin()
        self.n.job_selected("1", "A", True)
        self.assertEqual(self.events(), [])
        self.n.preferences("a", "job_switch", True)
        self.assertFalse(self.n.preferences("b")["job_switch_enabled"])
        self.client.candidate_name_scope.return_value = "b"
        self.n.job_selected("1", "B", True)
        self.assertEqual(self.events(), [])

    def test_only_verified_change(self):
        self.n.preferences("a", "job_switch", True)
        self.begin()
        for name, switched in [("A", False), ("A", True), ("B", True), ("B", False), ("A", True)]:
            self.n.job_selected("1", name, switched)
        self.n.stopping("1", "manual_stop")
        self.n.job_selected("1", "C", True)
        self.assertEqual(self.events(), ["job_switch", "job_switch"])
        bodies = [c.kwargs["body"] for c in self.client.hosting_request.call_args_list]
        self.assertNotEqual(bodies[0]["event_id"], bodies[1]["event_id"])
        self.assertEqual([(b["details"]["previous_job"], b["details"]["current_job"]) for b in bodies],
                         [("A", "B"), ("B", "A")])

    def test_dry_run_is_silent(self):
        self.n.preferences("a", "job_switch", True)
        self.n.track("2", False, True)
        self.n.job_selected("2", "A", True)
        self.assertEqual(self.events(), [])


del _Notices
