"""Synthetic BOSS documents. No account access, input, screenshot or live window calls."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from test_boss_electron_adapter import _FakeBackend
from test_v16113_dpi_documents import node


class MixedDpiWorkbenchTests(TestCase):
    def setUp(self):
        self.backend = _FakeBackend()
        self.backend.processes = [be.ProcessInfo(pid=777, exe=be.BOSS_MAIN_EXE)]
        self.backend.list_display_monitors = lambda: []
        self.adapter = be.BossElectronAdapter(backend=self.backend)
        self.adapter._system_dpi = lambda: 168
        self.adapter.detect_boss_app_error_window = lambda: None
        self.adapter.dispatch_action = Mock(side_effect=AssertionError("read-only"))
        self.screen()

    def screen(self, *, width=1280, height=672, dpi=96, left=2560, top=0):
        self.content_width = width - round(380 * dpi / 96)
        self.window = be.WindowInfo(
            hwnd=42, pid=777, width=self.content_width + 24, height=height + 24, dpi=dpi,
            class_name="Chrome_WidgetWin_0", title="BOSS直聘", is_visible=True, is_zoomed=True,
            is_on_primary_monitor=False, monitor_work=(left, top, left + width, top + height),
            rect=(left - 12, top - 12, left + self.content_width + 12, top + height + 12),
        )
        self.backend.windows = [self.window]

    def page(self, route="client/job/list", frame="frame/job_v2/list", labels=("开放中", "待开放")):
        win = self.window
        left, top, _, bottom = win.monitor_work
        w, h = self.content_width, bottom - top
        x, y = round(left * win.dpi / 168), round(top * win.dpi / 168)
        title_h = round(32 * win.dpi / 96)
        host = node(x, y + title_h, w, h - title_h)
        docs = [
            be.DocumentInfo((1,), "file:///fixture/index.html#/main/webview", 42,
                            is_offscreen=True, element=node(left, top, w, h + 2)),
            be.DocumentInfo((2,), "https://www.zhipin.com/web/" + route, 42, is_offscreen=True, element=host),
        ]
        if frame:
            inset = round(69 * win.dpi / 96)
            root = node(x + inset, y + title_h, w - inset, h - title_h)
            docs.append(be.DocumentInfo((3,), "https://www.zhipin.com/web/" + frame,
                                        42, is_offscreen=True, element=root))
        root = docs[-1].element
        root.raw_children = []
        for i, label in enumerate(labels):
            el = node(x + 220 + 130 * i, y + title_h + 45, 100, 35, kind=be.CT_TEXT)
            el.CurrentName = label
            root.raw_children.append(el)
        self.backend.docs_by_hwnd[42] = docs
        return docs

    def detect(self):
        return self.adapter.detect_state(ax_timeout_s=0)

    def test_document_rebinding_no_stale_layers_in_job_chat_and_data(self):
        for size in ({}, dict(width=4096, height=2040, dpi=240), dict(left=-1280, top=-360)):
            self.screen(**size)
            for module, route, frame, labels in [
                ("jobs", "client/job/list", "frame/job_v2/list?type=5", ["开放中（11）", "待开放"]),
                ("jobs", "client/job/list", None, ["开放中", "已关闭"]),
                ("chat", "client/index", None, ["新招呼(3)", "沟通中"]),
                ("chat", "chat/index", None, ["新招呼", "未读"]),
                ("data", "client/data-recruit", None, ["月报", "明细数据"]),
                ("data", "chat/data-recruit", None, ["日报", "月报"]),
                ("data", "client/data-recruit", "frame/data-recruit", ["月报", "全部职位"]),
            ]:
                with self.subTest(size=size, module=module, route=route, frame=frame):
                    docs = self.page(route, frame, labels)
                    self.assertEqual(self.adapter.discover_documents(42, timeout_s=0),
                                     [replace(d, is_offscreen=False) for d in docs])
                    current = self.detect()
                    self.assertEqual(current["state"], "workbench_ready")
                    self.assertEqual(current["active_module"], module)
                    self.assertTrue(all(d.is_offscreen and d.element.CurrentIsOffscreen for d in docs))
                    self.adapter.dispatch_action.assert_not_called()

    def test_unconfirmed_never_authorizes_reads_or_turns_into_a_login_prompt(self):
        for labels in (["开放中"], ["昨日数据", "今日数据"], ["月报", "明细数据"]):
            self.page(labels=labels)
            self.assertEqual(self.detect()["visible_document_state"], "unknown")
            r = self.adapter.fetch_published_jobs()
            self.assertFalse(r["ok"])
            self.assertEqual(r["code"], "workbench_unconfirmed")
            self.assertFalse(r["jobs"])
            self.assertEqual(self.adapter.read_current_native_account_id(daily_check=True), "")
            self.adapter.dispatch_action.assert_not_called()

    def test_login_challenge_and_cross_process_cannot_be_repaired(self):
        docs = self.page()
        for url in ("https://www.zhipin.com/web/user/safe/verify", "file:///fixture#/login",
                    "https://www.zhipin.com/web/frame/data-recruit",
                    "https://www.zhipin.com/web/frame/job/list?captcha=1"):
            docs[-1] = replace(docs[-1], url=url)
            self.assertNotEqual(self.detect()["state"], "workbench_ready")
        docs[:] = [replace(docs[0], url="file:///fixture#/login", is_offscreen=False)]
        self.assertEqual(self.adapter.fetch_published_jobs()["code"], "boss_login_required")
        docs = self.page()
        docs[-1].element.raw_children[1].CurrentProcessId += 1
        self.assertNotEqual(self.detect()["state"], "workbench_ready")
        docs = self.page()
        docs[-1] = replace(docs[-1], source_hwnd=43)
        self.assertNotEqual(self.detect()["state"], "workbench_ready")
        self.page()
        self.backend.windows.append(replace(self.window, hwnd=43))
        self.assertTrue(all(d.is_offscreen for d in self.adapter.discover_documents(42, timeout_s=0)))

    def test_account_recheck_observes_new_page_and_never_synthesizes_business_identity(self):
        docs = self.page()
        with patch.object(be, "_process_birth", return_value=10):
            self.assertTrue(self.adapter.read_current_native_account_id(daily_check=True).startswith("workbench:"))
            self.assertFalse(self.adapter.read_current_native_account_id())
            docs[-1].element.raw_children.clear()
            self.assertFalse(self.adapter.read_current_native_account_id(daily_check=True))

    def test_monthly_report_selects_only_a_unique_verified_inner_frame(self):
        self.page("client/data-recruit", "frame/data-recruit", ["月报", "明细数据"])
        docs = self.adapter.discover_documents(42, timeout_s=0)
        read = self.adapter._monthly_data_element
        shell, host, frame = docs
        self.assertIs(read(self.window, docs), frame.element)
        self.assertIs(read(self.window, [shell, host]), host.element)
        self.assertIs(read(self.window, [shell, frame, host]), frame.element)
        for invalid in (replace(frame, source_hwnd=43), replace(frame, runtime_id=host.runtime_id),
                        replace(frame, url=host.url)):
            self.assertIsNone(read(self.window, [shell, host, invalid]))
        frame.element.CurrentProcessId += 1
        self.assertIsNone(read(self.window, docs))
        frame.element.CurrentProcessId -= 1
        frame.element.raw_children.clear()
        self.assertIsNone(read(self.window, docs))

    def test_visible_documents_no_extra_window_lookup(self):
        docs = self.page()
        docs[1].is_offscreen = False
        self.adapter.find_main_windows = Mock(side_effect=AssertionError)
        self.assertEqual(self.adapter.discover_documents(42, timeout_s=0), docs)
        self.adapter.find_main_windows.assert_not_called()
