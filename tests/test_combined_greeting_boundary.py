import unittest
from unittest.mock import Mock, patch

import ledger
from workflow_runner import Runner
from workflow_windows import CandidateBoundaryBlocked, WindowsAdapter


class CombinedGreetingBoundaryTests(unittest.TestCase):
    def runner_at(self, phase, **data):
        runner = Runner.__new__(Runner)
        runner.db = Mock()
        runner.run = 'example'
        runner.root = Mock()
        runner.status = lambda state=None: {'state': state}
        runner.adapter = Mock()
        runner.combined = Mock()
        runner.combined.guard_candidate.return_value = None
        runner.phase = phase
        runner.data = data
        runner.save = Mock()
        return runner

    def test_final_candidate_closes_and_saves_before_reply_only_phase(self):
        card = dict(candidate_id='boss-geek:demo', card_runtime='77,3',
                    business_id='demo', summary='sample')
        runner = self.runner_at('next', candidate=card, processed=[], visits=2, sent=True)
        events = []
        runner.adapter.close_for_handoff.side_effect = lambda: events.append('close')
        runner.save.side_effect = lambda: events.append(('save', runner.phase))
        runner.combined.tick.side_effect = lambda **kw: (
            events.append(('tick', kw['greeting_finished'])) or {'state': 'combined_listening'}
        )
        with patch.object(ledger, 'control_state', return_value='running'), \
                patch.object(ledger, 'run_row', return_value={'evaluation_mode': 'resume'}), \
                patch('workflow_runner.recruiting_rules.run_rules', return_value={}), \
                patch('workflow_runner.run_safety.quantity_reason', return_value='run_target_reached'), \
                patch('workflow_runner.report_batch.flush_now'), \
                patch('stop_controller.final_report', return_value='greetings.xlsx') as report:
            self.assertIsNone(runner.step())
            self.assertEqual(events, ['close', ('save', 'complete')])
            self.assertEqual(runner.data['visits'], 3)
            self.assertEqual(runner.data['processed'][0]['business_id'], 'demo')
            self.assertTrue(runner.data['last_result']['sent'])
            self.assertEqual(runner.step()['state'], 'combined_listening')
            self.assertEqual(runner.step()['state'], 'combined_listening')
        report.assert_called_once()
        runner.adapter.next.assert_not_called()
        runner.adapter.select.assert_not_called()

    def test_close_failure_retains_candidate_checkpoint_and_blocks_reply(self):
        card = dict(candidate_id='example', card_runtime='77,3')
        runner = self.runner_at('next', candidate=card, processed=[], visits=2, sent=True)
        runner.adapter.close_for_handoff.side_effect = CandidateBoundaryBlocked('open')
        with patch.object(ledger, 'control_state', return_value='running'), \
                patch.object(ledger, 'run_row', return_value={'evaluation_mode': 'resume'}), \
                patch('workflow_runner.recruiting_rules.run_rules', return_value={}), \
                patch('workflow_runner.run_safety.quantity_reason', return_value='run_target_reached'), \
                patch('workflow_runner.report_batch.flush_now'):
            with self.assertRaises(CandidateBoundaryBlocked):
                runner.step()
        runner.combined.tick.assert_not_called()
        self.assertEqual(runner.phase, 'next')
        self.assertEqual(runner.data['visits'], 2)
        runner.save.assert_not_called()

    def test_legacy_open_prefetch_is_cleared_before_scheduling(self):
        runner = self.runner_at('select', prefetched=dict(candidate_id='sample', already_open=True))
        runner.combined.tick.return_value = {'state': 'combined_reply'}
        with patch.object(ledger, 'control_state', return_value='running'), \
                patch('workflow_runner.run_safety.quantity_reason', return_value=None):
            self.assertEqual(runner.step()['state'], 'combined_reply')
        runner.adapter.close_for_handoff.assert_called_once()
        runner.adapter.select.assert_not_called()
        self.assertNotIn('prefetched', runner.data)

    def test_pause_after_dispatch_only_checks_receipt_once(self):
        candidate = {'candidate_id': 'example'}
        resume_document = {'document_url': 'bound-example'}
        runner = self.runner_at('verify', token='attempt', candidate=candidate,
                                receipt_document=resume_document)
        runner.adapter.verify.return_value = {'state': 'sent'}
        with patch.object(ledger, 'control_state', return_value='paused'), \
                patch.object(ledger, 'run_row', return_value={'evaluation_mode': 'resume'}), \
                patch('workflow_runner.call') as record:
            self.assertEqual(runner.step()['state'], 'paused')
            self.assertEqual(runner.step()['state'], 'paused')
        runner.adapter.verify.assert_called_once_with(
            candidate, 'resume', current_only=True, receipt_document=resume_document)
        record.assert_called_once_with(ledger.resolve, runner.db, token='attempt', result='sent')
        runner.adapter.send.assert_not_called()
        runner.combined.tick.assert_not_called()

    def test_stopped_boundary_keeps_coordinator_draining_in_flight_reply(self):
        runner = self.runner_at('select')
        runner.combined.tick.side_effect = [{'state': 'combined_stopping'}, {'state': 'stopped'}]
        with patch.object(ledger, 'control_state', return_value='stopped'):
            self.assertEqual(runner.step()['state'], 'combined_stopping')
            self.assertEqual(runner.step()['state'], 'stopped')
        runner.adapter.select.assert_not_called()


class NativeBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.adapter = WindowsAdapter.__new__(WindowsAdapter)
        self.adapter.query = Mock()
        self.adapter.invoke = Mock()

    @staticmethod
    def state(resume_count=0, related=None):
        return dict(state='recommendation', resume_count=resume_count,
                    resume_layer=bool(resume_count), related_open=bool(related),
                    related=related or {'state': 'unavailable', 'count': 0})

    def test_close_both_surfaces_then_observe_two_clean_reads(self):
        self.adapter.query.side_effect = [
            self.state(resume_count=1),
            {'state': 'found', 'match': {'target': {'name': 'resume-x'}}},
            self.state(related={'state': 'found', 'match': {'target': {'name': 'related-x'}}}),
            self.state(), self.state(),
        ]
        with patch('workflow_windows.time.sleep'):
            self.adapter.close_for_handoff()
        self.assertEqual([c.args[0]['name'] for c in self.adapter.invoke.call_args_list],
                         ['resume-x', 'related-x'])
        self.assertFalse(self.adapter.detail_open)

    def test_wrong_page_does_not_click(self):
        self.adapter.query.return_value = {'state': 'not_recommendation'}
        with self.assertRaises(CandidateBoundaryBlocked):
            self.adapter.close_for_handoff()
        self.adapter.invoke.assert_not_called()

    def test_ambiguous_related_popup_does_not_click(self):
        self.adapter.query.return_value = self.state(related={'state': 'unavailable', 'count': 2})
        with self.assertRaises(CandidateBoundaryBlocked):
            self.adapter.close_for_handoff()
        self.adapter.invoke.assert_not_called()

    def test_receipt_from_different_resume_is_unknown(self):
        self.adapter.query.return_value = {
            'state': 'recommendation', 'resume_count': 1,
            'resume_document': {'browser_binding_id': 'bind', 'runtime_id': [5],
                                'document_url': 'doc-second'},
        }
        result = self.adapter.verify(
            {'candidate_id': 'demo'}, 'resume', current_only=True,
            receipt_document={'browser_binding_id': 'bind', 'runtime_id': [1],
                              'document_url': 'doc-first'})
        self.assertEqual(result['state'], 'unknown')
        self.adapter.query.assert_called_once_with('HandoffState')


if __name__ == '__main__':
    unittest.main()
