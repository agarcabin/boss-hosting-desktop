"""Offline log paging, retention and export. Never resolve or write the real desktop."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import ctypes
import inspect
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

from hosting_sidecar import protocol, server


class LogTests(unittest.TestCase):
    def setUp(self):
        self.s = s = server.SidecarServer.__new__(server.SidecarServer)
        s._lock = threading.RLock()
        s._logs = deque(maxlen=inspect.signature(server.SidecarServer).parameters["max_log_entries"].default)
        s._log_seq = 0
        s._connections = set()
        s._desktop_connections = set()
        s.app_version = "test"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.desktop = Path(folder.name) / "重定向目录"
        self.desktop.mkdir()
        for hook in (
            patch.object(s, "_known_desktop_dir", return_value=self.desktop),
            patch.object(server, "_load_version", return_value={"version": "test", "channel": "local"}),
        ):
            hook.start()
            self.addCleanup(hook.stop)

    def seed(self, n, text=""):
        for i in range(1, n + 1):
            self.s._logs.append({"id": f"log-{i}", "timestamp": "01:23:45", "stage": "Alpha",
                                 "level": "warning" if i % 2 else "info",
                                 "message": f"Row#{i}# {text}", "meta": {"internal": "hidden"}})
        self.s._log_seq = n

    def test_second_launch_only_logs_allowlisted_actions_and_page_emits_nothing(self):
        s = self.s
        s._methods = {"logs.second_launch": s._rpc_logs_second_launch, "logs.page": s._rpc_logs_page}
        conn = Mock()
        s._desktop_connections.add(conn)
        s._connections.add(conn)
        for action in ("panel_only", "unavailable", "tray_wake", "pending", "restore", "background", "panel"):
            result = s.dispatch("logs.second_launch", {"action": action})
            self.assertEqual(result, {"ok": True})
            entry = s._logs[-1]
            self.assertEqual(entry["message"], f"second_launch action={action}")
            self.assertEqual(entry["stage"], "desktop")
            self.assertEqual(entry["level"], "warn" if action in ("panel_only", "unavailable") else "info")
        for action in ("panel\nsensitive", {"secret": "forged"}, None):
            s.dispatch("logs.second_launch", {"action": action})
            self.assertEqual(s._logs[-1]["message"], "second_launch action=unknown")
        self.assertEqual(conn.write_line.call_count, 10)
        conn.reset_mock()
        for index in range(10):
            s._execute_and_write_rpc(conn, index, "logs.page", {"query": "SECOND_LAUNCH"}, desktop_wire=True)
            result = json.loads(conn.write_line.call_args.args[0])["result"]
            self.assertEqual((result["total"], result["matched"]), (10, 10))
        self.assertEqual(conn.write_line.call_count, 10)  # exactly one response per request, no event.log
        self.assertEqual(s._log_seq, 10)

    def test_evict_cursor_append_and_filtered_counts(self):
        self.seed(5002)
        page = self.s._rpc_logs_page
        first = page({})
        self.assertEqual((first["ok"], first["total"], first["matched"], len(first["items"])),
                         (True, 5000, 5000, 80))
        self.assertEqual(first["items"][0]["id"], "log-5002")
        self.assertEqual(set(first["items"][0]), {"id", "level", "stage", "message", "timestamp"})
        self.assertEqual(page({"query": " row#3# "})["matched"], 1)
        self.assertEqual(page({"query": "row#2#"})["matched"], 0)
        self.assertEqual(page({"query": "hidden"})["matched"], 0)
        for query, count in (("aLPha", 5000), ("23:45", 5000), ("信息", 2500), ("WaRn", 2500)):
            self.assertEqual(page({"query": query})["matched"], count)
        before = page({"limit": 2, "query": "警告"})["items"][-1]["id"]
        self.s.log("critical", "Beta", "oops")
        self.assertEqual(page({"query": "错误"})["items"][0]["level"], "error")
        found = page({"query": "warning", "before": before, "limit": 2})
        self.assertEqual((found["matched"], found["total"], found["has_more"]), (2499, 5000, True))
        self.assertEqual([x["id"] for x in found["items"]], ["log-4997", "log-4995"])
        last = page({"before": "log-6", "limit": 2})
        self.assertEqual([x["id"] for x in last["items"]], ["log-5", "log-4"])
        self.assertFalse(last["has_more"])
        self.assertEqual(page({"before": "log-3"})["items"], [])
        with self.assertRaises(protocol.ProtocolError):
            page({"before": "log-2x"})

    def test_common_reads_are_bounded_and_search_outside_lock(self):
        self.seed(501)
        original = self.s._snapshot_logs
        with patch.object(self.s, "_snapshot_logs", side_effect=AssertionError("copied full log")):
            recent = self.s._rpc_logs_recent({"limit": 2})
            self.assertEqual([x["id"] for x in recent["items"]], ["log-500", "log-501"])
            self.assertEqual(recent["total"], 501)
            self.assertTrue(self.s._rpc_logs_page({})["has_more"])
        with patch.object(self.s, "_snapshot_logs", wraps=original) as snapshot:
            copy = self.s._rpc_logs_copy_text({"limit": 5000})
            self.assertEqual(copy["count"], 500)
            self.assertNotIn("Row#1#", copy["text"])
            snapshot.assert_called_once_with(500)
        self.assertEqual(self.s._rpc_logs_recent({"level": "warning", "limit": 2})["total"], 251)
        def matches(entry, query):
            self.assertFalse(self.s._lock._is_owned())
            return True
        with patch.object(self.s, "_log_matches", side_effect=matches):
            self.assertEqual(self.s._rpc_logs_page({"query": "ok"})["matched"], 501)

    def test_large_entries_fit_wire_and_desktop_events_skip_meta(self):
        self.seed(500, "\x01" * 5000 + "needle")
        page = self.s._rpc_logs_page({"limit": 5000, "query": "needle"})
        self.assertEqual(len(page["items"]), 100)
        self.assertEqual(page["matched"], 500)
        recent = self.s._adapt_result_for_desktop("logs.recent", self.s._rpc_logs_recent({"limit": 500}))
        for result in (page, recent):
            protocol.encode_message(protocol.make_response(1, result))
        conn = Mock()
        self.s._desktop_connections.add(conn)
        self.s._connections.add(conn)
        self.s.emit_event("event.log", {**self.s._logs[0], "meta": {"extra": object()}})
        data = json.loads(conn.write_line.call_args.args[0])
        self.assertNotIn("meta", data["params"])

    def test_export_full_history_and_preserve_feedback_limit(self):
        example_number = "139" + "0" * 8
        self.seed(5001, "示例 日志 " * 9 + " password=hide_this " + example_number)
        self.assertIn("logs.export", server.ASYNC_RPC_METHODS)
        result = self.s._rpc_logs_export({"prefer_desktop": True, "output_path": "ignored.log"})
        path = Path(result["path"])
        self.assertEqual(path.parent, self.desktop)
        self.assertEqual(result["line_count"], 5000)
        text = path.read_text(encoding="utf-8")
        self.assertGreater(len(text), 200000)
        self.assertNotIn("hide_this", text)
        self.assertNotIn(example_number, text)
        lines = text.splitlines()
        self.assertEqual(len(lines), 5002)
        self.assertIn("Row#2#", lines[2])
        self.assertIn("Row#5001#", lines[-1])
        self.s._logs.clear()
        self.seed(550, "测试 " * 230)
        _, feedback, count = self.s._feedback_snapshot()
        self.assertLessEqual(len(feedback.encode()), 512 * 1024)
        self.assertLess(count, 500)
        self.assertIn("Row#550#", feedback)
        self.assertNotIn("Row#51#", feedback)

    @unittest.skipUnless(os.name == "nt", "Windows Known Folder API")
    def test_redirected_known_folder_and_shell_path_cleanup(self):
        shell, ole = Mock(), Mock()
        path = ctypes.create_unicode_buffer(str(self.desktop))

        def resolve(folder, flags, token, out):
            self.assertEqual(UUID(bytes_le=ctypes.string_at(folder, 16)),
                             UUID("b4bfcc3a-db2c-424c-b029-7fe99a87c641"))
            self.assertEqual((flags, token), (0, None))
            ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(path)
            return 0

        shell.SHGetKnownFolderPath.side_effect = resolve
        with patch.object(ctypes, "WinDLL", side_effect={"shell32": shell, "ole32": ole}.__getitem__):
            self.assertEqual(server.SidecarServer._known_desktop_dir(), self.desktop)
            ole.CoTaskMemFree.assert_called_once()
            self.assertEqual(ole.CoTaskMemFree.call_args.args[0].value, ctypes.addressof(path))

    def test_collision_and_desktop_errors_never_fall_back(self):
        self.seed(1)
        def export(_):
            return Path(self.s._rpc_logs_export({"prefer_desktop": True})["path"])
        with patch.object(server.time, "strftime", return_value="fixed"):
            with ThreadPoolExecutor(2) as workers:
                paths = list(workers.map(export, range(2)))
        self.assertEqual(len(set(paths)), 2)
        self.assertTrue(all(p.is_file() and p.parent == self.desktop for p in paths))
        with patch.object(server.state_paths, "logs_dir", side_effect=AssertionError("fallback")):
            with patch.object(server.os, "replace", side_effect=PermissionError()):
                with self.assertRaisesRegex(protocol.ProtocolError, "桌面"):
                    export(0)
            self.assertEqual(set(self.desktop.iterdir()), set(paths))
            self.s._known_desktop_dir.return_value = Path(".")
            with self.assertRaisesRegex(protocol.ProtocolError, "桌面"):
                export(0)
            self.s._known_desktop_dir.side_effect = OSError
            with self.assertRaisesRegex(protocol.ProtocolError, "桌面"):
                export(0)
