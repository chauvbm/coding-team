import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/build_runtime_package.py'
SPEC = importlib.util.spec_from_file_location('runtime_builder', SCRIPT)
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


class RuntimePackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'source'
        self.root.mkdir()
        for name in ('LICENSE', 'SKILL.md'):
            (self.root / name).write_bytes(b'example\r\n')
        for name in ('scripts', 'references', 'agents', 'tests', 'benchmarks', 'evaluations', 'graphify-out', '.git'):
            (self.root / name).mkdir()
            (self.root / name / 'marker.txt').write_text(name)
        (self.root / 'platforms').mkdir()
        for name in ('a', 'b'):
            (self.root / 'platforms' / (name + '.json')).write_text('{"platform": "%s"}' % name)
        cache = self.root / 'scripts/__pycache__'
        cache.mkdir()
        (cache / 'ignore.pyc').write_bytes(b'cache')
        backups = self.root / 'scripts/backups'
        backups.mkdir()
        (backups / 'private.txt').write_text('do not distribute')
        self.out = self.root.parent / 'runtime.zip'

    def test_only_operational_resources_and_matching_manifest(self):
        builder.build_package(self.root, self.out)
        with zipfile.ZipFile(self.out) as archive:
            names = set(archive.namelist())
            self.assertEqual(names, {'coding-team/' + n for n in ('LICENSE', 'SKILL.md',
                'scripts/marker.txt', 'references/marker.txt', 'agents/marker.txt',
                'platforms/a.json', 'platforms/b.json', 'runtime-package.json')})
            manifest = json.loads(archive.read('coding-team/runtime-package.json'))
            self.assertIsNone(manifest['source_git_head'])
            self.assertEqual(archive.read('coding-team/SKILL.md'), b'example\n')
            for name, metadata in manifest['files'].items():
                data = archive.read('coding-team/' + name)
                self.assertEqual(metadata, {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)})

    def test_platform_filter_keeps_one_config(self):
        builder.build_package(self.root, self.out, platform='b')
        with zipfile.ZipFile(self.out) as archive:
            names = set(archive.namelist())
            manifest = json.loads(archive.read('coding-team/runtime-package.json'))
        self.assertIn('coding-team/platforms/b.json', names)
        self.assertNotIn('coding-team/platforms/a.json', names)
        self.assertIn('coding-team/scripts/marker.txt', names)
        self.assertNotIn('platforms/a.json', manifest['files'])
        self.assertEqual(manifest['platform'], 'b')

    def test_desktop_worker_directory_is_not_a_runtime_resource(self):
        worker = self.root / 'workers/antigravity/SKILL.md'
        worker.parent.mkdir(parents=True)
        worker.write_bytes(b'obsolete instructions\n')
        builder.build_package(self.root, self.out)
        with zipfile.ZipFile(self.out) as archive:
            self.assertFalse(any(name.startswith('coding-team/workers/') for name in archive.namelist()))

    def test_filtered_package_detects_platform_and_reports_invalid_adapter(self):
        bundle = builder.build_package(SCRIPT.parents[1], self.out, platform='claude-code')
        extracted = self.out.parent / 'extracted'
        with zipfile.ZipFile(bundle) as archive:
            archive.extractall(extracted)
        package = extracted / 'coding-team'
        env = dict(os.environ, CLAUDECODE='1')
        cli = [sys.executable, str(package / 'scripts/coding_team.py'), 'check-config']
        result = subprocess.run(cli, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['platform'], 'claude-code')

        (package / 'platforms/codex.json').write_text('{}', encoding='utf-8')
        invalid = subprocess.run(cli, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(invalid.returncode, 2, invalid.stdout + invalid.stderr)
        self.assertIn('schema', json.loads(invalid.stdout)['error'])

    def test_cli_runtime_resources_are_distributed(self):
        (self.root / 'scripts/ct_cli_workers.py').write_bytes(b'# controller\n')
        (self.root / 'references/antigravity-cli.md').write_bytes(b'adapter guide\n')
        (self.root / 'references/cli-workers.md').write_bytes(b'worker guide\n')
        builder.build_package(self.root, self.out)
        with zipfile.ZipFile(self.out) as archive:
            self.assertIn('coding-team/references/antigravity-cli.md', archive.namelist())
            self.assertEqual(archive.read('coding-team/references/antigravity-cli.md'), b'adapter guide\n')
            self.assertEqual(archive.read('coding-team/references/cli-workers.md'), b'worker guide\n')
            self.assertEqual(archive.read('coding-team/scripts/ct_cli_workers.py'), b'# controller\n')

    def test_release_packages_install_native_roles_and_cli_controls(self):
        required = {'scripts/ct_cli_workers.py', 'scripts/ct_cli_worker_state.py',
                    'scripts/ct_agy_cli.py', 'scripts/ct_cli_process.py', 'scripts/ct_roles.py',
                    'references/cli-workers.md', 'agents/roles/roles.json'}
        dot = {'scripts/ct_dot_batch.py', 'scripts/ct_dot_models.py', 'scripts/ct_dot_review.py', 'scripts/ct_dot_worker.py',
               'references/dot-batch-prompt.md', 'references/dot-followup-prompt.md'}
        for platform in (None, 'codex', 'antigravity', 'claude-code'):
            with self.subTest(platform=platform):
                root = self.root.parent / ('release-' + (platform or 'all'))
                root.mkdir()
                bundle = builder.build_package(SCRIPT.parents[1], root / 'runtime.zip', platform)
                with zipfile.ZipFile(bundle) as archive:
                    document = json.loads(archive.read('coding-team/runtime-package.json'))
                    self.assertTrue(required <= document['files'].keys())
                    expected_dot = dot if platform in (None, 'codex') else set()
                    self.assertEqual(dot & document['files'].keys(), expected_dot)
                    self.assertEqual({name for name in dot if f'coding-team/{name}' in archive.namelist()},
                                     expected_dot)
                    self.assertNotIn('scripts/ct_policy.py', document['files'])
                    self.assertFalse(any(name.startswith(('scripts/ct_bridge_', 'workers/'))
                                         for name in document['files']))
                    self.assertFalse({'tests', 'giai-doan1', 'evaluations', 'graphify-out'}
                                     & {name.split('/', 1)[0] for name in document['files']})
                    for name, metadata in document['files'].items():
                        payload = archive.read('coding-team/' + name)
                        self.assertEqual(hashlib.sha256(payload).hexdigest(), metadata['sha256'])
                    archive.extractall(root / 'extracted')
                home = root / 'home'
                home.mkdir()
                env = dict(os.environ, HOME=str(home), USERPROFILE=str(home),
                           CODEX_HOME=str(home / '.codex'), PYTHONIOENCODING='utf-8',
                           CODEX_THREAD_ID='package-fixture', CLAUDE_CODE_SESSION_ID='package-fixture',
                           ANTIGRAVITY_CONVERSATION_ID='package-fixture')
                for name in ('CLAUDE_CONFIG_DIR', 'GEMINI_CONFIG_DIR'):
                    env.pop(name, None)
                cli = root / 'extracted/coding-team/scripts/coding_team.py'
                targets = ['codex', 'antigravity', 'claude-code'] if platform is None else [platform]
                for target in targets:
                    result = subprocess.run([sys.executable, str(cli), 'install', '--platform', target],
                                            cwd=root, env=env, capture_output=True, text=True, timeout=45)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    manifest = Path(json.loads(result.stdout)['manifest'])
                    installed = json.loads(manifest.read_bytes())
                    installed_cli = str(manifest.parent / 'scripts/coding_team.py')
                    self.assertIn('agents_dir', installed['files'])
                    for name in required:
                        self.assertIn(name, installed['files']['skill_dir'])
                    expected_dot = dot if target == 'codex' else set()
                    self.assertEqual(dot & installed['files']['skill_dir'].keys(), expected_dot)
                    self.assertEqual({name for name in dot if (manifest.parent / name).is_file()},
                                     expected_dot)
                    status = subprocess.run([sys.executable, installed_cli, 'command', '/coding-team status'],
                                            cwd=root, env=env,
                                            capture_output=True, text=True, timeout=30)
                    self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
                    data = json.loads(status.stdout)
                    self.assertEqual((data['platform'], data['chat_id']), (target, 'package-fixture'))
                    help_result = subprocess.run([sys.executable, installed_cli, 'command', '/coding-team help'],
                                                 cwd=root, env=env, capture_output=True, text=True, timeout=30)
                    self.assertEqual(help_result.returncode, 0, help_result.stdout + help_result.stderr)
                    help_text = '\n'.join(json.loads(help_result.stdout)['help'])
                    self.assertIn('/coding-team status', help_text)
                    expected_providers = {
                        'claude-code': {'agy', 'codex'},
                        'codex': {'agy', 'dot'} if sys.platform == 'win32' else {'agy'},
                        'antigravity': set(),
                    }[target]
                    self.assertEqual(set(data['external_workers']), expected_providers)
                    for provider in expected_providers:
                        self.assertFalse(data['external_workers'][provider]['enabled'])
                        self.assertIn(f'/coding-team {provider} on', help_text)
                    if target in ('codex', 'claude-code'):
                        self.assertIn('/coding-team agy on|off', help_text)
                        self.assertFalse(data['external_workers']['agy']['enabled'])
                        self.assertEqual(data['external_workers']['agy']['active_runs'], 0)
                        no_chat_env = {key: value for key, value in env.items()
                                       if key not in ('CODEX_THREAD_ID', 'CLAUDE_CODE_SESSION_ID')}
                        without_chat = subprocess.run([sys.executable, installed_cli, 'status'], cwd=root,
                                                      env=no_chat_env, capture_output=True, text=True, timeout=30)
                        self.assertEqual(without_chat.returncode, 0, without_chat.stdout + without_chat.stderr)
                        self.assertEqual(json.loads(without_chat.stdout)['chat_id'], 'UNKNOWN')
                        for action, expected in (('on', True), ('off', False)):
                            control = subprocess.run(
                                [sys.executable, str(cli), 'command', '/coding-team agy ' + action,
                                 '--platform', target], cwd=root, env=env,
                                capture_output=True, text=True, timeout=30)
                            self.assertEqual(control.returncode, 0, control.stdout + control.stderr)
                            observed = subprocess.run(
                                [sys.executable, str(cli), 'command', '/coding-team status',
                                 '--platform', target], cwd=root, env=env,
                                capture_output=True, text=True, timeout=30)
                            self.assertEqual(observed.returncode, 0, observed.stdout + observed.stderr)
                            self.assertEqual(json.loads(observed.stdout)['external_workers']['agy']['enabled'],
                                             expected)
                    else:
                        self.assertEqual(data['external_workers'], {})
                        self.assertNotIn('/coding-team agy', help_text)
                for relative in ('.codex/AGENTS.md', '.claude/CLAUDE.md',
                                 '.gemini/config/rules/coding-team-policy.md', '.codex/coding-team/state.json',
                                 '.claude/coding-team/state.json', '.gemini/antigravity/coding-team/state.json'):
                    self.assertFalse((home / relative).exists(), relative)

    def test_unknown_platform_rejected_before_output(self):
        for bad in ('c', '../a', ''):
            with self.assertRaises(ValueError): builder.build_package(self.root, self.out, platform=bad)
        self.assertFalse(self.out.exists())

    def test_existing_output_and_in_tree_output_are_preserved(self):
        self.out.write_bytes(b'keep')
        with self.assertRaises(FileExistsError): builder.build_package(self.root, self.out)
        self.assertEqual(self.out.read_bytes(), b'keep')
        with self.assertRaises(ValueError): builder.build_package(self.root, self.root / 'recursive.zip')

    def test_link_preflight_happens_before_output_allocation(self):
        target = (self.root / 'scripts/marker.txt').resolve()
        original = Path.is_symlink
        with mock.patch.object(Path, 'is_symlink', lambda p: p == target or original(p)), \
                mock.patch.object(builder.tempfile, 'mkdtemp') as allocate:
            with self.assertRaises(ValueError): builder.build_package(self.root)
            allocate.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_publication_failure_leaves_no_partial_file(self):
        with mock.patch.object(builder.os, 'link', side_effect=OSError('no hard links')):
            with self.assertRaises(OSError): builder.build_package(self.root, self.out)
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.out.parent.glob('.runtime-*.zip')), [])

    def test_real_broken_link_is_rejected_before_output(self):
        link = self.root / 'scripts/linked'
        try: link.symlink_to(self.root / 'absent')
        except OSError as error: self.skipTest(str(error))
        with self.assertRaises(ValueError): builder.build_package(self.root, self.out)
        self.assertFalse(self.out.exists())


if __name__ == '__main__': unittest.main()
