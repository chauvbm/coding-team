"""Managed Dot controller integration with a simulated terminal transport."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from threading import Barrier, Event
import time
import unittest
from unittest.mock import patch
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import ct_cli_worker_state as worker_state  # noqa: E402
import ct_cli_workers as workers  # noqa: E402
import coding_team  # noqa: E402
import ct_dot_models  # noqa: E402
import ct_dot_worker as dot  # noqa: E402
from ct_platform import load_platform, target_paths  # noqa: E402


class DotWorkerTests(unittest.TestCase):
    def setUp(self):
        # A directory under the checkout also works in Windows' workspace sandbox.
        self.base = ROOT / ('.dot-worker-test-' + uuid4().hex)
        self.base.mkdir()
        self.addCleanup(self.remove_fixture)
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
        self.enterContext(patch.object(ct_dot_models, 'list_models', return_value=[
            {'model': 'gpt-6.2-sol', 'display_name': 'Sol', 'reasoning_efforts': ['ultra']},
            {'model': 'gpt-6.3-astra', 'display_name': 'Astra', 'reasoning_efforts': ['high', 'persistent']},
        ]))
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
        result = workers.control(self.cfg, self.env, self.home, provider, action)
        if (provider, action) == ('dot', 'on') and not result['ready']:
            self.select_settings()
        return result

    def select_settings(self, model='1', effort='1'):
        choice = workers.control(self.cfg, self.env, self.home, 'dot', 'agent')
        selected = workers.control(self.cfg, self.env, self.home, 'dot', 'agent',
                                   dot_selection=(choice['selection_id'], model, effort))
        return selected['model_settings']

    def status(self):
        return workers.status(self.cfg, self.env, self.home)

    def claude_status(self):
        cfg = load_platform('claude-code', ROOT)
        env = {'CLAUDE_CODE_SESSION_ID': 'claude-chat',
               'CLAUDE_CONFIG_DIR': str(self.home / 'claude-profile')}
        return workers.status(cfg, env, self.home)['agy']

    def execute(self, operation, payload):
        return workers.execute(self.cfg, self.env, self.home, 'dot', operation, payload, ROOT)

    def run_dot(self):
        return self.execute('run', self.payload)

    def ack(self, run_id='dot-run'):
        return self.execute('ack', {'run_id': run_id, 'evidence': 'Compared the workspace diff.'})

    def rejected(self, reason, action):
        with self.assertRaises(workers.CliWorkerError) as caught:
            action()
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception

    def row(self, run_id='dot-run'):
        with self.store.transaction(create=False) as connection:
            return self.store.run(connection, run_id)

    def fake_lease_clock(self):
        self.lease_elapsed = 0
        self.enterContext(patch.object(worker_state, 'time', side_effect=lambda: 1700000000 + self.lease_elapsed))
        self.enterContext(patch.object(worker_state, 'monotonic', side_effect=lambda: 1000 + self.lease_elapsed))

    def remove_fixture(self):
        def retry_readonly_file(remove, name, exc_info):
            # Git creates its loose object files with the Windows read-only attribute.
            path = Path(name)
            if (not isinstance(exc_info[1], PermissionError) or not path.is_file()
                    or not path.resolve().is_relative_to(self.base.resolve())):
                raise exc_info[1]
            path.chmod(stat.S_IREAD | stat.S_IWRITE)
            remove(name)

        self.assertTrue(self.base.resolve().is_relative_to(ROOT))
        for attempt in range(5):
            try:
                shutil.rmtree(self.base, onerror=retry_readonly_file)
                return
            except PermissionError as exc:
                if getattr(exc, 'winerror', None) != 32 or attempt == 4:
                    raise
                time.sleep(0.1)

    def git(self, *args, stdin=None):
        git = shutil.which('git')
        if git is None:
            self.skipTest('Git is required for tracked read roots')
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith('GIT_')}
        env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        return subprocess.run(
            [git, '-C', str(self.workspace), '-c', 'core.autocrlf=false', '-c', 'core.symlinks=false',
             '-c', 'user.name=Dot Test', '-c', 'user.email=dot-test@example.invalid',
             '-c', 'commit.gpgSign=false', *args],
            input=stdin, check=True, capture_output=True, env=env,
        ).stdout.decode('utf-8').strip()

    def put(self, name, text):
        path = self.workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def commit_fixture(self):
        self.git('add', '--', '.')
        self.git('commit', '-qm', 'Test fixture')

    def setup_resume_writer(self):
        self.git('init', '-q', '--template=')
        self.put('code.txt', 'initial')
        self.put('unrelated.txt', 'untouched')
        self.commit_fixture()
        self.payload['items'][0].update(variant='ct-developer', read_roots=['.'], write_paths=['code.txt'])
        self.control('dot', 'on')

    def followup(self, run_id, *, predecessor=None):
        previous = self.payload['run_id'] if predecessor is None else predecessor
        self.payload.update(run_id=run_id, resume_run_id=previous)
        for item in self.payload['items']:
            item['prompt'] = f'Apply the next change for {run_id}.'
        for result in self.reply['items']:
            result['continuation'] = {'operation': 'continue', 'tool_name': 'collaboration.followup_task',
                                      'target': result['task_name'], 'accepted': True}
        return self.payload

    def test_default_off_blocks_dot_before_executable_or_transport(self):
        self.assertFalse(self.status()['dot']['enabled'])
        self.assertFalse(self.store.path.exists())
        self.find_executable.reset_mock()
        self.rejected('WORKER_OFF', self.run_dot)
        self.find_executable.assert_not_called()
        self.transport.assert_not_called()
        self.assertFalse(self.store.path.exists())

    def test_enabled_dot_requires_an_agent_choice_before_fresh_dispatch(self):
        activation = workers.control(self.cfg, self.env, self.home, 'dot', 'on')
        self.assertTrue(activation['enabled'])
        self.assertFalse(activation['ready'])
        self.assertIsNone(self.execute('inspect', None)['requested_model'])
        self.find_executable.reset_mock()
        self.rejected('DOT_AGENT_SETTINGS_REQUIRED', self.run_dot)
        self.find_executable.assert_not_called()
        self.transport.assert_not_called()
        self.assertIsNone(self.row())

    def test_new_batches_use_and_persist_the_selected_settings(self):
        self.control('dot', 'on')
        selected = self.select_settings('2', '2')
        self.assertEqual(selected, {'model': 'gpt-6.3-astra', 'reasoning_effort': 'persistent'})
        self.reply['items'][0]['sub_agent'].update(selected)

        inspect = self.execute('inspect', None)
        self.assertEqual((inspect['requested_model'], inspect['requested_reasoning_effort']),
                         ('gpt-6.3-astra', 'persistent'))
        self.assertFalse(inspect['availability_verified'])
        result = self.run_dot()
        self.assertEqual(result['status'], 'NEEDS_ACK')
        self.assertEqual((result['requested_model'], result['requested_reasoning_effort']),
                         ('gpt-6.3-astra', 'persistent'))
        prompt = self.transport.call_args.args[1]
        self.assertIn('model gpt-6.3-astra and reasoning effort persistent', prompt)
        self.assertNotIn('gpt-6.2-sol', prompt)
        self.assertEqual(self.row()['requested_model'], 'gpt-6.3-astra')
        self.assertEqual(self.row()['metadata']['worker_settings'], selected)
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_model_change_during_composition_prevents_unselected_dispatch(self):
        self.control('dot', 'on')

        def stale(*args, **kwargs):
            self.select_settings('2', '1')
            return self.deliver(*args, **kwargs)

        self.transport.side_effect = stale
        result = self.run_dot()
        self.assertEqual((result['status'], result['delivery'], result['reason']),
                         ('ERROR', 'not_sent', 'WORKER_ACTIVATION_CHANGED'))
        self.assertFalse(self.submitted)
        self.assertEqual(self.row()['state'], 'NOT_STARTED')
        self.assertEqual(self.row()['metadata']['worker_settings'],
                         {'model': 'gpt-6.2-sol', 'reasoning_effort': 'ultra'})

    def test_reconcile_and_followup_use_frozen_settings_after_reselection(self):
        self.control('dot', 'on')
        initial = self.select_settings('2', '2')
        self.reply['items'][0]['sub_agent'].update(initial)

        def lose_reply(*args, **kwargs):
            self.deliver(*args, **kwargs)
            raise dot.ReviewError('Temporary timeout.')

        self.transport.side_effect = lose_reply
        result = self.run_dot()
        self.assertEqual(result['status'], 'UNKNOWN')
        self.select_settings('1', '1')
        self.control('dot', 'off')
        self.transport.side_effect = self.deliver
        recovered = self.execute('reconcile', self.payload)
        self.assertEqual(recovered['status'], 'NEEDS_ACK')
        self.assertEqual((recovered['requested_model'], recovered['requested_reasoning_effort']),
                         ('gpt-6.3-astra', 'persistent'))
        self.assertEqual(self.submitted, [result['request_id']])
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

        self.control('dot', 'on')
        self.followup('round-two')
        continued = self.run_dot()
        self.assertEqual(continued['status'], 'NEEDS_ACK')
        self.assertEqual(continued['batch']['items'][0]['task_name'], 'review-worker')
        prompt = ' '.join(self.transport.call_args.args[1].split())
        self.assertIn('original launch settings are model gpt-6.3-astra and reasoning effort persistent', prompt)
        self.assertEqual(self.row('round-two')['metadata']['worker_settings'], initial)
        self.assertEqual(self.ack('round-two')['status'], 'ACKNOWLEDGED')

        self.payload.pop('resume_run_id')
        self.payload['run_id'] = 'dot-fresh'
        self.reply['items'][0].pop('continuation')
        self.reply['items'][0].update(task_name='fresh-worker')
        self.reply['items'][0]['sub_agent'].update(model='gpt-6.2-sol', reasoning_effort='ultra')
        fresh = self.run_dot()
        self.assertEqual(fresh['status'], 'NEEDS_ACK')
        self.assertEqual((fresh['requested_model'], fresh['requested_reasoning_effort']), ('gpt-6.2-sol', 'ultra'))

    def test_rejects_relative_or_workspace_local_codex_home(self):
        with patch.dict(self.env, CODEX_HOME='relative-profile'):
            self.rejected('DOT_ABSOLUTE_CODEX_HOME_REQUIRED', lambda: self.control('dot', 'on'))
        with patch.dict(self.env, CODEX_HOME=str(self.workspace / 'profile')):
            self.rejected('DOT_CODEX_HOME_INSIDE_WORKSPACE', lambda: self.control('all', 'on'))
        self.assertFalse(self.store.path.exists())

    def test_dot_preflight_failure_keeps_agy_status_and_bulk_off_available(self):
        with patch.dict(self.env, CODEX_HOME=str(self.workspace / 'profile')):
            self.assertTrue(self.control('agy', 'on')['enabled'])
            status = self.status()
            self.assertTrue(status['agy']['enabled'])
            self.assertEqual(status['dot']['preflight_error']['reason'], 'DOT_CODEX_HOME_INSIDE_WORKSPACE')
            result = workers.control_all(self.cfg, self.env, self.home, 'off')
            self.assertTrue(result['ok'])
            self.assertFalse(self.status()['agy']['enabled'])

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
        self.assertTrue(self.claude_status()['workspace_busy'])
        self.assertNotIn('private transport timeout detail', json.dumps(result))
        self.control('dot', 'off')
        self.rejected('DOT_RUN_NOT_READY_FOR_ACK', self.ack)
        changed = deepcopy(self.payload)
        changed['items'][0]['prompt'] = 'Different assignment.'
        self.rejected('DOT_RECONCILE_ASSIGNMENT_MISMATCH', lambda: self.execute('reconcile', changed))
        self.assertEqual(self.transport.call_count, 1)

        self.transport.side_effect = self.deliver
        with_explicit_empty_roots = deepcopy(self.payload)
        with_explicit_empty_roots['items'][0]['read_roots'] = []
        receipt = self.execute('reconcile', with_explicit_empty_roots)
        self.assertEqual((receipt['status'], receipt['delivery']), ('NEEDS_ACK', 'confirmed'))
        self.assertEqual(receipt['request_id'], result['request_id'])
        self.assertEqual(self.submitted, [result['request_id']])
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.assertFalse(self.claude_status()['workspace_busy'])

    def test_new_dot_batch_can_wait_twenty_minutes(self):
        self.fake_lease_clock()
        self.control('dot', 'on')
        self.payload['timeout_seconds'] = 1201
        self.rejected('INVALID_PAYLOAD', self.run_dot)
        self.transport.assert_not_called()
        self.payload['timeout_seconds'] = 1200

        def after_previous_limit(*args, **kwargs):
            self.assertEqual(args[3], 1200)
            self.lease_elapsed = 900
            return self.deliver(*args, **kwargs)

        self.transport.side_effect = after_previous_limit
        result = self.run_dot()
        self.assertEqual(result['status'], 'NEEDS_ACK')
        self.assertEqual(result['lease_expires_at'], 1700001200)
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_legacy_dot_reservation_still_expires_at_ten_minutes(self):
        lease = {'lease_expires_at': 1700000600, 'lease_started_tick': 1000}
        # A backward wall-clock correction must not extend an old lease.
        with (
            patch.object(worker_state, 'time', return_value=1700000300),
            patch.object(worker_state, 'monotonic', return_value=1600),
        ):
            self.assertEqual(worker_state.dot_lease_remaining(lease), 0)

    def test_account_switch_in_same_profile_cannot_extend_the_original_lease(self):
        self.fake_lease_clock()
        self.control('dot', 'on')
        seen_accounts = []

        def switchable_transport(*args, **kwargs):
            account = kwargs['env']['SIMULATED_ACCOUNT']
            seen_accounts.append(account)
            reply = self.deliver(*args, **kwargs)
            if account == 'A' and kwargs['batch_id'] == 'dot-run':
                raise dot.ReviewError('Session ended after Enter.')
            return reply

        self.transport.side_effect = switchable_transport
        with patch.dict(self.env, SIMULATED_ACCOUNT='A'):
            self.assertEqual(self.run_dot()['status'], 'UNKNOWN')
        with patch.dict(self.env, CODEX_THREAD_ID='chat-two', SIMULATED_ACCOUNT='B'):
            self.lease_elapsed = worker_state.DOT_LEASE_SECONDS - 1
            error = self.rejected('DOT_ROOM_BUSY', lambda: self.control('all', 'on'))
            self.assertEqual(error.detail['lease_remaining_seconds'], 1)
            self.assertEqual(error.detail['run_id'], 'dot-run')
            self.assertFalse(self.status()['dot']['enabled'])
            self.assertFalse(self.status()['agy']['enabled'])
            self.lease_elapsed = worker_state.DOT_LEASE_SECONDS
            self.assertFalse(self.status()['dot']['room_busy'])
            self.assertFalse(self.status()['dot']['workspace_busy'])
            self.control('dot', 'on')
            self.assertEqual(self.execute('run', {**self.payload, 'run_id': 'account-b'})['status'], 'NEEDS_ACK')
            self.assertEqual(self.ack('account-b')['status'], 'ACKNOWLEDGED')
        with patch.dict(self.env, SIMULATED_ACCOUNT='A'):
            self.assertEqual(self.execute('run', {**self.payload, 'run_id': 'account-a-again'})['status'], 'NEEDS_ACK')
        self.assertEqual(seen_accounts, ['A', 'B', 'A'])
        self.assertTrue(self.row()['metadata']['submitted'])
        self.assertEqual(self.row()['state'], 'UNKNOWN')

    def test_shared_worktree_lease_expires_across_codex_profiles(self):
        self.fake_lease_clock()
        self.control('dot', 'on')
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        with patch.dict(self.env, CODEX_THREAD_ID='chat-two', CODEX_HOME=str(self.home / 'other-profile')):
            self.control('dot', 'on')
            self.assertFalse(self.status()['dot']['room_busy'])
            self.assertTrue(self.status()['dot']['workspace_busy'])
            other_run = {**self.payload, 'run_id': 'other-profile-run'}
            self.rejected('WORKSPACE_BUSY', lambda: self.execute('run', other_run))
            self.lease_elapsed = worker_state.DOT_LEASE_SECONDS
            self.assertFalse(self.status()['dot']['workspace_busy'])
            self.assertEqual(self.execute('run', other_run)['status'], 'NEEDS_ACK')
            self.assertEqual(self.ack(other_run['run_id'])['status'], 'ACKNOWLEDGED')
        self.rejected('DOT_ACK_LEASE_SUPERSEDED', self.ack)
        self.assertEqual(self.row()['state'], 'NEEDS_ACK')

    def test_picker_checks_the_room_on_open_and_before_saving_choices(self):
        self.fake_lease_clock()
        self.control('dot', 'on')
        with patch.dict(self.env, CODEX_THREAD_ID='chat-two'):
            self.control('dot', 'on')
            picker = workers.control(self.cfg, self.env, self.home, 'dot', 'agent')
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        with patch.dict(self.env, CODEX_THREAD_ID='chat-two'):
            self.rejected('DOT_ROOM_BUSY', self.select_settings)
            self.rejected('DOT_ROOM_BUSY', lambda: workers.control(
                self.cfg, self.env, self.home, 'dot', 'agent',
                dot_selection=(picker['selection_id'], '2', '1')))
            self.lease_elapsed = worker_state.DOT_LEASE_SECONDS
            self.assertEqual(self.select_settings('2')['model'], 'gpt-6.3-astra')

    def test_confirmed_handoff_waits_for_the_exact_run_then_releases_before_expiry(self):
        self.fake_lease_clock()
        self.control('dot', 'on')
        other_chat = {**self.env, 'CODEX_THREAD_ID': 'chat-two'}

        def enable_other(handoff_run):
            args = coding_team._parser().parse_args([
                'command', '/coding-team dot on', '--platform', 'codex', '--dot-handoff-run', handoff_run,
            ])
            result, code = coding_team._controls(args, other_chat, self.home)
            self.assertEqual(code, 0)
            return result

        def check_while_working(*args, **kwargs):
            self.rejected('DOT_ROOM_BUSY', lambda: enable_other('dot-run'))
            return self.deliver(*args, **kwargs)

        self.transport.side_effect = check_while_working
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.rejected('DOT_ROOM_BUSY', lambda: enable_other('some-other-run'))
        self.assertTrue(enable_other('dot-run')['enabled'])
        self.assertFalse(self.status()['dot']['room_busy'])
        self.assertFalse(self.status()['dot']['workspace_busy'])
        self.assertEqual(self.row()['state'], 'NEEDS_ACK')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_late_reply_cannot_reclaim_lease_while_two_chats_race_at_expiry(self):
        self.fake_lease_clock()
        self.control('dot', 'on')
        for chat in ('chat-two', 'chat-three'):
            with patch.dict(self.env, CODEX_THREAD_ID=chat):
                self.control('dot', 'on')
        sent = Event()
        allow_reply = Event()
        contender_start = Barrier(2)

        def slow_first(*args, **kwargs):
            reply = self.deliver(*args, **kwargs)
            if kwargs['batch_id'] == 'dot-run':
                sent.set()
                self.assertTrue(allow_reply.wait(15))
            return reply

        def compete(chat):
            contender_start.wait(timeout=10)
            try:
                return workers.execute(self.cfg, {**self.env, 'CODEX_THREAD_ID': chat}, self.home,
                                       'dot', 'run', {**self.payload, 'run_id': chat}, ROOT)
            except workers.CliWorkerError as error:
                return error.as_dict()

        self.transport.side_effect = slow_first
        with ThreadPoolExecutor(max_workers=3) as pool:
            old = pool.submit(self.run_dot)
            try:
                self.assertTrue(sent.wait(10))
                self.lease_elapsed = worker_state.DOT_LEASE_SECONDS
                contenders = [pool.submit(compete, chat) for chat in ('chat-two', 'chat-three')]
                results = [contender.result(timeout=10) for contender in contenders]
            finally:
                allow_reply.set()
            late = old.result(timeout=10)
        self.assertCountEqual([result['status'] for result in results], ['NEEDS_ACK', 'ERROR'])
        winner = next(result for result in results if result['status'] == 'NEEDS_ACK')
        loser = next(result for result in results if result['status'] == 'ERROR')
        self.assertEqual((loser['reason'], loser['run_id']), ('DOT_ROOM_BUSY', winner['run_id']))
        self.assertEqual((late['status'], late['reason'], late['requires_ack']), ('UNKNOWN', 'DOT_LEASE_EXPIRED', False))
        self.assertNotIn('batch', late)
        self.assertEqual(self.row()['state'], 'UNKNOWN')
        self.assertNotIn('dot_items', self.row()['metadata'])
        self.assertEqual(self.status()['dot']['room_holder']['run_id'], winner['run_id'])
        self.assertNotEqual(late['request_id'], winner['request_id'])

    def test_expiry_before_enter_prevents_the_old_runner_from_sending(self):
        self.fake_lease_clock()
        self.control('dot', 'on')

        def expired_composer(*args, **kwargs):
            self.lease_elapsed = worker_state.DOT_LEASE_SECONDS
            return self.deliver(*args, **kwargs)

        self.transport.side_effect = expired_composer
        result = self.run_dot()
        self.assertEqual((result['status'], result['reason']), ('ERROR', 'DOT_LEASE_EXPIRED'))
        self.assertEqual(self.submitted, [])
        self.assertEqual(self.row()['state'], 'NOT_STARTED')
        self.assertFalse(self.status()['dot']['workspace_busy'])

    def test_legacy_undated_runs_cannot_keep_the_room_or_worktree_busy(self):
        self.control('dot', 'on')
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        with self.store.transaction() as connection:
            metadata = self.store.run(connection, 'dot-run')['metadata']
            del metadata['lease_expires_at']
            del metadata['lease_started_tick']
            connection.execute('UPDATE runs SET metadata=? WHERE run_id=?', (json.dumps(metadata), 'dot-run'))
        self.assertFalse(self.status()['dot']['room_busy'])
        self.assertFalse(self.claude_status()['workspace_busy'])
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
        self.assertFalse(self.claude_status()['workspace_busy'])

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
        self.find_executable.reset_mock()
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

    def test_read_roots_fingerprint_only_indexed_regular_files_plus_exact_reads(self):
        self.git('init', '-q', '--template=')
        self.put('.gitignore', '*.tmp\n')
        self.put('tree/logic.py', 'committed')
        self.put('tree/nested/test_logic.py', 'test')
        self.put('tree_extra/sibling.py', 'outside the root')
        self.commit_fixture()

        # Write Git index modes without requiring Windows symlink privileges or a network submodule.
        link_target = b'../input.txt'
        blob = self.git('hash-object', '-w', '--stdin', stdin=link_target)
        commit = self.git('rev-parse', 'HEAD')
        self.git('update-index', '--add', '--cacheinfo', f'120000,{blob},tree/indexed-link')
        self.git('update-index', '--add', '--cacheinfo', f'160000,{commit},tree/indexed-submodule')
        self.put('tree/indexed-link', link_target.decode('ascii'))
        self.git('commit', '-qm', 'Index non-regular entries')

        self.put('tree/logic.py', 'current working-tree bytes')
        self.put('tree/untracked.txt', 'excluded')
        self.put('tree/ignored.tmp', 'excluded')
        self.put('tree/exact.tmp', 'included by the exact assignment')
        self.payload['items'][0].update(read_roots=['tree'], read_paths=['input.txt', 'tree/exact.tmp'])
        self.control('dot', 'on')
        result = self.run_dot()
        self.assertEqual(result['status'], 'NEEDS_ACK')
        self.assertEqual(result['baseline']['inputs'], {
            name: hashlib.sha256((self.workspace / name).read_bytes()).hexdigest()
            for name in ('input.txt', 'tree/exact.tmp', 'tree/logic.py', 'tree/nested/test_logic.py')
        })

        prompt = self.transport.call_args.args[1]
        inline = prompt.split('\n<BATCH_INPUT>\n', 1)[1].lstrip()
        batch, _ = json.JSONDecoder().raw_decode(inline)
        scope = next(line.removeprefix('Scope: ') for line in batch['items'][0]['prompt'].splitlines()
                     if line.startswith('Scope: '))
        sent = json.loads(scope)
        self.assertEqual(sent['read_roots'], ['tree'])
        self.assertEqual(sent['read_paths'], ['input.txt', 'tree/exact.tmp'])

    def test_read_roots_reject_bad_or_empty_roots_before_transport(self):
        self.git('init', '-q', '--template=')
        self.put('tracked/file.txt', 'committed')
        self.commit_fixture()
        self.put('untracked/file.txt', 'untracked')
        (self.workspace / 'empty').mkdir()
        self.control('dot', 'on')
        for roots, reason in (
            (['tracked/../untracked'], 'INVALID_ASSIGNMENT'),
            (['tracked/.'], 'INVALID_ASSIGNMENT'),
            ('tracked', 'INVALID_ASSIGNMENT'),
            (['input.txt'], 'DOT_INVALID_READ_ROOT'),
            (['missing'], 'DOT_INVALID_READ_ROOT'),
            (['empty'], 'DOT_INVALID_READ_ROOT'),
            (['untracked'], 'DOT_INVALID_READ_ROOT'),
        ):
            with self.subTest(roots=roots):
                self.payload['items'][0]['read_roots'] = roots
                self.rejected(reason, self.run_dot)
        self.transport.assert_not_called()
        self.assertIsNone(self.row())

    def test_full_repository_read_root_excludes_indexed_nonregular_and_untracked_files(self):
        self.git('init', '-q', '--template=')
        self.put('.gitignore', '*.tmp\n')
        self.put('README.md', 'top level')
        self.put('tree/deep/file.txt', 'nested')
        self.commit_fixture()
        link_target = b'input.txt'
        blob = self.git('hash-object', '-w', '--stdin', stdin=link_target)
        commit = self.git('rev-parse', 'HEAD')
        self.git('update-index', '--add', '--cacheinfo', f'120000,{blob},indexed-link')
        self.git('update-index', '--add', '--cacheinfo', f'160000,{commit},tree/indexed-submodule')
        self.put('indexed-link', link_target.decode('ascii'))
        self.git('commit', '-qm', 'Index non-regular entries')
        self.put('untracked.txt', 'excluded')
        self.put('ignored.tmp', 'excluded')
        self.put('tree/exact.tmp', 'explicit read')
        self.payload['items'][0].update(read_roots=['.'], read_paths=['tree/exact.tmp'])
        self.control('dot', 'on')
        result = self.run_dot()
        self.assertEqual(result['status'], 'NEEDS_ACK')
        self.assertEqual(result['baseline']['inputs'], {
            name: hashlib.sha256((self.workspace / name).read_bytes()).hexdigest()
            for name in ('.gitignore', 'README.md', 'input.txt', 'tree/deep/file.txt', 'tree/exact.tmp')
        })
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_large_repository_read_root_and_exact_read_paths_run_reconcile_and_ack(self):
        self.git('init', '-q', '--template=')
        names = [f'f/f{index:03}' for index in range(513)]
        for name in names:
            self.put(name, 'tracked')
        self.commit_fixture()
        self.control('dot', 'on')
        self.payload['items'][0].update(read_roots=['.'], read_paths=['input.txt'])
        result = self.run_dot()
        self.assertEqual(result['status'], 'NEEDS_ACK')
        self.assertEqual(set(result['baseline']['inputs']), {'input.txt', *names})
        receipt = self.execute('reconcile', self.payload)
        self.assertEqual(receipt['status'], 'NEEDS_ACK')
        self.assertEqual(receipt['request_id'], result['request_id'])
        self.assertEqual(receipt['baseline'], result['baseline'])
        self.assertEqual(self.submitted, [result['request_id']])
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

        self.payload['run_id'] = 'large-subdirectory'
        self.payload['items'][0].update(read_roots=['f'], read_paths=['input.txt'])
        result = self.run_dot()
        self.assertEqual(result['status'], 'NEEDS_ACK')
        self.assertEqual(set(result['baseline']['inputs']), {'input.txt', *names})
        self.assertEqual(self.execute('ack', {'run_id': 'large-subdirectory', 'evidence': 'Verified reads.'})['status'],
                         'ACKNOWLEDGED')

        self.payload['run_id'] = 'explicit-reads'
        self.payload['items'][0].update(read_roots=[], read_paths=names)
        result = self.run_dot()
        self.assertEqual(result['status'], 'NEEDS_ACK')
        self.assertEqual(set(result['baseline']['inputs']), set(names))
        self.assertEqual(self.execute('ack', {'run_id': 'explicit-reads', 'evidence': 'Verified reads.'})['status'],
                         'ACKNOWLEDGED')

    def test_full_repo_root_does_not_enable_directory_writes_or_staged_snapshot(self):
        self.git('init', '-q', '--template=')
        self.git('add', '--', 'input.txt')
        self.control('dot', 'on')
        item = self.payload['items'][0]
        item['read_roots'] = ['.']
        self.rejected('DOT_REQUIRES_UNSTAGED_WORKSPACE', self.run_dot)
        self.git('commit', '-qm', 'Initial commit')
        item.update(variant='ct-developer', write_paths=['.'])
        self.rejected('INVALID_ASSIGNMENT', self.run_dot)
        item.update(variant='ct-reviewer', write_paths=[], read_paths=['.'])
        self.rejected('INVALID_ASSIGNMENT', self.run_dot)
        self.transport.assert_not_called()

    def test_read_roots_reject_links_in_an_indexed_regular_paths_ancestor(self):
        self.git('init', '-q', '--template=')
        original = self.put('tree/nested/file.txt', 'tracked')
        self.commit_fixture()
        target = self.put('elsewhere/file.txt', 'would be read through the link').parent
        original.unlink()
        original.parent.rmdir()
        if os.name == 'nt':
            result = subprocess.run(['cmd.exe', '/c', 'mklink', '/J', str(original.parent), str(target)],
                                    capture_output=True, text=True)
            if result.returncode != 0:
                self.skipTest(f'Junction unavailable: {result.stderr.strip()}')
        else:
            try:
                original.parent.symlink_to(target, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f'Directory symlink unavailable: {exc}')

        self.control('dot', 'on')
        self.payload['items'][0]['read_roots'] = ['tree']
        with self.assertRaises(workers.CliWorkerError):
            self.run_dot()
        self.transport.assert_not_called()
        self.assertIsNone(self.row())

    def test_read_root_overlaps_another_items_write_or_check_output_in_either_order(self):
        self.git('init', '-q', '--template=')
        self.put('tree/existing.txt', 'tracked')
        self.commit_fixture()
        self.control('dot', 'on')
        reader = {**self.payload['items'][0], 'read_roots': ['tree']}
        writer = {'item_id': 'patch', 'variant': 'ct-developer', 'prompt': 'Patch.', 'read_paths': []}
        verifier = {'item_id': 'check', 'variant': 'ct-reviewer-verify', 'prompt': 'Check.',
                    'read_paths': [], 'write_paths': []}
        for other in (
            {**writer, 'write_paths': ['tree/existing.txt']},
            {**writer, 'write_paths': ['tree/nested/new.txt']},
            {**verifier, 'check_outputs': ['tree/report.txt']},
        ):
            for items in ([reader, other], [other, reader]):
                with self.subTest(items=items):
                    self.rejected('DOT_ITEM_SCOPE_OVERLAP',
                                  lambda: self.execute('run', {**self.payload, 'items': items}))
        self.transport.assert_not_called()
        self.assertIsNone(self.row())

    def test_full_repository_read_root_rejects_any_other_items_writer_or_check_output(self):
        self.git('init', '-q', '--template=')
        self.put('tree/existing.txt', 'tracked')
        self.commit_fixture()
        self.control('dot', 'on')
        reader = {**self.payload['items'][0], 'read_roots': ['.']}
        writer = {'item_id': 'patch', 'variant': 'ct-developer', 'prompt': 'Patch.', 'read_paths': []}
        verifier = {'item_id': 'check', 'variant': 'ct-reviewer-verify', 'prompt': 'Check.',
                    'read_paths': [], 'write_paths': []}
        for other in (
            {**writer, 'write_paths': ['tree/existing.txt']},
            {**writer, 'write_paths': ['outside/new.txt']},
            {**verifier, 'check_outputs': ['new-report.txt']},
        ):
            for items in ([reader, other], [other, reader]):
                with self.subTest(items=items):
                    self.rejected('DOT_ITEM_SCOPE_OVERLAP',
                                  lambda: self.execute('run', {**self.payload, 'items': items}))
        self.transport.assert_not_called()
        self.assertIsNone(self.row())

    def test_independent_read_only_items_may_share_the_full_repository(self):
        self.git('init', '-q', '--template=')
        self.put('tree/file.txt', 'tracked')
        self.commit_fixture()
        first = self.payload['items'][0]
        first.update(read_roots=['.'])
        self.payload['items'].append({**first, 'item_id': 'review-tests', 'prompt': 'Review tests.'})
        self.reply['items'].append({**self.reply['items'][0], 'item_id': 'review-tests',
                                    'task_name': 'tests-worker'})
        self.control('dot', 'on')
        result = self.run_dot()
        self.assertEqual(result['status'], 'NEEDS_ACK')
        self.assertEqual(result['execution_evidence']['distinct_task_names_observed'], 2)
        self.assertEqual(set(result['baseline']['inputs']), {'input.txt', 'tree/file.txt'})
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_full_repo_reader_can_write_own_exact_path_but_not_collateral_paths(self):
        self.git('init', '-q', '--template=')
        self.put('tree/assigned.txt', 'before')
        collateral = self.put('tree/collateral.txt', 'untouched')
        self.commit_fixture()
        self.payload['items'][0].update(variant='ct-developer', read_roots=['.'],
                                        write_paths=['tree/assigned.txt', 'new-file.txt'])
        self.control('dot', 'on')
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.put('tree/assigned.txt', 'permitted change')
        self.put('new-file.txt', 'permitted create')
        self.put('tree/collateral.txt', 'unassigned change')
        self.rejected('DOT_OUT_OF_SCOPE_CHANGES', self.ack)
        self.assertEqual(self.row()['state'], 'NEEDS_ACK')
        collateral.write_text('untouched', encoding='utf-8')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_read_root_changes_before_submission_prevent_send(self):
        self.git('init', '-q', '--template=')
        self.put('tree/file.txt', 'original')
        self.commit_fixture()
        self.payload['items'][0]['read_roots'] = ['tree']
        self.control('dot', 'on')

        def changed_before_send(*args, **kwargs):
            self.put('tree/file.txt', 'changed before Enter')
            return self.deliver(*args, **kwargs)

        self.transport.side_effect = changed_before_send
        result = self.run_dot()
        self.assertEqual((result['status'], result['delivery'], result['reason']),
                         ('ERROR', 'not_sent', 'DOT_READ_SCOPE_CHANGED'))
        self.assertFalse(result['requires_ack'])
        self.assertEqual(self.submitted, [])
        self.assertEqual(self.row()['state'], 'NOT_STARTED')

    def test_ack_detects_newly_indexed_file_in_read_root(self):
        self.git('init', '-q', '--template=')
        self.put('tree/file.txt', 'original')
        self.commit_fixture()
        self.payload['items'][0]['read_roots'] = ['tree']
        self.control('dot', 'on')
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.put('tree/new.txt', 'new tracked member')
        self.git('add', '--', 'tree/new.txt')
        self.rejected('DOT_READ_SCOPE_CHANGED', self.ack)
        self.assertEqual(self.row()['state'], 'NEEDS_ACK')

    def test_ack_allows_assigned_deletion_of_last_file_in_own_read_root(self):
        self.git('init', '-q', '--template=')
        tracked = self.put('tree/file.txt', 'obsolete')
        self.commit_fixture()
        self.payload['items'][0].update(variant='ct-developer', read_roots=['tree'],
                                        write_paths=['tree/file.txt'])
        self.control('dot', 'on')
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        tracked.unlink()
        tracked.parent.rmdir()
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_reconcile_uses_original_expansion_when_read_root_no_longer_exists(self):
        self.git('init', '-q', '--template=')
        tracked = self.put('tree/file.txt', 'tracked')
        self.commit_fixture()
        self.payload['items'][0]['read_roots'] = ['tree']
        self.control('dot', 'on')
        sent = self.run_dot()
        self.assertEqual(sent['status'], 'NEEDS_ACK')
        self.assertIn('tree/file.txt', sent['baseline']['inputs'])

        self.git('rm', '--', 'tree/file.txt')
        self.assertFalse(tracked.parent.exists())
        self.control('dot', 'off')
        receipt = self.execute('reconcile', self.payload)
        self.assertEqual(receipt['status'], 'NEEDS_ACK')
        self.assertEqual(receipt['request_id'], sent['request_id'])
        self.assertEqual(receipt['baseline'], sent['baseline'])
        self.assertEqual(self.submitted, [sent['request_id']])

    def test_resume_three_rounds_same_worker_changes_same_file_without_commits(self):
        self.fake_lease_clock()
        self.setup_resume_writer()
        head = self.git('rev-parse', 'HEAD')
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.put('code.txt', 'round one')
        self.lease_elapsed = worker_state.DOT_LEASE_SECONDS + 1
        self.assertFalse(self.status()['dot']['room_busy'])
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

        for round_number, run_id in enumerate(('round-two', 'round-three'), start=2):
            self.lease_elapsed += 900
            previous = self.payload['run_id']
            payload = self.followup(run_id)
            result = self.run_dot()
            self.assertEqual(result['status'], 'NEEDS_ACK')
            self.assertEqual(result['lease_expires_at'], 1700000000 + self.lease_elapsed + worker_state.DOT_LEASE_SECONDS)
            self.assertEqual(result['batch']['items'][0]['task_name'], 'review-worker')
            prompt = self.transport.call_args.args[1]
            self.assertIn('collaboration.followup_task', prompt)
            inline = prompt.split('\n<BATCH_INPUT>\n', 1)[1].lstrip()
            assignment, _ = json.JSONDecoder().raw_decode(inline)
            self.assertEqual(assignment['continuations']['review'], {
                'root_batch_id': 'dot-run', 'previous_batch_id': previous,
                'round': round_number, 'task_name': 'review-worker',
            })
            self.put('code.txt', f'change {round_number}')
            self.assertEqual(self.ack(payload['run_id'])['status'], 'ACKNOWLEDGED')
            self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(len(set(self.submitted)), 3)
        self.assertEqual((self.workspace / 'code.txt').read_text(encoding='utf-8'), 'change 3')

        stale = self.followup('stale-round', predecessor='dot-run')
        self.rejected('DOT_RESUME_ITEM_USED', lambda: self.execute('run', stale))
        self.assertEqual(self.transport.call_count, 3)

    def test_resume_requires_acknowledgment_and_same_owner(self):
        self.setup_resume_writer()
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.followup('round-two')
        self.rejected('DOT_ROOM_BUSY', self.run_dot)
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        for owner_change in (patch.dict(self.env, CODEX_THREAD_ID='chat-two'),
                             patch.object(workers, 'current_workspace', return_value=self.other_workspace)):
            with owner_change:
                self.control('dot', 'on')
                self.rejected('RUN_OWNER_MISMATCH', self.run_dot)
        self.assertEqual(self.transport.call_count, 1)

    def test_resume_rejects_changed_role_paths_and_root_scope(self):
        self.setup_resume_writer()
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.followup('round-two')
        item = self.payload['items'][0]
        for changed_fields in (
            {'variant': 'ct-reviewer', 'write_paths': []},
            {'read_paths': ['input.txt', 'unrelated.txt']},
            {'write_paths': ['unrelated.txt']},
            {'read_roots': []},
            {'item_id': 'different'},
        ):
            with self.subTest(changed_fields=changed_fields):
                changed = {**self.payload, 'items': [{**item, **changed_fields}]}
                self.rejected('DOT_RESUME_SCOPE_MISMATCH', lambda: self.execute('run', changed))
        self.assertEqual(self.transport.call_count, 1)

    def test_resume_rejects_changes_since_acknowledgment_including_index_and_head(self):
        self.setup_resume_writer()
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.put('code.txt', 'reviewed first change')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.followup('round-two')
        # Same path is writable by the worker, but must still begin from the acknowledged bytes.
        self.put('code.txt', 'edited after ack')
        self.rejected('DOT_RESUME_SNAPSHOT_CHANGED', self.run_dot)
        self.put('code.txt', 'reviewed first change')
        self.put('unrelated.txt', 'unreviewed collateral')
        self.rejected('DOT_RESUME_SNAPSHOT_CHANGED', self.run_dot)
        self.put('unrelated.txt', 'untouched')
        self.put('untracked.txt', 'unreviewed new path')
        self.rejected('DOT_RESUME_SNAPSHOT_CHANGED', self.run_dot)
        (self.workspace / 'untracked.txt').unlink()
        self.git('add', '--', 'code.txt')
        self.rejected('DOT_RESUME_SNAPSHOT_CHANGED', self.run_dot)
        self.git('commit', '-qm', 'Commit after ACK')
        self.rejected('DOT_RESUME_SNAPSHOT_CHANGED', self.run_dot)
        self.assertEqual(self.transport.call_count, 1)

    def test_resume_snapshot_is_rechecked_at_submission(self):
        self.setup_resume_writer()
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.followup('round-two')

        def changed_before_send(*args, **kwargs):
            self.put('code.txt', 'changed after admission')
            return self.deliver(*args, **kwargs)

        self.transport.side_effect = changed_before_send
        result = self.run_dot()
        self.assertEqual((result['status'], result['delivery'], result['reason']),
                         ('ERROR', 'not_sent', 'DOT_RESUME_SNAPSHOT_CHANGED'))
        self.assertFalse(result['requires_ack'])
        self.assertEqual(self.row('round-two')['state'], 'NOT_STARTED')
        self.assertEqual(len(self.submitted), 1)
        self.put('code.txt', 'initial')
        self.transport.side_effect = self.deliver
        self.followup('round-retry', predecessor='dot-run')
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')

    def test_resume_requires_successful_distinct_worker_identity(self):
        self.setup_resume_writer()
        original_payload = deepcopy(self.payload)
        original_reply = deepcopy(self.reply)
        for index, mode in enumerate(('failed', 'null', 'duplicate')):
            with self.subTest(mode=mode):
                self.payload = deepcopy(original_payload)
                self.reply = deepcopy(original_reply)
                self.payload['run_id'] = f'identity-{index}'
                if mode == 'failed':
                    self.reply['status'] = 'error'
                    self.reply['items'][0].update(status='error', result=None,
                        error={'code': 'task_failed', 'message': 'Task failed.'})
                elif mode == 'null':
                    self.reply['items'][0].update(task_name=None, sub_agent=None)
                else:
                    self.payload['items'][0].update(variant='ct-reviewer', write_paths=[])
                    self.payload['items'].append({**self.payload['items'][0], 'item_id': 'another'})
                    self.reply['items'].append({**self.reply['items'][0], 'item_id': 'another'})
                self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
                self.assertEqual(self.ack(self.payload['run_id'])['status'], 'ACKNOWLEDGED')
                self.followup(f'resume-identity-{index}')
                self.payload['items'] = self.payload['items'][:1]
                self.rejected('DOT_RESUME_UNAVAILABLE', self.run_dot)
                self.assertEqual(self.transport.call_count, index + 1)

    def test_resume_subset_cannot_change_unselected_items_files(self):
        self.git('init', '-q', '--template=')
        self.put('first.txt', 'first original')
        self.put('second.txt', 'second original')
        self.commit_fixture()
        first = self.payload['items'][0]
        first.update(variant='ct-developer', read_paths=[], write_paths=['first.txt'])
        self.payload['items'].append({**first, 'item_id': 'other', 'write_paths': ['second.txt']})
        self.reply['items'].append({**self.reply['items'][0], 'item_id': 'other', 'task_name': 'other-worker'})
        self.control('dot', 'on')
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.put('first.txt', 'first reviewed')
        self.put('second.txt', 'second reviewed')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.payload['items'] = self.payload['items'][:1]
        self.reply['items'] = self.reply['items'][:1]
        self.followup('round-two')
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.put('first.txt', 'continuation changed first')
        self.put('second.txt', 'collateral change')
        self.rejected('DOT_OUT_OF_SCOPE_CHANGES', lambda: self.ack('round-two'))
        self.assertEqual(self.row('round-two')['state'], 'NEEDS_ACK')
        self.put('second.txt', 'second reviewed')
        self.assertEqual(self.ack('round-two')['status'], 'ACKNOWLEDGED')

    def test_resume_inherits_unselected_ignored_read_path_across_rounds(self):
        self.git('init', '-q', '--template=')
        self.put('.gitignore', 'private/\n')
        self.put('first.txt', 'original')
        self.commit_fixture()
        private = self.put('private/sibling.txt', 'original ignored input')
        first = self.payload['items'][0]
        first.update(variant='ct-developer', read_paths=[], write_paths=['first.txt'])
        self.payload['items'].append({'item_id': 'other', 'variant': 'ct-reviewer', 'prompt': 'Review.',
                                      'read_paths': ['private/sibling.txt'], 'write_paths': []})
        self.reply['items'].append({**self.reply['items'][0], 'item_id': 'other', 'task_name': 'other-worker'})
        self.control('dot', 'on')
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.put('first.txt', 'first reviewed')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.payload['items'] = self.payload['items'][:1]
        self.reply['items'] = self.reply['items'][:1]
        self.followup('rejected-round')

        def changed_before_send(*args, **kwargs):
            private.write_text('changed after admission', encoding='utf-8')
            return self.deliver(*args, **kwargs)

        self.transport.side_effect = changed_before_send
        blocked = self.run_dot()
        self.assertEqual((blocked['status'], blocked['delivery'], blocked['reason']),
                         ('ERROR', 'not_sent', 'DOT_RESUME_SNAPSHOT_CHANGED'))
        self.assertEqual(len(self.submitted), 1)
        private.write_text('original ignored input', encoding='utf-8')
        self.transport.side_effect = self.deliver

        predecessor = 'dot-run'
        for run_id in ('round-two', 'round-three'):
            self.followup(run_id, predecessor=predecessor)
            result = self.run_dot()
            self.assertEqual(result['status'], 'NEEDS_ACK')
            self.assertEqual(result['batch']['items'][0]['task_name'], 'review-worker')
            self.put('first.txt', f'updated in {run_id}')
            private.write_text(f'collateral mutation in {run_id}', encoding='utf-8')
            self.rejected('DOT_OUT_OF_SCOPE_CHANGES', lambda: self.ack(run_id))
            self.assertEqual(self.row(run_id)['state'], 'NEEDS_ACK')
            self.assertIn('private/sibling.txt', self.row(run_id)['metadata']['guard']['baseline']['inputs'])
            private.write_text('original ignored input', encoding='utf-8')
            self.assertEqual(self.ack(run_id)['status'], 'ACKNOWLEDGED')
            predecessor = run_id

    def test_legacy_dot_run_still_reconciles_and_acks_but_cannot_resume(self):
        self.setup_resume_writer()
        result = self.run_dot()
        self.assertEqual(result['status'], 'NEEDS_ACK')
        # Simulate state persisted before per-item continuation identity was recorded.
        with self.store.transaction() as connection:
            metadata = self.store.run(connection, 'dot-run')['metadata']
            for key in ('item_contracts', 'dot_items', 'all_changes', 'worker_settings'):
                metadata.pop(key, None)
            connection.execute('UPDATE runs SET metadata=? WHERE run_id=?', (json.dumps(metadata), 'dot-run'))
        recovered = self.execute('reconcile', self.payload)
        self.assertEqual(recovered['status'], 'NEEDS_ACK')
        self.assertEqual(recovered['request_id'], result['request_id'])
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.followup('round-two')
        self.rejected('DOT_RESUME_UNAVAILABLE', self.run_dot)
        self.assertEqual(self.submitted, [result['request_id']])

    def test_legacy_followup_can_continue_without_settings_for_new_batches(self):
        self.setup_resume_writer()
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        # Simulate an acknowledged run from before Dot agent selection existed.
        with self.store.transaction() as connection:
            metadata = self.store.run(connection, 'dot-run')['metadata']
            del metadata['worker_settings']
            connection.execute('UPDATE runs SET metadata=? WHERE run_id=?', (json.dumps(metadata), 'dot-run'))
            connection.execute('DROP TABLE dot_preferences')
        self.assertFalse(self.status()['dot']['ready'])
        self.rejected('DOT_AGENT_SETTINGS_REQUIRED', self.run_dot)
        self.followup('round-two')
        result = self.run_dot()
        self.assertEqual(result['status'], 'NEEDS_ACK')
        self.assertEqual((result['requested_model'], result['requested_reasoning_effort']),
                         ('gpt-6.2-sol', 'ultra'))
        self.assertEqual(result['batch']['items'][0]['task_name'], 'review-worker')
        self.assertEqual(self.ack('round-two')['status'], 'ACKNOWLEDGED')

    def test_resume_unknown_delivery_can_reconcile_without_redispatch_while_off(self):
        self.setup_resume_writer()
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.followup('round-two')
        self.control('dot', 'off')
        self.rejected('WORKER_OFF', self.run_dot)
        self.control('dot', 'on')

        def lose_reply(*args, **kwargs):
            self.deliver(*args, **kwargs)
            raise dot.ReviewError('private transport timeout detail')

        self.transport.side_effect = lose_reply
        result = self.run_dot()
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertTrue(result['requires_ack'])
        self.control('dot', 'off')
        self.transport.side_effect = self.deliver
        changed = {**self.payload, 'resume_run_id': 'not-the-predecessor'}
        self.rejected('DOT_RECONCILE_ASSIGNMENT_MISMATCH', lambda: self.execute('reconcile', changed))
        self.put('code.txt', 'continuation changed file')
        receipt = self.execute('reconcile', self.payload)
        self.assertEqual(receipt['status'], 'NEEDS_ACK')
        self.assertEqual(receipt['request_id'], result['request_id'])
        self.assertEqual(len(self.submitted), 2)
        self.assertEqual(receipt['batch']['items'][0]['task_name'], 'review-worker')
        self.assertEqual(self.ack('round-two')['status'], 'ACKNOWLEDGED')

    def test_expired_submitted_followup_cannot_replay_the_predecessor_item(self):
        self.fake_lease_clock()
        self.setup_resume_writer()
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.followup('round-two')

        def lose_reply(*args, **kwargs):
            self.deliver(*args, **kwargs)
            raise dot.ReviewError('Lost after submit.')

        self.transport.side_effect = lose_reply
        self.assertEqual(self.run_dot()['status'], 'UNKNOWN')
        self.lease_elapsed = worker_state.DOT_LEASE_SECONDS
        self.assertFalse(self.status()['dot']['room_busy'])
        self.rejected('DOT_LEASE_EXPIRED', lambda: self.execute('reconcile', self.payload))
        self.followup('replay', predecessor='dot-run')
        self.rejected('DOT_RESUME_ITEM_USED', self.run_dot)
        self.assertEqual(len(self.submitted), 2)

    def test_resume_reply_with_changed_worker_name_keeps_reservation_unknown(self):
        self.setup_resume_writer()
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.followup('round-two')
        self.reply['items'][0]['task_name'] = 'unexpected-new-worker'
        result = self.run_dot()
        self.assertEqual((result['status'], result['reason']), ('UNKNOWN', 'DOT_REPLY_INVALID'))
        self.assertTrue(result['requires_ack'])
        self.rejected('DOT_RUN_NOT_READY_FOR_ACK', lambda: self.ack('round-two'))
        self.assertEqual(self.row('round-two')['state'], 'UNKNOWN')

    def test_resume_rejects_task_name_reported_by_different_fresh_batches(self):
        self.control('dot', 'on')
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        # A different fresh dispatch returned the same name in the same Dot profile.
        self.payload['run_id'] = 'another-initial-batch'
        self.assertEqual(self.run_dot()['status'], 'NEEDS_ACK')
        self.assertEqual(self.ack('another-initial-batch')['status'], 'ACKNOWLEDGED')
        for predecessor in ('dot-run', 'another-initial-batch'):
            with self.subTest(predecessor=predecessor):
                self.followup('ambiguous-resume', predecessor=predecessor)
                self.rejected('DOT_RESUME_UNAVAILABLE', self.run_dot)
        self.assertEqual(len(self.submitted), 2)

    def test_unborn_git_review_resume_checks_untracked_and_staged_changes(self):
        self.git('init', '-q', '--template=')
        self.control('dot', 'on')
        result = self.run_dot()
        self.assertEqual(result['status'], 'NEEDS_ACK')
        self.assertIsNone(result['baseline']['head'])
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.followup('round-two')
        self.put('untracked.txt', 'new file')
        self.rejected('DOT_RESUME_SNAPSHOT_CHANGED', self.run_dot)
        (self.workspace / 'untracked.txt').unlink()
        self.git('add', '--', 'input.txt')
        self.rejected('DOT_RESUME_SNAPSHOT_CHANGED', self.run_dot)
        self.assertEqual(len(self.submitted), 1)


if __name__ == '__main__':
    unittest.main()
