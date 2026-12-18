"""Controller behavior tests; adapter/process doubles avoid real model calls."""
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import shutil
import time
import uuid
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ct_platform

try:
    import ct_cli_workers as workers
except ImportError:
    workers = None


class ControllerContractTests(unittest.TestCase):
    def test_cli_controller_is_available(self):
        self.assertIsNotNone(workers, 'CLI worker controller has not been implemented')


@unittest.skipIf(workers is None, 'controller not implemented yet')
class CliWorkerTests(unittest.TestCase):
    def setUp(self):
        self.base = ROOT / (".cli-test-" + uuid.uuid4().hex)
        self.base.mkdir()
        self.addCleanup(shutil.rmtree, self.base)
        self.workspace = self.base / 'project'
        self.workspace.mkdir()
        (self.workspace / 'input.txt').write_text('baseline', encoding='utf-8')
        self.home = self.base / 'home'
        self.home.mkdir()
        self.cfg = ct_platform.load_platform('codex', ROOT)
        self.env = {'CODEX_THREAD_ID': 'chat-one'}
        self.state = ct_platform.target_paths(self.cfg, 'user', self.env, self.home, None)['state_file']
        self.adapter = FakeAdapter()
        self.start = mock.Mock(side_effect=lambda invocation, **kwargs: FakeHandle())
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(workers, 'current_workspace', return_value=self.workspace).start()
        mock.patch.object(workers, 'adapter_for', return_value=self.adapter).start()
        mock.patch.object(workers, 'process_start', self.start).start()

    def enable(self):
        return workers.control(self.cfg, self.env, self.home, 'agy', 'on')

    def inspect(self):
        return workers.execute(self.cfg, self.env, self.home, 'agy', 'inspect', None, ROOT)

    def do_run(self, **updates):
        payload = {'run_id': 'run-1', 'work_item_id': 'item-1', 'variant': 'ct-developer',
                   'prompt': 'Update assigned file', 'model': 'model-a',
                   'read_paths': ['input.txt'], 'write_paths': ['output.txt']}
        payload.update(updates)
        return workers.execute(self.cfg, self.env, self.home, 'agy', 'run', payload, ROOT)

    def ack(self, run_id='run-1', **updates):
        payload = {'run_id': run_id, 'evidence': 'Compared workspace diff and verified output.'}
        payload.update(updates)
        return workers.execute(self.cfg, self.env, self.home, 'agy', 'ack', payload, ROOT)

    def rejected(self, reason, action):
        with self.assertRaises(workers.CliWorkerError) as caught:
            action()
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception

    def test_default_off_and_status_does_not_create_database(self):
        before = set(self.home.iterdir())
        result = workers.status(self.cfg, self.env, self.home)
        self.assertFalse(result['agy']['enabled'])
        self.assertEqual(set(self.home.iterdir()), before)
        self.rejected('WORKER_OFF', self.inspect)
        self.rejected('WORKER_OFF', self.do_run)
        self.assertEqual(self.adapter.inspections, 0)
        self.start.assert_not_called()

    def test_fresh_opt_in_runs_without_creating_legacy_policy(self):
        self.enable()
        self.assertTrue(workers.status(self.cfg, self.env, self.home)['agy']['enabled'])
        self.assertEqual(self.inspect()['models'][0]['id'], 'model-a')
        self.assertEqual(self.do_run()['status'], 'SUCCESS')
        self.assertFalse(self.state.exists())
        self.assertTrue(self.state.with_name('cli-workers.sqlite3').is_file())
        self.assertTrue(self.state.with_name('state.json.lock').is_file())
        self.env['CODEX_THREAD_ID'] = 'chat-two'
        self.assertFalse(workers.status(self.cfg, self.env, self.home)['agy']['enabled'])
        self.rejected('WORKER_OFF', self.inspect)

    def test_opt_in_ignores_legacy_off_and_corrupt_policy_bytes(self):
        old_off = b'{"schema_version":1,"global_policy":"OFF","chat_policies":{}}'
        self.state.parent.mkdir(parents=True)
        for index, legacy_data in enumerate((old_off, b'not valid JSON')):
            with self.subTest(legacy_data=legacy_data):
                self.state.write_bytes(legacy_data)
                self.enable()
                run_id = f'legacy-{index}'
                self.assertEqual(self.inspect()['models'][0]['id'], 'model-a')
                self.assertEqual(self.do_run(run_id=run_id)['status'], 'SUCCESS')
                self.assertEqual(self.ack(run_id)['status'], 'ACKNOWLEDGED')
                self.assertEqual(self.state.read_bytes(), legacy_data)

    def test_off_during_preflight_prevents_spawn(self):
        self.enable()
        self.adapter.on_inspect = lambda: workers.control(self.cfg, self.env, self.home, 'agy', 'off')
        self.rejected('ACTIVATION_CHANGED', self.do_run)
        self.start.assert_not_called()

    def test_agy_off_on_during_preflight_still_prevents_spawn(self):
        self.enable()

        def change():
            workers.control(self.cfg, self.env, self.home, 'agy', 'off')
            self.enable()

        self.adapter.on_inspect = change
        self.rejected('ACTIVATION_CHANGED', self.do_run)
        self.start.assert_not_called()

    def test_process_starts_under_existing_admission_lock(self):
        self.enable()

        def start(invocation, **kwargs):
            with self.assertRaises(TimeoutError):
                with workers.ct_storage.locked(self.state, timeout=0):
                    pass
            return FakeHandle()

        self.start.side_effect = start
        self.assertEqual(self.do_run()['status'], 'SUCCESS')

    def test_success_keeps_reservation_until_ack_and_does_not_persist_content(self):
        self.enable()
        result = self.do_run(prompt='private-task-marker')
        self.assertEqual(result['status'], 'SUCCESS')
        self.assertEqual(result['response'], 'private-response-marker')
        self.assertTrue(result['requires_ack'])
        self.assertEqual(result['baseline']['inputs']['output.txt'], 'ABSENT')
        self.rejected('WORKSPACE_BUSY', lambda: self.do_run(run_id='run-2', work_item_id='item-2'))
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.rejected('RUN_ID_USED', self.do_run)
        self.assertEqual(self.do_run(run_id='run-2', work_item_id='item-2')['status'], 'SUCCESS')
        for file in self.state.parent.iterdir():
            if file.is_file():
                raw = file.read_bytes()
                self.assertNotIn(b'private-task-marker', raw)
                self.assertNotIn(b'private-response-marker', raw)

    def test_read_role_is_conservatively_exclusive_and_not_given_shell(self):
        self.enable()
        self.do_run(variant='ct-reviewer', write_paths=[])
        self.assertFalse(self.adapter.prepared['can_write'])
        self.assertFalse(self.adapter.prepared['can_shell'])
        self.env['CODEX_THREAD_ID'] = 'chat-two'
        self.enable()
        self.rejected('WORKSPACE_BUSY', lambda: self.do_run(run_id='run-2'))

    def test_different_workspace_can_run_while_first_requires_ack(self):
        self.enable()
        self.do_run()
        other = self.base / 'other-worktree'
        other.mkdir()
        (other / 'input.txt').write_text('other', encoding='utf-8')
        with mock.patch.object(workers, 'current_workspace', return_value=other):
            self.enable()
            self.assertEqual(self.do_run(run_id='run-2')['status'], 'SUCCESS')

    def test_workspace_busy_status_is_aggregate_without_owner_details(self):
        self.enable()
        self.do_run()
        self.env['CODEX_THREAD_ID'] = 'chat-two'
        self.enable()
        status = workers.status(self.cfg, self.env, self.home)['agy']
        self.assertEqual(status['active_runs'], 0)
        self.assertIs(status.get('workspace_busy'), True)
        self.assertNotIn('run-1', json.dumps(status))
        self.assertNotIn('chat-one', json.dumps(status))
        nested = self.workspace / 'nested'
        nested.mkdir()
        separate = self.base / 'project-extra'
        separate.mkdir()
        for path, expected in ((nested, True), (separate, False)):
            with self.subTest(path=path), mock.patch.object(workers, 'current_workspace', return_value=path):
                self.assertIs(workers.status(self.cfg, self.env, self.home)['agy']['workspace_busy'], expected)
        self.env['CODEX_THREAD_ID'] = 'chat-one'
        self.ack()
        self.assertFalse(workers.status(self.cfg, self.env, self.home)['agy']['workspace_busy'])

    def test_lost_commit_confirmation_preserves_run_id_and_workspace_hold(self):
        self.enable()
        transaction = workers.Store.transaction

        @contextmanager
        def fail_after_commit(store, *, create=True):
            with transaction(store, create=create) as connection:
                yield connection
            if create:
                raise sqlite3.OperationalError('private commit diagnostic')

        with mock.patch.object(workers.Store, 'transaction', fail_after_commit):
            result = self.do_run()
        self.assertEqual((result['status'], result['reason'], result['run_id'], result['requires_ack']),
                         ('UNKNOWN', 'STATE_UNAVAILABLE', 'run-1', True))
        self.assertNotIn('private commit diagnostic', json.dumps(result))
        self.start.assert_not_called()
        self.assertEqual(workers.status(self.cfg, self.env, self.home)['agy']['active_runs'], 1)
        self.rejected('WORKSPACE_BUSY', lambda: self.do_run(run_id='run-2'))

    def test_failed_receipt_write_preserves_run_identity_and_stopped_proof(self):
        self.enable()
        finish = workers.Store.finish

        def fail_receipt(store, connection, run_id, **kwargs):
            if kwargs.get('conversation_id') is not None:
                raise sqlite3.OperationalError('private receipt diagnostic')
            return finish(store, connection, run_id, **kwargs)

        with mock.patch.object(workers.Store, 'finish', fail_receipt):
            result = self.do_run()
        self.assertEqual((result['status'], result['reason'], result['run_id'], result['requires_ack']),
                         ('UNKNOWN', 'STATE_UNAVAILABLE', 'run-1', True))
        self.assertNotIn('private-response-marker', json.dumps(result))
        self.rejected('WORKSPACE_BUSY', lambda: self.do_run(run_id='run-2'))
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.rejected('RESUME_SESSION_UNVERIFIED', lambda: self.do_run(run_id='run-2', resume_run_id='run-1'))

    def test_admission_lock_exit_failure_cancels_handle_and_preserves_hold(self):
        self.enable()
        locked = workers.ct_storage.locked
        handle = mock.Mock()
        handle.wait.return_value = capture()
        self.start.return_value = handle
        self.start.side_effect = None

        @contextmanager
        def fail_after_unlock(path, *args, **kwargs):
            with locked(path, *args, **kwargs):
                yield
            if path == self.state and self.start.called:
                raise OSError('private admission-lock diagnostic')

        with mock.patch.object(workers.ct_storage, 'locked', fail_after_unlock):
            result = self.do_run()
        self.assertEqual((result['status'], result['reason'], result['run_id'], result['requires_ack']),
                         ('UNKNOWN', 'STATE_UNAVAILABLE', 'run-1', True))
        self.assertEqual([event[0] for event in handle.method_calls], ['cancel', 'wait'])
        self.assertLessEqual(handle.wait.call_args.args[0], 1)
        self.rejected('WORKSPACE_BUSY', lambda: self.do_run(run_id='run-2'))

    def test_ack_state_failure_reports_owned_run_and_keeps_hold(self):
        self.enable()
        self.do_run()
        with mock.patch.object(workers.Store, 'acknowledge', side_effect=OSError('private ack diagnostic')):
            error = self.rejected('STATE_UNAVAILABLE', self.ack)
        self.assertEqual((error.run_id, error.requires_ack), ('run-1', True))
        self.rejected('WORKSPACE_BUSY', lambda: self.do_run(run_id='run-2'))
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_missing_ack_baseline_keeps_hold(self):
        self.enable()
        self.do_run()
        store = workers.Store(self.state)
        with store.transaction() as connection:
            metadata = store.run(connection, 'run-1')['metadata']
            del metadata['baseline']
            connection.execute('UPDATE runs SET metadata=? WHERE run_id=?', (json.dumps(metadata), 'run-1'))
        error = self.rejected('STATE_UNAVAILABLE', self.ack)
        self.assertEqual((error.run_id, error.requires_ack), ('run-1', True))
        self.rejected('WORKSPACE_BUSY', lambda: self.do_run(run_id='run-2'))

    def test_ack_is_owner_scoped_and_rejects_live_runner(self):
        self.enable()
        def waiting(timeout):
            self.rejected('RUN_ACTIVE', self.ack)
            return capture()
        self.start.side_effect = lambda invocation, **kwargs: SimpleNamespace(wait=waiting)
        self.do_run()
        self.env['CODEX_THREAD_ID'] = 'chat-two'
        self.rejected('RUN_OWNER_MISMATCH', self.ack)
        self.env['CODEX_THREAD_ID'] = 'chat-one'
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_uncertain_tree_retains_hold_and_cannot_be_acknowledged(self):
        self.enable()
        self.start.side_effect = lambda invocation, **kwargs: FakeHandle(capture(stopped=False, reason='TIMEOUT'))
        result = self.do_run()
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertTrue(result['requires_ack'])
        self.assertIsNone(result['conversation_id'])
        self.assertIsNone(result['response'])
        with mock.patch.object(workers, 'job_is_stopped', return_value=False):
            self.rejected('TREE_NOT_STOPPED', self.ack)
        self.rejected('WORKSPACE_BUSY', lambda: self.do_run(run_id='run-2'))

    def test_decode_crash_retains_stopped_proof_and_can_ack(self):
        self.enable()
        self.adapter.decode_error = RuntimeError('secret diagnostic marker')
        result = self.do_run()
        self.assertEqual(result['reason'], 'ADAPTER_DECODE_FAILED')
        self.assertNotIn('secret diagnostic marker', json.dumps(result))
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_wait_crash_retains_unknown_lease(self):
        self.enable()
        self.start.side_effect = lambda invocation, **kwargs: SimpleNamespace(wait=mock.Mock(side_effect=RuntimeError('raw-secret')))
        result = self.do_run()
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertNotIn('raw-secret', json.dumps(result))
        with mock.patch.object(workers, 'job_is_stopped', return_value=False):
            self.rejected('TREE_NOT_STOPPED', self.ack)

    def test_resume_uses_observed_session_after_ack_only(self):
        self.enable()
        self.do_run()
        self.rejected('RESUME_NOT_ACKNOWLEDGED', lambda: self.do_run(run_id='run-2', resume_run_id='run-1'))
        self.ack()
        result = self.do_run(run_id='run-2', resume_run_id='run-1')
        self.assertEqual(self.adapter.prepared['conversation_id'], 'observed-session')
        self.assertEqual(result['conversation_id'], 'observed-session')
        self.ack('run-2')
        self.rejected('RESUME_OWNER_MISMATCH', lambda: self.do_run(
            run_id='run-3', work_item_id='different-task', resume_run_id='run-2'))

    def test_exhausted_model_rejected_but_unknown_quota_runs(self):
        self.enable()
        self.adapter.remaining = 0
        self.rejected('MODEL_QUOTA_EXHAUSTED', self.do_run)
        self.adapter.remaining = None
        self.assertEqual(self.do_run()['status'], 'SUCCESS')

    def test_unknown_model_or_payload_and_untrusted_session_rejected(self):
        self.enable()
        self.rejected('MODEL_UNAVAILABLE', lambda: self.do_run(model='invented'))
        self.rejected('INVALID_PAYLOAD', lambda: self.do_run(conversation_id='guessed-session'))
        self.rejected('INVALID_PAYLOAD', lambda: self.do_run(pid=1234))

    def test_role_and_file_scope_rejected_before_launch(self):
        self.enable()
        cases = [dict(variant='ct-reviewer'), dict(write_paths=['../escape']),
                 dict(read_paths=['missing.txt']), dict(read_paths=['.']),
                 dict(variant='ct-test-engineer', test_paths=['tests/a.py'], write_paths=['output.txt']),
                 dict(variant='ct-reviewer-verify', write_paths=[], test_paths=['input.txt'])]
        for payload in cases:
            with self.subTest(payload=payload):
                self.rejected('INVALID_ASSIGNMENT', lambda: self.do_run(**payload))
        self.start.assert_not_called()

    def test_linked_file_scope_is_rejected(self):
        target = self.base / 'outside'
        target.write_text('outside')
        try:
            (self.workspace / 'link.txt').symlink_to(target)
        except OSError:
            self.skipTest('symlink privilege unavailable')
        self.enable()
        self.rejected('INVALID_ASSIGNMENT', lambda: self.do_run(read_paths=['link.txt']))

    def test_windows_aliases_case_collisions_and_git_targets_rejected(self):
        self.enable()
        for paths in (['out.'], ['out '], ['NUL.txt'], ['com1/data'], ['folder/.git/config'],
                      ['Input.txt', 'input.txt'], ['a*/out']):
            with self.subTest(paths=paths):
                self.rejected('INVALID_ASSIGNMENT', lambda: self.do_run(write_paths=paths))
        self.start.assert_not_called()

    def test_hardlinked_write_target_rejected(self):
        original = self.base / 'outside.txt'
        original.write_text('keep outside untouched', encoding='utf-8')
        os.link(original, self.workspace / 'output.txt')
        self.enable()
        self.rejected('INVALID_ASSIGNMENT', self.do_run)
        self.assertEqual(original.read_text(encoding='utf-8'), 'keep outside untouched')
        self.start.assert_not_called()

    def test_proven_not_started_failure_releases_reservation(self):
        self.enable()
        exc = RuntimeError('sensitive startup text')
        exc.started = False
        exc.stopped = True
        exc.reason = 'UNSUPPORTED_PLATFORM'
        self.start.side_effect = exc
        result = self.do_run()
        self.assertFalse(result['requires_ack'])
        self.assertEqual(result['reason'], 'UNSUPPORTED_PLATFORM')
        self.start.side_effect = lambda invocation, **kwargs: FakeHandle()
        self.assertEqual(self.do_run(run_id='run-2')['status'], 'SUCCESS')
        self.rejected('RUN_ID_USED', self.do_run)

    def test_off_after_spawn_does_not_prevent_ack(self):
        self.enable()

        def waiting(timeout):
            workers.control(self.cfg, self.env, self.home, 'agy', 'off')
            return capture()

        self.start.side_effect = lambda invocation, **kwargs: SimpleNamespace(wait=waiting)
        self.assertTrue(self.do_run()['requires_ack'])
        self.assertFalse(workers.status(self.cfg, self.env, self.home)['agy']['enabled'])
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    def test_existing_activation_and_run_survive_legacy_policy_removal(self):
        legacy_data = b'{"schema_version":1,"global_policy":"ON","chat_policies":{}}'
        self.state.parent.mkdir(parents=True)
        self.state.write_bytes(legacy_data)
        activation = self.enable()
        self.assertTrue(self.do_run()['requires_ack'])
        self.state.unlink()
        status = workers.status(self.cfg, self.env, self.home)['agy']
        self.assertTrue(status['enabled'])
        self.assertEqual(status['epoch'], activation['epoch'])
        self.assertTrue(status['workspace_busy'])
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.assertEqual(self.do_run(run_id='run-2', resume_run_id='run-1')['status'], 'SUCCESS')
        self.assertFalse(self.state.exists())

    def test_preproof_crash_without_job_identity_cannot_be_released_by_claimed_evidence(self):
        self.enable()
        def waiting(timeout):
            raise KeyboardInterrupt()
        self.start.side_effect = lambda invocation, **kwargs: SimpleNamespace(wait=waiting)
        with self.assertRaises(KeyboardInterrupt):
            self.do_run()
        store = workers.Store(self.state)
        with store.transaction() as connection:
            metadata = store.run(connection, 'run-1')['metadata']
            metadata.pop('job_identity', None)
            connection.execute('UPDATE runs SET metadata=? WHERE run_id=?', (json.dumps(metadata), 'run-1'))
        self.rejected('TREE_NOT_STOPPED', lambda: self.ack(evidence='I claim the process is dead'))
        self.rejected('WORKSPACE_BUSY', lambda: self.do_run(run_id='run-2'))

    @unittest.skipUnless(os.name == 'nt', 'requires Windows Job objects')
    def test_unavailable_job_query_or_other_windows_session_keeps_hold(self):
        import ctypes
        import ct_cli_windows_job as windows

        self.enable()
        self.start.side_effect = lambda invocation, **kwargs: FakeHandle(capture(stopped=False))
        self.assertEqual(self.do_run()['status'], 'UNKNOWN')

        def denied(access, inherit, name):
            ctypes.set_last_error(5)  # ERROR_ACCESS_DENIED
            return None

        with mock.patch.object(windows._api, 'OpenJobObjectW', side_effect=denied):
            self.rejected('TREE_NOT_STOPPED', self.ack)
        other_session = windows.current_session_id() + 1
        with mock.patch.object(windows, 'current_session_id', return_value=other_session):
            self.rejected('TREE_NOT_STOPPED', self.ack)
        self.rejected('WORKSPACE_BUSY', lambda: self.do_run(run_id='run-2'))
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')

    @unittest.skipUnless(os.name == 'nt', 'requires Windows Job objects')
    def test_supervisor_exit_before_receipt_recovers_same_workspace(self):
        self.enable()
        child = subprocess.run([sys.executable, __file__, '--crash-supervisor', str(self.base)],
                               capture_output=True, timeout=12, check=False)
        self.assertEqual(child.returncode, 77, child.stderr.decode(errors='replace'))
        self.assertTrue((self.workspace / 'ready').exists())
        self.assertEqual(workers.status(self.cfg, self.env, self.home)['agy']['active_runs'], 1)
        self.rejected('WORKSPACE_BUSY', lambda: self.do_run(run_id='run-2'))
        self.env['CODEX_THREAD_ID'] = 'chat-two'
        self.rejected('RUN_OWNER_MISMATCH', self.ack)
        self.env['CODEX_THREAD_ID'] = 'chat-one'
        self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        self.rejected('RESUME_SESSION_UNVERIFIED', lambda: self.do_run(run_id='run-2', resume_run_id='run-1'))
        self.assertEqual(self.do_run(run_id='run-2')['status'], 'SUCCESS')
        time.sleep(2)
        self.assertFalse((self.workspace / 'late').exists())

    @unittest.skipUnless(os.name == 'nt', 'requires Windows Job objects')
    def test_existing_job_blocks_ack_until_its_active_processes_stop(self):
        import ct_cli_process as process

        self.enable()
        invocation = process.Invocation(Path(sys.executable), ('-c', 'import time; time.sleep(15)'),
                                        self.workspace, dict(os.environ))
        handle = None
        stopped = False

        def lose_receipt(unused_invocation, **kwargs):
            nonlocal handle
            handle = process.start(invocation, **kwargs)
            return FakeHandle(capture(stopped=False))

        self.start.side_effect = lose_receipt
        try:
            self.assertEqual(self.do_run()['status'], 'UNKNOWN')
            self.rejected('TREE_NOT_STOPPED', self.ack)
            self.rejected('WORKSPACE_BUSY', lambda: self.do_run(run_id='run-2'))
            # Retain an open handle so acknowledgment has to query an existing
            # job with no active processes, instead of using the not-found path.
            handle.job.terminate()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if not handle.job.poll().active_processes:
                    stopped = True
                    break
                time.sleep(.01)
            self.assertTrue(stopped)
            self.assertEqual(self.ack()['status'], 'ACKNOWLEDGED')
        finally:
            if handle is not None:
                handle.job.close()

    def test_plain_complete_command_grammar(self):
        self.assertEqual(workers.parse_command('/coding-team agy on'), ('agy', 'on'))
        self.assertEqual(workers.parse_command('$coding-team agy off'), ('agy', 'off'))
        self.assertEqual(workers.parse_command('/coding-team dot agent'), ('dot', 'agent'))
        self.assertIsNone(workers.parse_command('/coding-team on'))
        for text in ('"/coding-team agy on"', '/coding-team agy on\n/coding-team off',
                     '/coding-team agy on --global', '/coding-team agy auto on',
                     '/coding-team agy agent', '/coding-team all agent', '/coding-team dot agent 1 2'):
            self.assertIsNone(workers.parse_command(text))

    def dot_control(self, action, selection=None, provider='dot'):
        return workers.control(self.cfg, self.env, self.home, provider, action, dot_selection=selection)

    def dot_status(self):
        return workers.status(self.cfg, self.env, self.home)['dot']

    def stub_dot_catalog(self):
        import ct_dot_models

        self.enterContext(mock.patch.object(workers.sys, 'platform', 'win32'))
        return self.enterContext(mock.patch.object(ct_dot_models, 'list_models', return_value=[
            {'model': 'model-a', 'display_name': 'Model A', 'reasoning_efforts': ['low', 'high']},
            {'model': 'model-b', 'display_name': 'Model B', 'reasoning_efforts': ['medium']},
        ]))

    def test_dot_agent_stores_selected_pair_and_unlocks_fresh_dispatch(self):
        catalog = self.stub_dot_catalog()
        self.rejected('WORKER_OFF', lambda: self.dot_control('agent'))
        self.assertTrue(self.dot_control('on')['enabled'])
        self.assertFalse(self.dot_status()['ready'])
        self.assertIsNone(self.dot_status()['model_settings'])
        catalog.assert_not_called()

        picker = self.dot_control('agent')
        self.assertEqual(picker['status'], 'DOT_SELECTION_REQUIRED')
        self.assertEqual(picker['models'], catalog.return_value)
        self.assertIsNone(picker['model_settings'])
        self.assertFalse(self.dot_status()['ready'])
        self.assertEqual(catalog.call_args.kwargs['workspace'], self.workspace)
        self.assertEqual(Path(catalog.call_args.kwargs['env']['CODEX_HOME']), self.home / '.codex')

        updated = self.dot_control('agent', (picker['selection_id'], '1', '2'))
        selected = {'model': 'model-a', 'reasoning_effort': 'high'}
        self.assertTrue(updated['enabled'])
        self.assertEqual(updated['model_settings'], selected)
        observed = self.dot_status()
        self.assertEqual(observed['model_settings'], selected)
        self.assertTrue(observed['ready'])
        self.assertEqual(observed['epoch'], updated['epoch'])
        catalog.assert_called_once()

    def test_dot_agent_checks_indices_and_consumes_only_successful_selection(self):
        self.stub_dot_catalog()
        self.dot_control('on')
        token = self.dot_control('agent')['selection_id']
        for pair in (('0', '1'), ('3', '1'), ('2', '2'), ('1', '0'), ('a', '1'), ('１', '1')):
            with self.subTest(pair=pair):
                self.rejected('INVALID_DOT_SELECTION', lambda: self.dot_control('agent', (token, *pair)))
        self.assertFalse(self.dot_status()['ready'])
        self.assertEqual(self.dot_control('agent', (token, '2', '1'))['model_settings'],
                         {'model': 'model-b', 'reasoning_effort': 'medium'})
        self.rejected('DOT_SELECTION_STALE', lambda: self.dot_control('agent', (token, '1', '1')))

    def test_dot_agent_confirmation_cli_accepts_picker_numbers_only_for_dot_agent(self):
        import coding_team

        self.stub_dot_catalog()
        self.dot_control('on', provider='all')
        parser = coding_team._parser()

        def command(text, *options):
            args = parser.parse_args(['command', text, '--platform', 'codex', *options])
            result, code = coding_team._controls(args, self.env, self.home)
            self.assertEqual(code, 0)
            return result

        picker = command('$coding-team dot agent')
        selection = ('--dot-selection', picker['selection_id'], '1', '1')
        for other in ('/coding-team dot on', '/coding-team all off', '/coding-team status'):
            with self.subTest(command=other):
                self.rejected('INVALID_DOT_SELECTION', lambda: command(other, *selection))
        self.assertEqual(command('/coding-team dot agent', *selection)['model_settings'],
                         {'model': 'model-a', 'reasoning_effort': 'low'})

    def test_dot_agent_rejects_other_owner_superseded_and_off_tokens(self):
        self.stub_dot_catalog()
        self.dot_control('on')
        old_token = self.dot_control('agent')['selection_id']
        token = self.dot_control('agent')['selection_id']
        self.rejected('DOT_SELECTION_STALE', lambda: self.dot_control('agent', (old_token, '1', '1')))

        with mock.patch.dict(self.env, CODEX_THREAD_ID='chat-two'):
            self.dot_control('on')
            self.rejected('DOT_SELECTION_STALE', lambda: self.dot_control('agent', (token, '1', '1')))
        other_workspace = self.base / 'other-workspace'
        other_workspace.mkdir()
        with mock.patch.object(workers, 'current_workspace', return_value=other_workspace):
            self.dot_control('on')
            self.rejected('DOT_SELECTION_STALE', lambda: self.dot_control('agent', (token, '1', '1')))
        with mock.patch.dict(self.env, CODEX_HOME=str(self.base / 'other-profile')):
            self.dot_control('on')
            self.rejected('DOT_SELECTION_STALE', lambda: self.dot_control('agent', (token, '1', '1')))

        self.dot_control('off', provider='all')
        self.dot_control('on')
        self.rejected('DOT_SELECTION_STALE', lambda: self.dot_control('agent', (token, '1', '1')))
        self.assertFalse(self.dot_status()['ready'])

    def test_dot_agent_catalog_failure_and_race_preserve_committed_settings(self):
        catalog = self.stub_dot_catalog()
        enabled = self.dot_control('on')
        token = self.dot_control('agent')['selection_id']
        chosen = self.dot_control('agent', (token, '1', '2'))
        self.assertGreater(chosen['epoch'], enabled['epoch'])

        catalog.side_effect = workers.CliWorkerError('DOT_CATALOG_UNAVAILABLE')
        self.rejected('DOT_CATALOG_UNAVAILABLE', lambda: self.dot_control('agent'))
        self.assertEqual(self.dot_status()['model_settings'], chosen['model_settings'])
        self.assertEqual(self.dot_status()['epoch'], chosen['epoch'])

        def complete_after_off_on(*args, **kwargs):
            self.dot_control('off')
            self.dot_control('on')
            return catalog.return_value

        catalog.side_effect = complete_after_off_on
        self.rejected('DOT_SELECTION_STALE', lambda: self.dot_control('agent'))
        after = self.dot_status()
        self.assertTrue(after['enabled'])
        self.assertEqual(after['model_settings'], chosen['model_settings'])
        self.assertGreater(after['epoch'], chosen['epoch'])

    def test_dot_agent_updates_epoch_only_when_settings_change(self):
        self.stub_dot_catalog()
        self.dot_control('on')
        token = self.dot_control('agent')['selection_id']
        first = self.dot_control('agent', (token, '1', '2'))
        token = self.dot_control('agent')['selection_id']
        self.assertEqual(self.dot_control('agent', (token, '1', '2'))['epoch'], first['epoch'])
        token = self.dot_control('agent')['selection_id']
        change = self.dot_control('agent', (token, '2', '1'))
        self.assertEqual(change['epoch'], first['epoch'] + 1)
        self.assertEqual(self.dot_status()['model_settings'], change['model_settings'])

    def test_dot_agent_status_reads_existing_state_before_creating_picker_table(self):
        self.stub_dot_catalog()
        self.dot_control('on')
        store = workers.Store(self.state)
        with store.transaction() as connection:
            connection.execute('DROP TABLE dot_preferences')
        previous = store.path.read_bytes()
        self.assertTrue(self.dot_status()['enabled'])
        self.assertIsNone(self.dot_status()['model_settings'])
        self.assertEqual(store.path.read_bytes(), previous)

        token = self.dot_control('agent')['selection_id']
        self.dot_control('agent', (token, '2', '1'))
        self.assertEqual(self.dot_status()['model_settings'], {'model': 'model-b', 'reasoning_effort': 'medium'})

    def test_dot_agent_can_replace_incomplete_settings(self):
        self.stub_dot_catalog()
        self.dot_control('on')
        token = self.dot_control('agent')['selection_id']
        self.dot_control('agent', (token, '1', '1'))
        with workers.Store(self.state).transaction() as connection:
            connection.execute("UPDATE dot_preferences SET reasoning_effort=NULL WHERE provider='dot'")
        self.assertFalse(self.dot_status()['ready'])
        picker = self.dot_control('agent')
        self.assertIsNone(picker['model_settings'])
        self.assertTrue(self.dot_control('agent', (picker['selection_id'], '2', '1'))['ready'])


