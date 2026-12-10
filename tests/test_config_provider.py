"""Offline unit tests for engine/config_provider.py."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

import config_provider  # noqa: E402
import hr_job  # noqa: E402
import secrets_dpapi  # noqa: E402

TEMPLATE = (ENGINE / "templates" / "HR-JOB-TEMPLATE.md").read_text(encoding="utf-8")


class ConfigProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.configs = self.root / "Desktop" / "自动招呼" / "02 招呼配置"
        self.configs.mkdir(parents=True)
        self.state = self.root / "state"
        self.secrets = secrets_dpapi.SecretsStore(
            self.state / "secrets.dpapi",
            cipher=secrets_dpapi.InMemoryMockCipher(),
        )
        self.provider = config_provider.LocalDesktopConfigProvider(
            configs_root=self.configs,
            settings_file=self.state / "settings.json",
            secrets_store=self.secrets,
        )

    def _create_job(self, company: str, position: str) -> Path:
        folder = self.configs / company
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{position}.md"
        content = TEMPLATE.replace("{{岗位名称}}", position)
        content = content.replace(
            "### 1. 初筛词库\n",
            "### 1. 初筛词库\n\n仓管、仓库\n",
            1,
        )
        path.write_text(content, encoding="utf-8")
        return path

    def test_list_and_get_job_tree(self):
        p1 = self._create_job("01 示例企业", "仓管")
        self._create_job("01 示例企业", "叉车工")
        listing = self.provider.list_jobs()
        self.assertEqual(listing["provider"], "local_desktop")
        self.assertEqual(listing["company_count"], 1)
        self.assertEqual(listing["job_count"], 2)

        job_id = listing["jobs"][0]["project_id"]
        detail = self.provider.get_job(job_id)
        self.assertEqual(detail["project_id"], job_id)
        self.assertTrue(detail["is_hr_format"])
        self.assertEqual(detail["switches"]["greeting_mode"], "single")

        # Reading by path inside configs_root works; outside path rejected
        detail_by_path = self.provider.get_job(str(p1))
        self.assertEqual(detail_by_path["position"], "仓管")
        outside = self.root / "outside.md"
        outside.write_text(TEMPLATE.replace("{{岗位名称}}", "外部"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "job_path_outside_configs_root"):
            self.provider.get_job(str(outside))

    def test_update_job_switches_safely_preserves_rules_and_validates(self):
        job_path = self._create_job("01 示例企业", "仓管")
        updated = self.provider.update_job_switches(
            str(job_path),
            {
                "greeting_mode": "triple",
                "ai_total_review": True,
                "overall_review": False,
                "overall_review_on_pass": True,
                "coworker_days": 14,
                "average_seconds": 45,
                "rest_seconds": 60,
                "preferred_location_filter_enabled": True,
            },
        )
        sw = updated["switches"]
        self.assertEqual(sw["greeting_mode"], "triple")
        self.assertTrue(sw["ai_total_review"])
        self.assertFalse(sw["overall_review"])
        self.assertTrue(sw["overall_review_on_pass"])
        self.assertEqual(sw["coworker_days"], 14)
        self.assertEqual(sw["average_seconds"], 45)
        self.assertEqual(sw["rest_seconds"], 60)
        self.assertTrue(sw["preferred_location_filter_enabled"])

        # Re-parse raw file directly with hr_job.parse to confirm integrity
        parsed = hr_job.parse(job_path.read_text(encoding="utf-8"))
        self.assertEqual(parsed["list"]["groups"]["A"], ["仓管", "仓库"])
        self.assertEqual(parsed["greeting_mode"], "triple")

        # Invalid switch name fails cleanly without corrupting file
        before = job_path.read_text(encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unsupported_job_switches"):
            self.provider.update_job_switches(str(job_path), {"unknown_key": True})
        self.assertEqual(job_path.read_text(encoding="utf-8"), before)

    def test_settings_never_write_secrets_to_plaintext_json(self):
        fake_sk = "sk" + "-provider-test-1234567890wxyz"
        saved = self.provider.save_settings(
            settings_patch={
                "llm_base_url": "https://api.deepseek.com/v1/",
                "llm_model": "deepseek-chat",
                "llm_api_key": fake_sk,  # Even if passed in settings_patch, must route to DPAPI!
                "mouse_trajectory_enabled": True,
            }
        )
        self.assertEqual(saved["settings"]["llm_base_url"], "https://api.deepseek.com/v1")
        self.assertTrue(saved["settings"]["mouse_trajectory_enabled"])
        self.assertTrue(saved["secrets"]["llm_api_key_configured"])
        self.assertEqual(saved["secrets"]["llm_api_key_masked"], "sk-****wxyz")

        raw_settings_json = (self.state / "settings.json").read_text(encoding="utf-8")
        self.assertNotIn(fake_sk, raw_settings_json)
        self.assertNotIn("llm_api_key", json.loads(raw_settings_json))
        self.assertEqual(self.provider.get_runtime_secrets()["llm_api_key"], fake_sk)

    def test_jiebo_console_provider_phase3_contract_stub(self):
        remote = config_provider.JieboConsoleConfigProvider()
        self.assertIsInstance(remote, config_provider.ConfigProvider)
        self.assertTrue(remote.supports_remote_sync)
        meta = remote.sync_metadata()
        self.assertEqual(meta["status"], "reserved_for_phase3")
        with self.assertRaises(NotImplementedError):
            remote.list_jobs()
        with self.assertRaises(NotImplementedError):
            remote.get_settings()


if __name__ == "__main__":
    unittest.main()
