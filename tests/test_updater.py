"""Unit tests for dual-channel auto-updater, anti-v0.1.0 rollback guard, SHA-256 & hot-swap scripts."""
from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
for p in (str(ENGINE), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import config_provider  # noqa: E402
import error_reporter  # noqa: E402
from hosting_sidecar import server as sidecar_server  # noqa: E402
import platform_client  # noqa: E402
import secrets_dpapi  # noqa: E402
import updater  # noqa: E402


class _FakeBoss:
    def detect_state(self, **_kwargs):
        return {"state": "workbench_ready", "main_process_count": 1, "window": {"hwnd": 1001}}

    def self_check(self, include_screenshot: bool = True):
        return {
            "healthy": True,
            "state": "workbench_ready",
            "main_process_count": 1,
            "document_count": 1,
            "blocking_issues": [],
            "window": {"hwnd": 1001},
        }

    def list_display_monitors(self):
        return [
            {"index": 0, "is_primary": True, "device": "DISPLAY1", "rect": [0, 0, 1920, 1080], "width": 1920, "height": 1080},
            {"index": 1, "is_primary": False, "device": "DISPLAY2", "rect": [1920, 0, 3840, 1080], "width": 1920, "height": 1080},
        ]

    def verify_secondary_display_switch(self, settle_seconds: float = 0.05):
        return {"ok": True, "verified": True, "code": "verified", "monitor_count": 2, "secondary_display_available": True}


class TestUpdaterLogic(unittest.TestCase):
    def test_semver_comparison_and_prerelease_ordering(self) -> None:
        self.assertEqual(updater.compare_versions("0.0.1", "v0.0.1"), 0)
        self.assertLess(updater.compare_versions("0.0.1", "0.0.2-beta.1"), 0)
        self.assertLess(updater.compare_versions("0.0.2-beta.1", "0.0.2-beta.2"), 0)
        self.assertLess(updater.compare_versions("0.0.2-beta.2", "0.0.2"), 0)
        self.assertGreater(updater.compare_versions("0.0.2", "0.0.1"), 0)

    def test_legacy_v010_anti_rollback_guard(self) -> None:
        # 1) Exact live cloud response with legacy v0.1.0 must be rejected!
        eligible, reason = updater.is_candidate_eligible(
            current_version="0.0.1",
            candidate_version="0.1.0",
            requested_channel="stable",
            candidate_channel="stable",
            published_at="2026-12-10T10:09:08Z",
            sha256="a78303fe2ade772d4c70b908d2e8fc888a6db82aff44284511793f62282062c5",
            download_url="https://github.com/agarcabin/boss-hosting-desktop/releases/download/v0.1.0/BossHostingDesktop-Setup-0.1.0-x64.exe",
        )
        self.assertFalse(eligible)
        self.assertEqual(reason, "ignored_legacy_v010")

        # 2) Even without timestamp/sha256, bare 0.1.0 without epoch>=2 is blocked!
        eligible2, reason2 = updater.is_candidate_eligible(
            current_version="0.0.1",
            candidate_version="v0.1.0",
            requested_channel="beta",
            candidate_channel="stable",
        )
        self.assertFalse(eligible2)
        self.assertEqual(reason2, "ignored_legacy_v010")

        # 3) Future post-reset v0.0.2 is allowed!
        eligible3, reason3 = updater.is_candidate_eligible(
            current_version="0.0.1",
            candidate_version="0.0.2",
            requested_channel="stable",
            candidate_channel="stable",
            published_at="2026-12-12T10:00:00Z",
            manifest_epoch=2,
        )
        self.assertTrue(eligible3)
        self.assertEqual(reason3, "update_available")

        # 4) Future post-reset v0.1.0 explicitly marked epoch=2 is allowed!
        eligible4, reason4 = updater.is_candidate_eligible(
            current_version="0.0.9",
            candidate_version="0.1.0",
            requested_channel="stable",
            candidate_channel="stable",
            published_at="2027-02-01T10:00:00Z",
            manifest_epoch=2,
        )
        self.assertTrue(eligible4)
        self.assertEqual(reason4, "update_available")

    def test_channel_filtering_stable_vs_beta(self) -> None:
        # Stable channel ignores beta prerelease
        ok_stable, reason_stable = updater.is_candidate_eligible(
            current_version="0.0.1",
            candidate_version="0.0.2-beta.1",
            requested_channel="stable",
            candidate_channel="beta",
            prerelease=True,
            published_at="2026-12-12T10:00:00Z",
            manifest_epoch=2,
        )
        self.assertFalse(ok_stable)
        self.assertEqual(reason_stable, "channel_mismatch_beta_disabled")

        # Beta channel accepts beta prerelease AND newer stable releases
        ok_beta, reason_beta = updater.is_candidate_eligible(
            current_version="0.0.1",
            candidate_version="0.0.2-beta.1",
            requested_channel="beta",
            candidate_channel="beta",
            prerelease=True,
            published_at="2026-12-12T10:00:00Z",
            manifest_epoch=2,
        )
        self.assertTrue(ok_beta)
        self.assertEqual(reason_beta, "update_available")

    def _race_fixture(self, tmp, version="1.6.65"):
        body = b"MZ" + bytes(updater._PROBE_BYTES * 2)
        primary = (platform_client.DEFAULT_PLATFORM_BASE_URL +
                   f"/api/v1/desktop/updates/files/BossHostingDesktop-Setup-{version}-x64.exe")
        feed = dict(source="database", latest_version=version, channel="stable",
                    download_url=primary, sha256=hashlib.sha256(body).hexdigest())
        upd = updater.DesktopUpdater(platform_base_url_getter=lambda: platform_client.DEFAULT_PLATFORM_BASE_URL,
            platform_token_getter=lambda: "synthetic", updates_dir=Path(tmp) / "updates",
            install_dir=Path(tmp) / "install", current_version="1.6.64", current_channel="stable",
            http_get_json=lambda *_: feed)
        return upd, upd.check_for_updates(), body

    @staticmethod
    def _stream(req, data):
        resp = io.BytesIO(data)
        resp.status = 200
        resp.headers = {"Content-Length": str(len(data))}
        resp.geturl = lambda: req.full_url
        return resp

    def test_official_installer_races_mirrors_and_rejects_bad_copies(self):
        with tempfile.TemporaryDirectory() as tmp:
            upd, info, body = self._race_fixture(tmp)
            calls, streams, events = [], [], []
            def fetch(req, **kwargs):
                calls.append(req)
                if req.full_url.startswith("https://gh-proxy.org/"):
                    response = self._stream(req, body[:-1] + b"x")
                elif req.full_url == info["download_url"] and events and events[-1]["stage"] == "verifying":
                    response = self._stream(req, body)
                else:
                    raise TimeoutError()
                streams.append(response)
                return response
            with patch.object(updater.urllib.request, "urlopen", side_effect=fetch):
                result = upd.download_and_prepare_update(info, on_progress=events.append)
            self.assertTrue(events[0]["selecting_route"])
            self.assertEqual(result["route_history"], ["gh-proxy.org", "platform"])
            self.assertEqual(events[-1]["switch_count"], 1)
            self.assertEqual(result["sha256"], info["sha256"])
            self.assertTrue(all(r.closed for r in streams))
            self.assertEqual(Path(result["artifact_path"]).read_bytes(), body)
            self.assertFalse(list(Path(tmp).rglob("*.part")))
            for req in calls:
                self.assertFalse(req.has_header("Authorization") or req.has_header("Range"))
                if req.full_url != info["download_url"]:
                    self.assertNotIn(platform_client.DEFAULT_PLATFORM_BASE_URL, req.full_url)

    def test_verified_mirror_survives_restart_and_version_change_only_on_this_device(self):
        with tempfile.TemporaryDirectory() as tmp:
            upd, info, body = self._race_fixture(tmp)
            chosen = "v4.gh-proxy.org"
            def fetch(req, **kwargs):
                if req.host != chosen:
                    raise TimeoutError()
                return self._stream(req, body)
            with patch.object(updater.urllib.request, "urlopen", side_effect=fetch):
                upd.download_and_prepare_update(info)
            other, _, _ = self._race_fixture(Path(tmp) / "other")
            self.assertEqual(other._read_mirror(), (None, 0))
            restarted, info, _ = self._race_fixture(tmp, "1.6.66")
            host, rate = restarted._read_mirror()
            self.assertEqual(host, chosen)
            self.assertGreater(rate, 0)
            for alternate in (False, True):
                with patch.object(updater.urllib.request, "urlopen", side_effect=fetch) as http:
                    restarted.download_and_prepare_update(info, use_alternate=alternate)
                self.assertEqual(http.call_count, 1)
                self.assertIn("https://" + chosen + "/https://github.com/", http.call_args.args[0].full_url)
                self.assertIn("/v1.6.66/", http.call_args.args[0].full_url)

    def test_blocked_or_corrupt_preference_switches_and_relearns(self):
        for fault in ("timeout", "bad_digest", "truncated", "disconnect"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                upd, info, body = self._race_fixture(tmp)
                upd.updates_dir.mkdir(parents=True, exist_ok=True)
                upd._save_mirror("gh-proxy.org", 5000000)
                calls = []
                def fetch(req, **kwargs):
                    calls.append(req.host)
                    if req.host == "ghproxy.net":
                        return self._stream(req, body)
                    if req.host != "gh-proxy.org" or fault == "timeout":
                        raise TimeoutError()
                    if fault == "bad_digest":
                        return self._stream(req, body[:-1] + b"x")
                    resp = self._stream(req, body[:updater._PROBE_BYTES])
                    resp.headers["Content-Length"] = str(len(body))
                    if fault == "disconnect":
                        read = resp.read1
                        def fail_after_probe(n):
                            if resp.tell() == updater._PROBE_BYTES:
                                raise ConnectionResetError()
                            return read(n)
                        resp.read1 = fail_after_probe
                    return resp
                with patch.object(updater.urllib.request, "urlopen", side_effect=fetch):
                    result = upd.download_and_prepare_update(info)
                self.assertEqual(calls[0], "gh-proxy.org")
                self.assertEqual(calls.count("gh-proxy.org"), 1)
                self.assertEqual(upd._read_mirror()[0], "ghproxy.net")
                self.assertEqual(result["sha256"], info["sha256"])
                self.assertFalse(list(upd.updates_dir.rglob("*.part")))

    def test_untrusted_or_unwritable_preference_cannot_redirect_or_block_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            upd, info, body = self._race_fixture(tmp)
            upd.updates_dir.mkdir(parents=True, exist_ok=True)
            path = upd.updates_dir / "preferred-mirror.json"
            for invalid in (b"{", b"null", b"[]", b'{"host":"other.test","bytes_per_second":40}'):
                path.write_bytes(invalid)
                self.assertEqual(upd._read_mirror(), (None, 0))
            path.unlink()
            path.mkdir()
            def fetch(req, **kwargs):
                if req.host != "ghproxy.net":
                    raise TimeoutError()
                return self._stream(req, body)
            with patch.object(updater.urllib.request, "urlopen", side_effect=fetch) as http:
                result = upd.download_and_prepare_update(info)
            self.assertTrue(all(c.args[0].host in updater.INSTALLER_MIRRORS for c in http.call_args_list))
            self.assertEqual(result["sha256"], info["sha256"])

    def test_race_reuses_stream_and_rejects_invalid_responses(self):
        with tempfile.TemporaryDirectory() as tmp:
            upd, info, body = self._race_fixture(tmp)
            req = updater.urllib.request.Request(info["download_url"])
            valid = self._stream(req, body)
            def fetch(request, **kwargs):
                if request.full_url.startswith("https://gh-proxy.org/"):
                    return valid
                raise TimeoutError()
            with patch.object(updater.urllib.request, "urlopen", side_effect=fetch):
                result = upd.download_and_prepare_update(info)
            self.assertEqual(result["route_history"], ["gh-proxy.org"])
            self.assertTrue(valid.closed)
            for case in ("html", "partial", "insecure", "short"):
                resp = self._stream(req, b"xx" + body if case == "html" else body)
                if case == "partial":
                    resp.status = 206
                if case == "insecure":
                    resp.geturl = lambda: "http://example.test/download"
                if case == "short":
                    resp.headers["Content-Length"] = "20"
                with patch.object(updater.urllib.request, "urlopen", return_value=resp):
                    self.assertIsNone(updater._InstallerRace([req.full_url], None, 1).take())

    def test_transfer_rate_eta_uses_recent_bytes_and_resets_on_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            upd, info, body = self._race_fixture(tmp)
            info["package_bytes"] = len(body)
            events = []
            def transfer(urls, dest, expected, record):
                record(urls[0], "downloading", 0, 0)
                record(urls[0], "downloading", 1024, 0)
                record(urls[1], "downloading", 0, len(body))
                record(urls[1], "downloading", 512, len(body))
                dest.write_bytes(body)
                record(urls[1], "verifying", len(body), len(body))
                return updater.verify_file_sha256(dest, expected)
            with patch.object(upd, "_download_installer", side_effect=transfer), \
                    patch.object(updater.time, "monotonic", side_effect=iter(range(1, 100))):
                result = upd.download_and_prepare_update(info, on_progress=events.append)
            self.assertTrue(events[0]["selecting_route"])
            self.assertEqual(events[0]["total_bytes"], len(body))
            self.assertEqual(events[2]["bytes_per_second"], 1024)
            self.assertEqual(events[2]["eta_seconds"], (len(body) - 1) // 1024)
            self.assertEqual(events[3]["switch_count"], 1)
            self.assertEqual(events[3]["bytes_per_second"], 0)
            self.assertIsNone(events[3]["eta_seconds"])
            self.assertEqual(events[4]["bytes_per_second"], 512)
            self.assertEqual(events[4]["mirror_host"], updater.INSTALLER_MIRRORS[1])
            self.assertEqual(result["progress"]["stage"], "ready_to_restart")
            self.assertIsNone(result["progress"]["eta_seconds"])

    def test_verified_receipt_retry_is_account_bound_and_keeps_its_id(self):
        c = platform_client.PlatformClient(in_memory=True)
        data = dict(version="1.6.202", channel="stable", ready_to_restart=True, sha256="a"*64,
                    artifact_path="do-not-send", route_history=["platform"])
        c.queue_verified_download(data)
        self.assertEqual(c.pending_queue_size, 0)
        c._access_token = "synthetic"
        c._user = dict(id=123, role="recruiter")
        c._offline_mode = False
        c.queue_verified_download(dict(data, ready_to_restart=False))
        c.queue_verified_download(dict(data, channel="beta"))
        c.queue_verified_download(data)
        self.assertEqual(c.pending_queue_size, 1)
        with patch.object(c, "_request_json") as post:
            c._user["id"] = 321
            c.flush_retry_queue()
            post.assert_not_called()
            c._user["id"] = 123
            post.side_effect = platform_client.PlatformClientError("retry", retryable=True)
            c.flush_retry_queue()
            body = post.call_args.kwargs["body"]
            self.assertEqual(set(body), {"event_id", "version", "sha256"})
            post.side_effect = None
            c.flush_retry_queue(ignore_backoff=True)
            self.assertEqual(post.call_args.args, ("POST", "/desktop/updates/download-completed"))
            self.assertEqual(post.call_args.kwargs["body"], body)
            self.assertEqual(c.pending_queue_size, 0)

    def test_race_slow_replacement_restarts_cleanly_and_respects_remaining_time(self):
        self.assertFalse(updater._worth_switching(100, 120, 0, 10000))
        self.assertFalse(updater._worth_switching(100, 500, 9800, 10000))
        self.assertTrue(updater._worth_switching(100, 500, 200, 10000))
        with tempfile.TemporaryDirectory() as tmp:
            upd, info, body = self._race_fixture(tmp)
            url = info["download_url"]
            mirror = upd._alternate_installer_url(info)
            def candidate(src, data, rate):
                resp = self._stream(updater.urllib.request.Request(src), data)
                return updater._InstallerStream(src, resp, resp.read(128), len(data), rate)
            old = candidate(url, b"MZxx" + body[4:], 1)
            new = candidate(mirror, body, 10000000)
            import time
            read = old.response.read1
            def limited(n):
                time.sleep(.01)
                return read(512)
            old.response.read1 = limited
            with patch.object(updater, "_SLOW_WINDOW", .005), patch.object(updater, "_InstallerRace") as race:
                race.return_value.take.side_effect = [old, new]
                race.return_value.finished.return_value = True
                result = upd.download_and_prepare_update(info)
            self.assertEqual(result["route_history"], ["platform", "gh-proxy.com"])
            self.assertTrue(old.response.closed and new.response.closed)
            self.assertEqual(Path(result["artifact_path"]).read_bytes(), body)

    def test_slow_remembered_mirror_replaced_after_verified_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            upd, info, body = self._race_fixture(tmp)
            upd.updates_dir.mkdir(parents=True, exist_ok=True)
            upd._save_mirror("gh-proxy.org", 12000000)
            calls = []
            def fetch(req, **kwargs):
                calls.append(req.host)
                if req.host == "ghproxy.net":
                    return self._stream(req, body)
                if req.host != "gh-proxy.org":
                    raise TimeoutError()
                resp = self._stream(req, body)
                read = resp.read1
                def limited(n):
                    if resp.tell() >= updater._PROBE_BYTES:
                        updater.time.sleep(.015)
                        return read(1024)
                    return read(n)
                resp.read1 = limited
                return resp
            with patch.object(updater, "_SLOW_WINDOW", .01), patch.object(
                    updater.urllib.request, "urlopen", side_effect=fetch):
                result = upd.download_and_prepare_update(info)
            self.assertEqual(calls[0], "gh-proxy.org")
            self.assertEqual(result["route_history"], ["gh-proxy.org", "ghproxy.net"])
            self.assertEqual(upd._read_mirror()[0], "ghproxy.net")
            self.assertEqual(Path(result["artifact_path"]).read_bytes(), body)

    def test_manual_mirrors_fail_closed_and_clear_unreachable_preference(self):
        with tempfile.TemporaryDirectory() as tmp:
            upd, info, _ = self._race_fixture(tmp)
            upd.updates_dir.mkdir(parents=True, exist_ok=True)
            upd._save_mirror("ghproxy.net", 1000000)
            with patch.object(updater.urllib.request, "urlopen", side_effect=TimeoutError) as http:
                with self.assertRaises(updater.UpdateError) as err:
                    upd.download_and_prepare_update(info, use_alternate=True)
            self.assertEqual(err.exception.code, "download_failed")
            self.assertCountEqual([c.args[0].host for c in http.call_args_list], updater.INSTALLER_MIRRORS)
            self.assertEqual(upd._read_mirror(), (None, 0))

    def test_race_all_unavailable_retries_original_with_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            upd, info, body = self._race_fixture(tmp)
            with patch.object(updater.urllib.request, "urlopen", side_effect=TimeoutError), \
                    patch.object(upd, "_http_download", side_effect=lambda url, dest, *a: dest.write_bytes(body)) as dl:
                result = upd.download_and_prepare_update(info)
            self.assertEqual(result["route_history"], ["platform"])
            self.assertEqual(dl.call_args.args[0], info["download_url"])
            self.assertEqual(result["sha256"], info["sha256"])

    def test_alternate_download_uses_checked_digest_and_can_retry_primary(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            body = b"test release"
            digest = hashlib.sha256(body).hexdigest()
            primary = "https://platform.example.test/files/BossHostingDesktop-Setup-1.6.61-x64.exe"
            feed = dict(source="database", latest_version="1.6.61", channel="stable",
                        download_url=primary, sha256=digest)
            calls = []
            def download(url, dest, headers, timeout, callback):
                calls.append((url, dest, headers))
                dest.write_bytes(b"bad" if len(calls) == 1 else body)
                callback(len(body), len(body))
            upd = updater.DesktopUpdater(
                platform_base_url_getter=lambda: "https://platform.example.test",
                updates_dir=Path(tmp) / "updates", install_dir=Path(tmp) / "install",
                current_version="1.6.60", current_channel="stable", http_get_json=lambda *_: feed,
                http_download=download, http_get_text=lambda *_: "")
            info = upd.check_for_updates()
            self.assertTrue(info["alternate_download_available"])
            for invalid in (dict(target_channel="beta"), dict(latest_version="../1.6.61"),
                            dict(sha256=""), dict(download_url="https://example.test/other.exe"),
                            dict(install_mode="portable", portable_url="https://example.test/app.zip")):
                self.assertFalse(upd._alternate_installer_url({**info, **invalid}))
            with self.assertRaises(updater.UpdateError) as err:
                upd.download_and_prepare_update(dict(info, sha256=hashlib.sha256(b"bad").hexdigest()),
                                                use_alternate=True)
            self.assertEqual(err.exception.code, "sha256_mismatch")
            self.assertFalse(calls[0][1].exists())
            self.assertEqual(calls[0][0], "https://gh-proxy.com/https://github.com/agarcabin/"
                             "boss-hosting-desktop/releases/download/v1.6.61/BossHostingDesktop-Setup-1.6.61-x64.exe")
            self.assertNotIn("Authorization", calls[0][2])
            self.assertEqual(upd.download_and_prepare_update(info)["sha256"], digest)
            self.assertEqual(calls[1][0], primary)
            progress = []
            result = upd.download_and_prepare_update(info, use_alternate=True, on_progress=progress.append)
            self.assertTrue(result["ready_to_restart"])
            self.assertTrue(any(p.get("use_alternate") for p in progress))
            with upd._download_lock, self.assertRaises(updater.UpdateError) as err:
                upd.download_and_prepare_update(info)
            self.assertEqual(err.exception.code, "download_in_progress")

    @unittest.skipUnless(os.name == "nt", "Windows process flags")
    def test_installer_survives_host_exit_and_only_script_console_is_hidden(self):
        with patch.object(subprocess, "Popen") as launch:
            updater.DesktopUpdater._default_launch_detached(["installer.exe", "/UPDATE", "/P", "/R"])
            kw = launch.call_args.kwargs
            self.assertTrue(kw["creationflags"] & subprocess.CREATE_BREAKAWAY_FROM_JOB)
            self.assertFalse(kw["creationflags"] & subprocess.CREATE_NO_WINDOW)
            self.assertTrue(kw["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW)
            self.assertEqual(kw["startupinfo"].wShowWindow, 1)
            updater.DesktopUpdater._default_launch_detached(["cmd.exe", "/c", "update.cmd"])
            flags = launch.call_args.kwargs["creationflags"]
            self.assertTrue(flags & subprocess.CREATE_BREAKAWAY_FROM_JOB)
            self.assertTrue(flags & subprocess.CREATE_NO_WINDOW)

    def test_tampered_installer_and_failed_launch_do_not_request_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            upd, info, body = self._race_fixture(tmp)
            with patch.object(updater.urllib.request, "urlopen", side_effect=TimeoutError), \
                    patch.object(upd, "_http_download", side_effect=lambda url, dest, *a: dest.write_bytes(body)):
                ready = upd.download_and_prepare_update(info)
            path = Path(ready["artifact_path"])
            with patch.object(upd, "_process_launcher", side_effect=PermissionError()) as launch:
                path.write_bytes(b"tampered")
                with self.assertRaises(updater.UpdateError) as err:
                    upd.apply_prepared_update()
                self.assertEqual(err.exception.code, "sha256_mismatch")
                launch.assert_not_called()
                path.write_bytes(body)
                with self.assertRaises(updater.UpdateError) as err:
                    upd.apply_prepared_update()
                self.assertEqual(err.exception.code, "launch_update_failed")
                launch.assert_called_once_with([str(path), "/UPDATE", "/P", "/R"])

    def test_stable_never_probes_github_after_platform_response(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            def get_json(url, _headers, _timeout):
                calls.append(url)
                return {"source": "database", "latest_version": "1.6.32", "channel": "stable",
                        "download_url": "https://platform.example.test/files/setup.exe",
                        "sha256": "1" * 64}

            upd = updater.DesktopUpdater(
                platform_base_url_getter=lambda: "https://platform.example.test",
                updates_dir=Path(tmp) / "updates", install_dir=Path(tmp) / "install",
                current_version="1.6.31", current_channel="stable", http_get_json=get_json,
            )
            self.assertTrue(upd.check_for_updates()["has_update"])
            self.assertEqual(len(calls), 1)
            self.assertIn("/api/v1/desktop/updates/latest", calls[0])

    def test_platform_legacy_v010_ignored_and_github_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Case A: Platform returns legacy v0.1.0 and GitHub only has v0.1.0 -> up_to_date!
            def mock_get_json_only_legacy(url, _headers, _timeout):
                if "/api/v1/desktop/updates/latest" in url:
                    return {
                        "has_update": True,
                        "current_version": "0.0.1",
                        "latest_version": "0.1.0",
                        "channel": "stable",
                        "published_at": "2026-12-10T10:09:08Z",
                        "sha256": "a78303fe2ade772d4c70b908d2e8fc888a6db82aff44284511793f62282062c5",
                        "source": "github_releases",
                    }
                return [
                    {
                        "tag_name": "v0.1.0",
                        "draft": False,
                        "prerelease": False,
                        "published_at": "2026-12-10T10:09:08Z",
                        "assets": [],
                    }
                ]

            upd = updater.DesktopUpdater(
                platform_base_url_getter=lambda: "https://platform.example.test",
                updates_dir=Path(tmp) / "updates",
                install_dir=Path(tmp) / "install",
                current_version="0.0.1",
                current_channel="stable",
                http_get_json=mock_get_json_only_legacy,
            )
            res = upd.check_for_updates(check_beta_updates=False)
            self.assertTrue(res["ok"])
            self.assertFalse(res["has_update"])
            self.assertEqual(res["ignored_legacy_version"], "0.1.0")
            self.assertEqual(res["status"], "up_to_date")

            # Case B: Platform unreachable -> falls back to GitHub Releases and finds v0.0.2-beta.1 when beta enabled
            requests = []
            def mock_get_json_fallback(url, _headers, _timeout):
                requests.append(url)
                if "/api/v1/desktop/updates/latest" in url:
                    raise OSError("network_down")
                return [
                    {
                        "tag_name": "v0.1.0",
                        "draft": False,
                        "prerelease": False,
                        "published_at": "2026-12-10T10:09:08Z",
                        "assets": [],
                    },
                    {
                        "tag_name": "v0.0.2-beta.1",
                        "draft": False,
                        "prerelease": True,
                        "published_at": "2026-12-12T10:00:00Z",
                        "body": "Beta test build",
                        "assets": [
                            {
                                "name": "BossHostingDesktop-0.0.2-beta.1-win64-portable.zip",
                                "browser_download_url": "https://example.test/portable.zip",
                            },
                            {
                                "name": "BossHostingDesktop-0.0.2-beta.1-win64-portable.zip.sha256",
                                "browser_download_url": "https://example.test/portable.zip.sha256",
                            },
                        ],
                    },
                ]

            upd2 = updater.DesktopUpdater(
                platform_base_url_getter=lambda: "https://platform.example.test",
                updates_dir=Path(tmp) / "updates2",
                install_dir=Path(tmp) / "install",
                current_version="0.0.1",
                current_channel="stable",
                http_get_json=mock_get_json_fallback,
            )
            stable_res = upd2.check_for_updates(check_beta_updates=False)
            self.assertFalse(stable_res["has_update"])
            self.assertFalse(stable_res["ok"])
            self.assertEqual(len(requests), 1)
            beta_res = upd2.check_for_updates(check_beta_updates=True)
            self.assertTrue(beta_res["has_update"])
            self.assertEqual(beta_res["latest_version"], "0.0.2-beta.1")
            self.assertEqual(beta_res["target_channel"], "beta")
            self.assertEqual(beta_res["source"], "github_releases")

    def test_download_sha256_verify_portable_hot_swap_script_and_tamper_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install_dir = root / "portable"
            (install_dir / "engine" / "hosting_sidecar").mkdir(parents=True)
            (install_dir / "engine" / "hosting_sidecar" / "server.py").write_text("# old", encoding="utf-8")
            (install_dir / "boss-hosting-desktop.exe").write_bytes(b"OLD-EXE")
            (install_dir / "runtime" / "python").mkdir(parents=True)
            (install_dir / "runtime" / "python" / "python.exe").write_bytes(b"PY")

            # Build valid portable zip in memory
            buf = io.BytesIO()
            with ZipFile(buf, "w") as zf:
                zf.writestr("boss-hosting-desktop.exe", b"NEW-EXE-0.0.1")
                zf.writestr("engine/hosting_sidecar/server.py", "# new")
                zf.writestr("engine/version.json", json.dumps({"version": "0.0.1", "channel": "stable"}))
            zip_bytes = buf.getvalue()
            good_sha = hashlib.sha256(zip_bytes).hexdigest()

            def fake_get_json(url, _headers, _timeout):
                return {
                    "has_update": True,
                    "latest_version": "0.0.1",
                    "channel": "stable",
                    "epoch": 2,
                    "published_at": "2026-12-15T10:00:00Z",
                    "portable_url": "https://example.test/BossHostingDesktop-0.0.1-win64-portable.zip",
                    "download_url": "https://example.test/BossHostingDesktop-Setup-0.0.1-x64.exe",
                    "sha256": good_sha,
                    "release_notes": "Bugfixes",
                }

            def fake_download(_url, dest: Path, _headers, _timeout, on_prog):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zip_bytes)
                if on_prog:
                    on_prog(len(zip_bytes), len(zip_bytes))

            launched_cmds: list[list[str]] = []
            upd = updater.DesktopUpdater(
                platform_base_url_getter=lambda: "https://platform.example.test",
                updates_dir=root / "updates",
                install_dir=install_dir,
                current_version="0.0.1-beta.20",
                http_get_json=fake_get_json,
                http_get_text=lambda *_a: f"{good_sha}  BossHostingDesktop-0.0.1-win64-portable.zip",
                http_download=fake_download,
                process_launcher=lambda cmd: launched_cmds.append(cmd),
            )

            check_res = upd.check_for_updates(check_beta_updates=False)
            self.assertTrue(check_res["has_update"])
            self.assertEqual(check_res["install_mode"], "portable")

            prep = upd.download_and_prepare_update(check_res, wait_pids=[99999])
            self.assertTrue(prep["ok"])
            self.assertTrue(prep["ready_to_restart"])
            self.assertEqual(prep["sha256"], good_sha)
            ps1_path = Path(prep["apply_ps1_path"])
            cmd_path = Path(prep["apply_cmd_path"])
            self.assertTrue(ps1_path.is_file())
            self.assertTrue(cmd_path.is_file())
            ps1_text = ps1_path.read_text(encoding="utf-8")
            self.assertIn("runtime/ preserved", ps1_text)
            self.assertIn("boss-hosting-desktop.exe", ps1_text)
            self.assertIn("99999", ps1_text)

            apply_res = upd.apply_prepared_update(launch=True)
            self.assertTrue(apply_res["ok"])
            self.assertTrue(apply_res["launched"])
            self.assertTrue(apply_res["restart_required"])
            self.assertEqual(len(launched_cmds), 1)
            self.assertEqual(launched_cmds[0][0], "cmd.exe")

            # Tampered SHA-256 MUST fail and delete corrupt artifact!
            bad_upd = updater.DesktopUpdater(
                platform_base_url_getter=lambda: "https://platform.example.test",
                updates_dir=root / "updates_bad",
                install_dir=install_dir,
                current_version="0.0.1-beta.20",
                http_get_json=fake_get_json,
                http_get_text=lambda *_a: "0" * 64,
                http_download=fake_download,
            )
            with self.assertRaises(updater.UpdateError) as ctx:
                bad_upd.download_and_prepare_update(check_res)
            self.assertEqual(ctx.exception.code, "sha256_mismatch")
            bad_zip = root / "updates_bad" / "0.0.1" / "BossHostingDesktop-0.0.1-win64-portable.zip"
            self.assertFalse(bad_zip.exists())

    def test_zip_slip_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            zpath = Path(tmp) / "evil.zip"
            with ZipFile(zpath, "w") as zf:
                zf.writestr("../escape.txt", b"bad")
            with self.assertRaises(updater.UpdateError) as ctx:
                updater.safe_extract_zip(zpath, Path(tmp) / "out")
            self.assertEqual(ctx.exception.code, "unsafe_zip_entry")

    def test_sidecar_self_check_auto_downloads_update_and_respects_beta_setting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install_dir = root / "portable"
            (install_dir / "engine" / "hosting_sidecar").mkdir(parents=True)
            (install_dir / "engine" / "hosting_sidecar" / "server.py").write_text("# old", encoding="utf-8")
            (install_dir / "boss-hosting-desktop.exe").write_bytes(b"OLD")

            buf = io.BytesIO()
            with ZipFile(buf, "w") as zf:
                zf.writestr("boss-hosting-desktop.exe", b"NEW")
                zf.writestr("engine/hosting_sidecar/server.py", "# new")
                zf.writestr("engine/version.json", json.dumps({"version": "0.0.1", "channel": "stable"}))
            zip_bytes = buf.getvalue()
            good_sha = hashlib.sha256(zip_bytes).hexdigest()

            seen_queries: list[str] = []

            def fake_get_json(url, _headers, _timeout):
                seen_queries.append(url)
                return {
                    "has_update": True,
                    "latest_version": "0.0.1",
                    "channel": "stable",
                    "epoch": 2,
                    "published_at": "2026-12-15T10:00:00Z",
                    "portable_url": "https://example.test/BossHostingDesktop-0.0.1-win64-portable.zip",
                    "sha256": good_sha,
                }

            upd = updater.DesktopUpdater(
                platform_base_url_getter=lambda: "https://platform.example.test",
                updates_dir=root / "updates",
                install_dir=install_dir,
                current_version="0.0.1-beta.20",
                http_get_json=fake_get_json,
                http_get_text=lambda *_a: good_sha,
                http_download=lambda _u, dest, _h, _t, prog: (dest.write_bytes(zip_bytes), prog(len(zip_bytes), len(zip_bytes))),
            )

            provider = config_provider.LocalDesktopConfigProvider(
                configs_root=root / "configs",
                settings_file=root / "settings.json",
                secrets_store=secrets_dpapi.SecretsStore(root / "secrets.dpapi", in_memory=True),
            )
            plat = platform_client.PlatformClient(in_memory=True)
            err_rep = error_reporter.ErrorReporter(queue_path=root / "err_queue.json")
            srv = sidecar_server.SidecarServer(
                bearer_token="a" * 64,
                provider=provider,
                boss_adapter=_FakeBoss(),
                db_path=root / "ledger.sqlite3",
                reply_db_path=root / "reply.sqlite3",
                platform_client=plat,
                updater=upd,
                error_reporter=err_rep,
            )

            # Default config follows installed channel (beta builds default check_beta_updates=True;
            # user can explicitly toggle it off to query stable channel).
            installed_ch = updater.load_installed_version_info().get("channel")
            cfg = srv.dispatch("config.get", {})
            self.assertEqual(cfg["behavior"]["check_beta_updates"], installed_ch == "beta")

            # Explicitly disabling beta updates persists and queries channel=stable
            saved_stable = srv.dispatch("config.save", {"behavior": {"check_beta_updates": False}})
            self.assertFalse(saved_stable["behavior"]["check_beta_updates"])

            # system.self_check schedules non-blocking update check on stable channel and downloads & stages 0.0.1!
            sc = srv.dispatch("system.self_check", {"include_screenshot": False, "fetch_jobs": False})
            self.assertTrue(sc.get("update_check_scheduled"))
            self.assertFalse(any(i["key"] == "desktop_update" for i in sc["items"]))
            if srv._bg_update_thread is not None:
                srv._bg_update_thread.join(timeout=5.0)
            self.assertTrue(any("channel=stable" in q for q in seen_queries))
            upd_status = srv.dispatch("updater.status", {})
            self.assertTrue((upd_status.get("prepared_update") or {}).get("ready_to_restart"))

            # Enabling check_beta_updates persists and switches channel=beta
            saved = srv.dispatch("config.save", {"behavior": {"check_beta_updates": True}})
            self.assertTrue(saved["behavior"]["check_beta_updates"])
            seen_queries.clear()
            srv.dispatch("updater.check", {"auto_download": False})
            self.assertTrue(any("channel=beta" in q for q in seen_queries))


@unittest.skipUnless(sys.platform == "win32", "executes the Windows portable update script")
class TestPortableUpdateScript(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="portable-host-fixture-")
        cls.addClassCleanup(tmp.cleanup)
        cls.hosts = Path(tmp.name)
        compiler = cls.hosts / "build.ps1"
        compiler.write_text(
            r"""
param($Directory, $CurrentVersion)
$ErrorActionPreference = 'Stop'
foreach ($release in 20, 23, 300) {
    $version = if ($release -eq 300) { $CurrentVersion } else { "0.0.2-beta.$release" }
    $source = @"
using System.Reflection;
[assembly: AssemblyInformationalVersion("$version")]
public static class PortableFixture$release {
    public static int Main(string[] args) {
        if (args.Length != 1 || args[0] != "--verify-installed-pair") return 17;
        string root = System.AppDomain.CurrentDomain.BaseDirectory;
        if (System.IO.Directory.GetCurrentDirectory() != root.TrimEnd((char)92)) return 18;
        if (!System.IO.File.Exists(System.IO.Path.Combine(root, "runtime/python/python.exe"))) return 1;
        string module = System.IO.File.ReadAllText(System.IO.Path.Combine(root, "engine/hosting_sidecar/server.py"));
        if (module == "hang") System.Threading.Thread.Sleep(60000);
        return module == "new" ? 0 : 1;
    }
}
"@
    Add-Type -TypeDefinition $source -OutputType ConsoleApplication -OutputAssembly (Join-Path $Directory "$release.exe")
}
""", encoding="utf-8",
        )
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(compiler), str(cls.hosts), updater.APP_VERSION],
            check=True, capture_output=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW,
        )

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="portable-update-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.install = self.root / "便携 [fixture]"
        self.source = self.root / "package-source"
        self.exe = self.install / "boss-hosting-desktop.exe"
        self.engine = self.install / "engine" / "hosting_sidecar" / "server.py"
        self.work = self.install / ".portable-update"
        for directory, version, revision in ((self.install, "old", 20), (self.source, "new", 23)):
            sidecar = directory / "engine" / "hosting_sidecar" / "server.py"
            sidecar.parent.mkdir(parents=True)
            sidecar.write_text(version, encoding="utf-8")
            release = f"0.0.2-beta.{revision}"
            self.write_release_fixture(directory, release, revision)
        self.runtime = self.install / "runtime" / "python" / "python.exe"
        self.runtime.parent.mkdir(parents=True)
        self.runtime.write_bytes(b"runtime")
        new_runtime = self.source / "runtime/python/python.exe"
        new_runtime.parent.mkdir(parents=True)
        new_runtime.write_bytes(b"new-runtime")
        self.config = self.install / "settings.json"
        self.config.write_bytes(b"settings")
        self.package = self.root / "package.zip"
        self.package.write_bytes(b"retained artifact")
        self.generate_script()
        self.launched = self.root / "launched.txt"

    def write_release_fixture(self, directory: Path, release: str, host_id: int) -> None:
        (directory / "engine/version.json").write_text(json.dumps({
            "name": "boss-hosting-desktop", "version": release, "epoch": 2,
            "channel": updater.infer_release_channel(release),
        }), encoding="utf-8-sig")
        (directory / "engine/updater.py").write_text(f'APP_VERSION = "{release}"\n', encoding="utf-8")
        shutil.copyfile(self.hosts / f"{host_id}.exe", directory / self.exe.name)

    def build_archive(self) -> Path:
        work = Path(tempfile.mkdtemp(dir=self.root))
        archive = work / "release.zip"
        with ZipFile(archive, "w") as package:
            for path in self.source.rglob("*"):
                if path.is_file():
                    package.write(path, path.relative_to(self.source))
        return archive

    def generate_script(self, *, timeout_ms: int = 15000) -> None:
        archive = self.build_archive()
        self.staged = archive.parent / "staged"
        with patch.object(updater, "PAIR_PREFLIGHT_TIMEOUT_MS", timeout_ms):
            scripts = updater.generate_portable_apply_scripts(
                staged_dir=self.staged, install_dir=self.install, target_version="0.0.2-beta.23",
                archive=archive, trusted_sha256=updater.compute_file_sha256(archive),
            )
        self.script = Path(scripts["ps1_path"])
        self.command = Path(scripts["cmd_path"])
        self.log = Path(scripts["log_path"])

    def apply(self, fault: str = "") -> subprocess.CompletedProcess:
        # Execute the generated script with real filesystem operations. Intercept only
        # the selected fault and record the relaunch instead of starting an app.
        wrapper = self.root / "run.ps1"
        wrapper.write_text(
            r"""
param($ApplyScript, $TargetExe, $LaunchLog, $Fault, $StagedEngine)
$ErrorActionPreference = 'Stop'
if ($Fault -eq 'hash-command-unavailable') {
    function Throw-UnavailableFileHash { throw 'Get-FileHash is unavailable in this session' }
    Set-Alias -Name Get-FileHash -Value Throw-UnavailableFileHash
}
function Start-Process($FilePath, $WorkingDirectory) {
    if ($FilePath -ne $TargetExe -or $WorkingDirectory -ne (Split-Path -Parent $TargetExe)) {
        throw 'Unexpected portable launch location'
    }
    $workspace = Join-Path $WorkingDirectory '.portable-update'
    foreach ($name in 'pending', 'RECOVERY.txt') {
        if (Test-Path -LiteralPath (Join-Path $workspace $name)) {
            throw "Unexpected launch with $name marker present"
        }
    }
    if ($Fault -eq 'launch-locked') {
        $script:fileLock = [IO.File]::Open($TargetExe, 'Open', 'Read', 'Read')
        throw 'injected relaunch failure with locked new host'
    }
    if ($Fault -eq 'launch') { throw 'injected relaunch failure' }
    Set-Content -LiteralPath $LaunchLog -Value $FilePath -Encoding UTF8
}
function Copy-Item {
    [CmdletBinding()]
    param([string]$LiteralPath, [string]$Destination, [switch]$Recurse, [switch]$Force)
    if ($Fault -eq 'stage-engine' -and $Destination.EndsWith('next-engine')) {
        [IO.Directory]::CreateDirectory($Destination) | Out-Null
        [IO.File]::WriteAllText((Join-Path $Destination 'partial'), 'partial')
        throw 'injected engine copy failure'
    }
    Microsoft.PowerShell.Management\Copy-Item @PSBoundParameters
}
$fileLock = $null
try {
    if ($Fault -eq 'locked') {
        $fileLock = [IO.File]::Open($TargetExe, 'Open', 'Read', 'Read')
    }
    if ($Fault -eq 'old-engine-locked') {
        $fileLock = [IO.File]::Open((Join-Path (Split-Path -Parent $TargetExe) 'engine/version.json'), 'Open', 'Read', 'None')
    }
    if ($Fault -eq 'staged-engine-locked') {
        $fileLock = [IO.File]::Open($StagedEngine, 'Open', 'Read', 'None')
    }
    if ($Fault -eq 'update-locked') {
        $lock = Join-Path (Split-Path -Parent $TargetExe) '.portable-update.lock'
        $fileLock = [IO.File]::Open($lock, 'OpenOrCreate', 'ReadWrite', 'None')
    }
    & $ApplyScript
} finally {
    if ($fileLock) { $fileLock.Dispose() }
}
""", encoding="utf-8",
        )
        script = self.root / "instrumented.ps1"
        declaration = "function Move-PortableComponent($LiteralPath, $Destination) {"
        fault_injection = r"""
    $item = Split-Path -Leaf $LiteralPath
    if ($Fault -eq 'late-engine-lock' -and $item -eq 'engine') {
        $script:fileLock = [IO.File]::Open((Join-Path $LiteralPath 'version.json'), 'Open', 'Read', 'None')
    }
    if ($Fault -in 'publish-engine', 'restore-engine' -and $item -eq 'next-engine') {
        throw 'injected engine publish failure'
    }
    if ($Fault -eq 'restore-engine' -and $item -eq 'previous-engine') {
        throw 'injected engine restore failure'
    }
    if ($Fault -eq 'interrupt' -and $item -eq 'next-engine') { Stop-Process -Id $PID -Force }
"""
        script.write_text(self.script.read_text(encoding="utf-8-sig").replace(
            declaration, declaration + fault_injection
        ), encoding="utf-8-sig")
        return subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(wrapper), str(script), str(self.exe), str(self.launched), fault,
             str(self.staged / "engine/hosting_sidecar/server.py")],
            capture_output=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW,
        )

    def assert_pair(self, version: str) -> None:
        expected_host = self.hosts / "20.exe" if version == "old" else self.source / self.exe.name
        self.assertEqual(self.exe.read_bytes(), expected_host.read_bytes())
        self.assertEqual(self.engine.read_text(encoding="utf-8"), version)
        self.assertEqual(self.runtime.read_bytes(), b"runtime")
        self.assertEqual(self.config.read_bytes(), b"settings")
        self.assertEqual(self.package.read_bytes(), b"retained artifact")

    def assert_success(self, fault: str = "") -> None:
        result = self.apply(fault)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_pair("new")
        self.assert_relaunch_target(self.exe)
        self.assertFalse(self.work.exists())

    def assert_relaunch_target(self, expected: Path) -> None:
        launched = Path(self.launched.read_text(encoding="utf-8-sig").strip())
        self.assertTrue(launched.is_absolute(), launched)
        self.assertTrue(launched.is_file(), launched)
        # Resolve existing paths to expand Windows 8.3 aliases while still
        # requiring the exact installed location (even for hard links).
        self.assertEqual(launched.resolve(strict=True), expected.resolve(strict=True))

    def test_success_preserves_fixed_path_runtime_configuration_and_package(self) -> None:
        self.assert_success()

    def test_installed_version_lock_and_interrupted_commit(self) -> None:
        self.assertNotEqual(self.apply("old-engine-locked").returncode, 0)
        self.assert_pair("old")
        self.assertFalse((self.work / "pending").exists())
        self.assertNotEqual(self.apply("interrupt").returncode, 0)
        self.assertTrue((self.work / "previous-engine/version.json").is_file())
        self.assert_success()
        self.assert_success()
        backups = list(self.install.glob(".portable-backup-*/previous.exe"))
        self.assertTrue(any(path.read_bytes() == (self.hosts / "20.exe").read_bytes()
                            and (path.parent / "previous-engine/hosting_sidecar/server.py").read_bytes() == b"old"
                            for path in backups))

    def test_lock_acquired_after_old_host_rename_never_splits_engine(self) -> None:
        old_files = {p.relative_to(self.install / "engine"): p.read_bytes()
                     for p in (self.install / "engine").rglob("*") if p.is_file()}
        self.assertNotEqual(self.apply("late-engine-lock").returncode, 0)
        self.assertTrue((self.work / "pending").is_file())
        self.assertFalse((self.work / "previous-engine").exists())
        self.assertEqual({p.relative_to(self.install / "engine"): p.read_bytes()
                          for p in (self.install / "engine").rglob("*") if p.is_file()}, old_files)
        self.assert_success()

    def test_relaunch_target_accepts_windows_path_alias(self) -> None:
        self.assert_success()
        long_path = self.exe.resolve(strict=True)
        buffer = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetShortPathNameW(str(long_path), buffer, len(buffer))
        self.assertTrue(0 < length < len(buffer), long_path)
        alias = buffer.value
        if alias == str(long_path):
            # Volumes without short names still have the extended DOS spelling.
            alias = "\\\\?\\" + str(long_path)
        self.assertNotEqual(str(long_path), alias)
        self.assert_relaunch_target(Path(alias))

    def test_installed_mismatch_refuses_swap_and_preserves_both_components(self) -> None:
        shutil.copyfile(self.hosts / "23.exe", self.exe)
        result = self.apply()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.exe.read_bytes(), (self.hosts / "23.exe").read_bytes())
        self.assertEqual(self.engine.read_bytes(), b"old")
        self.assertFalse(self.work.exists())
        self.assertFalse(self.launched.exists())

    def test_unknown_legacy_host_is_never_probed_with_a_new_switch(self) -> None:
        version = self.install / "engine/version.json"
        original = version.read_bytes()
        version.unlink()
        try:
            self.generate_script()
        finally:
            version.write_bytes(original)
        self.assertNotEqual(self.apply().returncode, 0)
        self.assertIn("Cannot establish the installed host version", self.log.read_text(encoding="utf-8-sig"))
        self.assert_pair("old")
        self.assertFalse(self.work.exists())

    def test_relaunch_target_rejects_wrong_location(self) -> None:
        wrong_install = self.source / self.exe.name
        shutil.copyfile(self.exe, wrong_install)
        hard_link = self.install / "other-host.exe"
        os.link(self.exe, hard_link)
        for wrong_target in (wrong_install, hard_link, self.install / "missing.exe"):
            with self.subTest(target=wrong_target):
                self.launched.write_text(str(wrong_target), encoding="utf-8-sig")
                with self.assertRaises(AssertionError):
                    self.assert_relaunch_target(self.exe)

    def test_update_succeeds_when_get_file_hash_is_unavailable(self) -> None:
        self.assert_success("hash-command-unavailable")
        self.assertIn("host pair preflight passed", self.log.read_text(encoding="utf-8-sig"))

    def test_preflight_passes_before_attempting_install_lock_and_can_retry(self) -> None:
        self.assertNotEqual(self.apply("update-locked").returncode, 0)
        self.assertIn("host pair preflight passed", self.log.read_text(encoding="utf-8-sig"))
        self.assertFalse(self.work.exists())
        self.assert_pair("old")
        self.assert_success()

    def test_recovery_marker_without_pending_is_preserved(self) -> None:
        self.work.mkdir()
        marker = self.work / "RECOVERY.txt"
        marker.write_bytes(b"recovery material")
        backup = self.work / "previous.exe"
        backup.write_bytes(b"backup host")
        self.assertNotEqual(self.apply().returncode, 0)
        self.assertEqual(marker.read_bytes(), b"recovery material")
        self.assertEqual(backup.read_bytes(), b"backup host")
        self.assert_pair("old")
        self.assertFalse(self.launched.exists())

    def test_preflight_timeout_preserves_recovery_and_retry_finishes(self) -> None:
        self.assertNotEqual(self.apply("restore-engine").returncode, 0)
        self.assertIn("injected engine restore failure", self.log.read_text(encoding="utf-8-sig"))
        material = ["pending", "RECOVERY.txt", "previous.exe", "previous-engine/hosting_sidecar/server.py"]
        saved = [(self.work / name).read_bytes() for name in material]
        module = self.source / "engine/hosting_sidecar/server.py"
        module.write_text("hang", encoding="utf-8")
        self.generate_script(timeout_ms=500)
        self.assertNotEqual(self.apply().returncode, 0)
        self.assertIn("preflight timed out", self.log.read_text(encoding="utf-8-sig"))
        self.assertEqual([(self.work / name).read_bytes() for name in material], saved)
        self.assertFalse(self.exe.exists())
        self.assertFalse(self.launched.exists())
        module.write_text("new", encoding="utf-8")
        self.generate_script()
        self.assert_success()

    def test_automatic_portable_preflight_requires_official_digest_and_good_pair(self) -> None:
        version = "0.0.2-beta.23"
        name = f"BossHostingDesktop-{version}-win64-portable.zip"
        digest_url = f"https://github.com/{updater.DEFAULT_GITHUB_REPO}/releases/download/v{version}/{name}.sha256"
        module = self.source / "engine/hosting_sidecar/server.py"
        module.write_text("corrupt", encoding="utf-8")
        archive = self.build_archive()
        official_digest = "0" * 64

        def get_text(url, *_args):
            self.assertEqual(url, digest_url)
            return f"{official_digest}  {name}"

        client = updater.DesktopUpdater(
            install_dir=self.install, updates_dir=self.root / "downloads", current_version="0.0.2-beta.20",
            http_get_text=get_text, http_download=lambda _url, dest, *_: shutil.copyfile(archive, dest),
        )
        info = {
            "has_update": True, "latest_version": version, "portable_url": "https://example.test/mirror.zip",
            "portable_sha256_url": "https://example.test/mirror.zip.sha256",
            "sha256": updater.compute_file_sha256(archive),
        }
        with self.assertRaisesRegex(updater.UpdateError, "SHA-256"):
            client.download_and_prepare_update(info, wait_pids=[])
        self.assert_pair("old")

        def prepare_and_use_script():
            prepared = client.download_and_prepare_update(info, wait_pids=[])
            self.script = Path(prepared["apply_ps1_path"])
            self.staged = Path(prepared["staged_dir"])
            self.log = Path(prepared["apply_log_path"])

        official_digest = updater.compute_file_sha256(archive)
        prepare_and_use_script()
        self.assertNotEqual(self.apply().returncode, 0)
        self.assertIn("preflight rejected the staged payload (exit 1)", self.log.read_text(encoding="utf-8-sig"))
        self.assert_pair("old")
        self.assertFalse(self.work.exists())
        failed_stage = self.staged
        module.write_text("new", encoding="utf-8")
        archive = self.build_archive()
        official_digest = updater.compute_file_sha256(archive)
        prepare_and_use_script()
        self.assertNotEqual(self.staged, failed_stage)
        self.assertTrue(failed_stage.is_dir())
        self.assert_success()

    def test_locked_executable_leaves_old_pair_and_retry_succeeds(self) -> None:
        self.assertNotEqual(self.apply("locked").returncode, 0)
        self.assert_pair("old")
        self.assertFalse(self.launched.exists())
        self.assert_success()

    def test_engine_copy_failure_keeps_old_pair_and_retry_succeeds(self) -> None:
        self.assertNotEqual(self.apply("stage-engine").returncode, 0)
        self.assert_pair("old")
        self.assertFalse(self.launched.exists())
        self.assert_success()

    def test_first_migration_with_staged_engine_lock_preserves_old_pair_and_retries(self) -> None:
        self.write_release_fixture(self.source, updater.APP_VERSION, 300)
        archive = self.build_archive()
        checksum = updater.compute_file_sha256(archive)
        work_dir = self.root / "migration"
        fixture = (
            f"import sys; sys.path.insert(0, {str(ENGINE)!r}); import updater; "
            f"updater.DesktopUpdater._default_http_get_text = lambda *_: "
            f"'{checksum}  BossHostingDesktop-{updater.APP_VERSION}-win64-portable.zip'; "
            "from prepare_portable_migration import main; main()"
        )
        command = [
            sys.executable, "-E", "-s", "-c", fixture,
            "--archive", str(archive), "--install-dir", str(self.install), "--work-dir", str(work_dir),
        ]
        rejected = subprocess.run([*command, "--sha256", "0" * 64], capture_output=True, timeout=15)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertFalse(work_dir.exists())
        unofficial = command.copy()
        unofficial[4] = fixture.replace(checksum, "0" * 64)
        rejected = subprocess.run([*unofficial, "--sha256", checksum], capture_output=True, timeout=15)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn(b"does not match the official release", rejected.stderr)
        self.assertFalse(work_dir.exists())
        subprocess.run([*command, "--sha256", checksum], check=True, capture_output=True, timeout=15)
        self.staged = work_dir / "staged"
        self.script = work_dir / self.script.name
        self.assertNotEqual(self.apply("staged-engine-locked").returncode, 0)
        self.assert_pair("old")
        self.assertFalse(self.launched.exists())
        self.assert_success()
        self.assertEqual(updater.compute_file_sha256(archive), checksum)

    def test_matching_hashes_reject_wrong_host_or_engine_prerelease(self) -> None:
        for relative in (self.exe.name, "engine/version.json", "engine/updater.py"):
            with self.subTest(component=relative):
                path = self.source / relative
                original = path.read_bytes()
                shutil.copyfile(self.install / relative, path)
                self.generate_script()
                self.assertNotEqual(self.apply().returncode, 0)
                self.assert_pair("old")
                self.assertFalse(self.launched.exists())
                self.assertFalse((self.work / "pending").exists())
                self.assertIn("component version mismatch", self.log.read_text(encoding="utf-8-sig"))
                path.write_bytes(original)
        self.generate_script()
        self.assert_success()

    def test_engine_hash_checked_before_moving_old_pair(self) -> None:
        (self.staged / "engine" / "hosting_sidecar" / "server.py").write_text("changed", encoding="utf-8")
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", str(self.command)],
            capture_output=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("payload hash mismatch", self.log.read_text(encoding="utf-8-sig"))
        self.assert_pair("old")
        self.assertFalse(self.launched.exists())

    def test_engine_publish_failure_restores_old_pair(self) -> None:
        self.assertNotEqual(self.apply("publish-engine").returncode, 0)
        self.assert_pair("old")
        self.assertFalse(self.launched.exists())
        self.assertIn("Restored the previous executable and engine", self.log.read_text(encoding="utf-8-sig"))
        self.assert_success()

    def test_relaunch_failure_restores_old_pair(self) -> None:
        self.assertNotEqual(self.apply("launch").returncode, 0)
        self.assert_pair("old")
        self.assertFalse(self.launched.exists())
        self.assert_success()

    def test_recovery_failure_keeps_backups_disables_launch_and_allows_retry(self) -> None:
        self.assertNotEqual(self.apply("restore-engine").returncode, 0)
        self.assertFalse(self.exe.exists())
        self.assertFalse(self.launched.exists())
        self.assertTrue((self.work / "pending").is_file())
        self.assertEqual((self.work / "previous.exe").read_bytes(), (self.hosts / "20.exe").read_bytes())
        previous = self.work / "previous-engine" / "hosting_sidecar" / "server.py"
        self.assertEqual(previous.read_bytes(), b"old")
        self.assertIn("Do not start the app", (self.work / "RECOVERY.txt").read_text(encoding="utf-8-sig"))
        self.assert_success()

    def test_launch_failure_with_locked_new_host_keeps_evidence_and_retries(self) -> None:
        self.assertNotEqual(self.apply("launch-locked").returncode, 0)
        self.assert_pair("new")
        self.assertFalse(self.launched.exists())
        self.assertTrue((self.work / "pending").is_file())
        recovery = self.work / "RECOVERY.txt"
        self.assertIn("Do not start the app", recovery.read_text(encoding="utf-8-sig"))
        self.assertEqual((self.work / "previous.exe").read_bytes(), (self.hosts / "20.exe").read_bytes())
        self.assertEqual((self.work / "previous-engine/hosting_sidecar/server.py").read_bytes(), b"old")
        self.assert_success()
        self.assertIn("injected relaunch failure with locked new host", self.log.read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
