"""Guard private credentials from ever entering the desktop repository."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PrivateCredentialTests(unittest.TestCase):
    def test_repo_contains_no_bundled_plaintext_rag_credentials(self):
        forbidden_name = "cloud-" + "client.json"
        matches = [p for p in (ROOT / "engine").rglob(forbidden_name)]
        self.assertEqual(matches, [])

    def test_gitignore_excludes_secrets_and_state(self):
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("*.dpapi", gitignore)
        self.assertIn("*.sqlite3*", gitignore)
        self.assertIn("cloud-" + "client.json", gitignore)


if __name__ == "__main__":
    unittest.main()
