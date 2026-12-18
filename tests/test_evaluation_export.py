import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
from types import SimpleNamespace
import unittest
from unittest import mock

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import export_evaluation_inputs as exporter
from scripts import ct_runtime_resources as runtime_resources


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'source'
        self.root.mkdir()
        (self.root / 'LICENSE').write_text('runtime only')
        for name in runtime_resources.RESOURCE_PATHS:
            resource = self.root / name
            resource.parent.mkdir(exist_ok=True)
            resource.write_bytes((name + '\r\n').encode('utf-8'))
        for folder in ('references', 'scripts', 'agents', 'tests', 'evaluations'):
            (self.root / folder).mkdir(exist_ok=True)
            (self.root / folder / 'example.txt').write_text(folder)
        for name in ('scripts/private.py', 'references/internal.md', 'agents/other.yaml'):
            (self.root / name).write_bytes(b'SECRET_ORACLE')
        self.fixture = self.root / 'tests/cases.json'
        self.fixture.write_text(json.dumps({'instructions': 'decide', 'cases': [
            {'id': 'a', 'input': 'request', 'checks': {'SECRET_ORACLE': True}}]}))
        self.output = self.root.parent / 'export'

    def test_omits_oracles_and_results_but_preserves_required_resources(self):
        out = exporter.export_inputs(self.root, self.fixture, self.output)
        payload = json.loads((out / 'inputs/01.json').read_text())
        self.assertEqual(payload, {'instructions': 'decide', 'case': {'id': 'a', 'input': 'request'}})
        skill = out / 'skill'
        files = {path.relative_to(skill).as_posix(): path.read_bytes()
                 for path in skill.rglob('*') if path.is_file()}
        self.assertEqual(files, {name: (name + '\r\n').encode('utf-8')
                                 for name in runtime_resources.RESOURCE_PATHS})
        self.assertFalse((skill / 'tests').exists())
        self.assertFalse((skill / 'evaluations').exists())

    @unittest.skipUnless(os.name == 'nt', 'requires Windows')
    def test_cli_exports_inputs_with_utf8_path_under_cp1252(self):
        script = self.root / 'scripts/export_evaluation_inputs.py'
        shutil.copy2(exporter.__file__, script)
        shutil.copy2(runtime_resources.__file__, script.with_name('ct_runtime_resources.py'))
        output = self.output.with_name('export-ti\u1ebfng').resolve()
        command = [sys.executable, '-B', str(script), '--cases', str(self.fixture), '--output', str(output)]
        env = {**os.environ, 'PYTHONUTF8': '0', 'PYTHONIOENCODING': 'cp1252'}

        result = subprocess.run(command, env=env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, b'')
        self.assertEqual(result.stdout.decode('utf-8').replace('\r\n', '\n'), f'{output}\n')
        self.assertEqual({path.name for path in (output / 'inputs').iterdir()}, {'01.json'})
        input_file = output / 'inputs/01.json'
        self.assertEqual(json.loads(input_file.read_text(encoding='utf-8')),
                         {'instructions': 'decide', 'case': {'id': 'a', 'input': 'request'}})
        self.assertEqual((output / 'skill/SKILL.md').read_bytes(), b'SKILL.md\r\n')

        original = input_file.read_bytes()
        again = subprocess.run(command, env=env, capture_output=True, timeout=30)
        self.assertEqual(again.returncode, 2, again.stdout + again.stderr)
        self.assertEqual(again.stderr, b'')
        self.assertEqual(json.loads(again.stdout.decode('utf-8')),
                         {'error': f'export destination already exists: {output}'})
        self.assertEqual(input_file.read_bytes(), original)

    @unittest.skipUnless(os.name == 'nt', 'requires Windows')
    def test_cli_cleanup_failure_preserves_export_publication_outcome(self):
        script = self.root / 'scripts/export_evaluation_inputs.py'
        shutil.copy2(exporter.__file__, script)
        shutil.copy2(runtime_resources.__file__, script.with_name('ct_runtime_resources.py'))
        launcher = textwrap.dedent("""
            from io import BytesIO, RawIOBase, TextIOWrapper
            import os, runpy, sys
            from pathlib import Path

            rename, rmdir = Path.rename, os.rmdir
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
                    destination.mkdir()
                    (destination / 'keep').write_bytes(b'competitor')
                    try:
                        rename(staging, destination)
                    except FileExistsError as error:
                        raise FileExistsError('injected publication collision') from error
                    raise AssertionError('rename overwrote the competitor')
                return rename(staging, destination)

            def fail_cleanup(path, *args, **kwargs):
                if Path(path).name.startswith('.coding-team-eval-'):
                    raise OSError('injected cleanup failure')
                return rmdir(path, *args, **kwargs)

            Path.rename, os.rmdir = publish, fail_cleanup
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
                directory = self.output.parent.resolve() / f'{phase}-{mode}-ti\u1ebfng'
                directory.mkdir()
                output = directory / self.output.name
                command = [sys.executable, '-B', '-c', launcher, phase, mode, str(script),
                           '--cases', str(self.fixture), '--output', str(output)]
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
                residue, = directory.glob('.coding-team-eval-*')
                if mode in ('captured', 'unbuffered', 'bytesio'):
                    self.assertIn(str(residue), stderr)
                    self.assertIn('injected cleanup failure', stderr)
                else:
                    self.assertFalse(stderr)
                self.assertEqual(list(residue.iterdir()), [])

                if phase == 'after':
                    self.assertEqual(stdout.splitlines(), [str(output)])
                    self.assertEqual((output / 'skill/SKILL.md').read_bytes(), b'SKILL.md\r\n')
                    self.assertEqual(json.loads((output / 'inputs/01.json').read_text(encoding='utf-8')),
                                     {'instructions': 'decide', 'case': {'id': 'a', 'input': 'request'}})
                else:
                    error = 'collision' if phase == 'compete' else 'failure'
                    self.assertEqual(json.loads(stdout), {'error': f'injected publication {error}'})
                    if phase == 'compete':
                        self.assertEqual({path.name for path in output.iterdir()}, {'keep'})
                        self.assertEqual((output / 'keep').read_bytes(), b'competitor')
                    else:
                        self.assertFalse(os.path.lexists(output))

    def test_default_destination_remains_a_temporary_export(self):
        with mock.patch.object(exporter.tempfile, 'tempdir', str(self.root.parent)):
            out = exporter.export_inputs(self.root, self.fixture)
        self.assertEqual(out.parent, self.root.parent.resolve())
        self.assertTrue(out.name.startswith('coding-team-eval-'))
        self.assertTrue((out / 'inputs/01.json').is_file())
        self.assertTrue((out / 'skill/SKILL.md').is_file())

    def test_cli_rejects_default_temp_at_or_inside_source(self):
        for module in (exporter, runtime_resources):
            script = Path(module.__file__)
            shutil.copy2(script, self.root / 'scripts' / script.name)
        script = self.root / 'scripts/export_evaluation_inputs.py'
        nested_temp = self.root / 'temp'
        nested_temp.mkdir()
        original_entries = set(self.root.rglob('*'))

        for temp_root in (self.root, nested_temp):
            with self.subTest(temp_root=temp_root):
                env = {**os.environ, **dict.fromkeys(('TMPDIR', 'TEMP', 'TMP'), str(temp_root))}
                result = subprocess.run(
                    [sys.executable, '-B', str(script), '--cases', str(self.fixture)],
                    cwd=self.root, env=env, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(result.stderr, '')
                self.assertIn('temporary directory is inside the source skill',
                              json.loads(result.stdout)['error'])
                self.assertEqual(set(self.root.rglob('*')), original_entries)

    def test_exported_snapshot_can_export_again_without_git_or_license(self):
        for module in (exporter, runtime_resources):
            script = Path(module.__file__)
            shutil.copy2(script, self.root / 'scripts' / script.name)
        first = exporter.export_inputs(self.root, self.fixture, self.output)
        second = self.root.parent / 'again'
        result = subprocess.run(
            [sys.executable, '-B', str(first / 'skill/scripts/export_evaluation_inputs.py'),
             '--cases', str(self.fixture), '--output', str(second)],
            cwd=self.root.parent, env={**os.environ, 'PATH': ''}, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for name in ('inputs/01.json', *('skill/' + name for name in runtime_resources.RESOURCE_PATHS)):
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes())
        self.assertFalse((second / 'skill/LICENSE').exists())

    def test_refuses_overwrite_and_in_tree_destination(self):
        self.output.mkdir()
        with self.assertRaises(FileExistsError):
            exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertEqual(list(self.output.iterdir()), [])
        marker = self.output / 'keep'
        marker.write_text('preserve')
        with self.assertRaises(FileExistsError):
            exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertEqual(marker.read_text(), 'preserve')
        with self.assertRaises(ValueError):
            exporter.export_inputs(self.root, self.fixture, self.root / 'recursive')

    def test_invalid_cases_are_rejected_before_output_creation(self):
        self.fixture.write_text(json.dumps({'instructions': 'decide', 'cases': [
            {'id': 'a', 'input': 'one'}, {'id': 'a', 'input': 'two'}]}))
        with self.assertRaises(ValueError):
            exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertFalse(self.output.exists())

    def test_cli_rejects_non_object_json_with_controlled_error(self):
        script = Path(exporter.__file__).resolve()
        for data in ([], None, 1, 'fixture', True):
            with self.subTest(data=data):
                self.fixture.write_text(json.dumps(data), encoding='utf-8')
                result = subprocess.run(
                    [sys.executable, '-B', str(script), '--cases', str(self.fixture),
                     '--output', str(self.output)],
                    cwd=self.root.parent, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(result.stderr, '')
                self.assertEqual(json.loads(result.stdout), {'error': 'fixture must be a JSON object'})
                self.assertFalse(self.output.exists())

    def test_cli_rejects_empty_or_malformed_cases_before_output_creation(self):
        script = Path(exporter.__file__).resolve()
        output = self.output / 'nested'
        original_entries = set(self.output.parent.iterdir())
        for cases in ([], [None], [{}], [{'id': '', 'input': 'one'}], [{'id': ' ', 'input': 'one'}],
                      [{'id': ['a'], 'input': 'one'}], [{'id': 'a', 'input': 1}],
                      [{'id': 'a', 'input': 'one'}, {'id': 'a', 'input': 'two'}]):
            with self.subTest(cases=cases):
                self.fixture.write_text(json.dumps({'instructions': 'decide', 'cases': cases}),
                                        encoding='utf-8')
                result = subprocess.run(
                    [sys.executable, '-B', str(script), '--cases', str(self.fixture),
                     '--output', str(output)],
                    cwd=self.root.parent, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(result.stderr, '')
                error = ('fixture requires at least one case' if not cases else
                         'cases require unique string IDs and string inputs')
                self.assertEqual(json.loads(result.stdout), {'error': error})
                self.assertEqual(set(self.output.parent.iterdir()), original_entries)

    def test_missing_selected_file_precedes_explicit_and_temporary_destinations(self):
        name = 'scripts/ct_cli_workers.py'
        (self.root / name).unlink()
        with mock.patch.object(exporter.tempfile, 'mkdtemp') as create_temp:
            for output in (self.output / 'nested', None):
                with self.subTest(output=output):
                    with self.assertRaisesRegex(ValueError, 'missing runtime resource: ' + name):
                        exporter.export_inputs(self.root, self.fixture, output)
            create_temp.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_mid_write_failure_cleans_staging_and_allows_retry(self):
        self.fixture.write_text(json.dumps({'instructions': 'decide', 'cases': [
            {'id': 'a', 'input': 'one'}, {'id': 'b', 'input': 'two'}]}), encoding='utf-8')
        original_entries = set(self.output.parent.iterdir())
        write_text = Path.write_text

        def fail_second_input(path, *args, **kwargs):
            if path.name == '02.json':
                staging = path.parents[1]
                self.assertEqual(staging.parent.parent, self.output.parent.resolve())
                self.assertFalse(self.output.exists())
                self.assertTrue(path.with_name('01.json').is_file())
                write_text(path, 'partial', encoding='utf-8')
                raise OSError('simulated write failure')
            return write_text(path, *args, **kwargs)

        with mock.patch.object(Path, 'write_text', fail_second_input):
            with self.assertRaisesRegex(OSError, 'simulated write failure'):
                exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertEqual(set(self.output.parent.iterdir()), original_entries)
        self.assertEqual(exporter.export_inputs(self.root, self.fixture, self.output), self.output.resolve())
        self.assertEqual(json.loads((self.output / 'inputs/02.json').read_text())['case']['id'], 'b')
        self.assertEqual(set(self.output.parent.iterdir()), original_entries | {self.output})

    def test_publish_failure_cleans_staging_and_allows_retry(self):
        (self.root / 'SKILL.md').chmod(stat.S_IREAD)
        original_entries = set(self.output.parent.iterdir())

        def fail_rename(staging, destination):
            self.assertEqual(destination, self.output.resolve())
            self.assertEqual(staging.parent.parent, destination.parent)
            self.assertTrue((staging / 'skill/SKILL.md').is_file())
            self.assertTrue((staging / 'inputs/01.json').is_file())
            self.assertFalse(os.path.lexists(destination))
            raise OSError('simulated publish failure')

        with mock.patch.object(Path, 'rename', fail_rename):
            with self.assertRaisesRegex(OSError, 'simulated publish failure'):
                exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertEqual(set(self.output.parent.iterdir()), original_entries)
        exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertTrue((self.output / 'skill/SKILL.md').is_file())
        self.assertTrue((self.output / 'inputs/01.json').is_file())
        self.assertEqual(set(self.output.parent.iterdir()), original_entries | {self.output})

    def test_preserves_empty_destination_that_appears_before_publish(self):
        original_entries = set(self.output.parent.iterdir())
        mkdir, rename = Path.mkdir, Path.rename
        destination = self.output.resolve()

        def compete_before_rename(path, target):
            self.assertEqual(target, destination)
            self.assertFalse(os.path.lexists(destination))
            mkdir(destination)
            return rename(path, target)

        with mock.patch.object(Path, 'rename', compete_before_rename):
            with self.assertRaises(FileExistsError):
                exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual(set(self.output.parent.iterdir()), original_entries | {self.output})

    def test_explicit_export_refuses_unsupported_publication_without_reserving_target(self):
        original_entries = set(self.output.parent.iterdir())
        with mock.patch.object(exporter, 'os', SimpleNamespace(name='posix', path=os.path)):
            with self.assertRaisesRegex(ValueError, 'explicit export publication requires Windows'):
                exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertEqual(set(self.output.parent.iterdir()), original_entries)

    @unittest.skipUnless(os.name == 'nt', 'requires Windows publication')
    def test_terminated_export_leaves_no_destination_and_retry_ignores_orphan(self):
        ready = self.root / 'ready-to-publish'
        child_code = textwrap.dedent('''
            from pathlib import Path
            import sys
            import time

            from scripts import export_evaluation_inputs as exporter

            def pause_before_rename(staging, destination):
                Path(sys.argv[4]).touch()
                time.sleep(60)
                raise RuntimeError('expected the test to terminate this process')

            Path.rename = pause_before_rename
            exporter.export_inputs(*sys.argv[1:4])
        ''')
        child = subprocess.Popen(
            [sys.executable, '-B', '-c', child_code, str(self.root), str(self.fixture),
             str(self.output), str(ready)],
            cwd=Path(exporter.__file__).resolve().parents[1],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.monotonic() + 30
            while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
        finally:
            if child.poll() is None:
                child.kill()
            stdout, stderr = child.communicate(timeout=30)
        self.assertTrue(ready.is_file(), stdout + stderr)
        self.assertNotEqual(child.returncode, 0)
        self.assertFalse(os.path.lexists(self.output))
        orphans = list(self.output.parent.glob('.coding-team-eval-*'))
        self.assertEqual(len(orphans), 1)
        orphan = orphans[0] / 'export'
        staged_files = {path.relative_to(orphan): path.read_bytes()
                        for path in orphan.rglob('*') if path.is_file()}
        self.assertEqual(set(staged_files), {Path('inputs/01.json'),
                                           *(Path('skill') / p for p in runtime_resources.RESOURCE_PATHS)})

        self.assertEqual(exporter.export_inputs(self.root, self.fixture, self.output),
                         self.output.resolve())
        for relative, original in staged_files.items():
            self.assertEqual((self.output / relative).read_bytes(), original)
            self.assertEqual((orphan / relative).read_bytes(), original)
        self.assertEqual(list(self.output.parent.glob('.coding-team-eval-*')), orphans)

    def test_link_preflight_precedes_explicit_and_temporary_destinations(self):
        original = Path.lstat
        linked = (self.root / 'scripts/ct_runtime_resources.py').resolve()

        def lstat(path):
            if path == linked:
                return mock.Mock(st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(path)

        with mock.patch.object(Path, 'lstat', lstat), \
                mock.patch.object(exporter.tempfile, 'mkdtemp') as create_temp:
            for output in (self.output, None):
                with self.assertRaisesRegex(ValueError, 'linked resource rejected: scripts/ct_runtime_resources.py'):
                    exporter.export_inputs(self.root, self.fixture, output)
            create_temp.assert_not_called()
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows directory junction')
    def test_selected_directory_junction_is_rejected_before_output(self):
        folder = self.root / 'scripts'
        other = folder.rename(self.root / 'plain-scripts')
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(folder), str(other)],
                                capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            self.skipTest('junctions unavailable: ' + result.stderr)
        self.addCleanup(folder.rmdir)
        with self.assertRaisesRegex(ValueError, 'linked resource rejected: scripts'):
            exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertFalse(self.output.exists())

    def test_real_links_are_rejected_without_copy_or_output(self):
        external = self.root.parent / 'private.txt'
        external.write_text('private')
        link = self.root / 'scripts/ct_cli_workers.py'
        link.unlink()
        try:
            link.symlink_to(external)
        except OSError as error:
            self.skipTest('Host cannot create symbolic links: ' + str(error))
        with self.assertRaises(ValueError):
            exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertFalse(self.output.exists())
        self.assertEqual(external.read_text(), 'private')
        link.unlink()
        link.symlink_to(self.root / 'absent')
        with self.assertRaises(ValueError):
            exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertFalse(self.output.exists())


if __name__ == '__main__':
    unittest.main()
