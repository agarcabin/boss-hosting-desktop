"""Unit tests for dual-channel auto-updater, anti-v0.1.0 rollback guard, SHA-256 & hot-swap scripts."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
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
            def mock_get_json_fallback(url, _headers, _timeout):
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
                zf.writestr("boss-hosting-desktop.exe", b"NEW-EXE-0.0.2")
                zf.writestr("engine/version.json", json.dumps({"version": "0.0.2", "channel": "stable"}))
            zip_bytes = buf.getvalue()
            good_sha = hashlib.sha256(zip_bytes).hexdigest()

            def fake_get_json(url, _headers, _timeout):
                return {
                    "has_update": True,
                    "latest_version": "0.0.2",
                    "channel": "stable",
                    "epoch": 2,
                    "published_at": "2026-12-15T10:00:00Z",
                    "portable_url": "https://example.test/BossHostingDesktop-0.0.2-win64-portable.zip",
                    "download_url": "https://example.test/BossHostingDesktop-Setup-0.0.2-x64.exe",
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
                current_version="0.0.1",
                http_get_json=fake_get_json,
                http_get_text=lambda *_a: f"{good_sha}  BossHostingDesktop-0.0.2-win64-portable.zip",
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
                current_version="0.0.1",
                http_get_json=fake_get_json,
                http_get_text=lambda *_a: "0" * 64,
                http_download=fake_download,
            )
            with self.assertRaises(updater.UpdateError) as ctx:
                bad_upd.download_and_prepare_update(check_res)
            self.assertEqual(ctx.exception.code, "sha256_mismatch")
            bad_zip = root / "updates_bad" / "0.0.2" / "BossHostingDesktop-0.0.2-win64-portable.zip"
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
                zf.writestr("engine/version.json", json.dumps({"version": "0.0.2", "channel": "stable"}))
            zip_bytes = buf.getvalue()
            good_sha = hashlib.sha256(zip_bytes).hexdigest()

            seen_queries: list[str] = []

            def fake_get_json(url, _headers, _timeout):
                seen_queries.append(url)
                return {
                    "has_update": True,
                    "latest_version": "0.0.2",
                    "channel": "stable",
                    "epoch": 2,
                    "published_at": "2026-12-15T10:00:00Z",
                    "portable_url": "https://example.test/BossHostingDesktop-0.0.2-win64-portable.zip",
                    "sha256": good_sha,
                }

            upd = updater.DesktopUpdater(
                platform_base_url_getter=lambda: "https://platform.example.test",
                updates_dir=root / "updates",
                install_dir=install_dir,
                current_version="0.0.1",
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

            # system.self_check automatically checks stable channel and downloads & stages 0.0.2!
            sc = srv.dispatch("system.self_check", {"include_screenshot": False, "fetch_jobs": False})
            self.assertTrue(any("channel=stable" in q for q in seen_queries))
            self.assertTrue(sc["update_check"]["ready_to_restart"])
            upd_item = next(i for i in sc["items"] if i["key"] == "desktop_update")
            self.assertEqual(upd_item["action"], "apply_update")

            # Enabling check_beta_updates persists and switches channel=beta
            saved = srv.dispatch("config.save", {"behavior": {"check_beta_updates": True}})
            self.assertTrue(saved["behavior"]["check_beta_updates"])
            seen_queries.clear()
            srv.dispatch("updater.check", {"auto_download": False})
            self.assertTrue(any("channel=beta" in q for q in seen_queries))


if __name__ == "__main__":
    unittest.main()
