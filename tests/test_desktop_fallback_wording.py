"""Desktop fallback wording and exchange behavior, using synthetic conversations only."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine' / 'combined_reply' / 'backend' / 'scripts'))
import cloud
import electron_auto_reply as ear
import reply_records
import segmentation
from test_beta12_eight_improvements import _DummyPlatform


class FallbackWordingTests(unittest.TestCase):
    def setUp(self):
        platform = _DummyPlatform(kb_responder=lambda *a, **kw: {'needs_verification': True})
        self.client = cloud.Cloud({}, platform_client=platform)
        self.messages = [{'id': 'q', 'role': 'candidate', 'text': '宿舍电费怎么算？'}]
        self.req = {
            'snapshot': {'messages': self.messages, 'job_title': '装配普工',
                         'platform_job_id': 201, 'platform_company_id': 101},
            'platform_job_id': 201, 'platform_company_id': 101,
            'preview_only': True, 'wechat_already_requested': False,
        }

    def test_all_seven_survive_platform_and_bubble_processing(self):
        self.assertEqual(len(cloud.DEFAULT_FALLBACK_REPLIES), 7)
        for phrase in cloud.DEFAULT_FALLBACK_REPLIES:
            with self.subTest(phrase=phrase), patch.object(cloud, 'FALLBACK_SELECTOR',
                                                        side_effect=lambda pool: pool[pool.index(phrase)]):
                result = self.client.generate(self.req)
                self.assertTrue(result['needs_verification'])
                self.assertIn('微信', phrase)
                self.assertNotIn('留个联系方式', result['text'])
                self.assertIn(phrase, segmentation.balance_reply_segments(result['segments'], max_segments=2))
                self.assertTrue(ear.evaluate_exchange_trigger(result['text'], result)[0])

    def test_no_repeat_or_exchange_after_contact_request_or_decline(self):
        for role, text in [('candidate', '不想加微信，就在这聊吧'),
                           ('candidate', '先在平台聊吧'), ('candidate', '不方便加'),
                           ('candidate', '不留联系方式'), ('candidate', '就在这聊吧'),
                           ('recruiter', '方便加个微信吗')]:
            with self.subTest(text=text):
                self.messages[:] = [{'role': role, 'text': text, 'id': 'previous'}, self.messages[-1]]
                self.assert_plain(self.client.generate(self.req))
        self.messages[:] = self.messages[-1:]
        for flag in ['wechat_already_requested', '_contact_available']:
            self.assert_plain(self.client.generate(dict(self.req, **{flag: True})))

    def assert_plain(self, result):
        self.assertEqual(result['action'], 'reply')
        self.assertNotRegex(result['text'], '微信|联系方式')
        self.assertFalse(ear.evaluate_exchange_trigger(result['text'], result)[0])
        self.assertEqual(result['handoff']['source'], 'knowledge_gap')

    def test_no_contact_append_for_custom_text_or_duplicate_invite_in_one_turn(self):
        self.client.cfg['fallback_replies'] = ['我问一下排班的同事']
        result = self.client.verification_reply(self.req, self.messages, '几点上班？')
        self.assertEqual(result['text'], '我问一下排班的同事')
        first = cloud.DEFAULT_FALLBACK_REPLIES[0]
        self.assertEqual(segmentation.balance_reply_segments([first, '再加一下微信吧']), [first])
        self.assertFalse(cloud.declined_contact([{'role': 'candidate', 'text': '周末不用加班吗'}]))

    def test_same_conversation_no_repeats_or_legacy_variants(self):
        for index in range(7):
            result = self.client.verification_reply(self.req, self.messages, '宿舍电费怎么算？')
            self.assertEqual(result['action'], 'reply')
            if index:
                self.assert_plain(result)
            self.messages.append({'role': 'recruiter', 'text': result['text']})
        exhausted = self.client.verification_reply(self.req, self.messages, '还有班车吗？')
        self.assertEqual(exhausted['reason'], 'fallback_exhausted')
        self.assertEqual(exhausted['handoff']['source'], 'knowledge_gap')

    def test_old_defaults_migrate_custom_text_kept_and_old_records_recognized(self):
        old = list(cloud.LEGACY_FALLBACK_REPLIES)
        self.assertEqual(cloud.configured_fallback_replies(old), list(cloud.DEFAULT_FALLBACK_REPLIES))
        self.client.cfg['fallback_replies'] = ['我问一下排班的同事']
        self.assertEqual(self.client.generate(self.req)['segments'][-1], '我问一下排班的同事')
        for phrase in [old[0] + '，方便的话留个联系方式', cloud.DEFAULT_FALLBACK_REPLIES[0]]:
            notes = reply_records.archived_fallbacks(self.req, {'segments': [phrase]})
            self.assertEqual(notes[0]['question'], self.messages[-1]['text'])
