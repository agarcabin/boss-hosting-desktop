"""Login transition and platform-owned job and monthly self-checks."""
from unittest import TestCase
from unittest.mock import Mock, patch

import test_startup_login_handoff as login
import test_v16110_monthly as monthly
import test_v16111_delta_flow as flow


class PlatformStartupTests(TestCase):
    def fixture(self, cls):
        f = cls()
        self.addCleanup(f.doCleanups)
        f.setUp()
        return f

    def test_stale_login_process_reopens_without_restarting_boss(self):
        f = self.fixture(login.LoginHandoffTests)
        s = f.s
        s._update_self_check_step = Mock()
        reader = f.reader()
        reader._stop = Mock()

        def exchange(request, budget):
            page = f.business if reader._stop.called else f.qr
            return dict(result="ready" if request["stage"] == "surface" else page, ms=1)

        reader._exchange.side_effect = exchange
        with patch("adapters.boss_electron._process_birth", return_value=42):
            self.assertTrue(s._wait_startup_workbench())
        self.assertLess(f.f.elapsed, 6)
        self.assertEqual(reader.metrics["login_refreshes"], 1)
        f.launch.assert_not_called()

    def test_real_login_still_waits_and_expires(self):
        f = self.fixture(login.LoginHandoffTests)
        f.s._update_self_check_step = Mock()
        reader = f.reader()
        reader._exchange.return_value = dict(result=f.qr, ms=1)
        self.assertFalse(f.s._wait_startup_workbench())
        self.assertEqual(f.s._render_startup_status, "login_timeout")
        self.assertLessEqual(f.f.elapsed, 65)
        f.launch.assert_not_called()

    def jobs(self, expected):
        f = self.fixture(monthly.MonthlyCheckTests)
        s = f.s
        del s._daily_check_key, s._sync_self_check_history
        s._read_record_identity = Mock(side_effect=AssertionError)
        s.boss.collect_daily_performance = Mock(side_effect=AssertionError)
        s.operation_counts.observe = Mock(return_value=None)
        s.platform_client.boss_monthly_missing = Mock(return_value=[[] for i in range(13)])
        s._monthly_outbox = Mock()
        jobs = [dict(key=str(i), title=f"岗位{i}", status="active") for i in range(12)]
        result = dict(ok=True, code="partial", jobs=jobs, total_count=12, source="job_management",
                      partial=True, scope_unverified=True, boss_account_id="ignored",
                      observed_account_label="ignored", paging=dict(complete=False, expected_rows=expected))
        with patch("job_paging.fetch_with_retries", return_value=result):
            report = f.check()
        s._read_record_identity.assert_not_called()
        q = s.platform_client.boss_monthly_missing
        q.assert_called_once()
        self.assertEqual(len(q.call_args.kwargs["scopes"]), 13)
        self.assertEqual(q.call_args.kwargs["account_id"], "")
        self.assertEqual(q.call_args.kwargs["account_label"], s.platform_client.user["username"])
        self.assertEqual(report["monthly_outcome"], "cached")
        item = next(i for i in report["check_items"] if i["id"] == "boss_published_jobs")
        self.assertFalse(item.get("scope_unverified"))
        self.assertEqual(f.metrics()["account_reason"], "platform")
        return item

    def test_twelve_jobs_without_footer_or_native_identity(self):
        item = self.jobs(0)
        self.assertFalse(item.get("jobs_partial"))
        self.assertEqual(item["detail"], "已读取 12 个本机岗位")

    def test_known_count_shows_actual_progress_and_queries_read_jobs(self):
        item = self.jobs(15)
        self.assertTrue(item["jobs_partial"])
        self.assertIn("12/15", item["detail"])

    def test_queue_only_uses_platform_label(self):
        f = self.fixture(flow.DeltaFlowTests)
        key = (*flow.KEY[:2], "platform-session:1")
        f.server._daily_check_key.return_value = key
        f.server._effective_boss_account_label = lambda label: label or "platform user"
        f.client.boss_monthly_missing.return_value = [[flow.YESTERDAY], [flow.D1], [flow.D2]]
        sink = Mock(return_value=True)
        report = f.run_delta(key=key, enqueue=sink)
        self.assertEqual(report["queued"], 3)
        self.assertIsNone(f.collect.call_args.kwargs["job_account"])
        for body in sink.call_args.args[1]:
            self.assertNotIn("boss_account_id", body)
            self.assertEqual(body["boss_account_label"], "platform user")

    def test_occluded_popup_reveals_job_without_a_screen_wheel(self):
        from adapters import boss_electron as be
        import test_v16114_dpi_monthly_popup as menu
        f = self.fixture(menu.ClasslessMonthlyMenuTests)
        def reveal(row):
            if row is f.rows[-1]:
                f.move(184)
            elif row is f.ui.aggregate:
                f.move(0)
            else:
                self.fail("wrong target")
            return {"ok": True}
        with patch.object(be, "scroll_element_into_view", side_effect=reveal):
            result = f.collect()
        self.assertEqual(result["skipped_count"], 0)
        self.assertEqual(f.ui.chosen, [f.rows[-1], f.ui.aggregate])
        f.wheel.assert_not_called()

    def test_final_fresh_probe_catches_handoff_at_timeout(self):
        f = self.fixture(login.LoginHandoffTests)
        f.s._update_self_check_step = Mock()
        reader = f.reader()
        def exchange(request, budget):
            page = f.business if reader.metrics.get("login_refreshes") == 4 else f.qr
            return dict(result="ready" if request["stage"] == "surface" else page, ms=1)
        reader._exchange.side_effect = exchange
        with patch("adapters.boss_electron._process_birth", return_value=42):
            self.assertTrue(f.s._wait_startup_workbench())
        self.assertGreaterEqual(f.f.elapsed, 60)
        f.launch.assert_not_called()

    def test_no_footer_does_not_start_more_readers(self):
        import job_paging
        reader = Mock(return_value=dict(
            ok=True, source="job_management", rows_verified=True,
            jobs=[dict(status="active", title=f"岗位{i}") for i in range(12)],
            paging=dict(reason="no_footer", complete=False)))
        result = job_paging.fetch_with_retries(reader, fast=True, confirm=True, platform_scoped=True)
        reader.assert_called_once()
        self.assertEqual(result["total_count"], 12)
        self.assertTrue(result["partial"])  # Do not delete older cards based on this observation.

    def test_monthly_menu_read_is_limited_to_open_selector(self):
        from adapters import boss_electron as be
        import test_v16125_monthly_upload as popup
        case = self.fixture(popup.Frame)
        ui = case.fixture.ui
        ui.trigger.BuildUpdatedCache = Mock()
        ui.opened = 0
        ui.discover()
        tree = Mock()
        tree.bind.side_effect = lambda n: n
        args = (tree, ui.trigger, ui.adapter.backend.walker, ui.trigger.CurrentBoundingRectangle)
        self.assertIs(be._monthly_anchored_popup(*args), ui.menu)
        self.assertIsNot(tree.bind.call_args.args[0], ui.root)
        case.frame.CurrentBoundingRectangle["x"] -= 12
        self.assertIsNone(be._monthly_anchored_popup(*args))
