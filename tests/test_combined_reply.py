"""Offline checks for the packaged reply worker's coordination primitives."""
from pathlib import Path
import os
import sys
import tempfile
import types
import unittest

WORKER = Path(__file__).resolve().parents[1] / 'engine' / 'combined_reply'
BACKEND = WORKER / 'backend' / 'scripts'
sys.path.insert(0, str(WORKER))
sys.path.insert(0, str(BACKEND))

from credentials import read_bundled_key
from lease_guard import process_birth, write_allowed
from session import QuietPeriod, Session
from daily import today


class QuietPeriodTests(unittest.TestCase):
    def test_work_then_healthy_silence_reaches_zero(self):
        quiet = QuietPeriod(30)
        self.assertIsNone(quiet.observe(True, True, 0))
        self.assertEqual(quiet.observe(True, False, 1), 30)
        self.assertEqual(quiet.observe(True, False, 31), 0)

    def test_unhealthy_or_active_observation_restarts_countdown(self):
        quiet = QuietPeriod(30)
        quiet.observe(True, True, 0)
        self.assertIsNone(quiet.observe(False, False, 5))
        self.assertEqual(quiet.observe(True, False, 6), 30)
        self.assertIsNone(quiet.observe(True, True, 20))


class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        birth = process_birth(os.getpid())
        self.lease = {'directory': str(self.directory), 'owner_pid': os.getpid(),
                      'owner_birth': birth, 'worker_pid': os.getpid(), 'worker_birth': birth}

    def command(self, action):
        (self.directory / 'command.json').write_text(
            '{"id":"command","action":"%s"}' % action, encoding='utf-8')

    def test_only_running_live_owner_may_write(self):
        self.assertTrue(write_allowed(self.lease))
        self.command('pause')
        self.assertFalse(write_allowed(self.lease))
        self.command('stop')
        self.assertFalse(write_allowed(self.lease))
        self.command('reply')
        self.assertTrue(write_allowed(self.lease))
        expired = dict(self.lease, date='2000-01-01')
        self.assertFalse(write_allowed(expired))

    def test_dead_owner_never_grants_page_access(self):
        broken = dict(self.lease, owner_pid=99999999)
        self.assertFalse(write_allowed(broken))


class BundledCredentialTests(unittest.TestCase):
    def test_both_released_client_identities_are_accepted(self):
        synthetic_token = 'rag_' + 'abcdefghijklmnopqrstuvwx'
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ('local-rag-import.json')
            for client in ('boss-hosting-desktop', 'boss-hosting', 'boss-recruiting', 'boss-auto-reply'):
                path.write_text(
                    '{"client":"%s","token":"%s"}' % (client, synthetic_token),
                    encoding='utf-8')
                self.assertTrue(read_bundled_key(path).startswith('rag_'))

    def test_unknown_client_does_not_reuse_an_embedded_token(self):
        synthetic_token = 'rag_' + 'abcdefghijklmnopqrstuvwx'
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ('local-rag-import.json')
            path.write_text(
                '{"client":"other","token":"%s"}' % synthetic_token,
                encoding='utf-8')
            self.assertEqual(read_bundled_key(path), '')


class StateTests(unittest.TestCase):
    def test_reply_report_template_uses_updater_compatible_resource_name(self):
        scripts_dir = Path(__file__).resolve().parents[1] / 'engine' / 'combined_reply' / 'backend' / 'scripts'
        template = scripts_dir / 'reply_report_template.txt'
        self.assertTrue(template.is_file())
        self.assertFalse((scripts_dir / 'reply_report.html').exists())
        self.assertIn('<!doctype html>', template.read_text(encoding='utf-8'))

    def test_parked_state_carries_handoff_capability(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            binding = directory / 'binding.json'
            binding.write_text('{}', encoding='utf-8')
            args = types.SimpleNamespace(
                session_dir=directory, browser_binding=binding, company='公司', job='岗位',
                owner_pid=os.getpid(), prepared_state=None, parked=False, quiet_seconds=30)
            session = Session(args)
            session.prepared = {'account': 'account', 'date': today(),
                                'mapping_version': 'version'}
            session.publish('parked', '等待排班安排回复')
            state = __import__('reply').load(directory / 'state.json')
            self.assertEqual(state['mode'], 'parked')
            self.assertTrue(state['can_yield'])
            self.assertEqual(state['account'], 'account')
            self.assertEqual(state['mapping_version'], 'version')


if __name__ == '__main__':
    unittest.main()
