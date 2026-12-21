import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'scripts' / 'coding_team.py'
STRIP_PREFIXES = ('CODEX_', 'ANTIGRAVITY_')
STRIP_NAMES = {'CLAUDECODE', 'CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_SESSION_ID',
               'CLAUDE_CODE_SUBAGENT_MODEL_FORCE', 'CLAUDE_CODE_ENTRYPOINT'}

BASE_FACTS = {
    'level': 'L2', 'user_choice': None, 'safety_forbids_user_choice': False,
    'architecture_dispute': False, 'multi_contract_change': False, 'has_plan': False,
    'sequential_review_sufficient': False, 'superpowers_available': True, 'independent_issues': 0,
}


def handoff_record(**overrides):
    record = {
        'task_id': 'task-1', 'reason': 'SDD stopped: blocked on design question',
        'from': 'superpowers-sdd', 'to': 'coding-team',
        'workers': [{'id': 'worker-1', 'terminated': True, 'evidence': 'runtime reports task stopped'}],
        'snapshot': {'head': 'abc1234', 'uncommitted': [], 'untracked': []},
        'tests': {'commands': ['python -m unittest'], 'result': 'pass', 'snapshot': 'abc1234'},
        'findings': [], 'previous_ledger': None, 'acknowledged_sdd': [],
    }
    record.update(overrides)
    return record


class CliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        env = {k: v for k, v in os.environ.items()
               if k not in STRIP_NAMES and not k.startswith(STRIP_PREFIXES)}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home),
                   GIT_CEILING_DIRECTORIES=str(self.root.parent), PYTHONIOENCODING='utf-8')
        self.env = env
        self.config_root = self.home / '.claude'
        self.skill = self.config_root / 'skills' / 'coding-team'
        self.agents = self.config_root / 'agents'
        self.state = self.config_root / 'coding-team' / 'state.json'

    def run_cli(self, *args, env=None, cwd=None, script=CLI, stdin=None):
        run_env = dict(self.env, **(env or {}))
        result = subprocess.run([sys.executable, str(script), *map(str, args)], env=run_env,
                                cwd=str(cwd or self.root), input=stdin, capture_output=True, text=True,
                                encoding='utf-8', timeout=120)
        self.assertEqual(result.stdout.count('\n'), 1, result.stdout + result.stderr)
        try:
            data = json.loads(result.stdout)
        except ValueError:
            self.fail('stdout is not one JSON object: %r %r' % (result.stdout, result.stderr))
        self.assertIsInstance(data, dict)
        return result.returncode, data, result.stdout

    def install(self, *extra):
        code, data, _ = self.run_cli('install', '--platform', 'claude-code', *extra)
        self.assertEqual(code, 0, data)
        return data

    def test_install_uses_host_skill_without_global_rules_or_policy_file(self):
        data = self.install()
        self.assertFalse(data['rules_removed'])
        self.assertIsNone(data.get('rules_file'))
        self.assertTrue((self.skill / 'SKILL.md').is_file())
        self.assertFalse((self.config_root / 'CLAUDE.md').exists())
        self.assertFalse(self.state.exists())

    def test_status_reports_runtime_chat_without_legacy_policy(self):
        session = {'CLAUDE_CODE_SESSION_ID': 's1'}
        for args in (('status',), ('command', '$coding-team status')):
            code, data, _ = self.run_cli(*args, '--platform', 'claude-code', env=session)
            self.assertEqual(code, 0, data)
            self.assertEqual((data['platform'], data['chat_id']), ('claude-code', 's1'))
            self.assertEqual(set(data['external_workers']), {'agy', 'codex'})
            self.assertFalse(any(worker['enabled'] for worker in data['external_workers'].values()))
        self.assertFalse(self.state.exists())

    def test_status_reports_catalog_capabilities_for_each_agent_role_variant(self):
        catalog = json.loads((ROOT / 'agents' / 'roles' / 'roles.json').read_text(encoding='utf-8'))
        expected = {
            variant: {'description': role['description'], 'capabilities': capabilities}
            for role in catalog['roles'].values()
            for variant, capabilities in role['variants'].items()
        }
        for platform in ('codex', 'claude-code', 'antigravity'):
            for args in (('status',), ('command', '/coding-team status')):
                with self.subTest(platform=platform, args=args):
                    code, data, _ = self.run_cli(*args, '--platform', platform)
                    self.assertEqual(code, 0, data)
                    self.assertEqual(data['agent_roles'], expected)
    def test_antigravity_status_lists_no_external_workers(self):
        code, data, _ = self.run_cli('status', '--platform', 'antigravity',
                                     env={'ANTIGRAVITY_CONVERSATION_ID': 'a1'})
        self.assertEqual(code, 0, data)
        self.assertEqual(data['external_workers'], {})
        code, data, _ = self.run_cli('command', '/coding-team agy on', '--platform', 'antigravity',
                                     env={'ANTIGRAVITY_CONVERSATION_ID': 'a1'})
        self.assertNotEqual(code, 0, data)
        self.assertEqual(data['reason'], 'SELF_PAIR_UNSUPPORTED')

    def test_claude_code_agy_control_requires_session_id(self):
        code, data, _ = self.run_cli('command', '/coding-team agy on', '--platform', 'claude-code')
        self.assertNotEqual(code, 0, data)
        self.assertEqual(data['reason'], 'TRUSTED_CHAT_REQUIRED')

    def test_codex_agy_controls_scope_to_chat_and_workspace(self):
        self.check_agy_controls('codex', '.agents/skills/coding-team', 'CODEX_THREAD_ID')

    def test_claude_code_agy_controls_scope_to_chat_and_workspace(self):
        self.check_agy_controls('claude-code', '.claude/skills/coding-team', 'CLAUDE_CODE_SESSION_ID')

    def test_claude_code_all_controls_scope_to_chat_and_workspace(self):
        workspace, other = self.root / 'workspace', self.root / 'other'
        workspace.mkdir()
        other.mkdir()

        def command(text, cwd=workspace, chat='leader'):
            code, data, _ = self.run_cli('command', f'/coding-team {text}', '--platform', 'claude-code',
                                         cwd=cwd, env={'CLAUDE_CODE_SESSION_ID': chat})
            self.assertEqual(code, 0, data)
            return data

        def assert_enabled(expected, cwd=workspace, chat='leader'):
            workers = command('status', cwd, chat)['external_workers']
            self.assertEqual(set(workers), {'agy', 'codex'})
            for worker in workers.values():
                self.assertIs(worker['enabled'], expected)

        def assert_bulk_result(data, action, enabled):
            self.assertEqual((data['provider'], data['action'], data['platform']),
                             ('all', action, 'claude-code'))
            self.assertIs(data['ok'], True)
            self.assertEqual(data['providers'], ['agy', 'codex'])
            self.assertEqual(set(data['results']), {'agy', 'codex'})
            for provider, result in data['results'].items():
                self.assertEqual(result['provider'], provider)
                self.assertIs(result['enabled'], enabled)

        assert_bulk_result(command('all on'), 'on', True)
        assert_enabled(True)
        assert_enabled(False, other)
        assert_enabled(False, chat='different')

        command('all on', other)
        command('all on', chat='different')
        assert_bulk_result(command('all off'), 'off', False)
        assert_enabled(False)
        assert_enabled(True, other)
        assert_enabled(True, chat='different')

    def test_codex_all_on_enables_supported_workers_without_selecting_dot_settings(self):
        session = {'CODEX_THREAD_ID': 'leader'}
        workspace = self.root / 'workspace'
        workspace.mkdir()
        providers = ['agy', 'dot'] if sys.platform == 'win32' else ['agy']
        code, data, _ = self.run_cli('command', '/coding-team all on', '--platform', 'codex',
                                     cwd=workspace, env=session)
        self.assertEqual(code, 0, data)
        self.assertEqual((data['provider'], data['action'], data['platform']), ('all', 'on', 'codex'))
        self.assertIs(data['ok'], True)
        self.assertEqual(data['providers'], providers)
        self.assertEqual(set(data['results']), set(providers))
        self.assertTrue(all(result['enabled'] for result in data['results'].values()))

        code, status, _ = self.run_cli('status', '--platform', 'codex', cwd=workspace, env=session)
        self.assertEqual(code, 0, status)
        self.assertEqual(set(status['external_workers']), set(providers))
        self.assertTrue(all(worker['enabled'] for worker in status['external_workers'].values()))
        if sys.platform == 'win32':
            dot = status['external_workers']['dot']
            self.assertIsNone(dot['model_settings'])
            self.assertFalse(dot['ready'])

    def test_antigravity_all_on_reports_no_cli_workers_without_writing(self):
        before = sorted(self.root.rglob('*'))
        code, data, _ = self.run_cli('command', '/coding-team all on', '--platform', 'antigravity',
                                     env={'ANTIGRAVITY_CONVERSATION_ID': 'leader'})
        self.assertEqual(code, 1, data)
        self.assertEqual(data['reason'], 'NO_CLI_WORKERS')
        self.assertTrue(data['hint'])
        self.assertEqual(sorted(self.root.rglob('*')), before)

    def test_all_on_exits_two_when_provider_controls_fail(self):
        code, data, _ = self.run_cli('command', '/coding-team all on', '--platform', 'claude-code')
        self.assertEqual(code, 2, data)
        self.assertIs(data['ok'], False)
        self.assertEqual({provider: result['reason'] for provider, result in data['results'].items()},
                         {'agy': 'TRUSTED_CHAT_REQUIRED', 'codex': 'TRUSTED_CHAT_REQUIRED'})

    def test_per_provider_controls_still_work_with_all(self):
        session = {'CLAUDE_CODE_SESSION_ID': 'leader'}
        code, data, _ = self.run_cli('command', '/coding-team all on', '--platform', 'claude-code', env=session)
        self.assertEqual(code, 0, data)
        for provider, action in (('agy', 'off'), ('agy', 'on'), ('codex', 'off')):
            with self.subTest(provider=provider, action=action):
                code, data, _ = self.run_cli('command', f'/coding-team {provider} {action}',
                                             '--platform', 'claude-code', env=session)
                self.assertEqual(code, 0, data)
                self.assertEqual(data['provider'], provider)
                self.assertIs(data['enabled'], action == 'on')
        code, status, _ = self.run_cli('status', '--platform', 'claude-code', env=session)
        self.assertEqual(code, 0, status)
        self.assertIs(status['external_workers']['agy']['enabled'], True)
        self.assertIs(status['external_workers']['codex']['enabled'], False)

    def test_agy_opt_in_is_scoped_to_the_leader_platform(self):
        for platform in ('codex', 'claude-code'):
            code, installed, _ = self.run_cli('install', '--platform', platform)
            self.assertEqual(code, 0, installed)
        workspace = self.root / 'workspace'
        workspace.mkdir()
        env = {'CODEX_THREAD_ID': 'same', 'CLAUDE_CODE_SESSION_ID': 'same'}
        code, data, _ = self.run_cli('command', '/coding-team agy on', '--platform', 'codex',
                                     cwd=workspace, env=env)
        self.assertEqual(code, 0, data)
        code, data, _ = self.run_cli('status', '--platform', 'claude-code', cwd=workspace, env=env)
        self.assertEqual(code, 0, data)
        self.assertIs(data['external_workers']['agy']['enabled'], False)

    def test_claude_code_help_advertises_agy_activation(self):
        code, data, _ = self.run_cli('command', '/coding-team help', '--platform', 'claude-code')
        self.assertEqual(code, 0, data)
        help_text = '\n'.join(data['help'])
        self.assertIn('/coding-team agy on|off', help_text)
        self.assertIn('/coding-team codex on|off', help_text)
        self.assertNotIn('/coding-team dot', help_text)
        self.assertIn('Claude Code Leader -> Agy CLI', help_text)

    def check_agy_controls(self, platform, skill_rel, chat_env):
        code, installed, _ = self.run_cli('install', '--platform', platform)
        self.assertEqual(code, 0, installed)
        script = self.home / skill_rel / 'scripts/coding_team.py'
        workspace, other = self.root / 'workspace', self.root / 'other'
        workspace.mkdir()
        other.mkdir()

        def command(text, cwd=workspace, chat='leader', *options):
            return self.run_cli('command', text, '--platform', platform, *options,
                                script=script, cwd=cwd, env={chat_env: chat})

        code, data, _ = command('/coding-team status')
        self.assertEqual(code, 0, data)
        self.assertIs(data['external_workers']['agy']['enabled'], False)
        self.assertIs(data['external_workers']['agy']['workspace_busy'], False)
        code, data, _ = command('/coding-team agy on')
        self.assertEqual(code, 0, data)
        for cwd, chat, expected in ((workspace, 'leader', True), (other, 'leader', False),
                                    (workspace, 'different', False)):
            with self.subTest(cwd=cwd.name, chat=chat):
                code, data, _ = command('/coding-team status', cwd, chat)
                self.assertEqual(code, 0, data)
                self.assertIs(data['external_workers']['agy']['enabled'], expected)
        code, data, _ = command('/coding-team agy off', workspace, 'different', '--chat-id', 'leader')
        self.assertNotEqual(code, 0, data)
        self.assertIs(command('/coding-team status')[1]['external_workers']['agy']['enabled'], True)
        code, data, _ = command('/coding-team agy off')
        self.assertEqual(code, 0, data)
        final_worker = command('/coding-team status')[1]['external_workers']['agy']
        self.assertIs(final_worker['enabled'], False)
        self.assertIs(final_worker['workspace_busy'], False)
        self.assertEqual(list(workspace.iterdir()), [])
        self.assertEqual(list(other.iterdir()), [])

    def test_codex_help_advertises_one_external_activation(self):
        code, data, _ = self.run_cli('command', '/coding-team help', '--platform', 'codex')
        self.assertEqual(code, 0, data)
        help_text = '\n'.join(data['help'])
        self.assertIn('/coding-team agy on|off', help_text)
        self.assertNotIn('auto on|off', help_text)
        for removed in ('/coding-team on', '/coding-team off', '/coding-team reset'):
            self.assertNotIn(removed, help_text)

    def test_relative_project_dir_is_stored_absolute(self):
        work, other = self.root / 'work', self.root / 'other'
        work.mkdir()
        other.mkdir()
        code, data, _ = self.run_cli('install', '--platform', 'claude-code', '--scope', 'project',
                                     '--project-dir', 'proj', cwd=work)
        self.assertEqual(code, 0, data)
        self.assertTrue((work / 'proj/.claude/agents/ct-architect.md').is_file())
        self.assertNotIn('"proj/', json.dumps(data).replace(work.as_posix(), ''))
        code, data, _ = self.run_cli('uninstall', '--platform', 'claude-code', '--scope', 'project',
                                     '--project-dir', work / 'proj', cwd=other)
        self.assertEqual(code, 0, data)
        self.assertEqual([p for p in (work / 'proj').rglob('*') if p.is_file()], [])
        self.assertFalse((work / 'proj/.claude/skills').exists())
        self.assertFalse((work / 'proj/.claude/agents').exists())

    def test_ambiguous_platform_detection(self):
        both = {'CLAUDECODE': '1', 'CODEX_THREAD_ID': 'thread-1'}
        for args in (('status',), ('doctor',), ('check-config',)):
            with self.subTest(args=args):
                code, data, _ = self.run_cli(*args, env=both)
                self.assertEqual(code, 2, data)
                self.assertIn('--platform', data['error'])
        code, data, _ = self.run_cli('check-config', env={'CLAUDECODE': '1', 'CODEX_HOME': str(self.home / '.codex')})
        self.assertEqual((code, data['platform']), (0, 'claude-code'))

    def test_installed_copy_infers_platform_and_doctor_runs(self):
        self.install()
        installed = self.skill / 'scripts' / 'coding_team.py'
        self.assertTrue(installed.is_file())
        code, data, _ = self.run_cli('status', script=installed)
        self.assertEqual(code, 0, data)
        self.assertEqual(data['platform'], 'claude-code')
        self.assertEqual(data['chat_id'], 'UNKNOWN')
        code, data, _ = self.run_cli('doctor', script=installed)
        self.assertEqual(code, 0, data)
        self.assertEqual(data['platform'], 'claude-code')
        self.assertTrue(data['healthy'])
        self.assertFalse((self.skill / 'scripts' / '__pycache__').exists())
        code, data, _ = self.run_cli('uninstall', '--platform', 'claude-code', script=installed)
        self.assertEqual(code, 0, data)
        self.assertFalse(self.skill.exists())

    def test_help_and_status_without_chat_id(self):
        for target in ('codex', 'claude-code', 'antigravity'):
            with self.subTest(platform=target):
                code, data, _ = self.run_cli('command', '/coding-team status', '--platform', target,
                                             env={'CODEX_THREAD_ID': ' '})
                self.assertEqual(code, 0, data)
                self.assertEqual((data['platform'], data['chat_id']), (target, 'UNKNOWN'))
                leader = target in ('codex', 'claude-code')
                if leader:
                    self.assertEqual(data['external_workers']['reason'], 'TRUSTED_CHAT_REQUIRED')
                else:
                    self.assertEqual(data['external_workers'], {})
                code, data, _ = self.run_cli('command', '/coding-team help', '--platform', target)
                self.assertEqual(code, 0, data)
                help_text = '\n'.join(data['help'])
                self.assertEqual('/coding-team agy on|off' in help_text, leader)
                codex_dot = target == 'codex' and sys.platform == 'win32'
                self.assertEqual('/coding-team dot on|off' in help_text, codex_dot)
                self.assertEqual('/coding-team dot select agent' in help_text, codex_dot)
                self.assertNotIn('/coding-team dot agent', help_text)
                worker_commands = [line for line in data['help']
                                   if line.startswith('/coding-team ') and ' on|off' in line]
                if leader:
                    self.assertTrue(worker_commands[0].startswith('/coding-team all on|off '), worker_commands)
                    provider_labels = {'claude-code': 'agy, codex',
                                       'codex': 'agy, dot' if codex_dot else 'agy'}
                    providers = provider_labels[target]
                    self.assertIn(f'({providers})', worker_commands[0])
                else:
                    self.assertNotIn('/coding-team all', help_text)

    def test_doctor_reports_guarantees_force_env_and_journal(self):
        self.install()
        self.state.write_bytes(b'old invalid policy')
        code, data, _ = self.run_cli('doctor', '--platform', 'claude-code')
        self.assertEqual(code, 0, data)
        self.assertTrue(data['healthy'])
        self.assertEqual(data['manifest'], 'ok')
        self.assertEqual(data['model_availability'], 'unverified')
        self.assertEqual((data['modified_files'], data['missing_files']), ([], []))
        self.assertFalse(data['journal_present'])
        self.assertEqual(data['force_model_env_active'], [])
        self.assertNotIn('state', data)
        self.assertEqual(data['rules_block'], 'absent')
        self.assertEqual(self.state.read_bytes(), b'old invalid policy')
        architect = data['agents']['ct-architect']
        self.assertEqual((architect['present'], architect['requested_tier'], architect['model_in_file']),
                         (True, 'strong', 'opus'))
        self.assertEqual(architect['guarantees']['no_file_write'], 'ENFORCED')
        self.assertEqual(data['agents']['ct-developer']['guarantees']['no_delegate'], 'ADVISORY')
        self.assertIn('ct-reviewer-verify', data['agents'])
        self.assertEqual(data['superpowers'], {'installed': 'not_found', 'enabled': None,
                                               'available_in_session': 'determined by Leader at runtime'})

        code, data, _ = self.run_cli('doctor', '--platform', 'claude-code',
                                     env={'CLAUDE_CODE_SUBAGENT_MODEL_FORCE': 'haiku'})
        self.assertEqual(data['force_model_env_active'], ['CLAUDE_CODE_SUBAGENT_MODEL_FORCE'])

        skill = self.config_root / 'plugins' / 'cache' / 'sp' / 'skills' / 'subagent-driven-development'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('# sdd\n', encoding='utf-8')
        (self.config_root / 'settings.json').write_text(
            json.dumps({'enabledPlugins': {'superpowers@marketplace': False}}), encoding='utf-8')
        code, data, _ = self.run_cli('doctor', '--platform', 'claude-code')
        self.assertEqual((data['superpowers']['installed'], data['superpowers']['enabled']), ('found', False))

        agent = self.agents / 'ct-security.md'
        agent.unlink()
        code, data, _ = self.run_cli('doctor', '--platform', 'claude-code')
        self.assertEqual(code, 1, data)
        self.assertFalse(data['healthy'])
        self.assertFalse(data['agents']['ct-security']['present'])
        self.assertIn(agent.as_posix(), data['missing_files'])

        self.install('--overwrite-modified')
        journal = self.state.parent / 'install-journal.json'
        journal.write_text('{}', encoding='utf-8')
        code, data, _ = self.run_cli('doctor', '--platform', 'claude-code')
        self.assertEqual(code, 1, data)
        self.assertTrue(data['journal_present'])
        self.assertFalse(data['healthy'])

    def test_install_conflict_exit_codes(self):
        self.install()
        agent = self.agents / 'ct-architect.md'
        agent.write_bytes(agent.read_bytes() + b'\nuser edit\n')
        edited = agent.read_bytes()
        code, data, _ = self.run_cli('install', '--platform', 'claude-code')
        self.assertEqual(code, 2, data)
        self.assertEqual(data['error_type'], 'ModifiedTargetError')
        self.assertIn(agent.as_posix(), data['paths'])
        self.assertEqual(agent.read_bytes(), edited)
        code, data, _ = self.run_cli('install', '--platform', 'claude-code', '--dry-run')
        self.assertEqual(code, 0, data)
        self.assertTrue(data['dry_run'])
        self.assertIn(agent.as_posix(), data['conflicts']['modified'])
        self.assertEqual(agent.read_bytes(), edited)
        code, data, _ = self.run_cli('install', '--platform', 'claude-code', '--overwrite-modified')
        self.assertEqual(code, 0, data)
        self.assertIn(agent.as_posix(), data['modified_overwritten'])
        self.assertNotEqual(agent.read_bytes(), edited)
        code, data, _ = self.run_cli('install', '--platform', 'claude-code', '--recover')
        self.assertEqual((code, data['journal_removed']), (0, False))
        code, data, _ = self.run_cli('install', '--platform', 'claude-code', '--scope', 'project',
                                     '--project-dir', self.root, '--default', 'on')
        self.assertEqual(code, 2, data)
        code, data, _ = self.run_cli('install', '--platform', 'nope')
        self.assertEqual(code, 2, data)
        self.assertIn('error', data)

    def test_doctor_guarantees_require_intact_installed_agent_and_config(self):
        self.install()
        agent = self.agents / 'ct-reviewer.md'
        original = agent.read_bytes()
        agent.write_bytes(original + b'\nlocal edit\n')
        code, report, _ = self.run_cli('doctor', '--platform', 'claude-code')
        self.assertEqual(code, 1, report)
        self.assertEqual(set(report['agents']['ct-reviewer']['guarantees'].values()), {'unverified'})
        self.assertEqual(report['agents']['ct-architect']['guarantees']['no_delegate'], 'ENFORCED')

        agent.write_bytes(original)
        config = self.skill / 'platforms/claude-code.json'
        original_config = config.read_bytes()
        config.write_bytes(original_config + b'\n')
        code, report, _ = self.run_cli('doctor', '--platform', 'claude-code')
        self.assertEqual(code, 1, report)
        self.assertEqual(set(report['agents']['ct-architect']['guarantees'].values()), {'unverified'})

        config.write_bytes(original_config)
        manifest = self.skill / 'install-manifest.json'
        info = json.loads(manifest.read_text(encoding='utf-8'))
        info['files']['agents_dir'].pop('ct-reviewer.md')
        manifest.write_text(json.dumps(info), encoding='utf-8')
        agent.write_bytes(original + b'\nlocal edit omitted from manifest\n')
        code, report, _ = self.run_cli('doctor', '--platform', 'claude-code',
                                       env={'CLAUDE_CODE_SESSION_ID': 'doctor-session'})
        self.assertEqual(code, 1, report)
        self.assertEqual(report['manifest'], 'ok')
        self.assertIs(report['healthy'], False)
        self.assertTrue(any('agent' in problem for problem in report['problems']), report)
        self.assertTrue(report['agents']['ct-reviewer']['present'])
        self.assertEqual(set(report['agents']['ct-reviewer']['guarantees'].values()), {'unverified'})
        self.assertEqual(set(report['external_workers']), {'agy', 'codex'})

    def test_retired_controls_explain_host_skill_and_preserve_legacy_data(self):
        self.state.parent.mkdir(parents=True)
        legacy = b'{"schema_version": 1, "global_policy": "ON", "chat_policies": {}}'
        self.state.write_bytes(legacy)
        for command in ('on', 'off', 'on --global', 'off --global', 'reset'):
            with self.subTest(command=command):
                code, data, _ = self.run_cli('command', '/coding-team ' + command, '--platform', 'claude-code',
                                             env={'CLAUDE_CODE_SESSION_ID': 'runtime'})
                self.assertEqual((code, data['reason']), (2, 'CONTROL_REMOVED'))
                self.assertIn('skill settings', data['hint'])
                self.assertEqual(self.state.read_bytes(), legacy)
        self.assertEqual(list(self.state.parent.iterdir()), [self.state])

    def test_quoted_or_multiline_text_is_not_a_command(self):
        for command in ('"/coding-team help"', '/coding-team agy on\n/coding-team help',
                        '/coding-team all\non'):
            with self.subTest(command=command):
                code, data, _ = self.run_cli('command', command, '--platform', 'codex',
                                             env={'CODEX_THREAD_ID': 'runtime'})
                self.assertEqual((code, data['reason']), (2, 'UNKNOWN_COMMAND'))
        self.assertFalse((self.home / '.codex/coding-team').exists())

    def test_help_is_one_json_object(self):
        for args in (('-h',), ('--help',), ('install', '--help'), ('orchestrator', '-h'), ('status', '-h')):
            with self.subTest(args=args):
                code, data, _ = self.run_cli(*args)
                self.assertEqual(code, 0, data)
                self.assertEqual(set(data), {'help'})
                self.assertIn('usage:', data['help'])

    def test_rejected_arguments_are_not_echoed(self):
        secret = 'SECRETTOKEN0123456789'
        for args in (('orchestrator', 'claim', '--task-id', 't1', '--mode', 'AUTO', '--phase', 'p', secret),
                     ('orchestrator', secret), ('status', '--platform', 'claude-code', secret, secret),
                     ('install', '--platform', secret)):
            with self.subTest(args=args[:2]):
                code, data, stdout = self.run_cli(*args, cwd=self.root)
                self.assertEqual(code, 2, data)
                self.assertNotIn(secret, stdout)
        code, data, _ = self.run_cli('status', '--platform', 'claude-code', secret, secret)
        self.assertIn('2 unrecognized argument(s) rejected', data['error'])

    def test_command_rejected_arguments_hint_names_only_accepted_arguments(self):
        code, data, stdout = self.run_cli('command', '/coding-team status', '--state', 'x')
        self.assertEqual(code, 2, data)
        self.assertEqual(data['error_type'], 'CliError')
        self.assertIn('2 unrecognized argument(s) rejected', data['error'])
        self.assertEqual(data['hint'], 'command accepts TEXT, --dot-selection, --dot-handoff-run and --platform only')
        self.assertNotIn('--state', stdout)
        self.assertNotRegex(stdout, r'\bx\b')

    def test_dot_handoff_argument_is_rejected_on_unrelated_commands(self):
        code, data, _ = self.run_cli('command', '/coding-team dot off', '--platform', 'codex',
                                     '--dot-handoff-run', 'pending-dot')
        self.assertEqual((code, data['reason']), (2, 'INVALID_DOT_HANDOFF'))

    def test_external_rejects_oversized_stdin_with_constraint(self):
        marker = 'private-stdin-marker'
        payload = json.dumps({'run_id': 'fixture', 'evidence': marker})
        payload = payload.ljust(256 * 1024 + 1)
        code, data, stdout = self.run_cli('external', 'ack', 'agy', '--platform', 'codex', stdin=payload,
                                          env={'CODEX_THREAD_ID': 'fixture-chat'})
        self.assertEqual((code, data['status'], data['reason']), (2, 'ERROR', 'INVALID_PAYLOAD'))
        self.assertEqual(data['detail'], {'constraint': 'one UTF-8 JSON object up to 256 KiB on stdin'})
        self.assertNotIn(marker, stdout)

    def test_recover_rejects_other_install_flags(self):
        self.install()
        journal = self.state.parent / 'install-journal.json'
        journal.write_text('{}', encoding='utf-8')
        for flags in (('--dry-run',), ('--docs-mcp', 'ctx'),
                      ('--replace-unmanaged',), ('--overwrite-modified',)):
            with self.subTest(flags=flags):
                code, data, _ = self.run_cli('install', '--platform', 'claude-code', '--recover', *flags)
                self.assertEqual(code, 2, data)
                self.assertIn('cannot be combined with ' + flags[0], data['error'])
                self.assertEqual(journal.read_text(encoding='utf-8'), '{}')

    def test_check_config(self):
        code, data, _ = self.run_cli('check-config', '--platform', 'claude-code')
        self.assertEqual(code, 0, data)
        self.assertEqual((data['valid'], data['availability_verified']), (True, False))
        config = json.loads((ROOT / 'platforms' / 'codex.json').read_text(encoding='utf-8'))
        source = self.root / 'input.json'
        source.write_text(json.dumps(config), encoding='utf-8')
        before = source.read_bytes()
        code, data, _ = self.run_cli('check-config', '--input', source)
        self.assertEqual((code, data['valid'], data['platform']), (0, True, 'codex'))
        self.assertEqual(source.read_bytes(), before)
        config['roles']['ct-architect']['tier'] = 'ultra'
        source.write_text(json.dumps(config), encoding='utf-8')
        before = source.read_bytes()
        code, data, _ = self.run_cli('check-config', '--input', source)
        self.assertEqual((code, data['valid']), (2, False))
        self.assertIn('tier', data['error'])
        self.assertEqual(source.read_bytes(), before)
        missing = self.root / 'absent.json'
        listing = sorted(p.name for p in self.root.iterdir())
        code, data, _ = self.run_cli('check-config', '--input', missing)
        self.assertEqual((code, data['valid']), (2, False))
        self.assertFalse(missing.exists())
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), listing)

    def test_orchestrator_cli(self):
        ws = self.root / 'workspace'
        progress = ws / '.superpowers' / 'sdd' / 'plan-a' / 'progress.md'
        progress.parent.mkdir(parents=True)
        progress.write_text('# ledger\n', encoding='utf-8')
        sdd = progress.resolve().as_posix()

        code, data, _ = self.run_cli('orchestrator', 'status', cwd=ws)
        self.assertEqual(code, 1, data)
        self.assertFalse(data['can_claim'])
        self.assertEqual(data['unresolved_sdd'], [sdd])

        record = self.root / 'handoff.json'
        record.write_text(json.dumps(handoff_record(acknowledged_sdd=[sdd])), encoding='utf-8')
        code, data, _ = self.run_cli('orchestrator', 'handoff', '--input', record, '--workspace', ws)
        self.assertEqual(code, 2, data)  # no record: user confirmation is required
        code, data, _ = self.run_cli('orchestrator', 'handoff', '--input', record, '--user-confirmed', cwd=ws)
        self.assertEqual(code, 0, data)
        token = data['token']
        self.assertTrue(token)
        self.assertEqual((data['from_verified'], data['termination_evidence']), (False, 'caller-asserted'))

        code, data, _ = self.run_cli('orchestrator', 'claim', '--task-id', 'task-1', '--mode', 'AUTO',
                                     '--phase', 'gate-1', '--token', token, cwd=ws)
        self.assertEqual(code, 0, data)
        self.assertEqual(data['phase'], 'gate-1')
        code, data, _ = self.run_cli('orchestrator', 'claim', '--task-id', 'task-1', '--mode', 'AUTO',
                                     '--phase', 'gate-2', '--session-id', 'other', cwd=ws)
        self.assertEqual(code, 2, data)
        self.assertTrue(data['blockers'])
        code, data, _ = self.run_cli('orchestrator', 'takeover', '--task-id', 'task-1', '--reason', 'lost',
                                     '--session-id', 'other', cwd=ws)
        self.assertEqual(code, 2, data)

        facts = self.root / 'facts.json'
        facts.write_text(json.dumps(BASE_FACTS), encoding='utf-8')
        code, data, _ = self.run_cli('orchestrator', 'route', '--input', facts, cwd=ws)
        self.assertEqual((code, data['orchestrator']), (0, 'coding-team'))

        code, data, stdout = self.run_cli('orchestrator', 'status', '--task-id', 'task-1', cwd=ws)
        self.assertIn('task-1', data['tasks'])
        self.assertNotIn(token, stdout)
        self.assertNotIn('owner_token', stdout)

        code, data, _ = self.run_cli('orchestrator', 'release', '--task-id', 'task-1', '--token', token, cwd=ws)
        self.assertEqual((code, data['released']), (0, True))
        code, data, _ = self.run_cli('orchestrator', 'status', '--workspace', self.root / 'missing')
        self.assertEqual(code, 2, data)
        self.assertIn('workspace', data['error'])


if __name__ == '__main__':
    unittest.main()
