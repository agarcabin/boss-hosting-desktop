"""Offline unit tests for scripts/privacy_gate.py."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import privacy_gate  # noqa: E402


class PrivacyGateTests(unittest.TestCase):
    def test_detects_all_forbidden_files_secrets_domains_ips_and_pii(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / ("cloud-" + "client.json")).write_text("{}", encoding="utf-8")
            (repo / ("secrets." + "dpapi")).write_text("enc", encoding="utf-8")
            (repo / ("ledger." + "sqlite3")).write_text("db", encoding="utf-8")
            (repo / "profiles").mkdir()
            (repo / "profiles" / "job.md").write_text("# job\n", encoding="utf-8")
            (repo / ".env.local").write_text("DEBUG=1\n", encoding="utf-8")

            leaks = "\n".join(
                [
                    "token_a = " + "rag" + "_1234567890abcdefghij",
                    "token_b = " + "sk" + "-1234567890abcdefghij",
                    "token_c = " + "ghp" + "_1234567890abcdefghijklmno",
                    "token_d = " + "gho" + "_1234567890abcdefghijklmno",
                    "token_e = " + "github_" + "pat_1234567890abcdefghijklmno",
                    "host = https://" + "new." + "jiebo.vip/console",
                    "-----BEGIN " + "RSA PRIVATE KEY-----",
                    "phone = " + "139" + "1234" + "5678",
                    "idcard = " + "110105" + "19491231" + "002X",
                    "email = " + "hr_person" + "@real-company.cn",
                    "server = " + "47.98." + "12.34",
                    "client = " + "杭州真实样本" + "科技" + "有限公司",
                ]
            )
            (repo / "leaks.txt").write_text(leaks, encoding="utf-8")

            report = privacy_gate.scan_repository(repo, tracked_only=False)
            self.assertFalse(report["ok"])
            rules = {item["rule"] for item in report["findings"]}
            expected = {
                "forbidden_filename",
                "forbidden_file_extension",
                "forbidden_directory",
                "rag_api_key",
                "openai_or_llm_key",
                "github_pat_classic",
                "github_oauth_token",
                "github_fine_grained_pat",
                "internal_domain",
                "private_key_pem",
                "cn_mobile_pii",
                "cn_id_card_pii",
                "personal_email_pii",
                "server_ipv4_address",
                "customer_company_name",
            }
            self.assertTrue(expected <= rules, f"missing rules: {expected - rules}")

    def test_allows_clean_code_loopback_ip_and_example_placeholders(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "clean.py").write_text(
                "\n".join(
                    [
                        "LOCAL = '127.0.0.1'",
                        "DOC_IP = '198.51.100.10'",
                        "EMAIL = 'demo@example.test'",
                        "COMPANY = '示例科技有限公司'",
                        "rag_api_key_configured = True",
                    ]
                ),
                encoding="utf-8",
            )
            report = privacy_gate.scan_repository(repo, tracked_only=False)
            self.assertTrue(report["ok"], report["findings"])

    def test_allows_retina_image_scale_filenames_without_relaxing_emails(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "tauri.conf.json").write_text(
                '{"icon": ["icons/32x32.png", "icons/128x128@2x.png", "icons/logo@3x.png", "icons/hero@1.5x.webp"]}\n',
                encoding="utf-8",
            )
            clean_report = privacy_gate.scan_repository(repo, tracked_only=False)
            self.assertTrue(clean_report["ok"], clean_report["findings"])

            (repo / "real_email.txt").write_text(
                "\n".join(
                    [
                        "contact = " + "alice" + "@2x.com",
                        "hr = " + "recruiter" + "@company.cn",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            leak_report = privacy_gate.scan_repository(repo, tracked_only=False)
            self.assertFalse(leak_report["ok"])
            email_findings = [
                f for f in leak_report["findings"] if f["rule"] == "personal_email_pii"
            ]
            self.assertEqual(len(email_findings), 2, leak_report["findings"])

    def test_allows_approved_public_platform_url_while_blocking_private_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            approved = "https://" + "new." + "jiebo.vip/platform"
            (repo / "approved.py").write_text(
                "\n".join(
                    [
                        f'DEFAULT_URL = "{approved}"',
                        f'TRAILING = "{approved}/"',
                        f'HEALTH = "{approved}/api/v1/health"',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            ok_report = privacy_gate.scan_repository(repo, tracked_only=False)
            self.assertTrue(ok_report["ok"], ok_report["findings"])

            (repo / "blocked.txt").write_text(
                "\n".join(
                    [
                        "console = https://" + "new." + "jiebo.vip/console",
                        "rag = https://" + "new." + "jiebo.vip/rag/",
                        "dash = https://" + "new." + "jiebo.vip/dashboard",
                        "bare = https://" + "new." + "jiebo.vip",
                        "insecure = http://" + "new." + "jiebo.vip/platform",
                        f'mixed = "{approved}" and "https://' + "new." + 'jiebo.vip/console"',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            leak_report = privacy_gate.scan_repository(repo, tracked_only=False)
            self.assertFalse(leak_report["ok"])
            domain_findings = [
                f for f in leak_report["findings"] if f["rule"] == "internal_domain"
            ]
            self.assertEqual(len(domain_findings), 6, leak_report["findings"])

    def test_engine_scripts_and_tests_have_zero_privacy_findings(self):
        for sub in ("engine", "scripts", "tests", "apps/desktop/src"):
            report = privacy_gate.scan_repository(ROOT / sub, tracked_only=False)
            self.assertTrue(report["ok"], f"{sub} findings: {report['findings']}")


if __name__ == "__main__":
    unittest.main()
