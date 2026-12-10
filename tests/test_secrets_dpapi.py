"""Offline unit tests for engine/secrets_dpapi.py."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
BACKEND = ENGINE / "combined_reply" / "backend" / "scripts"
for p in (ENGINE, BACKEND):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import secrets_dpapi  # noqa: E402


def _synthetic_sk() -> str:
    return "sk" + "-test-synthetic-9876543210abcd"


def _synthetic_rag() -> str:
    return "rag" + "_test_synthetic_1234567890efgh"


class SecretsDpapiTests(unittest.TestCase):
    def test_masking_never_exposes_plaintext(self):
        sk = _synthetic_sk()
        rag = _synthetic_rag()
        masked_sk = secrets_dpapi.mask_secret(sk)
        masked_rag = secrets_dpapi.mask_secret(rag)
        self.assertEqual(masked_sk, "sk-****abcd")
        self.assertEqual(masked_rag, "rag_****efgh")
        self.assertNotIn("9876543210", masked_sk)
        self.assertNotIn("1234567890", masked_rag)
        self.assertEqual(secrets_dpapi.mask_secret(""), "")
        self.assertEqual(secrets_dpapi.mask_secret("abcd"), "****")
        self.assertTrue(secrets_dpapi.mask_url("https://kb.example.test/rag/").startswith("https://"))

    def test_in_memory_mock_store_round_trip(self):
        store = secrets_dpapi.SecretsStore(in_memory=True)
        sk = _synthetic_sk()
        rag = _synthetic_rag()
        summary = store.save(
            {
                "llm_api_key": sk,
                "rag_api_key": rag,
                "rag_base_url": "https://kb.example.test/rag",
                "rag_username": "hr_demo_user",
            }
        )
        self.assertTrue(summary["llm_api_key_configured"])
        self.assertEqual(summary["llm_api_key_masked"], "sk-****abcd")
        self.assertTrue(summary["rag_api_key_configured"])
        self.assertEqual(summary["rag_api_key_masked"], "rag_****efgh")

        loaded = store.load()
        self.assertEqual(loaded["llm_api_key"], sk)
        self.assertEqual(loaded["rag_api_key"], rag)
        self.assertEqual(loaded["rag_base_url"], "https://kb.example.test/rag/")
        self.assertEqual(loaded["rag_username"], "hr_demo_user")

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI required")
    def test_windows_dpapi_file_round_trip_and_no_plaintext_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "secrets.dpapi"
            store = secrets_dpapi.SecretsStore(path)
            sk = _synthetic_sk()
            rag = _synthetic_rag()
            store.save(
                {
                    "llm_api_key": sk,
                    "rag_api_key": rag,
                    "rag_base_url": "https://kb.example.test/rag",
                    "rag_username": "demo_hr",
                }
            )
            self.assertTrue(path.is_file())
            raw_on_disk = path.read_text(encoding="utf-8")
            self.assertNotIn(sk, raw_on_disk)
            self.assertNotIn(rag, raw_on_disk)
            self.assertNotIn("demo_hr", raw_on_disk)
            self.assertNotIn("kb.example.test", raw_on_disk)

            reloaded = secrets_dpapi.SecretsStore(path).load()
            self.assertEqual(reloaded["llm_api_key"], sk)
            self.assertEqual(reloaded["rag_api_key"], rag)
            self.assertEqual(reloaded["rag_base_url"], "https://kb.example.test/rag/")
            self.assertEqual(reloaded["rag_username"], "demo_hr")

    def test_import_rag_json_file_writes_only_dpapi_no_plaintext_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            src = root / "import_rag.json"
            rag = _synthetic_rag()
            src.write_text(
                json.dumps(
                    {
                        "token": rag,
                        "base_url": "https://kb.example.test/rag",
                        "username": "team_hr",
                    }
                ),
                encoding="utf-8",
            )
            cipher = secrets_dpapi.InMemoryMockCipher()
            store = secrets_dpapi.SecretsStore(state / "secrets.dpapi", cipher=cipher)
            res = store.import_rag_json_file(src, delete_source=True)
            self.assertFalse(res["plaintext_copied"])
            self.assertTrue(res["source_deleted"])
            self.assertFalse(src.exists())
            self.assertEqual(sorted(res["imported_fields"]), ["rag_api_key", "rag_base_url", "rag_username"])
            # Only secrets.dpapi exists in state directory; no plaintext json copy
            state_files = [p.name for p in state.iterdir()]
            self.assertEqual(state_files, ["secrets.dpapi"])
            self.assertEqual(store.get("rag_api_key"), rag)

    def test_rejects_insecure_http_rag_url(self):
        store = secrets_dpapi.SecretsStore(in_memory=True)
        with self.assertRaisesRegex(ValueError, "invalid_https_url"):
            store.save({"rag_base_url": "http://insecure.example.test/rag"})

    def test_reply_credentials_loads_from_desktop_dpapi_store(self):
        import credentials

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            rag = _synthetic_rag()
            with patch.dict(os.environ, {"BOSS_HOSTING_DESKTOP_STATE_DIR": str(state)}, clear=False):
                os.environ.pop("BOSS_KB_API_KEY", None)
                store = secrets_dpapi.SecretsStore(
                    state / "secrets.dpapi",
                    cipher=secrets_dpapi.WindowsDpapiCipher() if os.name == "nt" else secrets_dpapi.InMemoryMockCipher(),
                )
                store.save(
                    {
                        "rag_api_key": rag,
                        "rag_base_url": "https://kb.example.test/rag",
                        "rag_username": "hr_user",
                    }
                )
                if os.name == "nt":
                    self.assertEqual(credentials.load_key({}), rag)
                    self.assertEqual(credentials.load_bundled_setting("cloud_url"), "https://kb.example.test/rag/")
                    self.assertEqual(credentials.load_bundled_setting("cloud_username"), "hr_user")


if __name__ == "__main__":
    unittest.main()
