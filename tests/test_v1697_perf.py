"""Offline 1.6.97 telemetry and narrow unread reads, no real desktop or accounts."""
from concurrent.futures import ThreadPoolExecutor
import os
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import uia_metrics as metrics


class MetricsTests(TestCase):
    def setUp(self):
        metrics._take()
        self.addCleanup(metrics._take)

    def test_no_text_or_identity_and_limited_samples(self):
        metrics.record("not_a_metric", elapsed_ms=1)
        for i in range(350):
            metrics.record("badge", elapsed_ms=i, fallback=int(i == 0), private_identifier=876543,
                           username="private_label", failed=float("nan"))
        data = metrics._take()
        self.assertEqual(set(data), {"badge"})
        row = data["badge"]
        self.assertEqual(len(row.times), 256)
        self.assertEqual(row.count, 350)
        msg = row.summary("badge")
        self.assertIn("fallback=1", msg)
        self.assertIn("max_ms=349", msg)
        self.assertNotIn("private", msg)
        self.assertNotIn("876543", msg)
        self.assertFalse(metrics._take())

    def test_multiple_readers_do_not_lose_samples(self):
        def sample(_):
            for i in range(300):
                metrics.record("snapshot", elapsed_ms=i, fallback=1)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(sample, range(8)))
        row = metrics._take()["snapshot"]
        self.assertEqual(row.count, 2400)
        self.assertEqual(row.total["fallback"], 2400)

    def test_rollup_every_30s_pause_and_exit(self):
        log = Mock()
        self.enterContext(patch.object(metrics, "_resources", return_value="handles=11"))
        tick = metrics.Reporter(log, clock=lambda: self.now).tick
        self.now = 1
        tick("combined", 7)
        metrics.record("cards", mounted=140, visible=13, scanned=13, elapsed_ms=80)
        self.now = 30
        tick("combined", 7)
        self.assertEqual(log.call_count, 1)
        self.now = 31
        tick("combined", 7)
        self.assertIn("mounted_max=140", log.call_args.args[2])
        metrics.record("close", uncertain=1, closed=0, elapsed_ms=3570)
        self.now = 32
        tick("paused", 7)
        self.assertIn("uncertain=1", log.call_args.args[2])
        self.assertEqual(log.call_args.args[:2], ("info", "uia_perf"))
        metrics.record("monitor", lock_ms=90, elapsed_ms=720)
        tick("idle", 7)
        self.assertIn("lock_ms_max=90", log.call_args.args[2])
        self.assertFalse(metrics._take())

    def test_cache_failure_falls_back_and_is_recorded(self):
        root = object()
        tree = be._RawViewRead(Mock(side_effect=RuntimeError()))
        self.assertIs(tree.bind(root), root)
        self.assertIs(tree.bind(root), root)
        self.assertEqual(metrics._take()["snapshot"].total["fallback"], 1)

    def test_counters_on_this_process(self):
        if os.name == "nt":
            before = metrics._resources(os.getpid())
            for key in ("handles=", "private_mb=", "rss_mb="):
                self.assertIn(key, before)
            self.assertEqual(metrics._resources(None), "unavailable")


def node(kind, name="", kids=(), cls="", hidden=False):
    return NS(CurrentControlType=kind, CurrentName=name, CurrentClassName=cls, CurrentIsOffscreen=hidden,
              CurrentAutomationId="", raw_children=list(kids), GetCurrentPropertyValue=lambda _: "")


class BadgeTests(TestCase):
    def setUp(self):
        class Backend:
            def chat_nav_scope(inner, root):
                self.assertIs(root, self.root)
                return self.scope
        self.backend = Backend()
        self.boss = be.BossElectronAdapter(backend=self.backend)
        self.scope = node(be.CT_LIST_ITEM, kids=[node(be.CT_HYPERLINK, "消息")])
        self.root = node(be.CT_DOCUMENT, kids=[self.scope, node(be.CT_DOCUMENT)])
        host = be.DocumentInfo(runtime_id=(1,), element=self.root, url="https://www.zhipin.com/web/client/recommend", source_hwnd=7)
        self.boss.bound_window = NS(hwnd=7, pid=3)
        self.boss.bound_state = "workbench_ready"
        self.boss.bound_documents = [host]
        self.boss.bound_layers = be.DocumentLayers(client_host=host, active_module="recommend")
        self.boss.detect_state = Mock(return_value={"state": "workbench_ready"})
        self.boss._resolve_walker = Mock(return_value=None)

    def test_local_count_change_and_zero_without_detect_state(self):
        self.assertEqual(self.boss.read_unread_chat_badge(), 0)
        link = self.scope.raw_children[0]
        link.CurrentName = "消息 21"
        self.assertEqual(self.boss.read_unread_chat_badge(), 21)
        link.CurrentName = "消息"
        link.raw_children.append(node(be.CT_TEXT, "22"))
        self.assertEqual(self.boss.read_unread_chat_badge(), 22)
        self.boss.detect_state.assert_not_called()

    def test_isolated_link_does_not_fabricate_zero_or_miss_sibling(self):
        self.scope = self.scope.raw_children[0]
        self.root.raw_children.append(node(be.CT_GROUP, cls="menu-chat", kids=[node(be.CT_TEXT, "3")]))
        self.assertEqual(self.boss.read_unread_chat_badge(), 3)
        self.boss.detect_state.assert_called_once()

    def test_no_nav_or_failed_observation_is_not_a_measured_zero(self):
        self.scope = None
        self.root.raw_children.clear()
        with self.assertRaises(be.BossElectronError):
            self.boss.read_unread_chat_badge()
        self.boss.detect_state.return_value = {"state":"login_page"}
        with self.assertRaises(be.BossElectronError):
            self.boss.read_unread_chat_badge()

    def test_edge_of_window_change_discards_first_measurement(self):
        def moved(root):
            self.boss.bound_window = NS(hwnd=9, pid=3)
            return node(be.CT_HYPERLINK, "消息 12")
        self.backend.chat_nav_scope = moved
        self.assertEqual(self.boss.read_unread_chat_badge(), 0)
        self.boss.detect_state.assert_called_once()

    def test_provider_walk_does_not_descend_into_content_document(self):
        backend = be.Win32BossBackend.__new__(be.Win32BossBackend)
        view, uia = Mock(), Mock()
        backend._get_uia = lambda: uia
        uia.CreateTreeWalker.return_value = view
        view.GetFirstChildElement.return_value = self.root.raw_children[1]
        view.GetNextSiblingElement.return_value = self.scope.raw_children[0]
        uia.RawViewWalker.GetParentElement.return_value = self.scope
        self.assertIs(backend.chat_nav_scope(self.root), self.scope)
        view.GetFirstChildElement.assert_called_once_with(self.root)
