"""Policy storage and controls regression tests; all writes use temporary fixtures."""
import base64
import codecs
import errno
import importlib.util
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock


HELPER = Path(__file__).resolve().parents[1] / 'scripts' / 'coding_team_policy.py'
SPEC = importlib.util.spec_from_file_location('coding_team_policy', HELPER)
policy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(policy)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.fixture = tempfile.TemporaryDirectory()
        self.addCleanup(self.fixture.cleanup)
        self.root = Path(self.fixture.name)
        self.state = self.root / 'custom state' / 'policy.json'

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(HELPER), *args, '--state', str(self.state)],
            capture_output=True, text=True, timeout=15,
        )

    def initialize(self):
        return policy.initialize(self.state)

    def test_initialize_defaults_and_preserves_existing_bytes(self):
        state = self.initialize()
        self.assertEqual(state['global_policy'], 'ON')
        self.assertEqual(state['chat_policies'], {})
        policy.apply_command(self.state, '/coding team off', 'first')
        before = self.state.read_bytes()
        self.assertEqual(policy.initialize(self.state)['chat_policies'], {'first': 'OFF'})
        self.assertEqual(self.state.read_bytes(), before)

    def test_all_aliases_and_normalization(self):
        expected = {'on': ('chat', 'ON'), 'off': ('chat', 'OFF'),
                    'on all': ('global', 'ON'), 'off all': ('global', 'OFF'),
                    'status': ('status', None), 'inherit': ('chat', 'INHERIT')}
        for prefix in ('/coding team', '/coding-team'):
            for suffix, result in expected.items():
                with self.subTest(prefix=prefix, suffix=suffix):
                    self.assertEqual(policy.parse_command(' \t' + prefix.upper() + '  ' + suffix.upper() + '\n'), result)

    def test_only_complete_unquoted_commands_are_accepted(self):
        for text in ('"/coding-team on"', "'/coding team off'", '`/coding-team status`',
                     'please /coding-team on', '/coding team on please', '/coding-team',
                     '/coding-team on all now', '/coding team on\n/coding team off',
                     '/coding-teams on', '/coding-team-on', '/coding-team on; echo yes'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                policy.parse_command(text)

    def test_chat_precedence_global_preservation_and_inherit(self):
        self.initialize()
        policy.apply_command(self.state, '/coding-team off', 'one')
        policy.apply_command(self.state, '/coding team on', 'two')
        for value in ('off', 'on'):
            policy.apply_command(self.state, '/coding-team ' + value + ' all', None)
            self.assertEqual(policy.load(self.state)['chat_policies'], {'one': 'OFF', 'two': 'ON'})
            self.assertEqual(policy.status(self.state, 'one')['effective_policy'], 'OFF')
            self.assertEqual(policy.status(self.state, 'two')['effective_policy'], 'ON')
            self.assertEqual(policy.status(self.state, 'three')['effective_policy'], value.upper())
        policy.apply_command(self.state, '/coding-team inherit', 'one')
        self.assertEqual(policy.load(self.state)['chat_policies'], {'two': 'ON'})
        self.assertEqual(policy.status(self.state, 'one')['chat_policy'], 'INHERIT')

    def test_status_unknown_identity_and_noop_do_not_write(self):
        self.initialize()
        before = self.state.read_bytes()
        result = policy.apply_command(self.state, '/coding-team status', None)
        self.assertEqual(result['chat_policy'], 'UNKNOWN')
        self.assertIsNone(result['effective_policy'])
        for identity in (None, '', ' bad '):
            with self.assertRaises(ValueError):
                policy.apply_command(self.state, '/coding-team off', identity)
        policy.apply_command(self.state, '/coding-team on all', None)
        policy.apply_command(self.state, '/coding-team inherit', 'absent')
        self.assertEqual(self.state.read_bytes(), before)

    def test_missing_and_corrupt_state_fail_closed_without_overwrite(self):
        for payload in (None, b'{broken', b'{}', b'[]',
                        b'{"schema_version":true,"global_policy":"ON","chat_policies":{}}',
                        b'{"schema_version":1,"global_policy":"OFF","chat_policies":{"x":"BAD"}}'):
            with self.subTest(payload=payload):
                self.state.parent.mkdir(parents=True, exist_ok=True)
                if payload is None:
                    self.state.unlink(missing_ok=True)
                else:
                    self.state.write_bytes(payload)
                for args in (('status',), ('command', '/coding-team off all')):
                    result = self.cli(*args)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertFalse(json.loads(result.stdout)['automatic_use_allowed'])
                    self.assertEqual(self.state.read_bytes() if self.state.exists() else None, payload)
                if payload is not None:
                    result = self.cli('init')
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(self.state.read_bytes(), payload)

    def test_duplicate_json_keys_fail_closed_without_overwrite(self):
        fixtures = {
            'top-level': b'{"schema_version":1,"global_policy":"OFF","global_policy":"ON","chat_policies":{}}',
            'chat override': (
                b'{"schema_version":1,"global_policy":"OFF","chat_policies":{"fixture-chat":"OFF","fixture-chat":"ON"}}'
            ),
            'deep object': (
                b'{"schema_version":1,"global_policy":"ON","chat_policies":{},"metadata":[{"flag":true,"flag":true}]}'
            ),
        }
        self.state.parent.mkdir(parents=True)
        for location, payload in fixtures.items():
            with self.subTest(location=location):
                payload += b'\r\n'
                self.state.write_bytes(payload)
                result = self.cli('status', '--chat-id', 'fixture-chat')
                self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
                status = json.loads(result.stdout)
                self.assertEqual(set(status), {'error', 'automatic_use_allowed'})
                self.assertIs(status['automatic_use_allowed'], False)
                self.assertIn('duplicate JSON key', status['error'])
                self.assertEqual(self.state.read_bytes(), payload)

    def test_cli_chat_identity_and_alias(self):
        self.initialize()
        result = self.cli('command', '/coding-team off', '--chat-id', 'fixture-chat')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['effective_policy'], 'OFF')

    def test_bootstrap_idempotent_preserves_unrelated_bytes_and_custom_paths(self):
        agents = self.root / 'instructions' / 'AGENTS.md'
        agents.parent.mkdir()
        prefix, suffix = b'\xef\xbb\xbf# unrelated\r\n\xff\r\n', b'\r\n# trailing\x80\n'
        agents.write_bytes(prefix + policy.START.encode() + b'old' + policy.END.encode() + suffix)
        skill = self.root / 'custom skill'
        policy.install_global_instructions(agents, skill, self.state)
        installed = agents.read_bytes()
        self.assertTrue(installed.startswith(prefix))
        self.assertTrue(installed.endswith(suffix))
        self.assertIn(policy.shell_argument(Path(sys.executable).as_posix()).encode(), installed)
        self.assertIn((skill.resolve() / 'scripts/coding_team_policy.py').as_posix().encode(), installed)
        self.assertIn(self.state.resolve().as_posix().encode(), installed)
        self.assertIn(b'before each coding-team delegation', installed)
        self.assertIn(b'Routine SOLO explanations do not require a per-turn shell status check', installed)
        self.assertNotIn(b'At the start of each user turn', installed)
        policy.install_global_instructions(agents, skill, self.state)
        self.assertEqual(agents.read_bytes(), installed)
        self.assertFalse(self.state.exists())

    def test_cli_bootstrap_round_trips_unicode_path_with_cp1252_stdout(self):
        folder = self.root / 'fixture \u6f22'
        folder.mkdir()
        agents = folder / 'AGENTS.md'
        state = folder / 'state' / 'policy.json'
        skill = folder / 'skill'
        default_home = self.root / 'unused codex home'
        original = '# Existing \u6f22\r\n'.encode('utf-8')
        agents.write_bytes(original)

        result = subprocess.run(
            [sys.executable, str(HELPER), 'install-global-instructions',
             '--agents', str(agents), '--state', str(state), '--skill', str(skill)],
            env=dict(os.environ, CODEX_HOME=str(default_home), PYTHONIOENCODING='cp1252'),
            capture_output=True, timeout=15,
        )

        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, b'')
        self.assertEqual(json.loads(result.stdout.decode('ascii')),
                         {'installed_global_instructions': str(agents)})
        installed = agents.read_bytes()
        start, end = policy.START.encode(), policy.END.encode()
        self.assertTrue(installed.startswith(original + b'\n' + start))
        self.assertTrue(installed.endswith(end + b'\n'))
        self.assertEqual(installed.count(start), 1)
        self.assertEqual(installed.count(end), 1)
        self.assertIn((skill.resolve() / 'scripts/coding_team_policy.py').as_posix().encode('utf-8'), installed)
        self.assertIn(state.resolve().as_posix().encode('utf-8'), installed)
        self.assertFalse(state.parent.exists())
        self.assertFalse(default_home.exists())

    def test_cli_error_round_trips_unicode_path_with_cp1252_stdout(self):
        state = self.root / '\u6f22' / 'missing.json'
        result = subprocess.run(
            [sys.executable, str(HELPER), 'status', '--state', str(state)],
            env=dict(os.environ, PYTHONIOENCODING='cp1252'),
            capture_output=True, timeout=15,
        )

        self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, b'')
        response = json.loads(result.stdout.decode('ascii'))
        self.assertIs(response['automatic_use_allowed'], False)
        self.assertIn('\u6f22', response['error'])
        self.assertFalse(state.parent.exists())

    def test_bootstrap_routes_adaptive_planning_before_spec_approval(self):
        agents = self.root / 'AGENTS.md'
        skill = self.root / 'custom skill'
        result = self.cli('install-global-instructions', '--agents', str(agents), '--skill', str(skill))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        instructions = agents.read_text(encoding='utf-8')

        reference = (skill.resolve() / 'references/adaptive-planning.md').as_posix()
        self.assert_inline_code(instructions, 'either artifact, and follow ', reference, '.')
        self.assertIn('work directly or use a checklist', instructions)
        self.assertIn('chooses a spec and plan or adopts an existing pair', instructions)
        self.assertIn('invoke coding-team immediately, before drafting or presenting', instructions)
        self.assertIn('The Leader personally drafts and revises both the spec and plan.', instructions)
        self.assertRegex(
            instructions,
            r'(?s)independent review.*explicit user approval of the spec.*review.*'
            r'explicit user approval of the plan.*coding-team implementation',
        )

    def test_shell_argument_quotes_metacharacters_for_both_shells(self):
        value = 'space apostrophe\' "double" $(echo substituted); & | >'
        with mock.patch.object(policy.os, 'name', 'nt'):
            self.assertEqual(policy.shell_argument(value), "'" + value.replace("'", "''") + "'")
        with mock.patch.object(policy.os, 'name', 'posix'):
            self.assertEqual(shlex.split(policy.shell_argument(value)), [value])

    @unittest.skipUnless(os.name == 'nt', 'requires Windows PowerShell parsing')
    def test_windows_powershell_literal_round_trip(self):
        shells = [shell for name in ('powershell', 'pwsh') if (shell := shutil.which(name))]
        self.assertTrue(shells, 'PowerShell is required for Windows bootstrap verification')
        value = "O'Brien O\u2019Brien \u2018left\u201a\u201b \u201csmart\u201d \"ASCII\" $(echo SUBSTITUTED)"
        command = (
            '& { param([string]$value) '
            '[Console]::Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($value))) } '
            + policy.shell_argument(value)
        )
        encoded = base64.b64encode(command.encode('utf-16-le')).decode('ascii')
        for shell in shells:
            with self.subTest(shell=shell):
                result = subprocess.run(
                    [shell, '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                    cwd=self.root, capture_output=True, timeout=15,
                )
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                self.assertEqual(base64.b64decode(result.stdout).decode('utf-8'), value)

    def assert_inline_code(self, markdown, before, literal, after):
        # An inline code span closes only at a maximal run of the same length.
        # Decode its optional padding as CommonMark does before copying the value.
        self.assertIn(before, markdown)
        opening = markdown.split(before, 1)[1]
        match = re.match(r'(`+)', opening)
        self.assertIsNotNone(match, opening)
        fence = match[1]
        self.assertGreater(len(fence), max((len(run) for run in re.findall(r'`+', literal)), default=0))
        rest = opening[len(fence):]
        closing = re.search(r'(?<!`)' + fence + r'(?!`)', rest)
        self.assertIsNotNone(closing, rest)
        self.assertTrue(rest[closing.end():].startswith(after), rest)
        copied = rest[:closing.start()]
        if copied.startswith(' ') and copied.endswith(' ') and copied.strip(' '):
            copied = copied[1:-1]
        self.assertEqual(copied, literal)
        return copied

    def test_generated_bootstrap_commands_execute_with_literal_special_paths(self):
        # If $() were expanded, neither literal helper nor state path would resolve.
        special = "spaces apostrophe' $(echo SUBSTITUTED) `one two`` \u6f22"
        if os.name == 'nt':
            special += ' O\u2019Brien \u2018left\u201a\u201b \u201csmart\u201d'
        else:
            special += ' "double quotes"'
        skill = self.root / special / 'skill'
        helper = skill / 'scripts' / 'coding_team_policy.py'
        helper.parent.mkdir(parents=True)
        shutil.copyfile(HELPER, helper)
        state = self.root / special / 'state ``` file.json'
        policy.initialize(state)
        agents = self.root / 'AGENTS.md'
        policy.install_global_instructions(agents, skill, state)
        bootstrap = agents.read_text(encoding='utf-8')
        executable = ('& ' if os.name == 'nt' else '') + policy.shell_argument(Path(sys.executable).as_posix())
        invoke = f'{executable} {policy.shell_argument(helper.resolve().as_posix())}'
        state_arg = policy.shell_argument(state.resolve().as_posix())
        placeholder = policy.shell_argument('<exact command>')
        status_command = self.assert_inline_code(
            bootstrap, 'by running ', f'{invoke} status --state {state_arg}', '. Routine SOLO',
        )
        command_template = self.assert_inline_code(
            bootstrap, 'for every command) with ', f'{invoke} command {placeholder} --state {state_arg}', '. Read ',
        )
        self.assert_inline_code(
            bootstrap, '. Read ', (skill.resolve() / 'references/control-policy.md').as_posix(), ' for command handling',
        )
        self.assert_inline_code(
            bootstrap, 'either artifact, and follow ', (skill.resolve() / 'references/adaptive-planning.md').as_posix(), '.',
        )
        if os.name == 'nt':
            shells = [shell for name in ('powershell', 'pwsh') if (shell := shutil.which(name))]
            self.assertTrue(shells, 'PowerShell is required for Windows bootstrap verification')
            shell_args = [[shell, '-NoProfile', '-NonInteractive', '-Command'] for shell in shells]
        else:
            shell_args = [['/bin/sh', '-c']]
        for index, args in enumerate(shell_args):
            with self.subTest(shell=args[0]):
                chat_id = f'fixture-shell-{index}'
                env = dict(os.environ, CODEX_THREAD_ID=chat_id)
                before = state.read_bytes()
                result = subprocess.run(args + [status_command], env=env,
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertEqual(json.loads(result.stdout)['effective_policy'], 'ON')
                self.assertEqual(state.read_bytes(), before)
                command = command_template.replace(placeholder, policy.shell_argument('/coding-team off'))
                result = subprocess.run(args + [command], env=env,
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertEqual(json.loads(result.stdout)['effective_policy'], 'OFF')
                self.assertEqual(policy.status(state, chat_id)['effective_policy'], 'OFF')

    def test_bootstrap_append_to_missing_and_unmarked_files(self):
        for original in (None, b'', b'unrelated', b'unrelated\n'):
            with self.subTest(original=original):
                agents = self.root / 'AGENTS.md'
                agents.unlink(missing_ok=True)
                if original is not None:
                    agents.write_bytes(original)
                policy.install_global_instructions(agents, self.root, self.state)
                installed = agents.read_bytes()
                self.assertTrue(installed.startswith(original or b''))
                self.assertEqual(installed.count(policy.START.encode()), 1)
                policy.install_global_instructions(agents, self.root, self.state)
                self.assertEqual(agents.read_bytes(), installed)

    def test_bootstrap_preserves_bomless_cp1252_with_ascii_policy(self):
        agents = self.root / 'AGENTS.md'
        original = '# Caf\u00e9 \u2013 existing\r\n'.encode('cp1252')
        agents.write_bytes(original)
        # Keep the generated block ASCII even under a non-ASCII user/temp path.
        ascii_root = Path(self.root.anchor) / 'ASCII bootstrap fixture'
        skill = ascii_root / 'skill'
        state = ascii_root / 'state.json'
        with mock.patch.object(policy.sys, 'executable', str(ascii_root / 'python')):
            policy.install_global_instructions(agents, skill, state)
            installed = agents.read_bytes()
            self.assertTrue(installed.startswith(original + b'\n' + policy.START.encode('ascii')))
            block = installed[len(original):].decode('ascii')
            self.assertIn((skill.resolve() / 'scripts/coding_team_policy.py').as_posix(), block)
            self.assertTrue(block.endswith(policy.END + '\n'))
            with mock.patch.object(policy, 'atomic_write', wraps=policy.atomic_write) as write:
                policy.install_global_instructions(agents, skill, state)
                write.assert_not_called()
            self.assertEqual(agents.read_bytes(), installed)

    def test_bootstrap_requires_utf8_conversion_before_writing_nonascii_policy(self):
        agents = self.root / 'AGENTS.md'
        skill = self.root / '\u6f22'
        helper = (skill.resolve() / 'scripts/coding_team_policy.py').as_posix().encode('utf-8')
        legacy = '# Caf\u00e9 \u2013 existing\r\n'.encode('cp1252')
        old_block = (policy.START + 'old' + policy.END).encode('ascii')
        fixtures = (
            (legacy, legacy + b'\n', b'\n'),
            (legacy + old_block + b'\r\n', legacy, b'\r\n'),
            (b'# Before\n' + old_block + b'\r\n' + legacy, b'# Before\n', b'\r\n' + legacy),
        )
        def converted(data):
            return data.decode('cp1252').encode('utf-8')

        for original, prefix, suffix in fixtures:
            with self.subTest(original=original):
                agents.write_bytes(original)
                with mock.patch.object(policy, 'atomic_write') as write:
                    with self.assertRaisesRegex(ValueError, 'save AGENTS.md as UTF-8'):
                        policy.install_global_instructions(agents, skill, self.state)
                    write.assert_not_called()
                result = self.cli('install-global-instructions', '--agents', str(agents), '--skill', str(skill))
                self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
                response = json.loads(result.stdout)
                self.assertIs(response['automatic_use_allowed'], False)
                self.assertIn('save AGENTS.md as UTF-8', response['error'])
                self.assertEqual(agents.read_bytes(), original)

                agents.write_bytes(converted(original))
                policy.install_global_instructions(agents, skill, self.state)
                installed = agents.read_bytes()
                self.assertTrue(installed.startswith(converted(prefix) + policy.START.encode('ascii')))
                self.assertTrue(installed.endswith(policy.END.encode('ascii') + converted(suffix)))
                self.assertIn(helper, installed)
                installed.decode('utf-8')

    def test_bootstrap_allows_nonascii_policy_when_only_removed_block_has_legacy_bytes(self):
        agents = self.root / 'AGENTS.md'
        prefix = '# Caf\u00e9\r\n'.encode('utf-8')
        suffix = b'\r\n# After'
        agents.write_bytes(prefix + policy.START.encode('ascii') + b'old \xe9' + policy.END.encode('ascii') + suffix)
        skill = self.root / '\u6f22'
        policy.install_global_instructions(agents, skill, self.state)
        installed = agents.read_bytes()
        self.assertTrue(installed.startswith(prefix))
        self.assertTrue(installed.endswith(suffix))
        self.assertIn((skill.resolve() / 'scripts/coding_team_policy.py').as_posix(), installed.decode('utf-8'))

    def test_bootstrap_bom_install_idempotent(self):
        agents = self.root / 'AGENTS.md'
        for bom, encoding in (
            (codecs.BOM_UTF8, 'utf-8'),
            (codecs.BOM_UTF16_LE, 'utf-16-le'),
            (codecs.BOM_UTF16_BE, 'utf-16-be'),
            (codecs.BOM_UTF32_LE, 'utf-32-le'),
            (codecs.BOM_UTF32_BE, 'utf-32-be'),
        ):
            with self.subTest(encoding=encoding):
                original = bom + '# Existing \u6f22\U0001f680\r\n'.encode(encoding)
                agents.write_bytes(original)
                skill = self.root / '\u6f22'
                policy.install_global_instructions(agents, skill, self.state)
                installed = agents.read_bytes()
                self.assertTrue(installed.startswith(original + ('\n' + policy.START).encode(encoding)))
                text = installed[len(bom):].decode(encoding)
                self.assertEqual(text.count(policy.START), 1)
                self.assertEqual(text.count(policy.END), 1)
                self.assertTrue(text.endswith(policy.END + '\n'))
                self.assertIn((skill.resolve() / 'scripts/coding_team_policy.py').as_posix(), text)
                with mock.patch.object(policy, 'atomic_write', wraps=policy.atomic_write) as write:
                    policy.install_global_instructions(agents, skill, self.state)
                    write.assert_not_called()
                self.assertEqual(agents.read_bytes(), installed)

    def test_bootstrap_utf16le_replaces_marked_block(self):
        agents = self.root / 'AGENTS.md'
        encoding = 'utf-16-le'
        prefix = codecs.BOM_UTF16_LE + '# Before \u6f22\r\n'.encode(encoding)
        suffix = '\r\n# After \U0001f680'.encode(encoding)
        agents.write_bytes(prefix + (policy.START + 'old block' + policy.END).encode(encoding) + suffix)
        policy.install_global_instructions(agents, self.root, self.state)
        installed = agents.read_bytes()
        self.assertTrue(installed.startswith(prefix))
        self.assertTrue(installed.endswith(suffix))
        block = installed[len(prefix):-len(suffix)].decode(encoding)
        self.assertTrue(block.startswith(policy.START))
        self.assertTrue(block.endswith(policy.END))
        self.assertNotIn('old block', block)

    def test_bootstrap_rejects_malformed_duplicate_and_reversed_markers(self):
        start, end = policy.START, policy.END
        for bom, encoding in ((b'', 'utf-8'), (codecs.BOM_UTF16_LE, 'utf-16-le')):
            for text in (start, end, start + end + start + end, end + 'text' + start,
                         start + start + end, start + end + end):
                with self.subTest(encoding=encoding, text=text):
                    agents = self.root / 'AGENTS.md'
                    original = bom + text.encode(encoding)
                    agents.write_bytes(original)
                    with self.assertRaises(ValueError):
                        policy.install_global_instructions(agents, self.root, self.state)
                    self.assertEqual(agents.read_bytes(), original)

    def test_bootstrap_rejects_legacy_mixed_encoding(self):
        agents = self.root / 'AGENTS.md'
        # Reproduce the old byte append, with a suffix that can decode as UTF-16.
        suffix = f'\n\n{policy.START}\n# Old\n{policy.END}\n'.encode('utf-8')
        self.assertEqual(len(suffix) % 2, 0)
        for bom, encoding in (
            (codecs.BOM_UTF16_LE, 'utf-16-le'),
            (codecs.BOM_UTF16_BE, 'utf-16-be'),
            (codecs.BOM_UTF32_LE, 'utf-32-le'),
            (codecs.BOM_UTF32_BE, 'utf-32-be'),
        ):
            with self.subTest(encoding=encoding):
                payload = '# Wide \u6f22'.encode(encoding) + suffix
                if encoding.startswith('utf-16'):
                    self.assertNotIn(policy.START, payload.decode(encoding))
                original = bom + payload
                agents.write_bytes(original)
                with mock.patch.object(policy, 'atomic_write') as write:
                    with self.assertRaisesRegex(ValueError, 'legacy UTF-8 policy block'):
                        policy.install_global_instructions(agents, self.root, self.state)
                    write.assert_not_called()
                self.assertEqual(agents.read_bytes(), original)

    def test_bootstrap_rejects_unsupported_encoding(self):
        agents = self.root / 'AGENTS.md'
        for original in ('# Unlabeled'.encode('utf-16-le'), codecs.BOM_UTF16_LE + b'X'):
            with self.subTest(original=original):
                agents.write_bytes(original)
                with mock.patch.object(policy, 'atomic_write') as write:
                    with self.assertRaisesRegex(ValueError, 'AGENTS.md'):
                        policy.install_global_instructions(agents, self.root, self.state)
                    write.assert_not_called()
                self.assertEqual(agents.read_bytes(), original)

    def test_bootstrap_refuses_windows_reparse_metadata_before_read(self):
        agents = self.root / 'AGENTS.md'
        original = b'benign fixture'
        metadata = SimpleNamespace(st_mode=stat.S_IFREG,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        for dangling in (False, True):
            with self.subTest(dangling=dangling):
                if dangling:
                    agents.unlink()
                else:
                    agents.write_bytes(original)
                with mock.patch.object(Path, 'lstat', autospec=True, return_value=metadata) as lstat, \
                        mock.patch.object(Path, 'read_bytes', return_value=original) as read, \
                        mock.patch.object(policy.os, 'replace') as replace:
                    with self.assertRaisesRegex(ValueError, 'symlink or reparse point'):
                        policy.install_global_instructions(agents, self.root, self.state)
                lstat.assert_called_once_with(agents)
                read.assert_not_called()
                replace.assert_not_called()
                self.assertFalse(agents.with_suffix('.md.lock').exists())
                self.assertEqual(agents.read_bytes() if agents.exists() else None, None if dangling else original)

    def test_bootstrap_rechecks_target_before_replacing(self):
        agents = self.root / 'AGENTS.md'
        original = b'benign fixture'
        agents.write_bytes(original)
        metadata = SimpleNamespace(st_mode=stat.S_IFREG,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        original_metadata = agents.lstat()
        with mock.patch.object(Path, 'lstat', side_effect=[original_metadata, original_metadata, metadata]), \
                mock.patch.object(policy.os, 'replace') as replace:
            with self.assertRaisesRegex(ValueError, 'symlink or reparse point'):
                policy.install_global_instructions(agents, self.root, self.state)
        replace.assert_not_called()
        self.assertEqual(agents.read_bytes(), original)
        self.assertEqual(list(self.root.glob('.*.tmp')), [])

    def test_bootstrap_refuses_real_live_and_dangling_links(self):
        agents = self.root / 'AGENTS.md'
        target = self.root / 'target.md'
        original = b'benign fixture'
        target.write_bytes(original)
        try:
            agents.symlink_to(target)
        except NotImplementedError as error:
            self.skipTest(f'file symlinks unsupported: {error}')
        except OSError as error:
            if (error.errno in (errno.EACCES, errno.EPERM, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP)
                    or getattr(error, 'winerror', None) == 1314):
                self.skipTest(f'file symlinks unavailable: {error}')
            raise
        link_target = agents.readlink()
        for dangling in (False, True):
            with self.subTest(dangling=dangling):
                if dangling:
                    target.unlink()
                result = self.cli('install-global-instructions', '--agents', str(agents), '--skill', str(self.root))
                self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
                response = json.loads(result.stdout)
                self.assertFalse(response['automatic_use_allowed'])
                self.assertIn('symlink or reparse point', response['error'])
                self.assertTrue(agents.is_symlink())
                self.assertEqual(agents.readlink(), link_target)
                self.assertEqual(target.read_bytes() if target.exists() else None, None if dangling else original)

    @unittest.skipUnless(os.name == 'nt', 'directory junctions are Windows-specific')
    def test_bootstrap_refuses_real_windows_junction(self):
        shell = shutil.which('powershell') or shutil.which('pwsh')
        if shell is None:
            self.skipTest('PowerShell unavailable for junction fixture')
        agents = self.root / 'AGENTS.md'
        target = self.root / 'directory'
        target.mkdir()
        marker = target / 'marker.txt'
        marker.write_bytes(b'benign fixture')
        command = (f'New-Item -ItemType Junction -Path . -Name AGENTS.md '
                   f'-Target {policy.shell_argument(target)} -ErrorAction Stop | Out-Null')
        created = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-Command', command],
                                 cwd=self.root, capture_output=True, text=True, timeout=15)
        if created.returncode:
            self.skipTest(f'junction fixture unavailable: {created.stderr.strip()}')
        self.addCleanup(agents.rmdir)
        result = self.cli('install-global-instructions', '--agents', str(agents), '--skill', str(self.root))
        self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
        self.assertIn('symlink or reparse point', json.loads(result.stdout)['error'])
        self.assertTrue(agents.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        self.assertEqual(marker.read_bytes(), b'benign fixture')

    def test_atomic_replace_failure_preserves_original_and_cleans_temp(self):
        self.initialize()
        before = self.state.read_bytes()
        with mock.patch.object(policy.os, 'replace', side_effect=OSError('fixture replace failure')):
            with self.assertRaises(OSError):
                policy.apply_command(self.state, '/coding-team off all', None)
        self.assertEqual(self.state.read_bytes(), before)
        self.assertEqual(list(self.state.parent.glob('.*.tmp')), [])
        # The failure must also release the lock for a subsequent real write.
        self.assertEqual(policy.apply_command(self.state, '/coding-team off all', None)['global_policy'], 'OFF')

    def test_atomic_fsync_failure_preserves_original_and_cleans_temp(self):
        self.initialize()
        before = self.state.read_bytes()
        with mock.patch.object(policy.os, 'fsync', side_effect=OSError(errno.EINVAL, 'fixture file sync failure')):
            with self.assertRaises(OSError):
                policy.atomic_write(self.state, b'replacement')
        self.assertEqual(self.state.read_bytes(), before)
        self.assertEqual(list(self.state.parent.glob('.*.tmp')), [])

    @staticmethod
    def fake_directory_io():
        directory_fd = object()
        fake_os = mock.Mock(wraps=os)
        fake_os.name = 'posix'
        fake_os.O_RDONLY = os.O_RDONLY
        fake_os.O_DIRECTORY = getattr(os, 'O_DIRECTORY', 0x10000)
        fake_os.open.return_value = directory_fd
        fake_os.close.return_value = None
        return fake_os, directory_fd

    def test_atomic_syncs_parent_after_file_flush_fsync_and_replace(self):
        self.initialize()
        fake_os, directory_fd = self.fake_directory_io()
        payload = b'replacement'

        def sync(fd):
            if fd is directory_fd:
                self.assertEqual(self.state.read_bytes(), payload)
            else:
                self.assertEqual(os.fstat(fd).st_size, len(payload))
                os.fsync(fd)

        fake_os.fsync.side_effect = sync
        with mock.patch.object(policy, 'os', fake_os):
            policy.atomic_write(self.state, payload)
        file_fd = fake_os.fdopen.call_args.args[0]
        temporary = fake_os.replace.call_args.args[0]
        actions = [call for call in fake_os.mock_calls if call[0] in {'fsync', 'replace', 'open', 'close'}]
        self.assertEqual(actions, [
            mock.call.fsync(file_fd), mock.call.replace(temporary, self.state),
            mock.call.open(self.state.parent, fake_os.O_RDONLY | fake_os.O_DIRECTORY),
            mock.call.fsync(directory_fd), mock.call.close(directory_fd),
        ])
        self.assertEqual(list(self.state.parent.glob('.*.tmp')), [])

    def test_atomic_skips_directory_sync_on_windows(self):
        fake_os, _ = self.fake_directory_io()
        fake_os.name = 'nt'
        with mock.patch.object(policy, 'os', fake_os):
            policy.atomic_write(self.state, b'replacement')
        self.assertEqual(self.state.read_bytes(), b'replacement')
        fake_os.fsync.assert_called_once()
        fake_os.open.assert_not_called()
        fake_os.close.assert_not_called()

    def test_atomic_ignores_only_unsupported_directory_fsync(self):
        for code in {errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}:
            with self.subTest(errno=code):
                fake_os, directory_fd = self.fake_directory_io()
                fake_os.fsync.side_effect = [None, OSError(code, 'fixture unsupported directory fsync')]
                with mock.patch.object(policy, 'os', fake_os):
                    policy.atomic_write(self.state, b'replacement')
                self.assertEqual(self.state.read_bytes(), b'replacement')
                self.assertEqual(list(self.state.parent.glob('.*.tmp')), [])
                fake_os.close.assert_called_once_with(directory_fd)

    def test_atomic_directory_io_failure_reports_replacement_not_rollback(self):
        self.initialize()
        for operation, code in [('open', errno.EACCES), ('fsync', errno.EIO), ('close', errno.EIO)]:
            with self.subTest(operation=operation):
                self.state.write_bytes(b'before')
                fake_os, directory_fd = self.fake_directory_io()
                error = OSError(code, 'fixture directory I/O failure')
                fake_os.fsync.return_value = None
                if operation == 'fsync':
                    fake_os.fsync.side_effect = [None, error]
                else:
                    getattr(fake_os, operation).side_effect = error
                with mock.patch.object(policy, 'os', fake_os):
                    with self.assertRaisesRegex(policy.PostReplaceDurabilityError, 'replacement took effect') as raised:
                        policy.atomic_write(self.state, b'replacement')
                self.assertIs(raised.exception.__cause__, error)
                self.assertEqual(raised.exception.errno, code)
                self.assertEqual(self.state.read_bytes(), b'replacement')
                self.assertEqual(list(self.state.parent.glob('.*.tmp')), [])
                if operation == 'open':
                    fake_os.close.assert_not_called()
                else:
                    fake_os.close.assert_called_once_with(directory_fd)

    def start_lock_holder(self):
        ready = self.root / 'lock-ready'
        code = (
            'import importlib.util,pathlib,sys,time;'
            's=importlib.util.spec_from_file_location("policy",sys.argv[1]);'
            'm=importlib.util.module_from_spec(s);s.loader.exec_module(m);'
            'lock=m.locked(sys.argv[2]);lock.__enter__();'
            'pathlib.Path(sys.argv[3]).write_text("ready");time.sleep(30)'
        )
        process = subprocess.Popen([sys.executable, '-c', code, str(HELPER), str(self.state), str(ready)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def cleanup():
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)
        self.addCleanup(cleanup)
        deadline = time.monotonic() + 10
        while not ready.exists():
            if process.poll() is not None:
                self.fail('lock holder failed: ' + process.communicate()[1])
            if time.monotonic() >= deadline:
                self.fail('lock holder startup timeout')
            time.sleep(.02)
        return process

    def test_os_lock_timeout_and_process_exit_release(self):
        self.initialize()
        process = self.start_lock_holder()
        with self.assertRaises(TimeoutError):
            with policy.locked(self.state, timeout=.08):
                self.fail('another process owns the lock')
        process.kill()
        process.communicate(timeout=10)
        with policy.locked(self.state, timeout=1):
            pass
        self.assertTrue(Path(str(self.state) + '.lock').exists())

    def test_os_lock_released_when_body_raises(self):
        with self.assertRaises(RuntimeError):
            with policy.locked(self.state):
                raise RuntimeError('fixture')
        with policy.locked(self.state, timeout=.1):
            pass

    def test_concurrent_subprocess_updates_do_not_lose_chat_overrides(self):
        self.initialize()
        processes = []
        try:
            for index in range(10):
                processes.append(subprocess.Popen(
                    [sys.executable, str(HELPER), 'command', '/coding-team off',
                     '--state', str(self.state), '--chat-id', 'fixture-' + str(index)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
            for process in processes:
                stdout, stderr = process.communicate(timeout=15)
                self.assertEqual(process.returncode, 0, stderr + stdout)
            self.assertEqual(policy.load(self.state)['chat_policies'],
                             {'fixture-' + str(index): 'OFF' for index in range(10)})
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=10)


if __name__ == '__main__':
    unittest.main()
