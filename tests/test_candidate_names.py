import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from adapters import boss_electron
from candidate_names import CandidateNames, full_name
from chat_archive import chat_archive_keys
from secrets_dpapi import InMemoryMockCipher


class CandidateNameTests(unittest.TestCase):
    def test_resolution_persists_and_requires_exact_owner_account_and_native_id(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "names.sqlite3"
            names = CandidateNames(path, InMemoryMockCipher())
            account = chat_archive_keys("owner-a", "boss-a", "")[0]
            names.observe("owner-a", "greeting", "例**", account="boss-a", geek_id="fixture-1")
            names.observe("owner-a", "chat:other", "样例乙", account="boss-b", geek_id="fixture-1")
            names.observe("owner-b", "chat:other", "样例丙", account="boss-a", geek_id="fixture-1")
            names.observe("owner-a", "unrelated", "样例丁", account="boss-a", geek_id="fixture-2")
            names.observe("owner-a", "unverified", "样例戊", geek_id="fixture-1")
            self.assertEqual(names.lookup("owner-a", "greeting", account_key=account), "")
            self.assertEqual(names.conversation("owner-a", "greeting", account_key=account), "")
            names.observe("owner-a", "chat:linked", "样例甲", account="boss-a", geek_id="fixture-1")
            reopened = CandidateNames(path, InMemoryMockCipher())
            self.assertEqual(reopened.lookup("owner-a", "greeting", account_key=account), "样例甲")
            self.assertEqual(reopened.conversation("owner-a", "greeting", account_key=account), "linked")
            self.assertEqual(reopened.lookup("owner-b", "greeting", account_key=account), "")
            self.assertEqual(reopened.lookup("owner-a", "greeting"), "")
            self.assertEqual(reopened.conversation("owner-a", "greeting"), "")
            names.observe("owner-a", "chat:second", "样例甲", account="boss-a", geek_id="fixture-1")
            self.assertEqual(reopened.conversation("owner-a", "greeting", account_key=account), "")
            names.observe("owner-a", "chat:second", "样例乙", account="boss-a", geek_id="fixture-1")
            self.assertEqual(reopened.lookup("owner-a", "greeting", account_key=account), "")
            self.assertEqual(reopened.lookup("owner-a", "chat:second", account_key=account), "")

    def test_identity_backfill_requires_matching_ownership_on_both_observations(self):
        with tempfile.TemporaryDirectory() as root:
            names = CandidateNames(Path(root) / "names.sqlite3", InMemoryMockCipher())
            owner = "fixture-platform"
            account = chat_archive_keys(owner, "fixture-native", "")[0]
            other = chat_archive_keys(owner, "fixture-other", "")[0]
            names.observe(owner, "record", "", account="fixture-native", geek_id="shared")
            names.observe(owner, "chat:link", "Fixture Name", account="fixture-native", geek_id="shared")
            with closing(sqlite3.connect(names.path)) as db:
                for key in (other, None, account):
                    with db:
                        db.execute("DELETE FROM name_accounts WHERE record='chat:link'")
                        if key:
                            db.execute("INSERT INTO name_accounts VALUES (?, 'chat:link', ?)", (owner, key))
                    with self.subTest(key=key):
                        self.assertEqual(names.lookup(owner, "record", account_key=account),
                                         "Fixture Name" if key == account else "")
                        self.assertEqual(names.conversation(owner, "record", account_key=account),
                                         "link" if key == account else "")

    def test_exact_name_and_link_are_rejected_if_other_observation_for_identity_disagrees(self):
        with tempfile.TemporaryDirectory() as root:
            names = CandidateNames(Path(root) / "names.sqlite3", InMemoryMockCipher())
            account = chat_archive_keys("owner", "native", "")[0]
            for key, name in (("row", "Fixture One"), ("chat:linked", "Fixture Two")):
                names.observe("owner", key, name, account="native", geek_id="same")
            self.assertEqual(names.lookup("owner", "row", account_key=account), "")
            self.assertEqual(names.conversation("owner", "row", account_key=account), "")

    def test_only_full_source_names_and_explicit_geek_ids_are_indexed(self):
        for value in ("甲**", "乙＊", "丙…", "例某先生", "候选人#abc", "姓名未获取"):
            self.assertEqual(full_name(value), "")
        self.assertEqual(full_name(" 示例甲 "), "示例甲")
        self.assertEqual(boss_electron._unique_geek_id(["?geekId=sample123&x=1"]), "sample123")
        self.assertEqual(boss_electron._unique_geek_id(["friendId=sample123", "sample123"]), "")
        self.assertEqual(boss_electron._unique_geek_id(["geekId=sample123", "geekId=sample456"]), "")