def capture(stopped=True, reason=None):
    return SimpleNamespace(returncode=0, stdout=b'raw stdout secret', stderr=b'raw stderr secret',
                           reason=reason, stopped=stopped)


class FakeHandle:
    def __init__(self, result=None):
        self.result = result or capture()

    def wait(self, timeout):
        return self.result


class FakeAdapter:
    def __init__(self):
        self.inspections = 0
        self.on_inspect = None
        self.remaining = 1.0
        self.decode_error = None
        self.prepared = None

    def find_executable(self, workspace, env, home):
        return home / 'agy.exe'

    def inspect(self, executable, workspace, env):
        self.inspections += 1
        if self.on_inspect:
            self.on_inspect()
        return {'models': [{'id': 'model-a', 'label': 'Model A', 'quota_group': None,
                            'remaining_fraction': self.remaining}],
                'quota_groups': [], 'quota_status': 'KNOWN'}

    def prepare(self, executable, workspace, env, home, **kwargs):
        self.prepared = kwargs
        return SimpleNamespace(executable=executable, cwd=workspace)

    def decode(self, result, **kwargs):
        if self.decode_error:
            raise self.decode_error
        return {'status': 'SUCCESS', 'reason': None, 'effective_model': 'model-a',
                'conversation_id': 'observed-session', 'response': 'private-response-marker'}


