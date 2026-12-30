"""Offline alert and presence regressions. No network, desktop or native input."""
from types import SimpleNamespace as NS
import threading
import unittest
from unittest.mock import Mock, patch
from adapters import boss_electron as be
import anomaly_monitor as am
from current_performance import CurrentPerformancePublisher, Lease
from operation_counts import OperationSession


class MonitorTests(unittest.TestCase):
    def test_interactive_scan_coalesces_poll_without_suppressing_actions(self):
        collector = Mock()
        collector.collect.return_value = am.BossSignalSnapshot(boss_state="workbench_ready")
        m = am.AnomalyMonitor(collector=collector)
        with patch.object(am.uia_metrics, "record") as metric:
            m.inspect_once()
            m._poll_unless_busy()
            m.inspect_once()
            self.assertEqual(collector.collect.call_count, 2)
            self.assertEqual(metric.call_count, 2)
            self.assertIn("lock_ms", metric.call_args.kwargs)
            self.assertIn("elapsed_ms", metric.call_args.kwargs)
        m._last_interactive_sample = -float("inf")
        with m._sample_lock:
            attempt = threading.Thread(target=m._poll_unless_busy)
            attempt.start()
            attempt.join(1)
            self.assertFalse(attempt.is_alive())
            self.assertEqual(collector.collect.call_count, 2)
        collector.collect.return_value = am.BossSignalSnapshot(
            boss_state="workbench_ready", webview_texts=["请完成验证"])
        m._poll_unless_busy()
        self.assertEqual(m.active_alert.code, am.AnomalyCode.HUMAN_VERIFICATION_REQUIRED)
        m.inspect_once()
        m._poll_unless_busy()
        self.assertEqual(collector.collect.call_count, 5)

    def test_monitor_uses_independent_window_documents(self):
        main = be.BossElectronAdapter(backend=Mock())
        main.bound_window = NS(hwnd=7)
        main.bound_documents = [object()]
        shared = main.bound_documents[0]
        main._set_operation_surface(("owned",))
        monitor = am.AnomalyMonitor(boss_adapter=main)
        def watch(collector, **kw):
            view = collector.boss
            self.assertIsNot(main, view)
            self.assertTrue(view._monitor_read_only)
            self.assertIs(main.backend, view.backend)
            view.bound_window = NS(hwnd=99)
            view.bound_documents.append(None)
            view.invalidate_operation_session()
            return am.BossSignalSnapshot(boss_state="workbench_ready")
        with patch.object(am.BossElectronSignalCollector, "collect", watch):
            monitor._poll_unless_busy()
        self.assertEqual(main.bound_window.hwnd, 7)
        self.assertEqual(main.bound_documents, [shared])
        self.assertEqual(main._operation_surface, ("owned",))

    def test_presence_can_only_skip_same_live_nonheartbeat_tick(self):
        now = [100.]
        clock = lambda: now[0]
        a = be.BossElectronAdapter(backend=Mock(), monotonic_fn=clock)
        generation = a._set_operation_surface(("first",))
        owner = ("fake", 1)
        lease = Lease(OperationSession(owner, generation), 3, "offline")
        pub = CurrentPerformancePublisher(Mock(), Mock(), clock=clock)
        def skip(o=owner):
            return pub.can_skip_presence_probe(o, a.recent_presence_generation())
        self.assertFalse(skip())
        pub.lease = lease
        pub.expires_at = 140
        pub.next_heartbeat = 115
        self.assertTrue(skip())
        self.assertFalse(skip(("other", 1)))
        self.assertFalse(skip(("fake", 3)))
        now[0] += 5
        self.assertFalse(skip())
        now[0] = 115
        a._set_operation_surface(("first",))
        self.assertFalse(skip())
        pub.next_heartbeat = 130
        self.assertTrue(skip())
        pub.expires_at = 116
        self.assertFalse(skip())
        pub.expires_at = 145
        a._set_operation_surface(("other",))
        self.assertFalse(skip())
        a.invalidate_operation_session()
        self.assertFalse(skip())
        pub.observe.assert_not_called()

    def test_partition_keeps_inline_alerts_and_falls_back_on_branch_failure(self):
        class Node:
            def __init__(self, text, kind, kids=()):
                self.CurrentControlType = self.CachedControlType = kind
                self.CurrentName = self.CachedName = text
                self.CurrentIsOffscreen = self.CachedIsOffscreen = False
                self.CachedClassName = self.CachedAutomationId = self.CachedAriaRole = ""
                self.kids = kids
            def BuildUpdatedCache(self, request):
                return self
            def GetCachedChildren(self):
                return NS(Length=len(self.kids), GetElement=self.kids.__getitem__)
        class Backend:
            def snapshot_raw_tree(self, root):
                raise AssertionError("no detailed snapshot required")
            def snapshot_signal_tree(self, root):
                return root
        nested = Node("", be.CT_GROUP, [Node("请完成验证", be.CT_TEXT)])
        group = Node("", be.CT_GROUP, [nested])
        root = Node("", be.CT_DOCUMENT, [group])
        boss = NS(backend=Backend())
        collector = am.BossElectronSignalCollector(boss)
        for bad in (False, True):
            def branch(n):
                if bad and n is group:
                    raise OSError("provider failed")
                return n
            with be.uia_observation(boss, signals_only=True) as read:
                read.signal_branch = branch
                texts = collector._sample_element_texts(root, None)
                self.assertIn("请完成验证", texts)
                self.assertEqual(read.branch_fallbacks, int(bad))
                self.assertGreater(read.branch_count, 0)

    def test_partition_backoff_is_per_scan_and_not_a_cache_of_alerts(self):
        tune = am.BossElectronSignalCollector._tune_signal_reads
        local = NS()
        read = NS(branch_fallbacks=0, signal_branch=None)
        with patch.object(am.time, "monotonic", return_value=100.):
            tune(local, read, .3)
            self.assertFalse(hasattr(local, "split_until"))
            tune(local, read, .8)
            self.assertEqual(local.split_until, 145.)
            read.signal_branch = True
            tune(local, read, .4)
            self.assertEqual(local.split_until, 145.)
            tune(local, read, 1.2)
            self.assertEqual(local.split_until, 0)
            self.assertEqual(local.retry_split, 190.)
            read.signal_branch = None
            tune(local, read, 1.)
            self.assertEqual(local.split_until, 0)

    def test_wide_mixed_region_is_batched_not_one_ipc_per_label(self):
        items = [NS(CachedControlType=be.CT_TEXT, CachedName=str(i),
                    GetCachedChildren=lambda: None) for i in range(300)]
        array = NS(Length=len(items), GetElement=items.__getitem__)
        root = NS(CurrentControlType=be.CT_DOCUMENT, GetCachedChildren=lambda: array,
                  BuildUpdatedCache=Mock())
        backend = NS(snapshot_raw_tree=Mock(return_value=root))
        with be.uia_observation(NS(backend=backend)) as read:
            read.signal_branch = Mock(return_value=root)
            self.assertEqual(be.iter_raw_descendants(root, max_nodes=240), items[:240])
            self.assertEqual(read.branch_count, 1)
            self.assertEqual(backend.snapshot_raw_tree.call_count, 1)

    def test_sample_only_expands_children_reachable_within_bfs_budget(self):
        nodes = [NS(raw_children=[]) for _ in range(500)]
        root = NS(raw_children=nodes)
        with patch.object(be, "iter_raw_children", wraps=be.iter_raw_children) as children:
            self.assertEqual(be.iter_raw_descendants(root, max_nodes=240), nodes[:240])
            self.assertEqual(children.call_count, 1)
