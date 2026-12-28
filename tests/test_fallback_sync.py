"""Offline simulation of semantic selection, contact state, delivery and retries."""
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock

from test_beta12_eight_improvements import _DummyPlatform, cloud_mod
from reply_fallback_cache import FallbackCache, API
import electron_auto_reply as ear


def rule(key, stage='before', job=None):
    return dict(id=key, stage=stage, job_id=job, enabled=True, name='核对排班', intent='我帮您问下老板，方便加个微信吗？' if stage=='before' else '我去问问，咱们微信上接着聊。')


class FallbackSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.platform = _DummyPlatform(kb_responder=lambda *a, **kw: {'needs_verification': True})
        self.rules = dict(revision=4,items=[rule('general'), rule('job',job=201),
                                             rule('other',job=202),rule('later','after')])
        self.platform._enqueue_retry=Mock()
        self.platform.hosting_request=Mock(side_effect=self.request)
        self.cache = self.platform.fallback_cache = FallbackCache(self.platform, self.folder)
        self.cloud = cloud_mod.Cloud({}, platform_client=self.platform)

    def request(self,method,path,**kwargs):
        if path==API:
            return self.rules
        self.assertEqual(path,API+'/generate')
        b=kwargs['body']
        return dict(id=b['id'],stage=b['stage'],invited=b['invite'],
                    text='我先问一下，方便加个微信吗？' if b['invite'] else '这个我核实一下再回您')

    def generate(self, question='宿舍几个人住？', **extra):
        return self.cloud.generate(dict(snapshot={'messages': [
            {'id':'1','role':'candidate','text':question}], 'job_title':'装配普工',
            'platform_job_id':201,'platform_company_id':101}, platform_job_id=201,
            platform_company_id=101, preview_only=True, **extra))

    def test_job_first_stage_and_disabled(self):
        first=self.generate()
        self.assertEqual(first['semantic_receipt'],dict(id='job',stage='before',invited=True))
        self.assertTrue(ear.evaluate_exchange_trigger(first['text'], first)[0])
        for result in (self.generate(wechat_already_requested=True),
                       self.generate('我不加微信，宿舍几个人住？')):
            self.assertEqual(result['semantic_receipt'],dict(id='later',stage='after',invited=False))
            self.assertNotIn('微信',result['text'])
            self.assertFalse(ear.evaluate_exchange_trigger(result['text'], result)[0])
        after = self.generate(_contact_available=True)
        self.assertEqual(after['semantic_receipt'],dict(id='later',stage='after',invited=False))
        self.assertFalse(ear.evaluate_exchange_trigger(after['text'], after)[0])
        self.platform._enqueue_retry.assert_not_called()
        self.rules=dict(revision=5,items=[])
        self.cache.due=0
        self.assertEqual(self.generate()['action'],'manual')
        self.platform.hosting_request.side_effect=OSError()
        self.assertEqual(FallbackCache(self.platform,self.folder).get(),[])

    def test_single_draw_context_and_confirmed_wechat(self):
        self.rules['items'].append(rule('second',job=201))
        msgs = [dict(id='1',role='candidate',text='我是小徐，想住厂里宿舍'),
                dict(id='2',role='recruiter',text='您想了解哪方面？'),
                dict(id='3',role='candidate',text='一个月多少呀？')]
        with unittest.mock.patch.object(cloud_mod,'FALLBACK_SELECTOR',side_effect=lambda pool:pool[-1]) as pick:
            result=self.cloud.generate(dict(snapshot=dict(messages=msgs,candidate_name='小徐',
                platform_job_id=201,platform_company_id=101),platform_job_id=201,platform_company_id=101,preview_only=True))
            pick.assert_called_once()
            self.assertEqual([r['id'] for r in pick.call_args.args[0]],['job','second'])
        body=self.platform.hosting_request.call_args.kwargs['body']
        self.assertEqual(result['semantic_receipt']['id'],'second')
        self.assertEqual(body['question'],'一个月多少呀？')
        self.assertEqual(len(body['history']),2)
        self.assertIn('宿舍',body['history'][0]['text'])
        self.assertNotIn('小徐',str(body))
        number = '138' + '1' * 8
        self.assertNotIn(number, str(cloud_mod.fallback_context({}, [], f'我电话{number}，宿舍费多少？')))
        self.platform.hosting_request.side_effect=None
        self.platform.hosting_request.return_value=dict(id='later',stage='after',invited=False,
            text='宿舍费我得问问老板，咱们在微信上继续联系')
        after=self.generate(_wechat_available=True,wechat_already_requested=True)
        self.assertIn('微信上',after['text'])
        self.assertTrue(after['suppress_contact_exchange'])
        self.assertFalse(ear.evaluate_exchange_trigger(after['text'],after)[0])
        self.assertNotIn('微信',self.generate(_contact_available=True)['text'])
        self.assertNotIn('微信',self.generate('先在这里聊，宿舍费多少？',_wechat_available=True)['text'])

    def test_optimization_off_keeps_exact_sentence_and_skips_model(self):
        self.rules['items'][1]['optimize']=False
        self.rules['items'][-1]['optimize']=False
        self.cache.get()
        self.platform.hosting_request.reset_mock()
        result=self.generate()
        self.assertEqual(result['segments'],[self.rules['items'][1]['intent']])
        self.assertTrue(result['semantic_receipt']['invited'])
        after=self.generate(_wechat_available=True)
        self.assertEqual(after['text'],self.rules['items'][-1]['intent'])
        self.assertTrue(after['suppress_contact_exchange'])
        for msg in (self.generate(wechat_already_requested=True),self.generate('不愿意交换，住宿费多少？')):
            self.assertNotIn('微信',msg['text'])
            self.assertTrue(msg['suppress_contact_exchange'])
        self.platform.hosting_request.assert_not_called()
        restarted=FallbackCache(self.platform,self.folder)
        self.platform.hosting_request.side_effect=OSError()
        self.assertFalse(restarted.get()[1]['optimize'])

    def test_prior_invitation_is_after_without_implying_success(self):
        result=self.generate(wechat_already_requested=True)
        body=self.platform.hosting_request.call_args.kwargs['body']
        self.assertEqual(body['stage'],'after')
        self.assertFalse(body['continue_wechat'])
        self.assertFalse(body['invite'])
        self.assertTrue(result['suppress_contact_exchange'])
        for text in ['我不交换','我不想加微信','就在这里聊','不要交换电话']:
            dialog={'messages':[dict(role='candidate',text=text)]}
            reply=ear.ElectronAutoReplyController.maybe_request_contact_exchange(
                Mock(),dialog=dialog,conv_id='test',reply_text='先问问',
                gen_result={'needs_verification':True},candidate_name='test',job_title='job',native_identity={})
            self.assertFalse(reply['triggered'])
            self.assertEqual(reply['reason'],'contact_declined')

    def test_one_invite_retains_wechat_follow_up_through_send(self):
        from segmentation import balance_reply_segments
        for tail in ('问清了我在微信上回您','有消息我就在微信上告诉您','问到后我微信发给您'):
            line='夜班补贴我去问问，方便加个微信吗？'+tail
            self.cache.get()
            self.platform.hosting_request.side_effect=None
            self.platform.hosting_request.return_value=dict(id='job',stage='before',invited=True,text=line)
            generated=self.generate('夜班有补贴吗？')
            self.assertEqual(balance_reply_segments(generated['segments']),[line])
        invite='我去问问，方便加个微信吗？'
        twice=balance_reply_segments([invite+'您再加我微信吧'])
        self.assertEqual(''.join(twice).count('微信'),1)
        self.assertNotIn('微信',''.join(balance_reply_segments([line],max_wechat=0)))

    def test_bad_refresh_and_restart(self):
        original=self.cache.get()
        for bad in [None, {'revision':5}, {'revision':6,'items':[dict(rule('a'),stage='wrong')]},
                    {'revision':3,'items':[]}]:
            self.rules=bad
            self.cache.due=0
            self.assertEqual(self.cache.get(),original)
        self.platform.hosting_request.side_effect=OSError()
        self.assertEqual(FallbackCache(self.platform,self.folder).get(),original)
        next(self.folder.glob('*.json')).write_text('{',encoding='utf8')
        self.assertIsNone(FallbackCache(self.platform,self.folder).get())

    def test_account_switch_during_and_after_fetch(self):
        self.platform.reply_session_stamp=Mock(side_effect=[('a',1),('b',2)])
        self.assertIsNone(self.cache.get())
        self.assertFalse(list(self.folder.iterdir()))
        self.platform.reply_session_stamp=lambda: ('a',3)
        self.assertTrue(self.cache.get())
        self.platform.reply_session_stamp=lambda: ('b',4)
        self.platform.hosting_request.side_effect=OSError()
        self.assertIsNone(self.cache.get())
        self.assertIsNone(self.cache.get('a'))

    def test_failure_does_not_send_instructions_or_invite(self):
        self.cache.get()
        self.platform.hosting_request.side_effect=RuntimeError('offline')
        result=self.generate()
        self.assertTrue(result['needs_verification'])
        self.assertTrue(result['suppress_contact_exchange'])
        self.assertNotIn('微信',result['text'])
        self.assertFalse(result['semantic_receipt'])

    def test_outgoing_contact_and_pending_card_are_not_success(self):
        obj=Mock(platform_client=self.platform)
        owner=self.platform.candidate_name_scope()
        def observe(msg):
            return ear.ElectronAutoReplyController._observe_semantic_exchange(
                obj,owner,dict(conversation_key='test-conv'),dict(messages=[msg]))
        self.assertEqual(observe(dict(role='recruiter',text='我的微信是HRdemo123')), (False,False))
        card=dict(role='system',kind='contact_exchange',card_type='wechat_exchange',exchange_state='request')
        self.assertEqual(observe(card), (False,False))
        card['exchange_state']='exchanged'
        self.assertEqual(observe(card), (False,True))

    def test_multi_question_rejection_uses_after(self):
        snapshot=dict(messages=[
            dict(id='1',role='candidate',text='我不加微信，宿舍几个人住？'),
            dict(id='2',role='candidate',text='上班时间怎么安排？')])
        other = cloud_mod.Cloud({},platform_client=self.platform)
        with unittest.mock.patch.object(other,'generate',side_effect=lambda sub: self.generate(
                sub['_focus_text'],_contact_available=sub['_contact_available'],
                wechat_already_requested=sub['wechat_already_requested'])):
            result=cloud_mod.finalize_reply(snapshot,other._generate(dict(snapshot=snapshot)))
        self.assertEqual(result['semantic_receipt'],dict(id='later',stage='after',invited=False))
        self.assertNotIn('微信',result['text'])
        self.assertFalse(cloud_mod.can_invite_contact(dict(_contact_available=True,wechat_already_requested=False),[]))

    def test_delivery_then_success_once(self):
        owner=self.platform.candidate_name_scope()
        self.cache.remember(owner,'demo',sent=self.generate()['semantic_receipt'])
        self.assertEqual(self.cache.remember(owner,'demo'),(True,False))
        self.assertEqual(self.platform._enqueue_retry.call_count,1)
        restarted=FallbackCache(self.platform,self.folder)
        self.assertEqual(restarted.remember(owner,'demo',phone=True),(True,True))
        self.assertEqual(self.platform._enqueue_retry.call_count,1)
        for _ in range(2):
            restarted.remember(owner,'demo',exchanged=True)
        self.assertEqual(self.platform._enqueue_retry.call_count,2)
        self.assertEqual(restarted.remember(owner,'demo',with_wechat=True),(True,True,True))
        first,last=[c.args[1] for c in self.platform._enqueue_retry.call_args_list]
        self.assertEqual(first['conversation'],last['conversation'])
        self.assertNotIn('demo',str(first))
        self.assertNotIn('exchanged_at',first)
        self.assertGreaterEqual(last['exchanged_at'],first['sent_at'])
