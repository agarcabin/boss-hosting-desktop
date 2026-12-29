"""Offline regression checks for modal stability and update transport."""
import dataclasses
import hashlib
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import threading
import unittest
from unittest.mock import Mock, patch
import anomaly_monitor as monitor
from adapters import boss_electron as be
import updater


class Stability(unittest.TestCase):
    def test_frame_rebind(self):
        doc = be.DocumentInfo((7, 9), "https://example.test/recommend", 22, element=object())
        header = dict(found=True, current_job_title="合成一岗")
        boss = NS(_extract_live_recommend_header=Mock(return_value=header))
        def same(**kwargs):
            new = dataclasses.replace(doc, **kwargs)
            return be.BossElectronAdapter._same_filter_frame(boss, doc, new, header, None)
        self.assertTrue(same(element=object()))
        for change in [dict(runtime_id=(7,10)), dict(source_hwnd=23), dict(is_offscreen=True), dict(url="")]:
            self.assertFalse(same(**change))
        boss._extract_live_recommend_header.return_value = dict(header, current_job_title="合成二岗")
        self.assertFalse(same())

    def test_foreground_safety_is_never_cached(self):
        collector = Mock()
        collector.collect.return_value = monitor.BossSignalSnapshot(boss_state="workbench_ready")
        m = monitor.AnomalyMonitor(collector=collector)
        m.inspect_once()
        m._poll_unless_busy()
        m.inspect_once()
        self.assertEqual(collector.collect.call_count, 2)
        m._last_interactive_sample = 0
        with m._sample_lock:
            worker = threading.Thread(target=m._poll_unless_busy)
            worker.start()
            worker.join(1)
            self.assertFalse(worker.is_alive())
        self.assertEqual(collector.collect.call_count, 2)
        m._poll_unless_busy()
        self.assertEqual(collector.collect.call_count, 3)

    def transfer(self, status, content_range, payload):
        class Response(io.BytesIO):
            def geturl(self):
                return "https://example.test/file"
        first = Response(b"abc")
        first.status = 200
        first.headers = {"Content-Length": "6", "ETag": '"v"'}
        second = Response(payload)
        second.status = status
        second.headers = {"Content-Length": str(len(payload)), "Content-Range": content_range}
        with tempfile.TemporaryDirectory() as td, patch("updater.urllib.request.urlopen", side_effect=[first,second]) as op, patch("updater.time.sleep"):
            dest = Path(td)/"file"
            updater.DesktopUpdater(updates_dir=td)._default_http_download(first.geturl(),dest,{},5)
            self.assertEqual(op.call_args.args[0].get_header("Range"), "bytes=3-")
            self.assertEqual(dest.read_bytes(),b"abcdef")
            self.assertFalse(dest.with_suffix(".part").exists())

    def test_resume(self):
        self.transfer(206, "bytes 3-5/6", b"def")

    def test_range_ignored(self):
        self.transfer(200, "", b"abcdef")

    def test_bad_range(self):
        with self.assertRaises(updater.UpdateError) as err:
            self.transfer(206, "bytes 0-2/6", b"abc")
        self.assertEqual(err.exception.code, "invalid_content_range")

    def test_fallback_uses_only_manifest_digest(self):
        with tempfile.TemporaryDirectory() as td:
            payload = b"installer fixture"
            sha = hashlib.sha256(payload).hexdigest()
            calls = []
            def download(url,dest,headers,*a):
                self.assertNotIn("Authorization",headers)
                calls.append(url)
                if len(calls)==1:
                    raise TimeoutError
                dest.write_bytes(payload)
            url="https://example.test/files/BossHostingDesktop-Setup-1.6.69-x64.exe"
            feed=dict(latest_version="1.6.69", channel="stable", source="database", download_url=url, sha256=sha)
            upd=updater.DesktopUpdater(current_version="1.6.68", current_channel="stable", updates_dir=td,
                platform_base_url_getter=lambda:"https://example.test", http_get_json=lambda *_:feed,
                http_get_text=Mock(side_effect=AssertionError),http_download=download)
            result=upd.download_and_prepare_update(upd.check_for_updates())
            self.assertEqual(result["download_route"],"mirror")
            self.assertEqual(result["sha256"],sha)
            self.assertEqual(calls[0],url)
            self.assertEqual(len(calls),2)


class ScreenRegression(unittest.TestCase):
    def test_embedded_canvas_offset_at_150_on_175_primary(self):
        boss=be.BossElectronAdapter(backend=Mock())
        win=NS(hwnd=22,rect=(2560,0,4455,996),dpi=144,is_on_primary_monitor=False)
        boss.bound_window=win
        boss.backend.get_window_rect.return_value=win.rect
        boss._resolve_crop_dpi_context=Mock(return_value=dict(monitor_dpi=144,primary_dpi=168))
        def box(x,y,w,h):
            return NS(element=dict(x=x,y=y,width=w,height=h))
        boss.bound_layers=NS(shell=box(2560,0,1897,997),client_host=box(2196,48,1896,948),
                             recommend_frame=box(2300,48,1792,948))
        with patch.object(be,'_element_bounds',side_effect=lambda x:x):
            b=dict(x=2307,y=48,width=1227,height=934)
            self.assertEqual(boss._resume_physical_bounds(b),dict(b,x=2671))
            boss.backend.get_window_rect.return_value=(0,0,1895,996)
            self.assertIsNone(boss._resume_physical_bounds(b))
            win.is_on_primary_monitor=True
            self.assertEqual(boss._resume_physical_bounds(b),b)

    def test_virtual_mode_prefers_60_without_changing_dimensions(self):
        import virtual_display as v
        modes=[(2560,1600,hz) for hz in [240,60,30,120]]
        for width in (2560,2600):
            self.assertEqual(v.select_best_display_mode(modes,width,1600)['frequency'],60)
        self.assertEqual(v.select_best_display_mode(modes[0:1],2560,1600)['frequency'],240)

    def test_parked_renderer_waits_once_and_invalidates_handles(self):
        import electron_greeting_loop as gl
        class Backend:
            def renderer_parked(self,hwnd):
                return self.parked
        x=object.__new__(gl.ElectronGreetingLoop)
        x.boss=NS(bound_window=NS(hwnd=12),backend=Backend())
        x._emit_log,x._emit_progress,x._interruptible_sleep=Mock(),Mock(),Mock()
        x.boss.backend.parked=True
        for _ in range(2):
            self.assertTrue(x._wait_parked_renderer(None))
        self.assertFalse(x._recommend_filters_synced)
        self.assertFalse(x._recommend_job_synced)
        self.assertIsNone(x._region_proof)
        self.assertEqual(x._emit_log.call_count,1)
        x.boss.backend.parked=False
        self.assertFalse(x._wait_parked_renderer(None))
