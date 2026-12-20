"""0.3.1-beta.21 regression tests:
1) run.resolve_pending_receipt (sent & not_sent paths), system.health/run.status/run.pending_receipts
   exposure, structured greeting_receipt_pending error data, and unblocking run.start/run.resume.
2) Full-repo version alignment for 0.3.1-beta.21 / app.manifest 0.3.1.21.
"""
from __future__ import annotations

import argparse
import contextlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
for p in (str(ENGINE_DIR), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import anomaly_monitor as am  # noqa: E402
import config_provider as cp  # noqa: E402
from hosting_sidecar import protocol, server as sidecar_server  # noqa: E402
import ledger  # noqa: E402
from platform_client import PlatformClient  # noqa: E402
from secrets_dpapi import InMemoryMockCipher, SecretsStore  # noqa: E402
import updater as updater_mod  # noqa: E402


def _make_offline_server(tmp_path: Path) -> tuple[sidecar_server.SidecarServer, str]:
    configs_dir = tmp_path / "configs"
    configs_dir.mkdir(parents=True, exist_ok=True)
    profile = configs_dir / "01 示例制造" / "数控操作工.md"
    profile.parent.mkdir(parents=True, exist_ok=True)
    template_md = (ENGINE_DIR / "templates" / "HR-JOB-TEMPLATE.md").read_text(encoding="utf-8")
    template_md = template_md.replace("{{岗位名称}}", "数控操作工")
    template_md = template_md.replace("### 1. 初筛词库\n", "### 1. 初筛词库\n\n数控、车床\n", 1)
    profile.write_text(template_md, encoding="utf-8")

    secrets = SecretsStore(path=tmp_path / "secrets.dpapi", cipher=InMemoryMockCipher())
    prov = cp.LocalDesktopConfigProvider(
        configs_root=configs_dir,
        settings_file=tmp_path / "settings.json",
        secrets_store=secrets,
    )
    class _HealthyCollector:
        def collect(self, *, check_screenshot: bool = False, check_selectors: bool = False):
            return am.BossSignalSnapshot(boss_state="workbench_ready")

    plat = PlatformClient(secrets_store=secrets, in_memory=True)
    plat.set_offline_mode(True)
    srv = sidecar_server.SidecarServer(
        bearer_token="b" * 64,
        provider=prov,
        platform_client=plat,
        anomaly_monitor=am.AnomalyMonitor(collector=_HealthyCollector(), is_hosting_active=lambda: True),
        db_path=tmp_path / "ledger.sqlite3",
        auto_run_loop=False,
    )
    jobs = prov.list_jobs()["jobs"]
    job_id = str(jobs[0]["project_id"])
    return srv, job_id


class TestBeta21PendingReceiptResolution(unittest.TestCase):
    def test_resolve_pending_receipt_sent_counts_quota_and_unblocks_run_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            srv, job_id = _make_offline_server(tmp_path)
            try:
                account = srv._quota_account()
                srv.greeting_quotas.set_target(account, job_id, 5)
                token, err = srv.greeting_quotas.reserve(account, job_id, "cand-demo-sent")
                self.assertIsNone(err)
                self.assertTrue(token)

                # Exposed in system.health, run.status, and run.pending_receipts
                health = srv._rpc_system_health({})
                self.assertEqual(health["pending_receipt_count"], 1)
                self.assertEqual(len(health["pending_receipts"]), 1)
                self.assertEqual(health["pending_receipts"][0]["token"], token)
                self.assertRegex(health["pending_receipts"][0]["opened_time"], r"^\d{2}:\d{2}$")

                status = srv._rpc_run_status({})
                self.assertEqual(status["pending_receipt_count"], 1)
                self.assertEqual(status["pending_receipts"][0]["token"], token)

                listed = srv._rpc_run_pending_receipts({})
                self.assertTrue(listed["ok"])
                self.assertEqual(listed["pending_count"], 1)

                # run.start is blocked with structured ProtocolError.data
                with self.assertRaises(protocol.ProtocolError) as ctx:
                    srv._rpc_run_start({"job_id": job_id, "daily_quota": True})
                self.assertEqual(ctx.exception.code, protocol.CONFLICT)
                self.assertEqual(ctx.exception.message, "greeting_receipt_pending")
                self.assertIsInstance(ctx.exception.data, dict)
                self.assertEqual(ctx.exception.data["code"], "greeting_receipt_pending")
                self.assertEqual(ctx.exception.data["pending_count"], 1)
                self.assertEqual(ctx.exception.data["pending_receipts"][0]["token"], token)

                # Resolve as "sent" without passing token (clears all pending for active account)
                res = srv._rpc_run_resolve_pending_receipt({"resolution": "sent"})
                self.assertTrue(res["ok"])
                self.assertEqual(res["resolution"], "sent")
                self.assertEqual(res["resolved_count"], 1)
                self.assertEqual(res["resolved_tokens"], [token])
                self.assertEqual(res["pending_count"], 0)
                self.assertEqual(res["pending_receipts"], [])

                # Quota counts the confirmed sent greeting
                snap = srv.greeting_quotas.snapshot(account, job_id)
                self.assertEqual(snap["completed"], 1)
                self.assertEqual(snap["remaining"], 4)
                self.assertIsNone(snap["pending"])

                # Subsequent run.start is no longer blocked
                started = srv._rpc_run_start({"job_id": job_id, "daily_quota": True})
                self.assertEqual(started["phase"], "running")
                self.assertEqual(started["pending_receipt_count"], 0)
            finally:
                srv.shutdown(timeout_seconds=0.3)

    def test_resolve_pending_receipt_not_sent_releases_quota_clears_pause_and_unblocks_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            srv, job_id = _make_offline_server(tmp_path)
            try:
                account = srv._quota_account()
                srv.greeting_quotas.set_target(account, job_id, 3)

                # Start a run, then pause with greeting_receipt_pending and seed a pending receipt
                started = srv._rpc_run_start({"job_id": job_id, "daily_quota": True})
                run_id = started["run_id"]
                with contextlib.closing(srv._open_ledger()) as db:
                    ledger.control(
                        db,
                        argparse.Namespace(run=run_id, action="pause", reason="greeting_receipt_pending"),
                        emit=False,
                    )

                token, err = srv.greeting_quotas.reserve(account, job_id, "cand-demo-not-sent")
                self.assertIsNone(err)
                self.assertTrue(token)

                # Attach minimal active loop config so _rpc_run_resume exercises quota pending check
                srv._active_loop_config = type(
                    "_Cfg",
                    (),
                    {
                        "run_id": run_id,
                        "quota_store": srv.greeting_quotas,
                        "quota_account": account,
                        "quota_jobs": ((job_id, None, {}),),
                    },
                )()

                with self.assertRaises(protocol.ProtocolError) as ctx:
                    srv._rpc_run_resume({"run_id": run_id})
                self.assertEqual(ctx.exception.message, "greeting_receipt_pending")
                self.assertEqual(ctx.exception.data["code"], "greeting_receipt_pending")
                self.assertEqual(ctx.exception.data["pending_count"], 1)

                # Resolve specific token as not_sent -> releases quota & clears pause_reason
                res = srv._rpc_run_resolve_pending_receipt({"token": token, "resolution": "not_sent"})
                self.assertTrue(res["ok"])
                self.assertEqual(res["resolution"], "not_sent")
                self.assertEqual(res["resolved_count"], 1)
                self.assertEqual(res["pending_count"], 0)
                self.assertIsNone(res["run_status"]["pause_reason"])
                self.assertEqual(res["run_status"]["pending_receipt_count"], 0)

                snap = srv.greeting_quotas.snapshot(account, job_id)
                self.assertEqual(snap["completed"], 0)
                self.assertEqual(snap["remaining"], 3)
                self.assertIsNone(snap["pending"])

                # Now run.resume succeeds cleanly
                resumed = srv._rpc_run_resume({"run_id": run_id})
                self.assertEqual(resumed["phase"], "running")
            finally:
                srv.shutdown(timeout_seconds=0.3)

    def test_resolve_pending_receipt_rejects_invalid_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            srv, _ = _make_offline_server(tmp_path)
            try:
                with self.assertRaises(protocol.ProtocolError) as ctx:
                    srv._rpc_run_resolve_pending_receipt({"resolution": "maybe"})
                self.assertEqual(ctx.exception.code, protocol.INVALID_PARAMS)
            finally:
                srv.shutdown(timeout_seconds=0.3)


class TestBeta21VersionAlignment(unittest.TestCase):
    def test_beta_version_alignment(self):
        expected = "0.3.1-beta.25"
        expected_manifest = "0.3.1.25"

        ver_json = json.loads((REPO_ROOT / "engine" / "version.json").read_text(encoding="utf-8"))
        self.assertEqual(ver_json["version"], expected)
        self.assertEqual(ver_json["channel"], "beta")
        self.assertEqual(updater_mod.APP_VERSION, expected)

        pkg = json.loads((REPO_ROOT / "apps" / "desktop" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["version"], expected)
        pkg_lock = json.loads((REPO_ROOT / "apps" / "desktop" / "package-lock.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg_lock["version"], expected)
        self.assertEqual(pkg_lock["packages"][""]["version"], expected)

        tauri_conf = json.loads(
            (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
        )
        self.assertEqual(tauri_conf["version"], expected)

        cargo_toml = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8")
        self.assertIn(f'version = "{expected}"', cargo_toml)
        cargo_lock = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.lock").read_text(encoding="utf-8")
        self.assertIn(f'name = "boss-hosting-desktop"\nversion = "{expected}"', cargo_lock)

        manifest = (REPO_ROOT / "apps" / "desktop" / "src-tauri" / "app.manifest").read_text(encoding="utf-8")
        self.assertIn(f'version="{expected_manifest}"', manifest)


if __name__ == "__main__":
    unittest.main()
