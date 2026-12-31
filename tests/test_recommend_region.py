"""Synthetic UIA3 trees. No external connections or native windows."""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock
import threading

from adapters import boss_electron as be, recommend_region as rr
from electron_greeting_loop import ElectronGreetingLoop, _LoopHalt
from platform_client import PlatformClient
import hr_job


TARGET = "合成岗位"
TITLE = TARGET + " _ 示例 _ 宁波 6-8K"
CONFIG = dict(city="宁波", district="北仑区", area="小港", only_local=True)


class Demo:
    def __init__(self):
        self.title = TITLE
        self.bound_layers = NS(recommend_frame=NS(element=NS()))
        self._sleep = lambda t: None
        self._resolve_walker = lambda: None
        self.city = "宁波"
        self.selected = self.saved = "区域"
        self.local = self.open = self.drop = self.scrolled = False
        self.actions = []
        self.unknown = False
        self.count_header = False

    def _extract_live_recommend_header(self, frame, walker):
        rows = []
        def row(name, op="", kind=be.CT_TEXT):
            n = NS(CurrentName=name, CurrentControlType=kind, op=op, raw_children=[],
                   CurrentIsOffscreen=name == "小港" and op == "area" and not self.scrolled)
            rows.append(n)
            return n
        row(self.title)
        row("\ue103")
        if self.count_header and self.selected in ("小港", "大榭"):
            row("北仑区", "trigger")
            row("·")
            row("1")
        else:
            row(self.selected, "trigger")
        if self.open:
            row(self.city)
            row("不限", "all")
            row("北仑区", "district")
            row("海曙区", "district")
            if self.count_header or self.selected not in ("区域", "不限"):
                row("不限", "allareas", be.CT_CHECKBOX)
                row("不限", "allareas")
            if self.selected not in ("区域", "不限", "宁波"):
                row("大榭", "area")
                row("小港", "area")
            c = row(rr.LOCAL, "local", be.CT_CHECKBOX)
            c.GetCurrentPropertyValue = lambda k: None if self.unknown else int(self.local)
            row(rr.LOCAL)
            row("清除", "clear", be.CT_BUTTON)
            row("确认", "confirm", be.CT_BUTTON)
        row("筛选")
        row("无效商圈", "forbidden")
        frame.element.raw_children = [NS(raw_children=rows)]
        return {"current_job_title": self.title}

    def scroll_into_view(self, n):
        self.scrolled = True
        n.CurrentIsOffscreen = False
        return {"ok": True}

    def dispatch_action_once(self, n):
        op = n.op
        self.actions.append(op)
        if op == "trigger":
            self.open = not self.open
            self.selected = self.saved
        elif op == "confirm":
            self.open = False
            if not self.drop:
                self.saved = self.selected
        elif op == "local":
            self.local = not self.local
        elif op == "area" and self.count_header and self.selected == n.CurrentName:
            self.selected = "北仑区"
        elif op in ("area", "district", "all"):
            self.selected = n.CurrentName
        elif op == "allareas":
            self.selected = "北仑区"
        else:
            raise AssertionError(op)
        return {"ok": True}


