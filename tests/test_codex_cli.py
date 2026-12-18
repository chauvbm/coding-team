"""Fixture-only Codex CLI adapter tests; event shapes captured from codex-cli 0.171.0-alpha."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import ct_codex_cli as codex  # noqa: E402
import ct_cli_process as process  # noqa: E402

THREAD = '01a23a5b-8472-7630-83a1-ac9afe4db66c'
EXE = 'codex.exe' if os.name == 'nt' else 'codex'


def arg(argv, flag):
    return [argv[i + 1] for i, value in enumerate(argv) if value == flag]


class CodexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / 'work'
        self.workspace.mkdir()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.binary = self.root / 'bin' / EXE
        self.binary.parent.mkdir()
        self.binary.write_bytes(b'fixture')
        if os.name != 'nt':
            self.binary.chmod(0o700)

    def capture(self, events, code=0, reason='EXITED', stopped=True, *, stdout_filter=None):
        lines = [json.dumps(event).encode() + b'\n' for event in events]
        if stdout_filter is not None:
            lines = [stdout_filter(line) for line in lines]
        return process.Capture(code, b''.join(lines), b'', reason, stopped)

    def events(self, *items, thread=THREAD, terminal='turn.completed'):
        body = [{'type': 'item.completed', 'item': {'id': f'item_{i}', **item}} for i, item in enumerate(items)]
        if not items:
            body = [{'type': 'item.completed', 'item': {'id': 'item_0', 'type': 'error',
                                                        'message': 'Codex is ignoring 1 unrecognized setting'}},
                    {'type': 'item.completed', 'item': {'id': 'item_1', 'type': 'agent_message',
                                                        'text': 'No; add() subtracts.'}}]
        return ([{'type': 'thread.started', 'thread_id': thread}, {'type': 'turn.started'}] + body
                + [{'type': terminal, 'usage': {'input_tokens': 1, 'output_tokens': 1}}])

    def decode(self, capture, conversation_id=None):
        return codex.decode(capture, workspace=self.workspace, model='gpt-6.2-sol', conversation_id=conversation_id)

    def prepare(self, **changes):
        options = dict(prompt='review ; $() \u03bb', model='gpt-6.2-sol', conversation_id=None, timeout=60,
                       can_write=False, can_shell=False)
        options.update(changes)
        return codex.prepare(self.binary, self.workspace, {}, self.home, **options)

    # --- prepare -----------------------------------------------------------------------------

    def test_read_only_turn_overrides_user_sandbox_and_never_prompts(self):
        invocation = self.prepare()
        argv = list(invocation.argv)
        self.assertEqual(argv[:2], ['exec', '--json'])
        self.assertEqual(argv[-1], '-')
        self.assertIn('sandbox_mode="read-only"', arg(argv, '-c'))
        self.assertIn('approval_policy="never"', arg(argv, '-c'))
        self.assertEqual(arg(argv, '-m'), ['gpt-6.2-sol'])
        self.assertTrue({'multi_agent', 'multi_agent_v2', 'apps', 'hooks', 'memories', 'plugins',
                         'image_generation', 'browser_use', 'computer_use'} <= set(arg(argv, '--disable')))
        # User config (MCP servers, plugins, danger-full-access) is not loaded; the sandbox is set explicitly.
        self.assertIn('--ignore-user-config', argv)
        for setting in ('windows.sandbox="unelevated"', 'web_search="disabled"',
                        'sandbox_workspace_write.network_access=false'):
            self.assertIn(setting, arg(argv, '-c'))
        for forbidden in ('--dangerously-bypass-approvals-and-sandbox', '--ignore-rules', 'danger-full-access',
                          '--yolo', 'mcp_servers'):
            self.assertNotIn(forbidden, ' '.join(argv))
        self.assertEqual(invocation.stdin.decode('utf-8').split('\n\n')[0], 'review ; $() \u03bb')
        self.assertNotIn('review', ' '.join(argv))
        self.assertEqual(invocation.cwd, self.workspace)

    def test_writer_gets_workspace_write_and_effort_with_network_off_by_default(self):
        argv = list(self.prepare(can_write=True, effort='high').argv)
        self.assertIn('sandbox_mode="workspace-write"', arg(argv, '-c'))
        self.assertIn('sandbox_workspace_write.network_access=false', arg(argv, '-c'))
        self.assertIn('model_reasoning_effort="high"', arg(argv, '-c'))
        argv = list(self.prepare(can_write=True, network=True).argv)
        self.assertIn('sandbox_workspace_write.network_access=true', arg(argv, '-c'))

    def test_network_requires_a_writer_turn(self):
        with self.assertRaises(codex.AdapterError):
            self.prepare(can_write=False, network=True)

    def test_resume_uses_thread_id(self):
        argv = list(self.prepare(conversation_id=THREAD).argv)
        self.assertEqual(argv[:3], ['exec', 'resume', '--json'])
        self.assertEqual(argv[-2:], [THREAD, '-'])
        self.assertIn('sandbox_mode="read-only"', arg(argv, '-c'))

    def test_exec_and_resume_install_a_stdout_filter(self):
        line = json.dumps({'type': 'item.updated', 'item': {'type': 'reasoning', 'text': 'x' * 4097}}).encode()
        for conversation_id in (None, THREAD):
            with self.subTest(conversation_id=conversation_id):
                invocation = self.prepare(conversation_id=conversation_id)
                self.assertTrue(callable(invocation.stdout_filter))
                event = json.loads(invocation.stdout_filter(line))
                self.assertEqual(event['item']['text'], 'x' * 4096 + '...[truncated 1 chars]')

    def test_prepare_rejects_bad_input(self):
        for changes in ({'model': 'bad model'}, {'effort': 'high" x'}, {'effort': 'High'}, {'effort': ''},
                        {'effort': 3}, {'timeout': float('nan')},
                        {'conversation_id': '../x'}, {'prompt': ' '}, {'can_write': 1}):
            with self.subTest(changes=changes), self.assertRaises(codex.AdapterError):
                self.prepare(**changes)

    def test_prepare_accepts_a_new_well_formed_effort(self):
        # The catalog, not a fixed list, says which efforts a model has; prepare only rejects unsafe text.
        argv = list(self.prepare(effort='persistent').argv)
        self.assertIn('model_reasoning_effort="persistent"', arg(argv, '-c'))

    def test_environment_is_filtered(self):
        environment = {'CLAUDE_CODE_SESSION_ID': 'leader', 'OPENAI_API_KEY': 'fake', 'CUSTOM_SECRET': 'x',
                       'USERPROFILE': str(self.home), 'CODEX_HOME': str(self.home / '.codex'),
                       'PATH': os.pathsep.join([str(self.workspace), str(self.root)])}
        invocation = codex.prepare(self.binary, self.workspace, environment, self.home, prompt='p',
                                   model='gpt-6.2-sol', conversation_id=None, timeout=5,
                                   can_write=False, can_shell=False)
        self.assertEqual(invocation.env, {'USERPROFILE': str(self.home), 'CODEX_HOME': str(self.home / '.codex'),
                                          'PATH': str(self.root)})

    # --- discovery ---------------------------------------------------------------------------

    def test_discovery_prefers_path_and_rejects_workspace_decoys(self):
        (self.workspace / EXE).write_bytes(b'decoy')
        with self.assertRaises(codex.AdapterError):
            codex.find_executable(self.workspace, {'PATH': str(self.workspace)}, self.home)
        self.assertEqual(codex.find_executable(self.workspace, {'PATH': str(self.binary.parent)}, self.home),
                         self.binary)

    def test_discovery_skips_case_insensitive_sandbox_stub_on_path(self):
        stub = self.home / '.CoDeX' / '.SaNdBoX-BiN' / EXE
        stub.parent.mkdir(parents=True)
        stub.write_bytes(b'executable stub fixture')
        if os.name != 'nt':
            stub.chmod(0o700)
        env = {'PATH': os.pathsep.join(map(str, (stub.parent, self.binary.parent)))}
        self.assertEqual(codex.find_executable(self.workspace, env, self.home), self.binary.resolve())

    def test_discovery_skips_sandbox_stub_in_custom_codex_home(self):
        custom_home = self.home / 'custom-profile'
        stub = custom_home / '.sandbox-bin' / EXE
        stub.parent.mkdir(parents=True)
        stub.write_bytes(b'executable stub fixture')
        if os.name != 'nt':
            stub.chmod(0o700)
        env = {'PATH': os.pathsep.join(map(str, (stub.parent, self.binary.parent)))}
        self.assertEqual(codex.find_executable(self.workspace, env, self.home), stub.resolve())
        env['CODEX_HOME'] = str(custom_home)
        self.assertEqual(codex.find_executable(self.workspace, env, self.home), self.binary.resolve())

    @unittest.skipUnless(os.name == 'nt', 'app bundle layout is Windows-only')
    def test_discovery_uses_newest_complete_app_bundle(self):
        local = self.root / 'local'
        bins = local / 'OpenAI' / 'Codex' / 'bin'
        complete_old, complete_new, partial = bins / 'aaa', bins / 'bbb', bins / 'ccc'
        for index, folder in enumerate((complete_old, complete_new, partial)):
            folder.mkdir(parents=True)
            (folder / 'codex.exe').write_bytes(b'x')
            if folder is not partial:
                (folder / 'codex-code-mode-host.exe').write_bytes(b'x')
            stamp = time.time() - 100 + index * 10
            os.utime(folder / 'codex.exe', (stamp, stamp))
        found = codex.find_executable(self.workspace, {'LOCALAPPDATA': str(local), 'PATH': ''}, self.home)
        self.assertEqual(found, complete_new / 'codex.exe')

    # --- inspect -----------------------------------------------------------------------------

    def test_inspect_lists_visible_models_with_efforts(self):
        catalog = {'models': [
            {'slug': 'gpt-6.2-sol', 'display_name': 'GPT-6.2-Sol', 'visibility': 'list',
             'supported_reasoning_levels': [{'effort': 'low'}, {'effort': 'high'}], 'default_reasoning_level': 'low'},
            {'slug': 'gpt-reserve', 'display_name': 'GPT-Reserve', 'visibility': 'hide',
             'supported_reasoning_levels': [], 'default_reasoning_level': 'medium'}]}
        with patch.object(process, 'start') as start:
            start.return_value.wait.return_value = process.Capture(0, json.dumps(catalog).encode(), b'', 'EXITED', True)
            result = codex.inspect(self.binary, self.workspace, {})
        start.assert_called_once()
        invocation = start.call_args.args[0]
        self.assertEqual(invocation.argv, ('debug', 'models'))
        self.assertIsNone(invocation.stdout_filter)
        self.assertEqual(result['models'], [{'id': 'gpt-6.2-sol', 'label': 'GPT-6.2-Sol', 'efforts': ['low', 'high'],
                                             'default_effort': 'low', 'quota_group': None,
                                             'remaining_fraction': None}])
        self.assertEqual(result['quota_status'], 'UNKNOWN')

    def test_inspect_keeps_models_with_new_efforts(self):
        catalog = {'models': [
            {'slug': 'gpt-6.3-astra', 'display_name': 'GPT-6.3-Astra', 'visibility': 'list',
             'supported_reasoning_levels': [{'effort': 'high'}, {'effort': 'persistent'}],
             'default_reasoning_level': 'persistent'},
            {'slug': 'gpt-6.2-sol', 'visibility': 'list', 'supported_reasoning_levels': ['low']}]}
        with patch.object(codex, '_probe', return_value=json.dumps(catalog)):
            result = codex.inspect(self.binary, self.workspace, {})
        self.assertEqual([(m['id'], m['efforts'], m['default_effort']) for m in result['models']],
                         [('gpt-6.3-astra', ['high', 'persistent'], 'persistent'), ('gpt-6.2-sol', ['low'], None)])

    def test_inspect_rejects_malformed_efforts(self):
        for effort in ('bad effort', 'x"y', None, 7, 'a' * 33):
            catalog = {'models': [{'slug': 'gpt-6.2-sol', 'supported_reasoning_levels': [{'effort': effort}]}]}
            with self.subTest(effort=effort), patch.object(codex, '_probe', return_value=json.dumps(catalog)):
                with self.assertRaises(codex.AdapterError) as raised:
                    codex.inspect(self.binary, self.workspace, {})
                self.assertEqual(raised.exception.reason, 'MODELS_UNAVAILABLE')

    def test_inspect_failure_is_stable(self):
        for payload in ('not json', json.dumps({'models': []}), json.dumps({'models': [{'slug': 'bad slug'}]})):
            with self.subTest(payload=payload), patch.object(codex, '_probe', return_value=payload):
                with self.assertRaises(codex.AdapterError) as raised:
                    codex.inspect(self.binary, self.workspace, {})
                self.assertEqual(raised.exception.reason, 'MODELS_UNAVAILABLE')

    # --- decode ------------------------------------------------------------------------------

    def test_decode_success_takes_last_agent_message_and_thread(self):
        result = self.decode(self.capture(self.events()))
        self.assertEqual((result['status'], result['response'], result['conversation_id']),
                         ('SUCCESS', 'No; add() subtracts.', THREAD))
        self.assertIsNone(result['effective_model'])

    def test_filter_preserves_thread_terminal_and_agent_message_events(self):
        stdout_filter = self.prepare().stdout_filter
        text = 'x' * 5000
        events = [{'type': kind, 'text': text}
                  for kind in ('thread.started', 'turn.completed', 'turn.failed', 'error')]
        events.extend({'type': kind, 'item': {'type': 'agent_message', 'text': text}}
                      for kind in ('item.started', 'item.updated', 'item.completed'))

        for event in events:
            with self.subTest(kind=event['type']):
                line = json.dumps(event).encode() + b'\r\n'
                self.assertEqual(stdout_filter(line), line)

    def test_decode_after_compacting_large_command_output_preserves_full_response(self):
        output = 'x' * (256 * 1024)
        response = 'agent response ' * 400
        item = {'type': 'command_execution', 'command': 'git status', 'aggregated_output': output,
                'exit_code': 0, 'status': 'completed'}
        events = self.events(item, {'type': 'agent_message', 'text': response})
        capture = self.capture(events, stdout_filter=self.prepare().stdout_filter)

        compacted = json.loads(capture.stdout.splitlines()[2])['item']
        self.assertEqual(compacted['aggregated_output'], 'x' * 4096 + '...[truncated 258048 chars]')
        result = self.decode(capture)
        self.assertEqual((result['status'], result['response'], result['conversation_id']),
                         ('SUCCESS', response, THREAD))

    def test_decode_unicode_line_separators_before_and_after_compaction(self):
        stdout_filter = self.prepare().stdout_filter
        response = 'first\u2028second\u2029third\u0085last'
        output_prefix = response.ljust(4096, 'x')
        events = self.events({'type': 'reasoning', 'text': output_prefix + 'x' * 1000},
                             {'type': 'agent_message', 'text': response})

        for ensure_ascii in (True, False):
            for ending in (b'\n', b'\r\n'):
                with self.subTest(ensure_ascii=ensure_ascii, ending=ending):
                    lines = [json.dumps(event, ensure_ascii=ensure_ascii).encode('utf-8') + ending for event in events]
                    filtered = [stdout_filter(line) for line in lines]
                    self.assertEqual(json.loads(filtered[2])['item']['text'],
                                     output_prefix + '...[truncated 1000 chars]')
                    for stage, stream in (('raw', lines), ('compacted', filtered)):
                        with self.subTest(stage=stage):
                            result = self.decode(process.Capture(0, b''.join(stream), b'', 'EXITED', True))
                            self.assertEqual((result['status'], result['reason'], result['response']),
                                             ('SUCCESS', 'SUCCESS', response))

    def test_decode_after_compaction_still_detects_nested_worker_command(self):
        command = 'Get-Date; ' * 450 + 'agy --print hi'
        item = {'type': 'command_execution', 'command': command, 'aggregated_output': 'x' * (256 * 1024),
                'exit_code': 0, 'status': 'completed'}
        capture = self.capture(self.events(item, {'type': 'agent_message', 'text': 'ok'}),
                               stdout_filter=self.prepare().stdout_filter)

        compacted = json.loads(capture.stdout.splitlines()[2])['item']
        self.assertEqual(compacted['command'], command)
        self.assertEqual(compacted['aggregated_output'], 'x' * 4096 + '...[truncated 258048 chars]')
        result = self.decode(capture)
        self.assertEqual((result['status'], result['reason']), ('ERROR', 'NESTED_EXECUTION'))

    def test_decode_failures(self):
        good = self.events()
        cases = [
            (self.capture(good, code=1), 'CLI_FAILED'),
            (self.capture(good, reason='TIMEOUT'), 'TIMEOUT'),
            (self.capture(good, stopped=False), 'TREE_UNCONFIRMED'),
            (self.capture(self.events(terminal='turn.failed')), 'CLI_FAILED'),
            (self.capture(good[1:]), 'INVALID_OUTPUT'),
            (self.capture(good + good[-1:]), 'INVALID_OUTPUT'),
            (self.capture(self.events({'type': 'reasoning', 'text': 'x'})), 'MISSING_RESPONSE'),
            (process.Capture(0, b'not json\n', b'secret', 'EXITED', True), 'INVALID_OUTPUT'),
        ]
        for capture, reason in cases:
            with self.subTest(reason=reason):
                result = self.decode(capture)
                self.assertEqual((result['status'], result['reason']), ('ERROR', reason))
                self.assertIsNone(result['conversation_id'])

    def test_decode_resume_must_keep_thread(self):
        self.assertEqual(self.decode(self.capture(self.events()), conversation_id='other')['reason'],
                         'SESSION_MISMATCH')
        self.assertEqual(self.decode(self.capture(self.events()), conversation_id=THREAD)['status'], 'SUCCESS')

    def test_decode_rejects_nested_agents_and_cli_sessions(self):
        commands = ['python C:/x/coding_team.py external run agy --platform codex',
                    '"agy.exe" --print hi', 'codex exec --json -', 'claude -p "do it"']
        items = [{'type': 'command_execution', 'command': command, 'exit_code': 0, 'status': 'completed'}
                 for command in commands]
        items.append({'type': 'collab_tool_call', 'tool': 'spawn_agent'})
        for item in items:
            with self.subTest(item=item):
                events = self.events({'type': 'agent_message', 'text': 'Draft'}, item,
                                     {'type': 'agent_message', 'text': 'Final answer'})
                result = self.decode(self.capture(events))
                self.assertEqual((result['status'], result['reason'], result['response']),
                                 ('ERROR', 'NESTED_EXECUTION', 'Final answer'))
                rule = 'collab_tool' if item['type'] == 'collab_tool_call' else 'worker_command'
                self.assertEqual(result['detail'], {'rule': rule})
                self.assertIs(result['response_untrusted'], True)

    def test_decode_rejects_credential_reads(self):
        for command in ('powershell -Command "Get-Content C:/Users/me/.ssh/id_ed25519"',
                        'type %USERPROFILE%\\.aws\\credentials', 'cat ~/.codex/auth.json',
                        'Get-Content C:\\Users\\me\\.claude\\.credentials.json', 'cat ~/.git-credentials',
                        'cat ~/.config/gcloud/application_default_credentials.json', 'more .netrc'):
            with self.subTest(command=command):
                item = {'type': 'command_execution', 'command': command, 'exit_code': 0, 'status': 'completed'}
                events = self.events({'type': 'agent_message', 'text': 'Draft'}, item,
                                     {'type': 'agent_message', 'text': 'Final answer'})
                result = self.decode(self.capture(events))
                # The answer may echo the secret, so it is never forwarded.
                self.assertEqual((result['status'], result['reason'], result['response']),
                                 ('ERROR', 'PROTECTED_READ', None))
                self.assertEqual(result['detail'], {'rule': 'credential_path'})
                self.assertNotIn('response_untrusted', result)

    def test_nested_turn_that_also_read_secrets_forwards_no_answer(self):
        nested = {'type': 'command_execution', 'command': 'agy --print hi', 'exit_code': 0, 'status': 'completed'}
        secret = {'type': 'command_execution', 'command': 'cat ~/.ssh/id_rsa', 'exit_code': 0, 'status': 'completed'}
        result = self.decode(self.capture(self.events(nested, secret, {'type': 'agent_message', 'text': 'key'})))
        self.assertEqual((result['reason'], result['response']), ('NESTED_EXECUTION', None))
        self.assertEqual(result['detail'], {'rule': 'worker_command'})
        self.assertNotIn('response_untrusted', result)

    def test_decode_rejects_bare_segments_and_encoded_commands(self):
        for command in ('cd ~; cat .ssh/id_rsa', 'Get-ChildItem $HOME\\.aws', 'cd $env:USERPROFILE; type .kube\\config',
                        'powershell -EncodedCommand SQBFAFgA', 'powershell -enc SQBFAFgA',
                        'powershell -Command "[Convert]::FromBase64String(\'eA==\')"',
                        'type .netrc|more', 'cat <.ssh/id_rsa', 'ls .aws*', 'echo x>.git-credentials',
                        'dir {.kube,x}', 'cat a,.gnupg/key'):
            with self.subTest(command=command):
                item = {'type': 'command_execution', 'command': command, 'exit_code': 0, 'status': 'completed'}
                result = self.decode(self.capture(self.events(item, {'type': 'agent_message', 'text': 'ok'})))
                self.assertEqual(result['reason'], 'PROTECTED_READ')

    def test_powershell_search_arguments_are_not_encoded_options(self):
        commands = (
            'powershell -Command "git grep -n -e x -- src"',
            'pwsh -NoProfile -Command "rg -n -E \'a|b\'"',
            'powershell -NoProfile -ExecutionPolicy Bypass -Command "Select-String -Pattern e -Path a.py"',
            'powershell -Command "git grep -e a -e b"',
        )
        for command in commands:
            for event_command in (command, 'tools.exec_command({cmd:' + json.dumps(command) + '})'):
                with self.subTest(command=event_command):
                    self.assertIsNone(codex._protected_read_rule(event_command))
                    item = {'type': 'command_execution', 'command': event_command}
                    result = self.decode(self.capture(self.events(item, {'type': 'agent_message', 'text': 'ok'})))
                    self.assertEqual((result['status'], result['response']), ('SUCCESS', 'ok'))
                    self.assertNotIn('detail', result)

    def test_protected_read_rule_reports_only_the_matching_rule(self):
        encoded = (
            'powershell -enc X',
            'powershell -NoProfile -ExecutionPolicy Bypass -e X',
            'pwsh -EncodedCommand X',
            'pwsh -ea X',
            'powershell -Command "powershell -ec X"',
            'cmd /c "powershell -enc X"',
            "tools.exec_command({cmd:'powershell -enc X'})",
            # Indirect launchers and combined shell flags (security review 2026-12-06).
            'env powershell -enc X', 'nohup pwsh -ec X', 'xargs powershell -e X',
            "Start-Process powershell -ArgumentList '-enc X'", 'bash -lc "powershell -enc X"',
            # Unmodelled launchers fail closed (security review 2026-12-06).
            'cmd /cpowershell -enc X', 'cmd /r powershell -enc X', 'dash -c "powershell -ec X"',
            'fish -c "pwsh -e X"',
            # Obfuscation and unsafe options on a "read-only" tool (security review 2026-12-06).
            'cmd /c p^ower^shell -e^nc X', 'cmd /c "powershell" "-enc" X',
            'rg --pre "powershell -enc X" x',
        )
        for harmless in ('git grep -n powershell -- docs', 'rg -n "pwsh -enc" docs',
                         'git grep -n -e "powershell -enc" -- docs', 'powershell -Command "git status"'):
            with self.subTest(harmless=harmless):
                self.assertIsNone(codex._protected_read_rule(harmless))
        cases = [(command, 'encoded_powershell') for command in encoded] + [
            ('powershell -Command "[Convert]::FromBase64String(\'eA==\')"', 'base64_decode'),
            ('Get-Content fixture/auth.json', 'credential_path'),
        ]
        for command, rule in cases:
            with self.subTest(command=command):
                self.assertEqual(codex._protected_read_rule(command), rule)
                item = {'type': 'command_execution', 'command': command}
                result = self.decode(self.capture(self.events(item, {'type': 'agent_message', 'text': 'withheld'})))
                self.assertEqual((result['status'], result['reason'], result['response']),
                                 ('ERROR', 'PROTECTED_READ', None))
                self.assertEqual(result['detail'], {'rule': rule})

    def test_windows_sandbox_mode_comes_from_user_config(self):
        codex_home = self.home / '.codex'
        codex_home.mkdir()
        env = {'USERPROFILE': str(self.home)}

        def mode():
            argv = list(codex.prepare(self.binary, self.workspace, env, self.home, prompt='p', model='gpt-6.2-sol',
                                      conversation_id=None, timeout=5, can_write=False, can_shell=False).argv)
            return [value for value in arg(argv, '-c') if value.startswith('windows.sandbox=')]
        self.assertEqual(mode(), ['windows.sandbox="unelevated"'])  # no config: the CLI's own default
        (codex_home / 'config.toml').write_text('model = "x"\n[windows]\nsandbox = "elevated"\n', encoding='utf-8')
        self.assertEqual(mode(), ['windows.sandbox="elevated"'])
        (codex_home / 'config.toml').write_text('[windows]\nsandbox = "none"\n', encoding='utf-8')
        with self.assertRaises(codex.AdapterError) as raised:
            mode()
        self.assertEqual(raised.exception.reason, 'SANDBOX_UNVERIFIED')
        (codex_home / 'config.toml').write_text('not = [valid toml', encoding='utf-8')
        with self.assertRaises(codex.AdapterError):
            mode()

    def test_similar_names_are_not_credential_reads(self):
        for command in ('cat docs/my.sshd-notes.txt', 'Get-Content tests/awsome.py', 'type x.kubeconfig-sample'):
            with self.subTest(command=command):
                item = {'type': 'command_execution', 'command': command, 'exit_code': 0, 'status': 'completed'}
                result = self.decode(self.capture(self.events(item, {'type': 'agent_message', 'text': 'ok'})))
                self.assertEqual(result['status'], 'SUCCESS')

    def test_skill_reads_are_not_credential_reads(self):
        item = {'type': 'command_execution', 'exit_code': 0, 'status': 'completed',
                'command': 'Get-Content C:/Users/me/.agents/skills/superpowers/using-superpowers/SKILL.md'}
        result = self.decode(self.capture(self.events(item, {'type': 'agent_message', 'text': 'ok'})))
        self.assertEqual(result['status'], 'SUCCESS')

    def test_spawn_shows_as_collab_wait_and_is_nested(self):
        # Shape observed when the alpha CLI spawned a helper despite the disabled multi-agent features.
        item = {'type': 'collab_tool_call', 'tool': 'wait', 'sender_thread_id': THREAD,
                'receiver_thread_ids': [], 'prompt': None, 'agents_states': {}, 'status': 'completed'}
        result = self.decode(self.capture(self.events(item, {'type': 'agent_message', 'text': 'hi'})))
        self.assertEqual(result['reason'], 'NESTED_EXECUTION')

    def test_launches_in_command_position_are_nested(self):
        for command in ('& "C:\\Users\\me\\AppData\\Local\\agy\\bin\\agy.exe" --print hi',
                        '"C:\\Windows\\powershell.exe" -Command "agy --print hi"',
                        'cmd /c codex exec -', 'Get-Date; claude -p hi', 'git status && agy',
                        '"C:\\Python\\python.exe" "D:/x/scripts/coding_team.py" external run agy',
                        'Start-Process agy.exe', 'bash -c "agy --print hi"', 'wsl agy', 'iex "agy --print x"',
                        'Invoke-Expression "codex exec -"', '{ agy }', 'echo `agy`', 'echo hi | agy',
                        'cmd /d /s /c "agy --print hi"', 'Write-Output $(agy)', 'env agy',
                        'python scripts/coding_team.py --platform codex external run agy',
                        'python scripts/coding_team.py command "$coding-team agy on" --platform claude-code',
                        'git -c alias.x="!agy" x', 'rg agy; agy --print hi',
                        'rg --pre agy pattern .', 'rg --pre=agy x', 'git grep -O agy x', 'git grep --open-files-in-pager=agy x',
                        'git diff --ext-diff agy', 'git log --exec agy', 'git grep -c core.pager=agy x',
                        'git log --config-env=core.pager=X agy', 'git grep -nO agy x', 'git grep --open agy x',
                        'git grep --open-files=agy x', 'git diff --ext agy', 'git log --tex agy',
                        'rg --pre-g x --pre agy y', 'rg --pr agy x',
                        'GIT_PAGER=agy git log', '$env:GIT_PAGER="agy"; git log',
                        'git grep -1O agy x', 'git grep -n1O agy x', 'rg --hostname-bin agy x',
                        'rg --hostname-bin=agy x', 'rg --host agy x', 'rg --unknown-flag agy',
                        # A ' inside double quotes or after a backslash must not hide a separator.
                        'rg "a\'b"; agy --print x', "echo \\'; agy; echo \\'", 'rg "it\'s" x; agy',
                        'Get-Content \'a\' "b\'"; agy'):
            with self.subTest(command=command):
                item = {'type': 'command_execution', 'command': command, 'exit_code': 0, 'status': 'completed'}
                result = self.decode(self.capture(self.events(item, {'type': 'agent_message', 'text': 'ok'})))
                self.assertEqual(result['reason'], 'NESTED_EXECUTION')

    def test_mentions_of_worker_names_are_not_nested(self):
        # Ordinary commands in a repository that talks about these CLIs (false positives seen 2026-12-03).
        for command in ('"C:\\Windows\\powershell.exe" -Command \'rg -n "agy" scripts\'',
                        'powershell -Command "Select-String -Pattern agy -Path README.md"',
                        'python -m unittest tests.test_agy_cli -v', 'Get-Content scripts/ct_agy_cli.py',
                        'git log --oneline -- scripts/ct_codex_cli.py', 'rg -c codex references',
                        'Get-Content scripts/coding_team.py | Select-String external',
                        '"C:\\Windows\\powershell.exe" -Command \'rg -n "agy" scripts | Select-Object -First 5\'',
                        'git grep -n agy -- scripts', 'grep -rn "claude -p" docs', 'rg -c agy scripts', 'git grep --color=always agy',
                        'Get-ChildItem $env:LOCALAPPDATA\\agy\\bin',
                        "C:\\Windows\\powershell.exe -Command graphify query 'Codex Agy output limit' --budget 1500",
                        "graphify explain 'agy adapter'"):
            with self.subTest(command=command):
                item = {'type': 'command_execution', 'command': command, 'exit_code': 0, 'status': 'completed'}
                result = self.decode(self.capture(self.events(item, {'type': 'agent_message', 'text': 'ok'})))
                self.assertEqual(result['status'], 'SUCCESS')

    def test_powershell_graphify_query_accepts_closing_quote_and_safe_options(self):
        query = "powershell -Command graphify query 'Codex and Agy adapters'"
        for options in ('', ' --dfs', ' --bfs', ' --depth 3', ' --graph graphify-out/graph.json', ' --budget=200'):
            command = query + options
            with self.subTest(command=command):
                item = {'type': 'command_execution', 'command': command, 'exit_code': 0, 'status': 'completed'}
                result = self.decode(self.capture(self.events(item, {'type': 'agent_message', 'text': 'ok'})))
                self.assertEqual((result['status'], result['reason']), ('SUCCESS', 'SUCCESS'))

    def test_graphify_exemption_covers_only_read_only_lookups(self):
        for command in ("graphify query 'x' ; agy -p hi", 'graphify update . && agy --print hi',
                        "graphify query 'agy' --pre agy", 'graphify run agy',
                        r"C:\tools\graphify.exe query 'agy'", '"graphify" query agy --exec agy',
                        'graphify update . ; agy -p x', "graphify query 'x' && codex exec hi",
                        'powershell -Command "agy --print hi"'):
            with self.subTest(command=command):
                item = {'type': 'command_execution', 'command': command, 'exit_code': 0, 'status': 'completed'}
                result = self.decode(self.capture(self.events(item, {'type': 'agent_message', 'text': 'ok'})))
                self.assertEqual(result['reason'], 'NESTED_EXECUTION')

    def test_code_mode_commands_are_checked_one_by_one(self):
        # Shape from codex 0.171 code mode: shell commands are string arguments inside JavaScript.
        safe = ("text(await Promise.allSettled([tools.exec_command({cmd:'rg -n \"agy\" scripts/ct_cli_workers.py'}),"
                "tools.exec_command({cmd:\"$env:X='1'; python -m unittest tests.test_msys_command -q\"}),"
                "tools.exec_command({cmd:`Select-String -Path a.py -Pattern 'agy|x'`})]))")
        unsafe = "text(await tools.exec_command({cmd:'Get-Date; agy --print hi'}))"
        hidden = "text(await tools.exec_command({cmd:'& $rg.FullName -n \"agy\" x.py'}))"
        # JS \n separates statements; a literal patch is file text, not a command (false positives 2026-12-03).
        multiline = "text(await tools.exec_command({cmd:\"graphify query 'Agy decode' --budget 850\\nGet-Item a.json\"}))"
        second_line = "text(await tools.exec_command({cmd:'Get-Date\\nagy --print hi'}))"
        patch = 'text(await tools.apply_patch("*** Update File: t.py\\n+import ct_agy_cli as agy\\n+agy -p x"))'
        patch_then_launch = patch + "; text(await tools.exec_command({cmd:'agy -p x'}))"
        hex_escape = "text(await tools.exec_command({cmd:'Get-Date; \\x61gy --print hi'}))"
        unicode_escape = "text(await tools.exec_command({cmd:'Get-Date\\u2028agy --print hi'}))"
        continuation = "text(await tools.exec_command({cmd:'Get-Date\\\nagy --print hi'}))"
        separator = "text(await tools.exec_command({cmd:'Get-Date agy --print hi'}))"
        template_patch = 'text(await tools.apply_patch(`x ${await tools.exec_command({cmd:"agy -p x"})}`))'
        for command, nested in ((safe, False), (unsafe, True), (hidden, True), (multiline, False),
                                (second_line, True), (patch, False), (patch_then_launch, True),
                                (hex_escape, True), (unicode_escape, True), (continuation, True),
                                (separator, True), (template_patch, True)):
            with self.subTest(command=command[:40]):
                item = {'type': 'command_execution', 'command': command, 'exit_code': 0, 'status': 'completed'}
                result = self.decode(self.capture(self.events(item, {'type': 'agent_message', 'text': 'ok'})))
                self.assertEqual(result['reason'] == 'NESTED_EXECUTION', nested, result['reason'])

    def test_prompt_tells_worker_to_call_tools_directly(self):
        stdin = self.prepare().stdin.decode('utf-8')
        self.assertIn('call search and read tools directly', stdin)

    def test_ordinary_commands_are_allowed(self):
        item = {'type': 'command_execution', 'command': 'powershell -Command "Get-Content calc.py; pytest -q"',
                'exit_code': 0, 'status': 'completed'}
        result = self.decode(self.capture(self.events(item, {'type': 'agent_message', 'text': 'ok'})))
        self.assertEqual(result['status'], 'SUCCESS')

    def test_guarantees_follow_sandbox(self):
        self.assertEqual(codex.guarantees(can_write=False), {'write_scope': 'ENFORCED'})
        self.assertEqual(codex.guarantees(can_write=True), {'write_scope': 'ADVISORY'})


if __name__ == '__main__':
    unittest.main()
