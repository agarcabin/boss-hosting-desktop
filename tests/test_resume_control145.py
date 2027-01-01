import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
from hosting_sidecar.server import SidecarServer
from adapters import boss_electron as be
from electron_greeting_loop import ElectronGreetingLoop, _LoopHalt


class Remote(unittest.TestCase):
    def setUp(self):
        s = self.server = SidecarServer.__new__(SidecarServer)
        s._control_lock = threading.Lock()
        s._control_scope = s._control_pending = s._control_receipt = None
        s._stop_epoch = 1
        s._active_run_id = 'run'
        s.platform_client = Mock()
        s.platform_client.candidate_name_scope.return_value = 'owner'
        s.platform_client.reply_session_stamp.return_value = ('user', 7)
        s._current_hosting_runtime_state = Mock(return_value=('paused', 'combined'))
        s.emit_event = Mock()
        self.id = 'f'*32
        self.answer = lambda *a,body,**kw: dict(force_continue=dict(id=self.id,key=body['control_key'],ttl=30))
        s.platform_client.hosting_request.side_effect = self.answer
        s._send_hosting_presence('owner', {'state':'paused'})
        s.emit_event.assert_called_once_with('event.remote_continue', {'id':self.id})

    def test_claim_once_and_ack(self):
        s = self.server
        self.assertEqual(s._rpc_remote_continue(dict(id=self.id)), dict(ok=True,active=True,run_id='run'))
        self.assertFalse(s._rpc_remote_continue(dict(id=self.id))['ok'])
        self.assertTrue(s._rpc_remote_continue(dict(id=self.id,status='executed'))['ok'])
        s._send_hosting_presence('owner', {'state':'paused'})
        self.assertEqual(s.platform_client.hosting_request.call_args.kwargs['body']['receipt_status'],'executed')
        s.emit_event.assert_called_once()

    def test_expired(self):
        self.server._control_pending['expires']=0
        self.assertFalse(self.server._rpc_remote_continue(dict(id=self.id))['ok'])

    def test_stop(self):
        self.server._stop_epoch += 1
        self.assertFalse(self.server._rpc_remote_continue(dict(id=self.id))['ok'])

    def test_account_changed(self):
        self.server.platform_client.reply_session_stamp.return_value = ('user',8)
        self.assertFalse(self.server._rpc_remote_continue(dict(id=self.id))['ok'])

    def test_run_changed(self):
        self.server._active_run_id='new'
        self.assertFalse(self.server._rpc_remote_continue(dict(id=self.id))['ok'])


class Recovery(unittest.TestCase):
    def setUp(self):
        a = self.a = be.BossElectronAdapter(backend=Mock(),sleep_fn=Mock())
        a.bound_window = NS(hwnd=9,pid=998877)
        a.detect_state = Mock(return_value=dict(state='workbench_ready',active_module='chat'))
        a.detect_boss_app_error_window = Mock(return_value=None)
        a.has_resume_rejection_prompt = Mock(return_value=False)
        a.read_bound_native_account_id = Mock(return_value='acc')
        a.ensure_chat_page = Mock(return_value={'ok':True})
        a._same_backdrop_resume = Mock(return_value=True)
        a.close_chat_online_resume = Mock(return_value=False)
        self.ov = NS(native_account_id='acc')
        a.extract_chat_resume_overlay = Mock(side_effect=[self.ov]*3+[None])
        a.read_current_chat_dialog = Mock(return_value={'ok':True})
        a._last_reload_by_pid = {}

    def test_chat_refresh_and_verify(self):
        a=self.a
        with patch.object(be,'_chat_dialog_matches_expected',return_value=(True,'')) as check:
            self.assertTrue(a.recover_chat_resume(self.ov,expected_dialog={'conversation_id':'c'}))
            self.assertEqual(check.call_args.kwargs['expected_conv_id'],'c')
        self.assertEqual(a.close_chat_online_resume.call_count,3)
        self.assertAlmostEqual(sum(c.args[0] for c in a._sleep.call_args_list),8.)
        a.backend.refresh_boss_menu.assert_called_once_with(9,998877)
        self.assertFalse(a.refresh_after_resume_failure(9,'acc','chat'))
        a.detect_state.return_value.update(active_module='recommend')
        self.assertFalse(a.refresh_after_resume_failure(9,'acc','recommend'))
        a.backend.refresh_boss_menu.assert_called_once()

    def test_changed_dialog(self):
        a=self.a
        a.scan_chat_conversations=Mock(return_value=[])
        with patch.object(be,'_chat_dialog_matches_expected',return_value=(False,'mismatch')):
            self.assertFalse(a.recover_chat_resume(self.ov,expected_dialog={'conversation_id':'c'}))

    def test_stop_while_waiting(self):
        a=self.a
        self.assertFalse(a.recover_chat_resume(self.ov,cancel_check_fn=lambda: a._sleep.called))
        a.close_chat_online_resume.assert_called_once()
        a.backend.refresh_boss_menu.assert_not_called()

    def test_recommend_refresh_checks_filters(self):
        l=ElectronGreetingLoop.__new__(ElectronGreetingLoop)
        l.boss=self.a
        self.a.detect_state.return_value.update(active_module='recommend')
        self.a.bound_layers=NS(resume_frame=None)
        l._ui_lock=threading.RLock()
        l._pre_action_gate=l._interruptible_sleep=l._emit_log=l._emit_progress=Mock()
        l._guard_region=Mock()
        l._probe_for_close=Mock(return_value=None)
        l._ensure_recommend_ready=Mock(return_value=dict(ok=True,job_switch=dict(ok=True),filter_sync=dict(ok=False)))
        with self.assertRaises(_LoopHalt) as ctx:
            l._begin_resume_recovery(self.ov, None)
        self.assertEqual(ctx.exception.state,'running')
        self.assertFalse(l._resume_page_ready())
        l._ensure_recommend_ready.return_value['filter_sync']['ok']=True
        self.assertTrue(l._resume_page_ready())
        l._guard_region.assert_called_once_with(configure=True)
        self.a.backend.refresh_boss_menu.assert_called_once()


class EmbeddedRefresh(unittest.TestCase):
    def test_only_context_menu_refresh(self):
        uia=Mock()
        results=uia.ElementFromHandle.return_value.FindAll.return_value
        results.Length=1
        label=NS(CurrentControlType=be.CT_TEXT,CurrentIsOffscreen=False)
        row=NS(CurrentControlType=be.CT_LIST_ITEM,CurrentIsOffscreen=False,CurrentIsEnabled=True)
        menu=NS(CurrentControlType=be.CT_LIST,CurrentIsOffscreen=False,CurrentAutomationId='boss-example-context-menu')
        results.GetElement.return_value=label
        uia.RawViewWalker.GetParentElement.side_effect=lambda x: row if x is label else menu
        action=Mock()
        with patch.object(be,'_resolve_invoke_action',return_value=action):
            read=be.Win32BossBackend._embedded_refresh_action
            self.assertIs(read(uia,5),action)
            results.Length=2
            self.assertIsNone(read(uia,5))
            results.Length=1
            menu.CurrentAutomationId='recommend-toolbar'
            self.assertIsNone(read(uia,5))
            action.assert_not_called()
