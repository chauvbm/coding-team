"""Fixture-only Agy protocol and owned process-tree acceptance tests."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import ct_agy_cli as agy
import ct_cli_process as process


class AgyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / 'work'
        self.workspace.mkdir()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.binary = self.root / ('agy.exe' if os.name == 'nt' else 'agy')
        self.binary.write_bytes(b'fixture')
        if os.name != 'nt':
            self.binary.chmod(0o700)

    def capture(self, events, code=0, reason='EXITED', stopped=True):
        return process.Capture(code, b''.join(json.dumps(e).encode() + b'\n' for e in events),
                               b'', reason, stopped)

    def events(self, **changes):
        init = {'model': 'gemini-4-hydrogen-low', 'cwd': str(self.workspace)}
        init.update(changes)
        return [{'event': 'init', 'conversation_id': 'conversation-1', 'init': init},
                {'event': 'result', 'result': {'conversation_id': 'conversation-1',
                 'status': 'SUCCESS', 'response': 'fixture result', 'num_turns': 1}}]

    def test_prepare_pins_model_uses_stdin_and_never_adds_permission_bypass(self):
        invocation = agy.prepare(self.binary, self.workspace, {}, self.home,
            prompt='a task with ; $() and unicode \u03bb', model='gemini-4-hydrogen-low',
            conversation_id='conversation-1', timeout=35, can_write=False, can_shell=False)
        self.assertEqual(invocation.cwd, self.workspace)
        self.assertEqual(invocation.argv[invocation.argv.index('--model') + 1], 'gemini-4-hydrogen-low')
        self.assertEqual(invocation.argv[invocation.argv.index('--conversation') + 1], 'conversation-1')
        event = json.loads(invocation.stdin)
        self.assertEqual(event['message']['content'], 'a task with ; $() and unicode \u03bb')
        self.assertNotIn('a task with', ' '.join(invocation.argv))
        self.assertIn('--disable-slash-commands', invocation.argv)
        self.assertNotIn('--yolo', invocation.argv)
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(list(self.workspace.iterdir()), [])

    def test_discovery_rejects_workspace_decoys_including_path_entry(self):
        decoy = self.workspace / self.binary.name
        decoy.write_bytes(b'project decoy')
        with self.assertRaises(agy.AdapterError) as raised:
            agy.find_executable(self.workspace, {'PATH': str(self.workspace)}, self.home)
        self.assertEqual(raised.exception.reason, 'CLI_NOT_FOUND')
        found = agy.find_executable(self.workspace, {'PATH': str(self.root)}, self.home)
        self.assertEqual(found, self.binary)

    def test_external_process_only_receives_cli_environment(self):
        environment = {'CODEX_THREAD_ID': 'native-leader', 'CLAUDE_CODE_SESSION_ID': 'another-leader',
                       'ANTIGRAVITY_CONVERSATION_ID': 'desktop-chat', 'GEMINI_API_KEY': 'fake-key',
                       'AWS_SESSION_TOKEN': 'fake-token', 'CUSTOM_SECRET': 'fake-secret',
                       'USERPROFILE': str(self.home), 'PATH': os.pathsep.join([str(self.workspace), str(self.root)])}
        invocation = agy.prepare(
            self.binary, self.workspace, environment, self.home,
            prompt='Read the fixture.', model='gemini-4-hydrogen-low',
            conversation_id=None, timeout=35, can_write=False, can_shell=False)
        self.assertEqual(invocation.env, {'USERPROFILE': str(self.home), 'PATH': str(self.root)})
        with patch.object(process, 'start', side_effect=agy.AdapterError('FIXTURE')):
            with self.assertRaises(agy.AdapterError):
                agy.inspect(self.binary, self.workspace, environment)
            self.assertEqual(process.start.call_args.args[0].env, invocation.env)

    def test_shell_role_gets_terminal_with_full_user_rights(self):
        # User decision 2026-12-03: agy shell roles run commands with the user's rights (agy's
        # --sandbox does not confine command writes), so the turn never stops for a confirmation.
        invocation = agy.prepare(self.binary, self.workspace, {}, self.home, prompt='Edit a file',
            model='model', conversation_id=None, timeout=20, can_write=True, can_shell=True)
        settings = json.loads(invocation.argv[invocation.argv.index('--settings') + 1])
        self.assertNotIn('command(*)', settings['permissions']['deny'])
        self.assertIn('command(*)', settings['permissions']['allow'])
        self.assertNotIn('write_file(*)', settings['permissions']['deny'])
        prompt = json.loads(invocation.stdin)['message']['content']
        self.assertIn('run the checks yourself', prompt)
        self.assertIn('--sandbox', invocation.argv)
        # Print mode cannot answer confirmations; agy asks one for every edit_file call.
        self.assertEqual(invocation.argv[invocation.argv.index('--mode') + 1], 'accept-edits')
        self.assertNotIn('--dangerously-skip-permissions', invocation.argv)

    def test_review_role_with_checks_gets_no_terminal_on_agy(self):
        # ct-reviewer-verify has shell:checks but no writes; agy cannot confine commands, so a
        # review there must not be able to change the code it reviews (Codex runs it read-only).
        invocation = agy.prepare(self.binary, self.workspace, {}, self.home, prompt='Verify',
            model='model', conversation_id=None, timeout=20, can_write=False, can_shell=True)
        settings = json.loads(invocation.argv[invocation.argv.index('--settings') + 1])
        self.assertIn('command(*)', settings['permissions']['deny'])
        self.assertNotIn('command(*)', settings['permissions']['allow'])
        prompt = json.loads(invocation.stdin)['message']['content']
        self.assertIn('Report terminal checks for the Leader to run', prompt)

    def test_role_without_shell_keeps_terminal_denied(self):
        invocation = agy.prepare(self.binary, self.workspace, {}, self.home, prompt='Review',
            model='model', conversation_id=None, timeout=20, can_write=False, can_shell=False)
        settings = json.loads(invocation.argv[invocation.argv.index('--settings') + 1])
        self.assertIn('command(*)', settings['permissions']['deny'])
        self.assertNotIn('command(*)', settings['permissions']['allow'])

    def test_read_only_turn_has_no_edit_mode(self):
        invocation = agy.prepare(self.binary, self.workspace, {}, self.home, prompt='Review',
            model='model', conversation_id=None, timeout=20, can_write=False, can_shell=False)
        self.assertNotIn('--mode', invocation.argv)
        settings = json.loads(invocation.argv[invocation.argv.index('--settings') + 1])
        self.assertIn('write_file(*)', settings['permissions']['deny'])

    def test_decode_requires_init_result_and_exact_workspace_session_model(self):
        result = agy.decode(self.capture(self.events()), workspace=self.workspace,
                            model='gemini-4-hydrogen-low', conversation_id=None)
        self.assertEqual(result['status'], 'SUCCESS')
        self.assertEqual(result['response'], 'fixture result')
        self.assertEqual(result['conversation_id'], 'conversation-1')
        self.assertEqual(result['effective_model'], 'gemini-4-hydrogen-low')
        for events in [self.events(cwd=str(self.home)), self.events(model='other'),
                       self.events()[1:], self.events() + self.events(),
                       self.events()[:1], list(reversed(self.events()))]:
            with self.subTest(events=events):
                result = agy.decode(self.capture(events), workspace=self.workspace,
                                    model='gemini-4-hydrogen-low', conversation_id=None)
                self.assertNotEqual(result['status'], 'SUCCESS')
                self.assertIsNone(result.get('conversation_id'))
        result = agy.decode(self.capture(self.events()), workspace=self.workspace,
                            model='gemini-4-hydrogen-low', conversation_id='wrong-session')
        self.assertEqual(result['reason'], 'SESSION_MISMATCH')

    def test_turn_filter_compacts_tool_output_and_preserves_init_and_result(self):
        model = 'gemini-4-hydrogen-low'
        invocation = agy.prepare(self.binary, self.workspace, {}, self.home, prompt='Read the fixture.',
                                 model=model, conversation_id=None, timeout=20, can_write=False, can_shell=False)
        self.assertTrue(callable(invocation.stdout_filter))

        response = 'answer ' * 1000
        init, terminal = self.events(extra='init ' * 1000)
        terminal['result']['response'] = response
        tool = {'event': 'step_update', 'step_update': {
            'step_type': 'tool', 'tool_name': 'read_file', 'tool_info': {'output': 'x' * 12000}}}
        lines = self.capture([init, tool, terminal]).stdout.splitlines(keepends=True)
        filtered = [invocation.stdout_filter(line) for line in lines]

        self.assertEqual(filtered[0], lines[0])
        self.assertEqual(filtered[-1], lines[-1])
        self.assertEqual(json.loads(filtered[1])['step_update']['tool_info']['output'],
                         'x' * 4096 + '...[truncated 7904 chars]')
        capture = process.Capture(0, b''.join(filtered), b'', 'EXITED', True)
        result = agy.decode(capture, workspace=self.workspace, model=model, conversation_id=None)
        self.assertEqual((result['status'], result['response']), ('SUCCESS', response))

    def test_decode_unicode_line_separators_before_and_after_compaction(self):
        model = 'gemini-4-hydrogen-low'
        stdout_filter = agy.prepare(self.binary, self.workspace, {}, self.home, prompt='Read the fixture.',
                                    model=model, conversation_id=None, timeout=20, can_write=False,
                                    can_shell=False).stdout_filter
        response = 'first\u2028second\u2029third\u0085last'
        output_prefix = response.ljust(4096, 'x')
        init, terminal = self.events()
        terminal['result']['response'] = response
        tool = {'event': 'step_update', 'step_update': {'step_type': 'tool', 'tool_name': 'read_file',
                'tool_info': {'output': output_prefix + 'x' * 1000}}}

        for ensure_ascii in (True, False):
            for ending in (b'\n', b'\r\n'):
                with self.subTest(ensure_ascii=ensure_ascii, ending=ending):
                    lines = [json.dumps(event, ensure_ascii=ensure_ascii).encode('utf-8') + ending
                             for event in (init, tool, terminal)]
                    filtered = [stdout_filter(line) for line in lines]
                    self.assertEqual(json.loads(filtered[1])['step_update']['tool_info']['output'],
                                     output_prefix + '...[truncated 1000 chars]')
                    for stage, stream in (('raw', lines), ('compacted', filtered)):
                        with self.subTest(stage=stage):
                            capture = process.Capture(0, b''.join(stream), b'', 'EXITED', True)
                            result = agy.decode(capture, workspace=self.workspace, model=model, conversation_id=None)
                            self.assertEqual((result['status'], result['reason'], result['response']),
                                             ('SUCCESS', 'SUCCESS', response))

    def test_compaction_preserves_denial_at_end_of_long_tool_error(self):
        model = 'gemini-4-hydrogen-low'
        stdout_filter = agy.prepare(self.binary, self.workspace, {}, self.home, prompt='Read the fixture.',
                                    model=model, conversation_id=None, timeout=20, can_write=False,
                                    can_shell=False).stdout_filter
        init, terminal = self.events()
        error = {'type': 'TOOL_ERROR', 'message': 'x' * 5001 + ': Permission denied'}
        tool = {'event': 'step_update', 'step_update': {'step_type': 'tool', 'tool_name': 'read_file',
                'tool_info': {'error': error, 'output': 'x' * 5000}}}
        lines = self.capture([init, tool, terminal]).stdout.splitlines(keepends=True)
        filtered = [stdout_filter(line) for line in lines]

        tool_info = json.loads(filtered[1])['step_update']['tool_info']
        self.assertEqual(tool_info['output'], 'x' * 4096 + '...[truncated 904 chars]')
        self.assertEqual(tool_info['error'], error)
        capture = process.Capture(0, b''.join(filtered), b'', 'EXITED', True)
        result = agy.decode(capture, workspace=self.workspace, model=model, conversation_id=None)
        self.assertEqual((result['status'], result['tool_issues']), ('SUCCESS', {'denied': 1, 'failed': 0}))

    def test_decode_malformed_errors_and_nonzero_are_not_success(self):
        fixtures = [process.Capture(0, b'not json\n', b'secret stderr', 'EXITED', True),
                    self.capture(self.events(), code=2),
                    self.capture(self.events(), reason='TIMEOUT'),
                    self.capture(self.events(), stopped=False)]
        for capture in fixtures:
            result = agy.decode(capture, workspace=self.workspace,
                                model='gemini-4-hydrogen-low', conversation_id=None)
            self.assertNotEqual(result['status'], 'SUCCESS')
            self.assertNotIn('secret stderr', json.dumps(result))

    def test_decode_rejects_nested_agents_from_real_event_shape(self):
        init, terminal = self.events()
        event = {'event': 'step_update',
                 'step_update': {'step_type': 'tool', 'subagent_info': {'subagents': [{'type_name': 'worker'}]}}}
        result = agy.decode(self.capture([init, event, terminal]), workspace=self.workspace,
                            model='gemini-4-hydrogen-low', conversation_id=None)
        self.assertEqual((result['status'], result['reason'], result['response']),
                         ('ERROR', 'NESTED_EXECUTION', 'fixture result'))
        self.assertIs(result['response_untrusted'], True)

    def test_denied_and_failed_tools_are_counted_not_fatal(self):
        # Shapes from agy 1.5.21: the guard blocked these calls and the turn still finished.
        steps = [
            {'step_type': 'tool', 'tool_name': 'mcp_agy-fast_fast_batch_search', 'tool_info': {'error': {
                'type': 'TOOL_ERROR', 'message': 'permission check failed for mcp "agy-fast_fast/batch_search": '
                                                 'Permission denied for mcp(agy-fast_fast/batch_search).'}}},
            {'step_type': 'tool', 'tool_name': 'run_command', 'tool_info': {'error': {
                'type': 'TOOL_ERROR', 'message': 'permission check failed for unsandboxed "Select-String": '
                                                 'Permission denied'}}},
            {'step_type': 'tool', 'tool_name': 'read_file', 'tool_info': {'error': {
                'type': 'TOOL_ERROR', 'message': 'file not found'}}},
        ]
        init, terminal = self.events()
        events = [init] + [{'event': 'step_update', 'step_update': step} for step in steps] + [terminal]
        result = agy.decode(self.capture(events), workspace=self.workspace,
                            model='gemini-4-hydrogen-low', conversation_id=None)
        self.assertEqual((result['status'], result['response']), ('SUCCESS', 'fixture result'))
        self.assertEqual(result['tool_issues'], {'denied': 2, 'failed': 1})

    def test_clean_turn_reports_no_tool_issues(self):
        result = agy.decode(self.capture(self.events()), workspace=self.workspace,
                            model='gemini-4-hydrogen-low', conversation_id=None)
        self.assertEqual(result['tool_issues'], {'denied': 0, 'failed': 0})

    def test_terminal_must_supply_the_verified_session_id(self):
        init, terminal = self.events()
        init['init']['conversation_id'] = init['conversation_id']
        del terminal['result']['conversation_id']
        result = agy.decode(self.capture([init, terminal]), workspace=self.workspace,
                            model='gemini-4-hydrogen-low', conversation_id=None)
        self.assertEqual(result['reason'], 'SESSION_MISMATCH')

    def test_inspect_matches_description_reasoning_suffix_and_limiting_bucket(self):
        models = b'gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)\ngemini-4-neon\tGemini 4 Neon\nother\tOther\n'
        usage = {'status': 'SUCCESS', 'command': {'data': {'groups': [
            {'name': 'group-1', 'description': 'Models within this group: Gemini 4 Neon, Gemini 4 Hydrogen, Orchestrator (Neon)',
             'buckets': [{'remaining_fraction': 0.6, 'reset_time': '2026-12-01T00:00:00Z'},
                         {'remaining_fraction': 0.0, 'reset_time': '2026-12-02T00:00:00Z'}]}]}}}
        captures = [process.Capture(0, models, b'', 'EXITED', True),
                    process.Capture(0, json.dumps(usage).encode(), b'', 'EXITED', True)]
        class Handle:
            def wait(self, timeout):
                return captures.pop(0)
        with patch.object(process, 'start', side_effect=lambda invocation: Handle()) as start:
            result = agy.inspect(self.binary, self.workspace, {})
        self.assertEqual([call.args[0].stdout_filter for call in start.call_args_list], [None, None])
        self.assertEqual(result['models'][0]['quota_group'], 'group-1')
        self.assertEqual(result['models'][0]['remaining_fraction'], 0.0)
        self.assertIsNone(result['models'][2]['remaining_fraction'])

    def test_inspect_retries_models_probe_once_after_transient_failure(self):
        models = process.Capture(0, b'id\tModel\n', b'', 'EXITED', True)
        usage = {'status': 'SUCCESS', 'command': {'data': {'groups': []}}}
        quota = process.Capture(0, json.dumps(usage).encode(), b'', 'EXITED', True)
        failure = process.Capture(1, b'', b'transient', 'EXITED', True)
        with patch.object(process, 'start') as start, patch.object(agy.time, 'sleep') as sleep:
            start.return_value.wait.side_effect = [failure, models, quota]
            result = agy.inspect(self.binary, self.workspace, {})
        self.assertEqual([call.args[0].argv[0] for call in start.call_args_list], ['models', 'models', '--print'])
        sleep.assert_called_once()
        self.assertEqual([model['id'] for model in result['models']], ['id'])
        self.assertEqual(result['quota_status'], 'AVAILABLE')

    def test_inspect_reports_models_unavailable_after_two_failed_probes(self):
        failure = process.Capture(1, b'', b'private', 'EXITED', True)
        with patch.object(process, 'start') as start, patch.object(agy.time, 'sleep') as sleep:
            start.return_value.wait.return_value = failure
            with self.assertRaises(agy.AdapterError) as raised:
                agy.inspect(self.binary, self.workspace, {})
        self.assertEqual([call.args[0].argv for call in start.call_args_list], [('models',), ('models',)])
        sleep.assert_called_once()
        self.assertEqual(raised.exception.reason, 'MODELS_UNAVAILABLE')

    def test_inspect_never_retries_a_probe_whose_tree_did_not_stop(self):
        # Review finding: a retry while the first probe may still run hides the unverified shutdown.
        unstopped = process.Capture(None, b'', b'', 'TIMEOUT', False)
        raised_unstopped = process.ProcessError('PROCESS_IO_FAILED', stopped=False, started=True)
        for outcome in (unstopped, raised_unstopped):
            with self.subTest(outcome=type(outcome).__name__):
                with patch.object(process, 'start') as start, patch.object(agy.time, 'sleep') as sleep:
                    if isinstance(outcome, Exception):
                        start.return_value.wait.side_effect = outcome
                    else:
                        start.return_value.wait.return_value = outcome
                    with self.assertRaises(agy.AdapterError) as raised:
                        agy.inspect(self.binary, self.workspace, {})
                self.assertEqual(start.call_count, 1)
                sleep.assert_not_called()
                self.assertEqual(raised.exception.reason, 'MODELS_UNAVAILABLE')

    def test_quota_failure_is_unknown(self):
        with patch.object(process, 'start') as start:
            start.return_value.wait.side_effect = [
                process.Capture(0, b'id\tModel\n', b'', 'EXITED', True),
                process.Capture(1, b'', b'private', 'EXITED', True),
            ]
            result = agy.inspect(self.binary, self.workspace, {})
        self.assertEqual(result['quota_status'], 'UNKNOWN')
        self.assertIsNone(result['models'][0]['remaining_fraction'])

    def test_permissions_preserve_existing_rules_and_never_modify_settings(self):
        folder = self.home / '.gemini' / 'antigravity-cli'
        folder.mkdir(parents=True)
        settings = folder / 'settings.json'
        original = json.dumps({'permissions': {'allow': ['read_file(*)'],
            'ask': ['command(git status)'], 'deny': ['write_file(secret)']},
            'unrelated': {'preserved': True}}).encode()
        settings.write_bytes(original)
        invocation = agy.prepare(self.binary, self.workspace, {}, self.home, prompt='read',
            model='model', conversation_id=None, timeout=20, can_write=False, can_shell=False)
        per_turn = json.loads(invocation.argv[invocation.argv.index('--settings') + 1])
        # agy's own read-only search tool is allowed; any other MCP tool needs a confirmation that
        # print mode refuses, so it stays blocked without a blanket mcp(*) deny.
        self.assertEqual(per_turn['permissions']['allow'], ['read_file(*)', 'mcp(agy-fast_fast/*)'])
        self.assertEqual(per_turn['permissions']['ask'], ['command(git status)'])
        self.assertIn('write_file(secret)', per_turn['permissions']['deny'])
        for rule in ('write_file(*)', 'command(*)', 'unsandboxed(*)'):
            self.assertIn(rule, per_turn['permissions']['deny'])
        self.assertNotIn('mcp(*)', per_turn['permissions']['deny'])
        self.assertFalse(per_turn['allowNonWorkspaceAccess'])
        self.assertEqual(settings.read_bytes(), original)
        settings.write_text('{"permissions":{"allow":"unknown-shape"}}')
        with self.assertRaises(agy.AdapterError):
            agy.prepare(self.binary, self.workspace, {}, self.home, prompt='read',
                model='model', conversation_id=None, timeout=20, can_write=False, can_shell=False)

    def test_reviewer_ignores_user_mcp_and_write_allows_while_writer_keeps_them(self):
        folder = self.home / '.gemini' / 'antigravity-cli'
        folder.mkdir(parents=True)
        read_allows = ['mcp(agy-fast_fast/*)', 'read_file(src/*)']
        writer_allows = ['mcp(some-server/*)', 'write_file(*)']
        deny = ['read_file(private/*)']
        settings = folder / 'settings.json'
        settings.write_text(json.dumps({'permissions': {'allow': read_allows + writer_allows, 'deny': deny}}),
                            encoding='utf-8')
        for can_write, expected in ((False, read_allows), (True, read_allows + writer_allows)):
            with self.subTest(can_write=can_write):
                invocation = agy.prepare(self.binary, self.workspace, {}, self.home, prompt='fixture task',
                                         model='model', conversation_id=None, timeout=20,
                                         can_write=can_write, can_shell=False)
                per_turn = json.loads(invocation.argv[invocation.argv.index('--settings') + 1])['permissions']
                self.assertCountEqual(per_turn['allow'], expected)
                self.assertIn(deny[0], per_turn['deny'])

    def test_unknown_init_event_and_duplicate_json_keys_are_rejected(self):
        for payload in [b'{"event":"init","event":"result"}\n',
                        b'{"event":"init","init":{},"conversation_id":"id"}\n']:
            decoded = agy.decode(process.Capture(0, payload, b'', 'EXITED', True),
                workspace=self.workspace, model='model', conversation_id=None)
            self.assertEqual(decoded['status'], 'ERROR')

    def test_prepare_rejects_nonfinite_timeout_and_invalid_slug(self):
        for timeout, model in [(float('nan'), 'model'), (0, 'model'), (20, '--bypass')]:
            with self.assertRaises(agy.AdapterError):
                agy.prepare(self.binary, self.workspace, {}, self.home, prompt='task', model=model,
                    conversation_id=None, timeout=timeout, can_write=True, can_shell=True)


    @unittest.skipUnless(os.name == 'nt', 'Windows official install fallback')
    def test_discovery_uses_official_localappdata_install_with_stale_path(self):
        local = self.root / 'local'
        binary = local / 'agy' / 'bin' / 'agy.exe'
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b'fixture')
        self.assertEqual(agy.find_executable(self.workspace, {'LOCALAPPDATA': str(local)}, self.home), binary)

    def test_quota_maps_xhigh_label_and_explicit_model_objects(self):
        models = [{'id': 'neon-xhigh', 'label': 'Gemini 4 Neon (XHigh)',
                   'quota_group': None, 'remaining_fraction': None},
                  {'id': 'other', 'label': 'Other label', 'quota_group': None, 'remaining_fraction': None}]
        payload = {'status': 'SUCCESS', 'command': {'data': {'groups': [
            {'id': 'neon', 'description': 'Models within this group: Gemini 4 Neon',
             'models': [{'id': 'other'}], 'buckets': [{'remaining_fraction': 0, 'reset_time': 'later'}]}]}}}
        agy._quota(payload, models)
        self.assertEqual([model['remaining_fraction'] for model in models], [0.0, 0.0])



@unittest.skipUnless(os.name == 'nt', 'Windows Job containment acceptance')
class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(process, 'owned process containment must exist')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def invoke(self, code, stdin=b''):
        return process.Invocation(Path(sys.executable).resolve(), ('-c', code), self.root,
                                  dict(os.environ), stdin)

    def test_capture_eof_argv_unicode_and_stderr(self):
        invocation = self.invoke('import sys; print(sys.stdin.read()); print("err",file=sys.stderr)', b'fixture stdin')
        capture = process.start(invocation).wait(10)
        self.assertEqual(capture.returncode, 0)
        self.assertIn(b'fixture stdin', capture.stdout)
        self.assertIn(b'err', capture.stderr)
        if os.name == 'nt': self.assertTrue(capture.stopped)

    def test_timeout_stops_descendant_after_root_exit_and_prevents_late_write(self):
        marker = self.root / 'late.txt'
        child = 'import time; from pathlib import Path; time.sleep(1.5); Path("late.txt").write_text("late")'
        code = 'import subprocess,sys; subprocess.Popen([sys.executable,"-c",' + repr(child) + ']); print("root done")'
        capture = process.start(self.invoke(code)).wait(.2)
        self.assertEqual(capture.reason, 'TIMEOUT')
        if os.name == 'nt': self.assertTrue(capture.stopped)
        time.sleep(1.6)
        self.assertFalse(marker.exists(), 'descendant wrote after runner reported containment stop')

    def test_output_overflow_is_bounded_and_tree_stopped(self):
        limit = 16 * 1024 * 1024
        self.assertEqual(process.STDOUT_LIMIT, limit)
        code = (
            'import sys, time\n'
            'from pathlib import Path\n'
            f'sys.stdout.buffer.write(b"x" * {limit + 1024 * 1024})\n'
            'sys.stdout.flush()\n'
            'time.sleep(.1)\n'
            'Path("finished.txt").write_text("finished", encoding="utf-8")\n'
        )
        capture = process.start(self.invoke(code)).wait(10)
        self.assertEqual(capture.reason, 'OUTPUT_LIMIT')
        self.assertLessEqual(len(capture.stdout), limit)
        self.assertTrue(capture.stopped)
        self.assertEqual(capture.returncode, 0)
        self.assertTrue((self.root / 'finished.txt').is_file())

    def test_cancel_stops_owned_tree(self):
        handle = process.start(self.invoke('import time; time.sleep(30)'))
        handle.cancel()
        capture = handle.wait(10)
        self.assertEqual(capture.reason, 'CANCELLED')
        if os.name == 'nt': self.assertTrue(capture.stopped)

    def test_invalid_wait_timeout_cleans_owned_child_without_false_stop_claim(self):
        handle = process.start(self.invoke('import time; time.sleep(30)'))
        with self.assertRaises(process.ProcessError) as raised:
            handle.wait(float('nan'))
        self.assertTrue(raised.exception.started)
        # A bad wait argument must not leave a writable child alive.
        if os.name == 'nt':
            self.assertIsNone(handle.job._job)



if __name__ == '__main__': unittest.main()
