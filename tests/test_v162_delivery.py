import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import job_paging
import updater


class DeliveryTests(unittest.TestCase):
    def test_retry_only_timeouts(self):
        success = {"ok": True, "jobs": [{"title": "A"}]}
        timeout = subprocess.TimeoutExpired("reader", 60)
        read = Mock(side_effect=[timeout, {"paging": {"reason": "time"}}, timeout, success])
        self.assertEqual(job_paging.fetch_with_retries(read, confirm=True), success)
        self.assertEqual(read.call_count, 4)
        read = Mock(side_effect=timeout)
        self.assertEqual(job_paging.fetch_with_retries(read)["code"], "fetch_timeout")
        self.assertEqual(read.call_count, 4)
        read = Mock(return_value={"ok": False, "code": "boss_login_required"})
        job_paging.fetch_with_retries(read)
        self.assertEqual(read.call_count, 1)

    def test_worker_has_hard_limit(self):
        with patch("job_paging.subprocess.run", side_effect=subprocess.TimeoutExpired("reader", 60)) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                job_paging.isolated_fetch(allow_navigation=True, include_closed=False)
            self.assertEqual(run.call_args.kwargs["timeout"], 60)

    def test_stable_digest_mirrors_and_update_command(self):
        name = "招呼托管平台-Setup-1.6.3-x64.exe"
        url = f"https://github.com/{updater.DEFAULT_GITHUB_REPO}/releases/download/v1.6.3/setup.exe"
        content = b"test-only"
        asset = dict(name=name, browser_download_url=url, digest="sha256:" + hashlib.sha256(content).hexdigest())
        def feed(endpoint, headers, timeout):
            if "api.github.com" not in endpoint:
                return {"has_update": False}
            return [dict(tag_name="v2.0.0-beta.1", assets=[asset]),
                    dict(tag_name="v1.7.0", prerelease=True, assets=[asset]),
                    dict(tag_name="v1.6.3", assets=[asset])]
        routes = []
        def download(src, dest, headers, timeout, progress):
            routes.append(src)
            if src == url:
                raise OSError()
            dest.write_bytes(b"wrong" if len(routes) == 2 else content)
        with tempfile.TemporaryDirectory() as tmp:
            client = updater.DesktopUpdater(current_version="1.6.2", current_channel="stable",
                platform_base_url_getter=lambda: "https://example.invalid", install_dir=Path(tmp),
                updates_dir=Path(tmp)/"updates", http_get_json=feed, http_download=download)
            # Stable must respect the platform's empty catalog. Exercise the
            # GitHub asset and mirror logic separately, without enabling a bypass.
            self.assertFalse(client.check_for_updates()["has_update"])
            info = client._query_github_releases_fallback("stable")
            self.assertEqual(info["latest_version"], "1.6.3")
            self.assertTrue(client.download_and_prepare_update(info)["ready_to_restart"])
            self.assertEqual(len(routes), 3)
            self.assertEqual(client.apply_prepared_update(launch=False)["command"][1:], ["/UPDATE", "/P", "/R"])