def crash_supervisor(base):
    import ct_cli_process as process

    workspace, home = base / 'project', base / 'home'
    cfg = ct_platform.load_platform('codex', ROOT)
    adapter = FakeAdapter()
    descendant = ('from pathlib import Path; import time; Path("ready").touch(); '
                  'time.sleep(1.5); Path("late").touch()')
    worker = f'import subprocess, sys; subprocess.Popen([sys.executable, "-c", {descendant!r}])'
    invocation = process.Invocation(Path(sys.executable), ('-c', worker), workspace, dict(os.environ))

    def start_and_crash(invocation, **kwargs):
        handle = process.start(invocation, **kwargs)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if (workspace / 'ready').exists():
                os._exit(77)
            time.sleep(.01)
        handle.cancel()
        handle.wait(2)
        raise RuntimeError('descendant did not signal readiness')

    payload = {'run_id': 'run-1', 'work_item_id': 'item-1', 'variant': 'ct-developer',
               'prompt': 'Update assigned file', 'model': 'model-a',
               'read_paths': ['input.txt'], 'write_paths': ['output.txt']}
    with (mock.patch.object(workers, 'current_workspace', return_value=workspace),
          mock.patch.object(workers, 'adapter_for', return_value=adapter),
          mock.patch.object(adapter, 'prepare', return_value=invocation),
          mock.patch.object(workers, 'process_start', side_effect=start_and_crash)):
        result = workers.execute(cfg, {'CODEX_THREAD_ID': 'chat-one'}, home, 'agy', 'run', payload, ROOT)
    raise RuntimeError(f'supervisor did not crash; unexpected result {result!r}')


if __name__ == '__main__':
    if sys.argv[1:2] == ['--crash-supervisor']:
        crash_supervisor(Path(sys.argv[2]))
    else:
        unittest.main()