class RegionTests(TestCase):
    def setUp(self):
        self.adapter = Demo()
        self.loop = loop = ElectronGreetingLoop.__new__(ElectronGreetingLoop)
        loop.boss = self.adapter
        loop.boss_job_title = TARGET
        loop.job_cfg = {"list_filters": {"region": CONFIG}}
        loop._config_lock = threading.RLock()
        loop._pre_action_gate = Mock()
        loop._freeze_run_with_reason = Mock()
        loop._emit_log = Mock()
        loop._platform_client = Mock()
        loop._platform_client.operation_person_stamp.return_value = ("test", 1)

    def test_load_compile_save(self):
        f = PlatformClient._compile_hr_compatible_markdown
        legacy = f("", config_json={"list_filters": {}}, title=TARGET)
        cfg = {"list_filters": {"region": CONFIG}}
        text = f(legacy, config_json=cfg)
        self.assertEqual(hr_job.parse(text)["list_filters"]["region"], CONFIG)
        self.assertNotIn("region", hr_job.parse(f(text, config_json={"list_filters": {}}))["list_filters"])

    def test_configure_scroll_reopen_and_sync(self):
        self.loop._guard_region(configure=True)
        self.assertTrue(self.adapter.scrolled)
        self.assertTrue(self.adapter.local)
        self.assertFalse(self.adapter.open)
        self.assertEqual(self.adapter.saved, "小港")
        self.loop._guard_region()
        self.loop._platform_client.sync_boss_region.assert_called_once_with(
            "宁波", "北仑区", ["大榭", "小港"], person=("test", 1))
        self.assertEqual(self.adapter.actions.count("confirm"), 1)

    def test_city_district_legacy(self):
        self.loop.job_cfg = {}
        self.loop._guard_region(configure=True)
        self.assertEqual(self.adapter.actions, [])
        for d in ("北仑区", ""):
            self.loop.job_cfg = {"list_filters":{"region":dict(CONFIG, district=d, area="", only_local=False)}}
            self.loop._guard_region(configure=True)
            self.assertEqual(self.adapter.saved, d or "不限")

    def test_mismatch_pauses(self):
        for attr, value in (("city","绍兴"), ("title","另一岗位"), ("drop",True), ("unknown",True)):
            with self.subTest(attr=attr):
                self.loop.boss = Demo()
                setattr(self.loop.boss, attr, value)
                with self.assertRaises(_LoopHalt):
                    self.loop._guard_region(configure=True)
                expected = "recommend_city_mismatch" if attr == "city" else "recommend_region_mismatch"
                self.loop._freeze_run_with_reason.assert_called_with(expected)
                if attr == "city":
                    self.assertEqual(self.loop.boss.actions, ["trigger"])
                self.loop._platform_client.sync_boss_region.assert_not_called()

    def test_district_list_mounts_after_city_and_unlimited(self):
        a = self.adapter
        self.loop.job_cfg = {"list_filters":{"region":dict(CONFIG, area="", only_local=False)}}
        extract = a._extract_live_recommend_header
        pending = [1, 2]
        def render(frame, walker):
            header = extract(frame, walker)
            if a.open and pending:
                pending.pop()
                rows = frame.element.raw_children[0].raw_children
                rows[:] = [row for row in rows if row.op != "district"]
            return header
        a._extract_live_recommend_header = render
        self.loop._guard_region(configure=True)
        self.assertEqual(a.saved, "北仑区")
        self.assertEqual(a.actions, ["trigger", "district", "confirm", "trigger", "trigger"])

    def test_district_after_delayed_remount_requires_live_node(self):
        a = self.adapter
        self.loop.job_cfg = {"list_filters":{"region":dict(CONFIG, area="", only_local=False)}}
        a.selected = a.saved = "宁波"
        extract = a._extract_live_recommend_header
        frames = []
        def render(frame, walker):
            header = extract(frame, walker)
            for row in frame.element.raw_children[0].raw_children:
                if row.CurrentName == "北仑区" and row.op == "district":
                    row.CurrentIsOffscreen = len(frames) < 2
                    frames.append(row)
            return header
        a._extract_live_recommend_header = render
        a.scroll_into_view = Mock(return_value={"ok":True})
        self.loop._guard_region(configure=True)
        self.assertEqual(a.saved, "北仑区")
        self.assertEqual(a.actions.count("district"), 1)
        a.scroll_into_view.assert_called_once_with(frames[0])

    def test_unresolved_scroll_does_not_dispatch_hidden_option(self):
        a = self.adapter
        a.scroll_into_view = Mock(return_value={"ok":True})
        with self.assertRaises(_LoopHalt):
            self.loop._guard_region(configure=True)
        self.assertEqual(a.scroll_into_view.call_count, 1)
        self.assertNotIn("area", a.actions)
        self.assertNotIn("confirm", a.actions)
        self.assertIsNone(self.loop._region_proof)

    def test_city_and_district_same_city_suffix_does_not_block(self):
        a = self.adapter
        a.city = "宁波市"
        a.selected = a.saved = "宁波"
        self.loop.job_cfg = {"list_filters":{"region":dict(CONFIG, area="", only_local=False)}}
        self.loop._guard_region(configure=True)
        self.assertEqual(a.saved, "北仑区")
        self.assertFalse(a.open)

    def test_scroll_does_not_click_after_job_change(self):
        a = self.adapter
        def changed(node):
            a.title = "另一个岗位"
            node.CurrentIsOffscreen = False
            return {"ok": True}
        a.scroll_into_view = changed
        with self.assertRaises(_LoopHalt):
            self.loop._guard_region(configure=True)
        self.assertNotIn("area", a.actions)
        self.assertNotIn("confirm", a.actions)

    def test_card_text_cannot_count_as_option(self):
        self.loop.job_cfg = {"list_filters":{"region":dict(CONFIG, area="无效商圈")}}
        with self.assertRaises(_LoopHalt):
            self.loop._guard_region(configure=True)
        self.assertNotIn("confirm", self.adapter.actions)

    def test_previous_area_is_reset_on_switch(self):
        self.adapter.selected = self.adapter.saved = "大榭"
        self.loop._guard_region(configure=True)
        self.assertIn("all", self.adapter.actions)
        self.assertEqual(self.adapter.saved, "小港")

    def test_city_placeholder_and_split_count(self):
        self.adapter.count_header = True
        self.adapter.selected = self.adapter.saved = "宁波"
        self.loop._guard_region(configure=True)
        self.loop._guard_region()
        self.assertEqual(self.adapter.saved, "小港")
        self.assertEqual(self.adapter.selected, "小港")
        self.assertEqual(self.adapter.actions.count("confirm"), 1)
        self.assertFalse(self.adapter.open)

    def test_clear_count_to_district(self):
        self.adapter.count_header = True
        self.adapter.selected = self.adapter.saved = "大榭"
        self.loop.job_cfg = {"list_filters":{"region":dict(CONFIG, area="")}}
        self.loop._guard_region(configure=True)
        self.assertEqual(self.adapter.saved, "北仑区")

    def test_wrong_area_same_count_pauses(self):
        self.adapter.count_header = True
        self.adapter.selected = self.adapter.saved = "大榭"
        self.adapter.drop = True
        with self.assertRaises(_LoopHalt):
            self.loop._guard_region(configure=True)
        self.loop._platform_client.sync_boss_region.assert_not_called()

    def test_return_from_chat_checks_header_without_reopening_region(self):
        loop = self.loop
        loop._guard_region(configure=True)
        actions = list(self.adapter.actions)
        loop._ui_lock = threading.RLock()
        loop.config = Mock(recommend_ready_timeout_s=5, poll_interval_s=.1)
        self.adapter.ensure_recommend_page = Mock(return_value={"ok": True, "navigated": True})
        self.adapter.select_recommend_job = Mock(return_value={"ok": True, "switched": False})
        loop._ensure_recommend_ready({"active_module": "chat"}, force_job_sync=True)
        loop._guard_region(configure=True)
        self.assertEqual(self.adapter.actions, actions)
        self.adapter.selected = "别的商圈"
        with self.assertRaises(_LoopHalt):
            loop._guard_region(configure=True)
        self.assertEqual(self.adapter.actions, actions)

    def test_header_change_blocks_dispatch(self):
        self.loop._guard_region(configure=True)
        self.adapter.selected = "别的商圈"
        with self.assertRaises(_LoopHalt):
            self.loop._guard_region()

    def test_no_region_downgrade_on_invalid_config(self):
        with self.assertRaises(hr_job.ConfigError):
            hr_job.normalize_list_filters({"region":dict(CONFIG, district="")})
        with self.assertRaises(_LoopHalt):
            self.loop._guard_region()

    def test_sync_failure_does_not_change_verified_selection(self):
        self.loop._platform_client.sync_boss_region.side_effect = TimeoutError()
        self.loop._guard_region(configure=True)
        self.loop._guard_region()
        self.assertEqual(self.adapter.saved, "小港")
