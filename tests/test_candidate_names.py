import tempfile
import unittest
from pathlib import Path

from adapters import boss_electron
from candidate_names import CandidateNames, full_name
from secrets_dpapi import InMemoryMockCipher


class CandidateNameTests(unittest.TestCase):
    def test_resolution_persists_and_requires_exact_owner_account_and_native_id(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "names.sqlite3"
            names = CandidateNames(path, InMemoryMockCipher())
            names.observe("owner-a", "greeting", "例**", account="boss-a", geek_id="fixture-1")
            names.observe("owner-a", "chat:other", "样例乙", account="boss-b", geek_id="fixture-1")
            names.observe("owner-b", "chat:other", "样例丙", account="boss-a", geek_id="fixture-1")
            names.observe("owner-a", "unrelated", "样例丁", account="boss-a", geek_id="fixture-2")
            names.observe("owner-a", "unverified", "样例戊", geek_id="fixture-1")
            self.assertEqual(names.lookup("owner-a", "greeting"), "")
            self.assertEqual(names.conversation("owner-a", "greeting"), "")
            names.observe("owner-a", "chat:linked", "样例甲", account="boss-a", geek_id="fixture-1")
            reopened = CandidateNames(path, InMemoryMockCipher())
            self.assertEqual(reopened.lookup("owner-a", "greeting"), "样例甲")
            self.assertEqual(reopened.conversation("owner-a", "greeting"), "linked")
            self.assertEqual(reopened.lookup("owner-b", "greeting"), "")
            names.observe("owner-a", "chat:second", "样例甲", account="boss-a", geek_id="fixture-1")
            self.assertEqual(reopened.conversation("owner-a", "greeting"), "")
            names.observe("owner-a", "chat:second", "样例乙", account="boss-a", geek_id="fixture-1")
            self.assertEqual(reopened.lookup("owner-a", "greeting"), "")
            self.assertEqual(reopened.lookup("owner-a", "chat:second"), "")

    def test_only_full_source_names_and_explicit_geek_ids_are_indexed(self):
        for value in ("甲**", "乙＊", "丙…", "例某先生", "候选人#abc", "姓名未获取"):
            self.assertEqual(full_name(value), "")
        self.assertEqual(full_name(" 示例甲 "), "示例甲")
        self.assertEqual(boss_electron._unique_geek_id(["?geekId=sample123&x=1"]), "sample123")
        self.assertEqual(boss_electron._unique_geek_id(["friendId=sample123", "sample123"]), "")
        self.assertEqual(boss_electron._unique_geek_id(["geekId=sample123", "geekId=sample456"]), "")
