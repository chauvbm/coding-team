"""Managed Dot controller integration with a simulated terminal transport."""

from copy import deepcopy
import json
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import ct_cli_workers as workers  # noqa: E402
import ct_dot_worker as dot  # noqa: E402
from ct_platform import load_platform, target_paths  # noqa: E402


class DotWorkerTests(unittest.TestCase):
    def setUp(self):
        # A directory under the checkout also works in Windows' workspace sandbox.
        self.base = ROOT / ('.dot-worker-test-' + uuid4().hex)
        self.base.mkdir()
        self.addCleanup(shutil.rmtree, self.base)
        self.workspace = self.base / 'workspace'
        self.workspace.mkdir()
        (self.workspace / 'input.txt').write_text('baseline', encoding='utf-8')
        self.other_workspace = self.base / 'separate-workspace'
        self.other_workspace.mkdir()
        (self.other_workspace / 'input.txt').write_text('other baseline', encoding='utf-8')
        self.home = self.base / 'home'
        self.home.mkdir()
        self.cfg = load_platform('codex', ROOT)
        self.env = {'CODEX_THREAD_ID': 'chat-one'}
        self.state = target_paths(self.cfg, 'user', self.env, self.home, None)['state_file']
        self.store = workers.Store(self.state)
        self.payload = {'run_id': 'dot-run', 'items': [{
            'item_id': 'review', 'variant': 'ct-reviewer', 'prompt': 'private-task-marker',
            'read_paths': ['input.txt'], 'write_paths': [],
        }]}
        self.reply = {'batch_id': 'dot-run', 'status': 'ok', 'error': None, 'items': [{
            'item_id': 'review', 'status': 'ok', 'result': 'private-result-marker', 'error': None,
            'task_name': 'review-worker', 'sub_agent': {
                'model': 'gpt-6.2-sol', 'reasoning_effort': 'ultra', 'source': 'dot_report',
            },
        }]}
        self.submitted = []
        self.enterContext(patch.object(workers.sys, 'platform', 'win32'))
        self.enterContext(patch.object(workers, 'current_workspace', return_value=self.workspace))
        self.find_executable = self.enterContext(patch.object(dot, 'find_executable',
                                                               return_value=self.base / 'codex.exe'))
        self.transport = self.enterContext(patch.object(dot, 'dispatch', side_effect=self.deliver))

    def deliver(self, executable, prompt, request_id, timeout, response, *, batch_id,
                reconcile, authorize_send, **kwargs):
        if reconcile:
            self.assertEqual(prompt, '')
            self.assertIsNone(authorize_send)
        else:
            self.assertIn(f'END_{request_id}', prompt)
            self.assertIn(self.payload['items'][0]['prompt'], prompt)
            with authorize_send():
                self.submitted.append(request_id)
            response['delivery'] = 'unknown'
        return json.dumps({**self.reply, 'batch_id': batch_id})

    def control(self, provider, action):
        return workers.control(self.cfg, self.env, self.home, provider, action)

    def status(self):
        return workers.status(self.cfg, self.env, self.home)

    def execute(self, operation, payload):
        return workers.execute(self.cfg, self.env, self.home, 'dot', operation, payload, ROOT)

    def run_dot(self):
        return self.execute('run', self.payload)

    def ack(self):
        return self.execute('ack', {'run_id': 'dot-run', 'evidence': 'Compared the workspace diff.'})

    def rejected(self, reason, action):
        with self.assertRaises(workers.CliWorkerError) as caught:
            action()
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception

    def row(self):
        with self.store.transaction(create=False) as connection:
            return self.store.run(connection, 'dot-run')

    def test_default_off_blocks_dot_before_executable_or_transport(self):
        self.assertFalse(self.status()['dot']['enabled'])
        self.assertFalse(self.store.path.exists())
        self.find_executable.reset_mock()
        self.rejected('WORKER_OFF', self.run_dot)
        self.find_executable.assert_not_called()
        self.transport.assert_not_called()
        self.assertFalse(self.store.path.exists())

    def test_rejects_relative_or_workspace_local_codex_home(self):
        with patch.dict(self.env, CODEX_HOME='relative-profile'):
            self.rejected('DOT_ABSOLUTE_CODEX_HOME_REQUIRED', lambda: self.control('dot', 'on'))
        with patch.dict(self.env, CODEX_HOME=str(self.workspace / 'profile')):
            self.rejected('DOT_CODEX_HOME_INSIDE_WORKSPACE', lambda: self.control('all', 'on'))
        self.assertFalse(self.store.path.exists())

    def test_control_is_scoped_and_all_changes_both_providers(self):
        self.assertEqual(workers.parse_command('/coding-team dot on'), ('dot', 'on'))
        self.assertEqual(workers.parse_command('$coding-team dot off'), ('dot', 'off'))
        self.assertIsNone(workers.parse_command('/coding-team dot on now'))
        self.assertIsNone(workers.parse_command('please /coding-team dot on'))
        self.assertTrue(self.control('dot', 'on')['enabled'])
        self.assertFalse(self.status()['agy']['enabled'])
        with patch.dict(self.env, CODEX_THREAD_ID='chat-two'):
            self.assertFalse(self.status()['dot']['enabled'])
        with patch.object(workers, 'current_workspace', return_value=self.other_workspace):
            self.assertFalse(self.status()['dot']['enabled'])
        actions = self.control('all', 'on')['external_workers']
        self.assertEqual(set(actions), {'agy', 'dot'})
        self.assertTrue(all(activation['enabled'] for activation in actions.values()))
        actions = self.control('all', 'off')['external_workers']
        self.assertTrue(all(not activation['enabled'] for activation in actions.values()))

    def test_initial_all_activation_rolls_back_when_second_provider_update_fails(self):
        update = workers.Store.set_activation

        def fail_dot(store, connection, owner, enabled):
            if owner[-1] == 'dot':
                raise workers.StateError('STATE_UNAVAILABLE')
            return update(store, connection, owner, enabled)

        with patch.object(workers.Store, 'set_activation', fail_dot):
            self.rejected('STATE_UNAVAILABLE', lambda: self.control('all', 'on'))
        self.assertFalse(self.status()['agy']['enabled'])
        self.assertFalse(self.status()['dot']['enabled'])

    def test_confirmed_result_keeps_exclusive_reservation_until_ack(self):
        self.control('dot', 'on')
        result = self.run_dot()
        self.assertEqual((result['status'], result['delivery']), ('NEEDS_ACK', 'confirmed'))
        self.assertTrue(result['requires_ack'])
        self.assertEqual(result['batch'], self.reply)
        self.assertEqual(result['execution_evidence']['distinct_task_names_observed'], 1)
        self.assertEqual(self.submitted, [result['request_id']])
        self.assertEqual(self.row()['state'], 'NEEDS_ACK')
        self.assertTrue(self.status()['agy']['workspace_busy'])
        self.assertNotIn(b'private-task-marker', self.store.path.read_bytes())
        self.assertNotIn(b'private-result-marker', self.store.path.read_bytes())
        self.rejected('DOT_ROOM_BUSY', lambda: self.execute('run', {**self.payload, 'run_id': 'second'}))
        self.assertEqual(self.transport.call_count, 1)
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.assertEqual(self.row()['state'], 'ACKNOWLEDGED')
        self.assertFalse(self.status()['agy']['workspace_busy'])
        self.assertEqual(self.execute('run', {**self.payload, 'run_id': 'second'})['status'], 'NEEDS_ACK')

    def test_ack_rejects_changed_read_inputs_and_keeps_reservation(self):
        self.control('dot', 'on')
        self.run_dot()
        (self.workspace / 'input.txt').write_text('changed', encoding='utf-8')
        error = self.rejected('DOT_READ_SCOPE_CHANGED', self.ack)
        self.assertTrue(error.requires_ack)
        self.assertEqual(self.row()['state'], 'NEEDS_ACK')
        (self.workspace / 'input.txt').write_text('baseline', encoding='utf-8')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_read_only_ack_detects_unassigned_git_changes(self):
        self.control('dot', 'on')
        fingerprint = workers._fingerprints

        def git_snapshot(workspace, scope):
            return {**fingerprint(workspace, scope), 'head': 'a' * 40}

        with (patch.object(workers, '_fingerprints', side_effect=git_snapshot),
              patch.object(dot, '_git_status', return_value=[' M existing.txt']) as git_status):
            (self.workspace / 'existing.txt').write_text('preexisting edit', encoding='utf-8')
            self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
            for entries in ([' M existing.txt', '?? unexpected.txt'], [' M existing.txt', '!! ignored/']):
                git_status.return_value = entries
                error = self.rejected('DOT_OUT_OF_SCOPE_CHANGES', self.ack)
                self.assertTrue(error.requires_ack)
            git_status.return_value = [' M existing.txt']
            (self.workspace / 'existing.txt').write_text('changed again', encoding='utf-8')
            self.rejected('DOT_OUT_OF_SCOPE_CHANGES', self.ack)
            (self.workspace / 'existing.txt').write_text('preexisting edit', encoding='utf-8')
            self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_report_uncertain_when_persisting_reply_fails_after_submit(self):
        self.control('dot', 'on')
        with patch.object(workers.Store, 'finish', side_effect=workers.StateError('STATE_UNAVAILABLE')):
            result = self.run_dot()
        self.assertEqual((result['status'], result['run_id']), ('UNKNOWN', 'dot-run'))
        self.assertTrue(result['requires_ack'])
        self.assertTrue(self.row()['metadata']['submitted'])
        self.assertEqual(self.execute('reconcile', self.payload)['status'], 'NEEDS_ACK')

    def test_rejects_staged_baseline_before_dispatch_even_for_review(self):
        self.control('dot', 'on')
        baseline = {'head': 'a' * 40, 'inputs': {'input.txt': 'b' * 64}}
        with (patch.object(workers, '_fingerprints', return_value=baseline),
              patch.object(dot, '_git_status', return_value=['MM unrelated.txt'])):
            self.rejected('DOT_REQUIRES_UNSTAGED_WORKSPACE', self.run_dot)
        self.transport.assert_not_called()
        self.assertFalse(self.status()['dot']['room_busy'])

    def test_unknown_child_blocks_ack_and_other_workspace_dot_dispatch(self):
        self.control('dot', 'on')
        self.reply.update(status='error')
        self.reply['items'][0].update(status='error', result=None,
                                      error={'code': 'task_state_unknown', 'message': 'Unconfirmed.'})
        result = self.run_dot()
        self.assertEqual((result['status'], result['delivery'], result['reason']),
                         ('UNKNOWN', 'confirmed', 'DOT_ITEM_STATE_UNKNOWN'))
        self.assertTrue(result['requires_ack'])
        self.assertEqual(self.row()['state'], 'UNKNOWN')
        self.rejected('DOT_RUN_NOT_READY_FOR_ACK', self.ack)
        with patch.object(workers, 'current_workspace', return_value=self.other_workspace):
            self.control('dot', 'on')
            self.rejected('DOT_ROOM_BUSY', lambda: self.execute('run', {**self.payload, 'run_id': 'second'}))
        self.assertEqual(self.transport.call_count, 1)

    def test_timeout_after_submit_can_reconcile_read_only_with_exact_assignment_while_off(self):
        self.control('dot', 'on')

        def lose_reply(*args, **kwargs):
            self.deliver(*args, **kwargs)
            raise dot.ReviewError('private transport timeout detail')

        self.transport.side_effect = lose_reply
        result = self.run_dot()
        self.assertEqual((result['status'], result['delivery'], result['reason']),
                         ('UNKNOWN', 'unknown', 'DOT_TRANSPORT_INCOMPLETE'))
        self.assertTrue(result['requires_ack'])
        self.assertTrue(self.row()['metadata']['submitted'])
        self.assertNotIn('private transport timeout detail', json.dumps(result))
        self.control('dot', 'off')
        self.rejected('DOT_RUN_NOT_READY_FOR_ACK', self.ack)
        changed = deepcopy(self.payload)
        changed['items'][0]['prompt'] = 'Different assignment.'
        self.rejected('DOT_RECONCILE_ASSIGNMENT_MISMATCH', lambda: self.execute('reconcile', changed))
        self.assertEqual(self.transport.call_count, 1)

        self.transport.side_effect = self.deliver
        receipt = self.execute('reconcile', self.payload)
        self.assertEqual((receipt['status'], receipt['delivery']), ('NEEDS_ACK', 'confirmed'))
        self.assertEqual(receipt['request_id'], result['request_id'])
        self.assertEqual(self.submitted, [result['request_id']])
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_off_on_during_composition_blocks_send_with_old_epoch(self):
        self.control('dot', 'on')

        def stale(*args, **kwargs):
            self.control('dot', 'off')
            self.control('dot', 'on')
            return self.deliver(*args, **kwargs)

        self.transport.side_effect = stale
        result = self.run_dot()
        self.assertEqual((result['status'], result['delivery'], result['reason']),
                         ('ERROR', 'not_sent', 'WORKER_ACTIVATION_CHANGED'))
        self.assertFalse(result['requires_ack'])
        self.assertEqual(self.submitted, [])
        self.assertEqual(self.row()['state'], 'NOT_STARTED')
        self.assertFalse(self.status()['dot']['workspace_busy'])

    def test_ack_and_reconcile_reject_another_chat_or_workspace(self):
        self.control('dot', 'on')
        self.run_dot()
        for wrong_owner in (
            patch.dict(self.env, CODEX_THREAD_ID='chat-two'),
            patch.object(workers, 'current_workspace', return_value=self.other_workspace),
        ):
            with wrong_owner:
                self.rejected('RUN_OWNER_MISMATCH', self.ack)
                self.rejected('RUN_OWNER_MISMATCH', lambda: self.execute('reconcile', self.payload))
        self.assertEqual(self.row()['state'], 'NEEDS_ACK')
        self.assertEqual(self.transport.call_count, 1)

    def test_cross_item_read_write_or_write_write_overlap_is_rejected_before_dispatch(self):
        self.control('dot', 'on')
        write = {'item_id': 'patch', 'variant': 'ct-developer', 'prompt': 'Patch.',
                 'read_paths': [], 'write_paths': ['input.txt']}
        for items in (
            [self.payload['items'][0], write],
            [write, self.payload['items'][0]],
            [write, {**write, 'item_id': 'other-patch'}],
        ):
            with self.subTest(items=items):
                self.rejected('DOT_ITEM_SCOPE_OVERLAP', lambda: self.execute('run', {**self.payload, 'items': items}))
        self.find_executable.assert_not_called()
        self.transport.assert_not_called()
        self.assertIsNone(self.row())


if __name__ == '__main__':
    unittest.main()
