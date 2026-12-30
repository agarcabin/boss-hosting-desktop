"""Offline team region contract tests, without credentials or network."""
import threading
from unittest import TestCase
from unittest.mock import Mock, patch

from platform_client import PlatformClient, PlatformClientError


class RegionSync98(TestCase):
    def setUp(self):
        c = self.client = PlatformClient.__new__(PlatformClient)
        c._region_lock = threading.Lock()
        c._region_pending = {}
        c._region_worker_active = False
        self.person = ("test-person", 1)
        c.operation_person_stamp = Mock(return_value=self.person)
        self.request = c._request_json = Mock(return_value={"count": 2})
        self.log = Mock()
        self.enterContext(patch("platform_client.time.sleep"))

    def sync(self, areas=("小港", "大榭")):
        with patch("platform_client.threading.Thread") as thread:
            self.client.schedule_boss_region_sync("宁波", "北仑区", areas, person=self.person, log=self.log)
            thread.return_value.start.assert_called_once()
        thread.call_args.kwargs["target"]()
        self.assertFalse(self.client._region_worker_active)
        return self.log.call_args.args[1]

    def test_payload_and_confirmation(self):
        self.assertIn("成功 count=2", self.sync([" 小港 ", "大榭", "小港"]))
        self.request.assert_called_once_with("PUT", "/boss-regions",
            body={"city":"宁波","district":"北仑区","areas":["小港", "大榭"]},
            operation_person=self.person, timeout_seconds=5)

    def test_transient_only_one_retry(self):
        self.request.side_effect = [TimeoutError(), {"count": 2}]
        self.assertIn("attempts=2", self.sync())
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(self.log.call_args.args[0], "info")

    def test_owner_changed_during_backoff_never_replays(self):
        self.request.side_effect = TimeoutError()
        self.client.operation_person_stamp.side_effect = [self.person, ("other", 2)]
        self.assertIn("登录状态已变化", self.sync())
        self.assertEqual(self.request.call_count, 1)

    def test_http_rejections_not_retried_or_leaked(self):
        for status in (401, 403, 404, 405, 422, 429):
            self.request.reset_mock()
            self.request.side_effect = PlatformClientError("private", code="private", status_code=status)
            msg = self.sync()
            self.assertIn(f"http={status}", msg)
            self.assertNotIn("private", msg)
            self.request.assert_called_once()

    def test_incomplete_write_is_not_success(self):
        self.request.return_value = {"count": 1}
        self.assertIn("数量不一致", self.sync())
        self.request.assert_called_once()

    def test_invalid_snapshot_is_never_truncated_or_written(self):
        for names in ([], ["不限"], ["合法", "另一个\n商圈"], ["a12345678"], ["x"*81]):
            self.assertIn("未通过校验", self.sync(names))
        self.request.assert_not_called()

    def test_serialized_coalescing_keeps_latest_snapshot_and_other_district(self):
        c = self.client
        with patch("platform_client.threading.Thread") as thread:
            for district, name in [("北仑区","旧"), ("江北区","保留"), ("北仑区","最新")]:
                c.schedule_boss_region_sync("宁波", district, [name], person=self.person, log=self.log)
            thread.assert_called_once()
        self.request.return_value = {"count": 1}
        c._drain_boss_regions()
        self.assertEqual([r.kwargs["body"]["areas"] for r in self.request.call_args_list], [["最新"],["保留"]])
        self.assertFalse(c._region_worker_active)
