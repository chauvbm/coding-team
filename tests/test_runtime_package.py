from contextlib import redirect_stdout
import hashlib
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock
import zipfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import build_runtime_package as builder
from scripts import ct_runtime_resources as runtime_resources


SCRIPT = Path(builder.__file__).resolve()
RUNTIME_FILES = {'LICENSE', *runtime_resources.RESOURCE_PATHS}


class RuntimePackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'source'
        self.root.mkdir()
        for name in RUNTIME_FILES:
            resource = self.root / name
            resource.parent.mkdir(parents=True, exist_ok=True)
            resource.write_bytes((name + '\r\n').encode('utf-8'))
        for name in ('scripts', 'references', 'agents', 'tests', 'benchmarks', 'evaluations', 'graphify-out', '.git'):
            (self.root / name).mkdir(exist_ok=True)
            (self.root / name / 'marker.txt').write_text(name)
        for name in ('scripts/private.py', 'references/internal.md', 'agents/other.yaml'):
            (self.root / name).write_bytes(b'private')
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
            self.assertEqual(names, {'coding-team/' + n for n in RUNTIME_FILES | {'runtime-package.json'}})
            manifest = json.loads(archive.read('coding-team/runtime-package.json'))
            self.assertIsNone(manifest['source_git_head'])
            self.assertEqual(set(manifest['files']), RUNTIME_FILES)
            for name, metadata in manifest['files'].items():
                data = archive.read('coding-team/' + name)
                self.assertEqual(data, (name + '\n').encode('utf-8'))
                self.assertEqual(metadata, {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)})

    @unittest.skipUnless(os.name == 'nt', 'requires Windows')
    def test_cli_builds_zip_with_utf8_path_under_cp1252(self):
        script = self.root / 'scripts/build_runtime_package.py'
        shutil.copy2(builder.__file__, script)
        shutil.copy2(runtime_resources.__file__, script.with_name('ct_runtime_resources.py'))
        output = self.out.with_name('runtime-ti\u1ebfng.zip')
        command = [sys.executable, '-B', str(script), '--output', str(output)]
        env = {**os.environ, 'PYTHONUTF8': '0', 'PYTHONIOENCODING': 'cp1252'}

        result = subprocess.run(command, env=env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, b'')
        self.assertEqual(result.stdout.decode('utf-8').replace('\r\n', '\n'), f'{output}\n')
        with zipfile.ZipFile(output) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(set(archive.namelist()),
                             {'coding-team/' + name for name in RUNTIME_FILES | {'runtime-package.json'}})
            self.assertEqual(archive.read('coding-team/SKILL.md'), b'SKILL.md\n')

        original = output.read_bytes()
        again = subprocess.run(command, env=env, capture_output=True, timeout=30)
        self.assertEqual(again.returncode, 2, again.stdout + again.stderr)
        self.assertEqual(again.stderr, b'')
        self.assertEqual(json.loads(again.stdout.decode('utf-8')), {'error': 'output already exists'})
        self.assertEqual(output.read_bytes(), original)

    @unittest.skipUnless(os.name == 'nt', 'requires Windows')
    def test_cli_cleanup_failure_preserves_zip_publication_outcome(self):
        script = self.root / 'scripts/build_runtime_package.py'
        shutil.copy2(builder.__file__, script)
        shutil.copy2(runtime_resources.__file__, script.with_name('ct_runtime_resources.py'))
        launcher = textwrap.dedent("""
            from io import BytesIO, RawIOBase, TextIOWrapper
            import os, runpy, sys
            from pathlib import Path

            link, unlink = os.link, os.unlink
            phase = sys.argv.pop(1)
            stderr_mode = sys.argv.pop(1)
            if stderr_mode == 'missing':
                sys.stderr = None
            elif stderr_mode == 'closed':
                sys.stderr.close()
            elif stderr_mode == 'rejecting':
                class RejectingStderr:
                    def write(self, text):
                        raise RuntimeError('injected custom stderr failure')
                    def flush(self):
                        pass
                sys.stderr = RejectingStderr()
            elif stderr_mode == 'bytesio':
                original_stderr = sys.stderr
                memory = BytesIO()
                sys.stderr = TextIOWrapper(memory, encoding='utf-8', newline='\\n')
            elif stderr_mode == 'rejecting_raw':
                class RejectingRawStderr(RawIOBase):
                    write_attempts = 0
                    def writable(self):
                        return True
                    def write(self, data):
                        self.write_attempts += 1
                        raise RuntimeError('injected raw stderr failure')
                original_stderr = sys.stderr
                raw_stderr = RejectingRawStderr()
                sys.stderr = TextIOWrapper(raw_stderr, encoding='utf-8', write_through=True)

            def publish(staging, destination):
                if phase == 'before':
                    raise OSError('injected publication failure')
                if phase == 'compete':
                    destination.write_bytes(b'competitor')
                    try:
                        link(staging, destination)
                    except FileExistsError as error:
                        raise FileExistsError('injected publication collision') from error
                    raise AssertionError('hard link overwrote the competitor')
                return link(staging, destination)

            def fail_cleanup(path, *args, **kwargs):
                if Path(path).name.startswith('.runtime-'):
                    raise OSError('injected cleanup failure')
                return unlink(path, *args, **kwargs)

            os.link, os.unlink = publish, fail_cleanup
            sys.argv = sys.argv[1:]
            try:
                runpy.run_path(sys.argv[0], run_name='__main__')
            finally:
                if stderr_mode == 'rejecting_raw':
                    sys.stderr = original_stderr
                    assert raw_stderr.write_attempts == 1
                elif stderr_mode == 'bytesio':
                    original_stderr.buffer.write(memory.getvalue())
                    sys.stderr = original_stderr
        """)
        env = {**os.environ, 'PYTHONUTF8': '0', 'PYTHONIOENCODING': 'cp1252', 'PYTHONUNBUFFERED': ''}
        cases = [(phase, mode) for mode in ('captured', 'bytesio', 'rejecting_raw')
                 for phase in ('before', 'compete', 'after')]
        other_modes = ('broken_pipe', 'closed', 'missing', 'rejecting', 'unbuffered')
        cases.extend((phase, mode) for mode in other_modes
                     for phase in ('before', 'after'))
        for phase, mode in cases:
            with self.subTest(phase=phase, stderr=mode):
                directory = self.out.parent / f'{phase}-{mode}-ti\u1ebfng'
                directory.mkdir()
                output = directory / self.out.name
                command = [sys.executable, '-B', '-c', launcher, phase, mode, str(script),
                           '--output', str(output)]
                if mode == 'broken_pipe':
                    # Close the reader before the child can write any warning.
                    reader, writer = os.pipe()
                    os.close(reader)
                    try:
                        result = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=writer,
                                                timeout=30)
                    finally:
                        os.close(writer)
                else:
                    launch_env = {**env, 'PYTHONUNBUFFERED': '1'} if mode == 'unbuffered' else env
                    result = subprocess.run(command, env=launch_env, capture_output=True, timeout=30)
                stdout = result.stdout.decode('utf-8')
                stderr = (result.stderr or b'').decode('utf-8')
                self.assertEqual(result.returncode, 0 if phase == 'after' else 2, stdout + stderr)
                residue, = directory.glob('.runtime-*.zip')
                if mode in ('captured', 'unbuffered', 'bytesio'):
                    self.assertIn(str(residue), stderr)
                    self.assertIn('injected cleanup failure', stderr)
                else:
                    self.assertFalse(stderr)

                with zipfile.ZipFile(residue) as archive:
                    self.assertIsNone(archive.testzip())
                    self.assertEqual(archive.read('coding-team/SKILL.md'), b'SKILL.md\n')
                    self.assertIn('coding-team/runtime-package.json', archive.namelist())
                if phase == 'after':
                    self.assertEqual(stdout.splitlines(), [str(output)])
                    self.assertTrue(output.samefile(residue))
                else:
                    error = 'collision' if phase == 'compete' else 'failure'
                    self.assertEqual(json.loads(stdout), {'error': f'injected publication {error}'})
                    if phase == 'compete':
                        self.assertEqual(output.read_bytes(), b'competitor')
                    else:
                        self.assertFalse(os.path.lexists(output))


    @unittest.skipUnless(os.name == 'nt', 'requires Windows')
    def test_cli_records_git_head_from_unicode_source_under_cp1252(self):
        git = shutil.which('git')
        if git is None:
            self.skipTest('requires Git for Windows')
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith('GIT_')}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                   PYTHONUTF8='0', PYTHONIOENCODING='cp1252')
        # Control subprocess's default text encoding even on non-CP1252 Windows systems.
        launcher = (
            "import locale, runpy, sys; "
            "locale.getencoding = lambda: 'cp1252'; "
            "locale.getpreferredencoding = lambda *args: 'cp1252'; "
            "sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
        )

        for index, suffix in enumerate(('\u00c1', '\u1ebf')):
            with self.subTest(source=suffix):
                source = self.root.with_name(f'source-{suffix}')
                shutil.copytree(self.root, source, ignore=shutil.ignore_patterns('.git'))
                script = source / 'scripts/build_runtime_package.py'
                shutil.copyfile(builder.__file__, script)
                shutil.copyfile(runtime_resources.__file__, script.with_name('ct_runtime_resources.py'))

                def git_stdout(*args):
                    result = subprocess.run([git, '-C', str(source), *args], env=env,
                                            capture_output=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    return result.stdout

                git_stdout('init', '--quiet', '--template=')
                git_stdout('-c', 'user.name=Runtime Package Test',
                           '-c', 'user.email=runtime-package@example.invalid',
                           'commit', '--quiet', '--allow-empty', '-m', 'fixture')
                head = git_stdout('rev-parse', 'HEAD').strip().decode('ascii')
                output = self.out.with_name(f'git-runtime-{index}.zip')

                result = subprocess.run([sys.executable, '-B', '-c', launcher, str(script),
                                         '--output', str(output)], env=env, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.stderr, b'')
                self.assertEqual(result.stdout.decode('utf-8').splitlines(), [str(output)])
                with zipfile.ZipFile(output) as archive:
                    self.assertIsNone(archive.testzip())
                    self.assertEqual(archive.read('coding-team/SKILL.md'), b'SKILL.md\n')
                    manifest = json.loads(archive.read('coding-team/runtime-package.json'))
                    self.assertEqual(manifest['source_git_head'], head)
                self.assertIsNone(builder.source_revision(source / 'scripts'))

    def test_source_revision_returns_only_full_hex_object_ids(self):
        root = self.root.resolve()
        top = subprocess.CompletedProcess([], 0, root.as_posix().encode('utf-8') + b'\r\n')
        for stdout, expected in (
            (b'a' * 40 + b'\r\n', 'a' * 40),
            (b'b' * 64 + b'\n', 'b' * 64),
            (b'a' * 39 + b'\n', None),
            (b'g' * 40 + b'\n', None),
            (b'\xff' + b'a' * 39 + b'\n', None),
            (b'a' * 40 + b'\nextra\n', None),
            (b'', None),
        ):
            with self.subTest(stdout=stdout), mock.patch.object(
                    builder.subprocess, 'run',
                    side_effect=(top, subprocess.CompletedProcess([], 0, stdout))):
                self.assertEqual(builder.source_revision(root), expected)

    def test_extracted_package_can_be_rebuilt_without_git(self):
        for module in (builder, runtime_resources):
            script = Path(module.__file__)
            shutil.copy2(script, self.root / 'scripts' / script.name)
        with mock.patch.object(builder.subprocess, 'run', side_effect=FileNotFoundError('git')):
            builder.build_package(self.root, self.out)
        unpacked = self.root.parent / 'unpacked'
        with zipfile.ZipFile(self.out) as archive:
            archive.extractall(unpacked)
        rebuilt = self.root.parent / 'rebuilt.zip'
        result = subprocess.run(
            [sys.executable, '-B', str(unpacked / 'coding-team/scripts/build_runtime_package.py'),
             '--output', str(rebuilt)],
            cwd=self.root.parent, env={**os.environ, 'PATH': ''}, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with zipfile.ZipFile(self.out) as first, zipfile.ZipFile(rebuilt) as second:
            self.assertEqual({name: first.read(name) for name in first.namelist()},
                             {name: second.read(name) for name in second.namelist()})

    def test_platform_filter_keeps_one_config_and_ignores_unlisted_platform_files(self):
        (self.root / 'platforms/private.json').write_bytes(b'private')
        builder.build_package(self.root, self.out, platform='claude-code')
        with zipfile.ZipFile(self.out) as archive:
            names = set(archive.namelist())
            manifest = json.loads(archive.read('coding-team/runtime-package.json'))
        self.assertEqual(names, {'coding-team/' + name
                                 for name in (*manifest['files'], 'runtime-package.json')})
        self.assertEqual({name for name in manifest['files'] if name.startswith('platforms/')},
                         {'platforms/claude-code.json'})
        self.assertIn('scripts/ct_cli_workers.py', manifest['files'])
        self.assertNotIn('scripts/ct_dot_batch.py', manifest['files'])
        self.assertEqual(manifest['platform'], 'claude-code')

    def test_selected_platform_does_not_need_other_platform_files(self):
        (self.root / 'platforms/codex.json').unlink()
        (self.root / 'scripts/ct_dot_batch.py').unlink()
        builder.build_package(self.root, self.out, platform='antigravity')
        self.assertTrue(self.out.is_file())
        with self.assertRaisesRegex(ValueError, 'missing runtime resource: platforms/codex.json'):
            builder.build_package(self.root, self.out.with_name('all.zip'))
        self.assertFalse(self.out.with_name('all.zip').exists())

    def test_unlisted_desktop_and_cli_artifacts_are_not_runtime_resources(self):
        worker = self.root / 'workers/antigravity/SKILL.md'
        worker.parent.mkdir(parents=True)
        worker.write_bytes(b'obsolete instructions\n')
        (self.root / 'references/antigravity-cli.md').write_bytes(b'obsolete guide\n')
        builder.build_package(self.root, self.out)
        with zipfile.ZipFile(self.out) as archive:
            self.assertNotIn('coding-team/workers/antigravity/SKILL.md', archive.namelist())
            self.assertNotIn('coding-team/references/antigravity-cli.md', archive.namelist())
            self.assertIn('coding-team/references/cli-workers.md', archive.namelist())
            self.assertIn('coding-team/scripts/ct_cli_workers.py', archive.namelist())

    def test_unknown_platform_rejected_before_output(self):
        (self.root / 'platforms/private.json').write_bytes(b'private')
        for bad in ('private', '../antigravity', '', ['codex']):
            with self.subTest(platform=bad), self.assertRaisesRegex(ValueError, 'unknown platform'):
                builder.build_package(self.root, self.out, platform=bad)
        self.assertFalse(self.out.exists())

    def test_extracted_filtered_zip_rebuilds_and_exports_with_its_platform(self):
        cases = self.root.parent / 'cases.json'
        cases.write_text(json.dumps({
            'instructions': 'review', 'cases': [
                {'id': 'one', 'input': 'request', 'checks': {'private_oracle': True}}
            ],
        }), encoding='utf-8')
        for platform in ('claude-code', 'codex', 'antigravity'):
            with self.subTest(platform=platform):
                folder = self.root.parent / platform
                folder.mkdir()
                bundle = builder.build_package(SCRIPT.parents[1], folder / 'bundle.zip', platform)
                with zipfile.ZipFile(bundle) as archive:
                    original = json.loads(archive.read('coding-team/runtime-package.json'))
                    archive.extractall(folder / 'unpacked')
                unpacked = folder / 'unpacked' / 'coding-team'
                metadata = unpacked / 'runtime-package.json'
                document = {**original, 'private': 'archive metadata must not enter an evaluation'}
                document['files'] = {**original['files'], 'scripts/private.py': {}}
                metadata.write_text(json.dumps(document), encoding='utf-8')
                (unpacked / 'scripts/private.py').write_text('private', encoding='utf-8')

                def run(entry, *args):
                    result = subprocess.run([sys.executable, '-B', str(entry), *args],
                                            capture_output=True, text=True, encoding='utf-8', timeout=30)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

                rebuilt = folder / 'rebuilt.zip'
                run(unpacked / 'scripts/build_runtime_package.py', '--output', str(rebuilt))
                with zipfile.ZipFile(rebuilt) as archive:
                    manifest = json.loads(archive.read('coding-team/runtime-package.json'))
                self.assertEqual(manifest['platform'], platform)
                self.assertEqual(manifest['files'], original['files'])

                out = folder / 'exported'
                run(unpacked / 'scripts/export_evaluation_inputs.py',
                    '--cases', str(cases), '--output', str(out))
                skill = out / 'skill'
                self.assertEqual([p.name for p in (skill / 'platforms').iterdir()], [platform + '.json'])
                self.assertEqual(json.loads((skill / 'evaluation-scope.json').read_bytes()),
                                 {'schema_version': 1, 'platform': platform})
                self.assertFalse((skill / 'runtime-package.json').exists())
                self.assertFalse((skill / 'scripts/private.py').exists())
                self.assertFalse((skill / 'LICENSE').exists())
                self.assertEqual(json.loads((out / 'inputs/01.json').read_bytes()),
                                 {'instructions': 'review', 'case': {'id': 'one', 'input': 'request'}})
                again = folder / 'exported-again'
                run(skill / 'scripts/export_evaluation_inputs.py', '--cases', str(cases), '--output', str(again))
                self.assertEqual({p.relative_to(out): p.read_bytes() for p in out.rglob('*') if p.is_file()},
                                 {p.relative_to(again): p.read_bytes() for p in again.rglob('*') if p.is_file()})

    def test_missing_config_cannot_be_hidden_by_stale_or_malformed_metadata(self):
        path = self.root / 'runtime-package.json'
        (self.root / 'platforms/antigravity.json').unlink()
        (self.root / 'platforms/codex.json').unlink()
        manifest = {'schema_version': 1, 'platform': 'claude-code', 'source_kind': 'working_tree',
                    'text_encoding': 'UTF-8/LF', 'files': {'platforms/claude-code.json': {}}}
        path.write_text(json.dumps(manifest), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'missing runtime resource: platforms/antigravity.json'):
            builder.build_package(self.root, self.out)  # A Git checkout must be complete.
        (self.root / '.git' / 'marker.txt').unlink()
        (self.root / '.git').rmdir()
        for invalid in ([], {**manifest, 'schema_version': True}, {**manifest, 'platform': 'private'},
                        {**manifest, 'files': {'platforms/codex.json': {}}}):
            path.write_text(json.dumps(invalid), encoding='utf-8')
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'missing runtime resource'):
                builder.build_package(self.root, self.out)
        self.assertFalse(self.out.exists())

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

    def test_existing_output_and_in_tree_output_are_preserved(self):
        self.out.write_bytes(b'keep')
        with self.assertRaises(FileExistsError): builder.build_package(self.root, self.out)
        self.assertEqual(self.out.read_bytes(), b'keep')
        with self.assertRaises(ValueError): builder.build_package(self.root, self.root / 'recursive.zip')

    def test_link_preflight_happens_before_output_allocation(self):
        target = (self.root / 'references').resolve()
        original = Path.lstat

        def lstat(path):
            if path == target:
                return mock.Mock(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(path)

        with mock.patch.object(Path, 'lstat', lstat), mock.patch.object(builder.tempfile, 'mkdtemp') as allocate:
            with self.assertRaisesRegex(ValueError, 'linked resource rejected: references'):
                builder.build_package(self.root)
            allocate.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_delivery_cli_reports_missing_local_inventory(self):
        (self.root / 'tests/orchestration_cases_v2.json').write_text(
            '{"instructions":"test", "cases":[{"id":"probe","input":"request"}]}', encoding='utf-8',
        )
        (self.root / 'scripts/ct_runtime_resources.py').unlink()
        for name in ('build_runtime_package.py', 'export_evaluation_inputs.py'):
            with self.subTest(script=name):
                entry = self.root / 'scripts' / name
                shutil.copy2(Path(builder.__file__).with_name(name), entry)
                result = subprocess.run(
                    [sys.executable, '-B', str(entry), '--output', str(self.out)],
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('ct_runtime_resources.py', json.loads(result.stdout)['error'])
                self.assertEqual(result.stderr, '')
                self.assertFalse(self.out.exists())

    def test_delivery_cli_checks_inventory_file_and_directory_before_loading(self):
        (self.root / 'tests/orchestration_cases_v2.json').write_text(
            '{"instructions":"test", "cases":[{"id":"probe","input":"request"}]}', encoding='utf-8',
        )
        directory = (self.root / 'scripts').absolute()
        helper = directory / 'ct_runtime_resources.py'
        original_lstat = Path.lstat
        for name in ('build_runtime_package.py', 'export_evaluation_inputs.py'):
            entry = directory / name
            shutil.copy2(Path(builder.__file__).with_name(name), entry)
            for target, mode, attributes in (
                (helper, stat.S_IFLNK, 0),
                (directory, stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT),
                (directory.parent, stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT),
            ):
                with self.subTest(script=name, target=target.name):
                    def lstat(path):
                        if path == target:
                            return mock.Mock(st_mode=mode, st_file_attributes=attributes)
                        return original_lstat(path)

                    stdout = StringIO()
                    with mock.patch.object(Path, 'lstat', lstat), \
                            mock.patch.object(importlib.util, 'spec_from_file_location') as load, \
                            mock.patch.object(sys, 'argv', [str(entry), '--output', str(self.out)]), \
                            redirect_stdout(stdout), self.assertRaises(SystemExit) as result:
                        runpy.run_path(str(entry), run_name='__main__')
                    load.assert_not_called()
                    self.assertEqual(result.exception.code, 2)
                    self.assertIn('linked resource rejected: ', json.loads(stdout.getvalue())['error'])
                    self.assertFalse(self.out.exists())

    def test_publication_failure_leaves_no_partial_file(self):
        with mock.patch.object(builder.os, 'link', side_effect=OSError('no hard links')):
            with self.assertRaises(OSError): builder.build_package(self.root, self.out)
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.out.parent.glob('.runtime-*.zip')), [])

    def test_real_broken_link_is_rejected_before_output(self):
        link = self.root / 'scripts/ct_cli_workers.py'
        link.unlink()
        try: link.symlink_to(self.root / 'absent')
        except OSError as error: self.skipTest(str(error))
        with self.assertRaises(ValueError): builder.build_package(self.root, self.out)
        self.assertFalse(self.out.exists())


if __name__ == '__main__': unittest.main()
