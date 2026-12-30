"""Offline startup safety checks using synthetic UIA providers only."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from adapters import boss_electron as be
import anomaly_monitor as am


class Node:
    def __init__(self, kind=be.CT_TEXT, name="", *, children=(), rid=(), css=""):
        self.CachedControlType = self.CurrentControlType = kind
        self.CachedName = self.CurrentName = name
        self.CachedClassName = self.CurrentClassName = css
        self.CachedAriaRole = self.CachedAutomationId = ""
        self.CachedIsOffscreen = self.CurrentIsOffscreen = False
        self.raw_children = children
        self.rid = rid

    def BuildUpdatedCache(self, request):
        raise AssertionError("only the backend owns the synthetic snapshot")

    def GetRuntimeId(self):
        return self.rid

    def GetCachedChildren(self):
        return NS(Length=len(self.raw_children), GetElement=self.raw_children.__getitem__)


class Backend:
    def __init__(self):
        self.snapshots = []
        self.windows = [be.WindowInfo(hwnd=1, pid=2, class_name="Chrome_WidgetWin_0",
                                     title="Fixture", is_visible=True, width=900, height=700)]
        self.pages = {}
        self.list_boss_processes = Mock(return_value=[be.ProcessInfo(pid=2, exe=be.BOSS_MAIN_EXE)])

    def list_top_windows(self, pids):
        return self.windows

    def list_render_child_hwnds(self, hwnd):
        return []

    def find_documents_for_hwnd(self, hwnd):
        return self.pages.get(hwnd, [])

    def snapshot_signal_tree(self, root):
        self.snapshots.append(("compact", root.rid))
        return root

    def snapshot_raw_tree(self, root):
        self.snapshots.append(("full", root.rid))
        return root


def document(root, hwnd=1):
    return be.DocumentInfo(runtime_id=root.rid, url="https://www.zhipin.com/web/client/recommend",
                           source_hwnd=hwnd, element=root)


class StartupScanTests(unittest.TestCase):
    def setUp(self):
        self.backend = Backend()
        self.boss = be.BossElectronAdapter(backend=self.backend)
        self.monitor = am.AnomalyMonitor(boss_adapter=self.boss)
        self.body = Node(be.CT_DOCUMENT, rid=(2,), children=[Node(name="Fixture")])
        root = Node(be.CT_DOCUMENT, rid=(1,), children=[self.body])
        self.backend.pages[1] = [document(root), document(self.body)]

    def test_single_compact_read_per_frame_and_no_reuse_between_checks(self):
        times = {}
        with be.uia_observation(self.boss):
            self.assertTrue(self.monitor.clear_if_resolved(startup_timings=times)["resolved"])
            self.assertEqual(self.backend.snapshots, [("compact", (1,))])
            self.assertEqual(set(times), {"lock", "detect", "prepare", "snapshot",
                                          "text", "notices", "popups", "review"})
            self.assertTrue(all(isinstance(v, int) and v >= 0 for v in times.values()))
            self.body.raw_children[:] = [Node(name="请完成验证")]
            result = self.monitor.clear_if_resolved(startup_timings={})
        self.assertEqual(result["active_alert"]["code"], "human_verification_required")
        self.assertEqual(self.backend.snapshots, [("compact", (1,))] * 2)
        self.assertEqual(self.backend.list_boss_processes.call_count, 2)
        # Latched verification requires a fresh detailed sample even at startup.
        result = self.monitor.clear_if_resolved(startup_timings={})
        self.assertFalse(result["resolved"])
        self.assertEqual(self.backend.snapshots[-1], ("full", (1,)))

    def test_popup_preserves_challenge_even_if_main_tree_is_clean(self):
        self.backend.windows.append(be.WindowInfo(hwnd=3, pid=2, class_name="Chrome_WidgetWin_0",
                                                 title="Popup", is_visible=True, width=500, height=400))
        challenge = Node(be.CT_DOCUMENT, rid=(3,), children=[Node(name="请完成验证")])
        self.backend.pages[3] = [document(challenge, hwnd=3)]
        result = self.monitor.clear_if_resolved(startup_timings={})
        self.assertEqual(result["active_alert"]["code"], "human_verification_required")
        self.assertEqual(self.backend.snapshots, [("compact", (1,)), ("compact", (3,))])

    def test_cache_failure_falls_back_to_live_challenge(self):
        self.body.raw_children[:] = [Node(name="请完成验证")]
        with patch.object(self.backend, "snapshot_signal_tree", side_effect=OSError("fixture")):
            result = self.monitor.clear_if_resolved(startup_timings={})
        self.assertEqual(result["active_alert"]["code"], "human_verification_required")

    def test_notice_uses_independent_budget_after_text_cutoff(self):
        rows = [Node(name="Fixture") for _ in range(300)]
        rows[190] = Node(name="操作频繁", css="ui-toast")
        wide = Node(be.CT_DOCUMENT, rid=(5,), children=rows)
        self.backend.pages[1] = [document(wide)]
        with patch.object(be, "iter_raw_children", wraps=be.iter_raw_children) as walk:
            result = self.monitor.clear_if_resolved(startup_timings={})
        self.assertEqual(result["active_alert"]["code"], "rate_limited")
        self.assertEqual(walk.call_count, 2)  # only the root per reader, no unreachable children

    def test_hidden_verification_requires_full_observation(self):
        hidden = self.backend.pages[1][1]
        hidden.url = "https://www.zhipin.com/web/user/safe/verify"
        hidden.is_offscreen = True
        result = self.monitor.clear_if_resolved(startup_timings={})
        self.assertEqual(result["active_alert"]["code"], "human_verification_required")
        self.assertEqual(self.backend.snapshots, [("full", (1,))])
