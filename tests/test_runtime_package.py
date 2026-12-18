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
from scripts import runtime_resources


RUNTIME_FILES = {'LICENSE', *runtime_resources.RESOURCE_PATHS}


class RuntimePackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'source'
        self.root.mkdir()
        for name in RUNTIME_FILES:
            resource = self.root / name
            resource.parent.mkdir(exist_ok=True)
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
        shutil.copy2(runtime_resources.__file__, script.with_name('runtime_resources.py'))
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
        shutil.copy2(runtime_resources.__file__, script.with_name('runtime_resources.py'))
        launcher = textwrap.dedent("""
            from io import RawIOBase, TextIOWrapper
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
        """)
        env = {**os.environ, 'PYTHONUTF8': '0', 'PYTHONIOENCODING': 'cp1252', 'PYTHONUNBUFFERED': ''}
        cases = [(phase, mode) for mode in ('captured', 'rejecting_raw')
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
                if mode in ('captured', 'unbuffered'):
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
                shutil.copyfile(runtime_resources.__file__, script.with_name('runtime_resources.py'))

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

    def test_extracted_real_package_initializes_and_preserves_policy_state(self):
        builder.build_package(output=self.out)
        unpacked = self.root.parent / 'unpacked'
        with zipfile.ZipFile(self.out) as archive:
            archive.extractall(unpacked)
        policy = unpacked / 'coding-team/scripts/coding_team_policy.py'
        state = self.root.parent / 'policy-state.json'
        env = {**os.environ, 'CODEX_HOME': str(self.root.parent / 'codex-home'),
               'HOME': self.temp.name, 'USERPROFILE': self.temp.name}
        # Give status a known test identity so it can resolve global eligibility.
        chat_id = '00000000-0000-4000-8000-000000000001'

        def run_policy(*args, expected_returncode=0):
            result = subprocess.run(
                [sys.executable, '-E', '-B', '-X', 'utf8', str(policy), *args,
                 '--state', str(state), '--chat-id', chat_id],
                cwd=self.root.parent, env=env, capture_output=True, text=True, encoding='utf-8', timeout=30,
            )
            self.assertEqual(result.returncode, expected_returncode, result.stdout + result.stderr)
            return result.stdout

        self.assertFalse(state.exists())
        missing = json.loads(run_policy('status', expected_returncode=2))
        self.assertIn('error', missing)
        self.assertIs(missing['automatic_use_allowed'], False)
        self.assertFalse(state.exists())

        run_policy('init')
        initial_state = state.read_bytes()
        self.assertEqual(json.loads(run_policy('status'))['effective_policy'], 'ON')
        run_policy('command', '/coding-team off all')
        existing_state = state.read_bytes()
        self.assertNotEqual(existing_state, initial_state)
        self.assertEqual(json.loads(run_policy('status'))['effective_policy'], 'OFF')

        run_policy('init')
        self.assertEqual(state.read_bytes(), existing_state)
        self.assertEqual(json.loads(run_policy('status'))['effective_policy'], 'OFF')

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
        (self.root / 'tests/behavioral_cases.json').write_text(
            '{"instructions":"test", "cases":[{"id":"probe","input":"request"}]}', encoding='utf-8',
        )
        (self.root / 'scripts/runtime_resources.py').unlink()
        for name in ('build_runtime_package.py', 'export_evaluation_inputs.py'):
            with self.subTest(script=name):
                entry = self.root / 'scripts' / name
                shutil.copy2(Path(builder.__file__).with_name(name), entry)
                result = subprocess.run(
                    [sys.executable, '-B', str(entry), '--output', str(self.out)],
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('runtime_resources.py', json.loads(result.stdout)['error'])
                self.assertEqual(result.stderr, '')
                self.assertFalse(self.out.exists())

    def test_delivery_cli_checks_inventory_file_and_directory_before_loading(self):
        (self.root / 'tests/behavioral_cases.json').write_text(
            '{"instructions":"test", "cases":[{"id":"probe","input":"request"}]}', encoding='utf-8',
        )
        directory = (self.root / 'scripts').absolute()
        helper = directory / 'runtime_resources.py'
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
        link = self.root / 'scripts/check_model_profiles.py'
        link.unlink()
        try: link.symlink_to(self.root / 'absent')
        except OSError as error: self.skipTest(str(error))
        with self.assertRaises(ValueError): builder.build_package(self.root, self.out)
        self.assertFalse(self.out.exists())


if __name__ == '__main__': unittest.main()
