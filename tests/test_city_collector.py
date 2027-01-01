from types import SimpleNamespace as NS
from unittest import TestCase, mock
import threading
from hosting_sidecar import region_collector as rc


class MockMenu:
    def __init__(self, label="示例城", opened=False):
        self.rows = {"南区": ["中心", "商场"], "北区": ["老街"], "东区": ["中心", "商场"]}
        self.label = label
        self.opened = opened
        self.clicks = []
        self.checked = True

    def read(self, _):
        menu = rc.rr.Panel("入口", self.label)
        if self.opened:
            menu.city = "示例城"
            menu.checked = lambda: self.checked
            menu.districts = tuple((s,s) for s in ["不限", *self.rows])
            menu.areas = tuple((s,s) for s in ["不限", *self.rows.get(self.label,[])])
        return menu

    def dispatch_action_once(self,node):
        self.clicks.append(node)
        if node == "入口":
            self.opened = not self.opened
        elif node in self.rows or node == "不限":
            self.label = node if node != "不限" else "示例城"
        else:
            raise AssertionError("Only district controls allowed")
        return {"ok":True}


@mock.patch.object(rc.rr, "read", MockMenu.read)
class CollectorTests(TestCase):
    def collect(self, menu, guard=lambda cleanup:None, due=lambda city:True):
        return rc.preview(menu, "岗位", guard, due, sleep=lambda delay:None)

    def test_original_and_duplicate_names(self):
        for start in ("示例城", "北区", "东区"):
            menu = MockMenu(start)
            result = self.collect(menu)
            self.assertEqual(result, ("示例城", menu.rows))
            self.assertEqual(list(result[1]), list(menu.rows))
            self.assertEqual(menu.label, start)
            self.assertTrue(menu.checked)
            self.assertFalse(menu.opened)
            self.assertNotIn("确认", menu.clicks)

    def test_skip_manual_panel_and_count(self):
        for menu in (MockMenu(opened=True), MockMenu("南区·1")):
            with self.assertRaises(rc.Deferred):
                self.collect(menu)
            self.assertEqual(menu.clicks, [])
        menu = MockMenu("商场")
        with self.assertRaises(rc.Deferred):
            self.collect(menu)
        self.assertEqual(menu.clicks, ["入口","入口"])

    def test_cancel_during_preview(self):
        menu = MockMenu("北区")
        def guard(cleanup):
            if not cleanup and menu.label == "南区":
                raise rc.Deferred()
        with self.assertRaises(rc.Deferred):
            self.collect(menu, guard)
        self.assertEqual(menu.label, "北区")
        self.assertFalse(menu.opened)

    def test_fresh_city_returns_without_district_clicks(self):
        menu = MockMenu()
        self.assertIsNone(self.collect(menu, due=lambda c:False))
        self.assertEqual(menu.clicks, ["入口","入口"])

    def test_uncertain_results_not_uploaded(self):
        menu = MockMenu()
        menu.rows["北区"] = ["重复", "重复"]
        with self.assertRaises(rc.Deferred):
            self.collect(menu)
        self.assertFalse(menu.opened)
        self.assertEqual(menu.label, "示例城")

    def test_automation_yields_before_ui_or_cloud(self):
        server = mock.Mock()
        server.is_idle_for_background_boss_ui.return_value = False
        server._terminating.is_set.return_value = False
        server._retry_flush_stop.is_set.return_value = False
        server._monthly_reading.is_set.return_value = False
        server._render_restarting.is_set.return_value = False
        server.anomaly_monitor.active_alert = None
        with mock.patch.object(rc, "attach") as attach:
            rc.CityCollector(server).tick()
            attach.assert_not_called()
            server.platform_client._request_json.assert_not_called()

    def test_owner_and_no_network_inside_lock(self):
        event = threading.Event()
        lock = threading.Lock()
        client = mock.Mock()
        client.operation_person_stamp.return_value = ("sample",1)
        def request(method, path, **kw):
            self.assertFalse(lock.locked())
            self.assertEqual(kw["operation_person"],("sample",1))
            if method == "GET":
                return {"can_collect":True,"cities":[]}
            self.assertEqual(path,"/boss-regions/city")
            self.assertEqual(kw["body"]["order"],["南区","北区","东区"])
            return {"count":5,"district_count":3}
        client._request_json.side_effect = request
        fake = MockMenu()
        fake.bound_window=NS(hwnd=123)
        fake.bound_layers=NS(recommend_frame=NS(element=NS(CurrentIsOffscreen=False)))
        fake.detect_boss_app_error_window=lambda:None
        fake._resolve_walker=lambda:None
        s = NS(platform_client=client,_retry_flush_stop=event,_terminating=event,
            _monthly_reading=event,_render_restarting=event,anomaly_monitor=NS(active_alert=None,
            collector=NS(_sample_element_texts=lambda *a,**k:[])),_cloud_blocked=None,
            _boss_ui_lock=lock,is_idle_for_background_boss_ui=lambda:True,
            _has_blocking_anomaly_for_schedule=lambda:False,log=lambda *args:None)
        user=NS(IsWindow=lambda n:True,IsIconic=lambda n:False,GetForegroundWindow=lambda:222)
        collector = rc.CityCollector(s)
        with mock.patch.object(rc,"attach",return_value=(fake,"岗位")), \
             mock.patch.object(rc,"idle_seconds",return_value=90), \
             mock.patch.object(rc.ctypes,"windll",NS(user32=user),create=True):
            collector.tick()
            collector.tick()
            self.assertEqual(client._request_json.call_count,2)
            collector.yield_now()
            self.assertFalse(collector.available())
