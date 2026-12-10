"""Offline isolation, de-Codexing, and privacy checks for Boss Hosting Desktop."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
BACKEND = ENGINE / "combined_reply" / "backend" / "scripts"
for p in (ENGINE, BACKEND):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import cloud
import company_match
import mapping_window
import project_vault
import reply
import reply_report
import skill_update
import state_paths


class BossHostingDesktopIsolationTests(unittest.TestCase):
    def test_identity_and_no_codex_files(self):
        version = json.loads((ENGINE / "version.json").read_text(encoding="utf-8"))
        self.assertEqual(version["name"], "boss-hosting-desktop")
        self.assertTrue(version["version"])
        for forbidden in (
            ROOT / "SKILL.md",
            ROOT / "update-source.json",
            ROOT / "agents",
            ENGINE / "mcp_config.py",
            ENGINE / "recruiting_mcp.py",
            ENGINE / "bind-codex-stop.ps1",
            ENGINE / "codex-stop.ps1",
            ENGINE / "codex-recovery-probe.ps1",
            ENGINE / "bootstrap.ps1",
        ):
            self.assertFalse(forbidden.exists(), str(forbidden))

    def test_state_dirs_isolated_under_boss_hosting_desktop(self):
        cleaned = {
            k: v
            for k, v in os.environ.items()
            if k not in (
                "BOSS_HOSTING_DESKTOP_STATE_DIR",
                "BOSS_HOSTING_STATE_DIR",
                "BOSS_STATE_DIR",
                "BOSS_HOSTING_REPLY_STATE_DIR",
                "BOSS_REPLY_STATE_DIR",
            )
        }
        with patch.dict(os.environ, cleaned, clear=True):
            self.assertEqual(state_paths.state_dir().name, "BossHostingDesktop")
            self.assertEqual(project_vault.state_dir().name, "BossHostingDesktop")
            self.assertEqual(skill_update.state_dir().name, "BossHostingDesktop")
            self.assertEqual(reply_report._state(None).name, "BossHostingDesktop")
            self.assertNotIn("Codex", str(state_paths.state_dir()))
            self.assertNotIn(".codex", str(state_paths.state_dir()))
        self.assertEqual(reply_report.APP_ID, "boss-hosting-desktop-reply-report")

    def test_no_hardcoded_internal_domain_or_company_aliases(self):
        self.assertEqual(mapping_window.DEFAULT_COMPANY_ALIASES, {})
        self.assertEqual(reply.defaults()["cloud_url"], "")
        self.assertEqual(reply.defaults()["cloud_username"], "")
        self.assertEqual(company_match.greeting_positions("05 示例企业", {"05 其他企业": ["普工"]}), [])
        with patch.dict(os.environ, {}, clear=True), patch.object(cloud, "load_bundled_setting", return_value=""):
            with self.assertRaisesRegex(ValueError, "cloud_url_required"):
                cloud.resolve_cloud_url({})
            with self.assertRaisesRegex(ValueError, "cloud_username_required"):
                cloud.resolve_cloud_username({})
            self.assertEqual(
                cloud.resolve_cloud_url({"cloud_url": "https://kb.example.test/rag"}),
                "https://kb.example.test/rag/",
            )
            self.assertEqual(
                cloud.resolve_console_url({}, "https://kb.example.test/rag/"),
                "https://kb.example.test/console/",
            )
            with self.assertRaisesRegex(ValueError, "cloud_url_invalid"):
                cloud.resolve_cloud_url({"cloud_url": "http://insecure.example.test/rag/"})


if __name__ == "__main__":
    unittest.main()
