"""Replay frozen repeated trials; this never dispatches agents or measures benefit."""
import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest

RECORD = Path(__file__).resolve().parents[1] / 'benchmarks/cross-module'


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def replay(workspace):
    result = subprocess.run([sys.executable, str(RECORD / 'score.py'), '--workspace', str(workspace)],
                            capture_output=True, text=True, encoding='utf-8', timeout=55)
    return result.returncode, json.loads(result.stdout)


class CrossModuleBenchmarkTests(unittest.TestCase):
    def run_standalone(self, benchmark, fixture, *, simulate=None, close_stderr=False):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runner = root / 'score.py'
            runner.write_bytes((RECORD.parent / benchmark / 'score.py').read_bytes())
            fixture_name = 'acceptance-live.py' if benchmark == 'repository-maintenance' else 'acceptance.py'
            acceptance = root / fixture_name
            acceptance.write_text(dedent(fixture), encoding='utf-8')
            args = [str(runner), '--workspace', str(root)]
            if benchmark == 'coding-pilot':
                args += ['--acceptance', str(acceptance)]
            command = [sys.executable, '-B']
            if simulate is not None:
                bootstrap = dedent("""\
                    import json
                    import os
                    from pathlib import Path
                    import runpy
                    import subprocess
                    import sys

                    scenario, benchmark = sys.argv[1:3]
                    sys.argv = sys.argv[3:]
                    real_run = subprocess.run
                    held_writers = []
                    minimal_stderr = scenario in ('text_stderr', 'text_tty_stderr')
                    original_stderr = sys.stderr

                    if minimal_stderr:
                        class TextSink:
                            def isatty(self):
                                return scenario == 'text_tty_stderr'

                            def write(self, data):
                                original_stderr.write(data)

                            def flush(self):
                                original_stderr.write('fixture sink flushed\\n')
                                original_stderr.flush()

                        sys.stderr = TextSink()

                    def run(command, **kwargs):
                        if minimal_stderr:
                            return real_run(command, **kwargs)
                        if scenario == 'timeout':
                            expected = {'coding-pilot': 60, 'repository-maintenance': 120,
                                        'external-sources': 45, 'cross-module': 45}
                            assert kwargs['timeout'] == expected[benchmark]
                            return real_run(command, **{**kwargs, 'timeout': 2})
                        if scenario == 'short_stderr_writes':
                            raw = getattr(sys.stderr.buffer, 'raw', sys.stderr.buffer)
                            raw_write = raw.write
                            raw.write = lambda data: raw_write(data[:3])
                            return real_run(command, **kwargs)
                        if scenario == 'spawn':
                            raise OSError('injected worker launch failure')
                        if scenario == 'writer_offset':
                            for stream in ('stdout', 'stderr'):
                                fd = os.dup(kwargs[stream].fileno())
                                held_writers.append(fd)
                                os.write(fd, f'held {stream} diagnostic\\n'.encode())
                                os.lseek(fd, 3, os.SEEK_SET)
                            raise subprocess.TimeoutExpired(command, kwargs['timeout'])
                        result_path = Path(command[command.index('--worker') + 1])
                        if scenario == 'malformed':
                            result_path.write_text('{broken', encoding='utf-8')
                        elif scenario == 'decode':
                            result_path.write_bytes(bytes([255]))
                        elif scenario == 'wrong_type':
                            result_path.write_text('[]', encoding='utf-8')
                        elif scenario in ('incomplete', 'mismatch'):
                            result_path.write_text(json.dumps({
                                'acceptance_mode': 'diagnostic', 'accepted': True,
                                'passed_available_checks': True,
                                **({'tests_run': 1, 'tasks': {}, 'failures': [], 'tests': []}
                                   if scenario == 'mismatch' else {}),
                            }), encoding='utf-8')
                        return subprocess.CompletedProcess(command, 1 if scenario == 'mismatch' else 0)

                    subprocess.run = run
                    try:
                        runpy.run_path(sys.argv[0], run_name='__main__')
                    finally:
                        sys.stderr = original_stderr
                        try:
                            for fd in held_writers:
                                assert os.lseek(fd, 0, os.SEEK_CUR) == 3, 'writer offset changed'
                        finally:
                            for fd in held_writers:
                                os.close(fd)
                    """)
                command += ['-c', bootstrap, simulate, benchmark]
            env = dict(os.environ, PYTHONUTF8='0', PYTHONIOENCODING='utf-8')
            if not close_stderr:
                return subprocess.run(command + args, capture_output=True, env=env, timeout=7)
            reader, writer = os.pipe()
            try:
                # No read handle is open when the CLI forwards to its ordinary stderr.
                os.close(reader)
                return subprocess.run(command + args, stdout=subprocess.PIPE, stderr=writer,
                                      env=env, timeout=7)
            finally:
                os.close(writer)

    def test_noisy_acceptance_preserves_cli_json(self):
        published = ast.parse((RECORD / 'acceptance.py').read_text(encoding='utf-8'))
        suite = next(group for group in published.body if isinstance(group, ast.ClassDef)
                     and group.name == 'StrictDotenvAcceptance')
        child = ("import os; "
                 "os.write(1, 'cross child stdout: \\u1ec7\\n'.encode()); "
                 "os.write(2, 'cross child stderr: \\u1ec7\\n'.encode())")
        preamble = dedent(f"""\
            import os, subprocess, sys, unittest
            from pathlib import Path

            assert sys.flags.isolated and sys.dont_write_bytecode
            assert Path.cwd() != Path(__file__).parent
            print('cross Python stdout: \u1ec7')
            print('cross Python stderr: \u1ec7', file=sys.stderr)
            os.write(1, b'x' * 9000)
            os.write(2, b'x' * 9000)
            os.write(1, '\\ncross native stdout: \\u1ec7\\n'.encode())
            os.write(2, '\\ncross native stderr: \\u1ec7\\n'.encode())
            subprocess.run([sys.executable, '-c', {child!r}], check=True)
            class StrictDotenvAcceptance(unittest.TestCase):
            """)
        for accepted in (True, False):
            with self.subTest(accepted=accepted):
                source = preamble
                for method in suite.body:
                    if isinstance(method, ast.FunctionDef) and method.name.startswith('test_'):
                        action = ('self.fail("fixture failure: \u1ec7")'
                                  if not accepted and method.name == 'test_public_error_export' else 'pass')
                        source += f'    def {method.name}(self): {action}\n'
                run = self.run_standalone('cross-module', source)
                payload = json.loads(run.stdout)
                self.assertEqual(run.returncode, 0 if accepted else 1, payload)
                self.assertIs(payload['accepted'], accepted)
                self.assertEqual(payload['tests_run'], 28)
                if not accepted:
                    row = next(row for row in payload['tests'] if row['status'] == 'failed')
                    self.assertIn('fixture failure: \u1ec7', row['detail'])
                self.assertEqual(payload['captured_output'].splitlines(),
                                 ['cross Python stdout: \u1ec7', 'cross Python stderr: \u1ec7'])
                for stream in ('stdout', 'stderr'):
                    diagnostic = payload[f'worker_{stream}']
                    self.assertEqual(len(diagnostic), 8000)
                    self.assertEqual(diagnostic.splitlines()[-2:],
                                     [f'cross native {stream}: \u1ec7', f'cross child {stream}: \u1ec7'])
                self.assertEqual(run.stderr, b'')

    def test_diagnostic_short_writes_preserve_raw_bytes(self):
        fixture = """\
            import os
            os.write(1, b'stdout: \\xff')
            os.write(2, b'stderr: \\xe1\\xbb\\x87')
            """
        for benchmark in ('coding-pilot', 'external-sources', 'repository-maintenance'):
            with self.subTest(benchmark=benchmark):
                run = self.run_standalone(benchmark, fixture, simulate='short_stderr_writes')
                self.assertIs(json.loads(run.stdout)['accepted'], False)
                self.assertEqual(run.returncode, 1)
                self.assertEqual(run.stderr, b'stdout: \xffstderr: \xe1\xbb\x87')

    @unittest.skipUnless(os.name == 'nt', 'Windows stderr selection regression')
    def test_minimal_text_stderr_receives_both_logs_and_flush(self):
        fixture = """\
            import os, unittest

            os.write(1, 'fixture stdout: \u1ec7\\n'.encode())
            os.write(2, 'fixture stderr: \u1ec7\\n'.encode())

            class Task1(unittest.TestCase):
                def test_refusal(self):
                    self.fail('fixture refusal')
            """
        for benchmark in ('coding-pilot', 'external-sources', 'repository-maintenance'):
            for simulate in ('text_stderr', 'text_tty_stderr'):
                with self.subTest(benchmark=benchmark, simulate=simulate):
                    run = self.run_standalone(benchmark, fixture, simulate=simulate)
                    payload = json.loads(run.stdout)
                    self.assertEqual(run.returncode, 1, payload)
                    self.assertEqual(payload['tests_run'], 1)
                    self.assertIn('fixture refusal', payload['failures'][0]['detail'])
                    self.assertEqual(run.stderr.decode('utf-8').splitlines(),
                                     ['fixture stdout: \u1ec7', 'fixture stderr: \u1ec7', 'fixture sink flushed'])

    @unittest.skipUnless(os.name == 'nt', 'Windows closed stderr pipe regression')
    def test_closed_stderr_preserves_worker_refusal_and_timeout(self):
        fixture = """\
            import os, time, unittest

            os.write(2, b'optional worker diagnostic\\n')
            {pause}

            class Task1(unittest.TestCase):
                def test_pass(self):
                    pass

                def test_refusal(self):
                    self.fail('fixture refusal: \u1ec7')
            """
        for benchmark in ('coding-pilot', 'external-sources', 'repository-maintenance'):
            for simulate in (None, 'timeout'):
                with self.subTest(benchmark=benchmark, simulate=simulate):
                    source = fixture.format(pause='time.sleep(9)' if simulate else '')
                    run = self.run_standalone(benchmark, source, simulate=simulate, close_stderr=True)
                    payload = json.loads(run.stdout)
                    self.assertIs(payload['accepted'], False)
                    if simulate == 'timeout':
                        self.assertEqual(run.returncode, 2, payload)
                        self.assertRegex(payload['execution_error'], 'timed out|exceeded')
                    else:
                        self.assertEqual(run.returncode, 1, payload)
                        self.assertEqual(payload['tests_run'], 2)
                        self.assertNotIn('execution_error', payload)
                        self.assertIn('fixture refusal: \u1ec7', payload['failures'][0]['detail'])

    @unittest.skipUnless(os.name == 'nt', 'Windows closed stderr pipe regression')
    def test_closed_stderr_preserves_published_acceptance(self):
        cases = (('coding-pilot', 'acceptance/test_contract.py', 36),
                 ('external-sources', 'acceptance.py', 18),
                 ('repository-maintenance', 'acceptance.py', 15))
        diagnostic = b"\nimport os\nos.write(2, b'published acceptance diagnostic\\n')\n"
        for benchmark, fixture, count in cases:
            with self.subTest(benchmark=benchmark), tempfile.TemporaryDirectory() as temporary:
                source = RECORD.parent / benchmark
                root = Path(temporary)
                runner = root / 'score.py'
                runner.write_bytes((source / 'score.py').read_bytes())
                acceptance = root / fixture
                acceptance.parent.mkdir(parents=True, exist_ok=True)
                acceptance.write_bytes((source / fixture).read_bytes() + diagnostic)
                if benchmark == 'repository-maintenance':
                    live = Path('acceptance-live.py')
                    (root / live).write_bytes((source / live).read_bytes())
                args = [sys.executable, '-B', str(runner), '--workspace', str(source / 'results/full_team')]
                reader, writer = os.pipe()
                try:
                    os.close(reader)
                    run = subprocess.run(args, stdout=subprocess.PIPE, stderr=writer,
                                         env=dict(os.environ, PYTHONIOENCODING='utf-8'), timeout=60)
                finally:
                    os.close(writer)
                payload = json.loads(run.stdout)
                self.assertEqual(run.returncode, 0, payload)
                self.assertNotIn('execution_error', payload)
                self.assertEqual(payload['tests_run'], count)
                if benchmark == 'repository-maintenance':
                    self.assertTrue(payload['passed_available_checks'])
                    self.assertEqual(payload['accepted'], payload['skipped'] == 0)
                else:
                    self.assertTrue(payload['accepted'])

    def test_worker_transport_errors_never_accept(self):
        for benchmark in ('coding-pilot', 'repository-maintenance', 'external-sources', 'cross-module'):
            for simulate in ('spawn', 'missing', 'malformed', 'decode', 'wrong_type', 'incomplete', 'mismatch'):
                with self.subTest(benchmark=benchmark, simulate=simulate):
                    run = self.run_standalone(benchmark, '', simulate=simulate)
                    payload = json.loads(run.stdout)
                    self.assertEqual(run.returncode, 2, payload)
                    self.assertIs(payload['accepted'], False)
                    self.assertTrue(payload['execution_error'])

    def test_worker_timeout_with_live_descendant_preserves_json(self):
        # The grandchild outlives the worker deadline and holds both inherited handles.
        child = ("import os, time; "
                 "os.write(1, 'timeout child stdout: \\u1ec7\\n'.encode()); "
                 "os.write(2, 'timeout child stderr: \\u1ec7\\n'.encode()); time.sleep(9)")
        fixture = f"""\
            import subprocess, sys
            subprocess.run([sys.executable, '-c', {child!r}], check=True)
            """
        for benchmark in ('coding-pilot', 'repository-maintenance', 'external-sources', 'cross-module'):
            with self.subTest(benchmark=benchmark):
                run = self.run_standalone(benchmark, fixture, simulate='timeout')
                payload = json.loads(run.stdout)
                self.assertEqual(run.returncode, 2, payload)
                self.assertIs(payload['accepted'], False)
                self.assertRegex(payload['execution_error'], 'timed out|exceeded')
                if benchmark == 'cross-module':
                    self.assertEqual(payload['worker_stdout'].splitlines(), ['timeout child stdout: \u1ec7'])
                    self.assertEqual(payload['worker_stderr'].splitlines(), ['timeout child stderr: \u1ec7'])
                else:
                    self.assertCountEqual(run.stderr.decode('utf-8').splitlines(),
                                          ['timeout child stdout: \u1ec7', 'timeout child stderr: \u1ec7'])

    def test_diagnostics_leave_inherited_writer_offsets_unchanged(self):
        for benchmark in ('coding-pilot', 'repository-maintenance', 'external-sources', 'cross-module'):
            with self.subTest(benchmark=benchmark):
                run = self.run_standalone(benchmark, '', simulate='writer_offset')
                payload = json.loads(run.stdout)
                self.assertEqual(run.returncode, 2, run.stderr.decode('utf-8'))
                self.assertIs(payload['accepted'], False)
                self.assertRegex(payload['execution_error'], 'timed out|exceeded')
                if benchmark == 'cross-module':
                    self.assertEqual(payload['worker_stdout'], 'held stdout diagnostic\n')
                    self.assertEqual(payload['worker_stderr'], 'held stderr diagnostic\n')
                else:
                    self.assertEqual(run.stderr, b'held stdout diagnostic\nheld stderr diagnostic\n')

    def test_frozen_contract_and_upstream_hashes(self):
        freeze = read_json(RECORD / 'freeze.json')
        for name, expected in freeze['sha256'].items():
            with self.subTest(path=name):
                if name == 'score.py':
                    content = (RECORD / 'score-frozen.py').read_bytes()
                else:
                    content = (RECORD / name).read_text(encoding='utf-8').encode()
                self.assertEqual(hashlib.sha256(content).hexdigest(), expected)
        source = read_json(RECORD / 'sources.json')
        self.assertEqual(source['commit'], freeze['source_commit'])
        for name, metadata in source['files'].items():
            content = (RECORD / 'baseline' / name).read_text(encoding='utf-8').encode()
            self.assertEqual(hashlib.sha256(content).hexdigest(), metadata['sha256_utf8_lf'])

    def test_unmodified_upstream_rejects_requested_feature(self):
        code, actual = replay(RECORD / 'baseline')
        self.assertEqual(code, 1)
        self.assertFalse(actual['accepted'])
        self.assertEqual(actual['tests_run'], 28)
        self.assertEqual(actual['tests_passed'], 2)
        self.assertEqual(actual['skipped'], 0)

    def test_frozen_trial_artifacts_and_outcomes(self):
        summary = read_json(RECORD / 'summary.json')
        freeze = read_json(RECORD / 'freeze.json')
        names = {f'{condition}-{i:02d}' for condition in ('auto', 'control') for i in range(1, 6)}
        self.assertEqual(set(summary['trials']), names)
        self.assertEqual(freeze['trials_per_condition'], 5)
        for name, trial in summary['trials'].items():
            with self.subTest(trial=name):
                workspace = RECORD / 'results' / name
                for path, expected in trial['final_sha256_utf8_lf'].items():
                    content = (workspace / path).read_text(encoding='utf-8').encode()
                    self.assertEqual(hashlib.sha256(content).hexdigest(), expected)
                published = read_json(workspace / 'acceptance.json')
                content = (workspace / 'acceptance.json').read_text(encoding='utf-8').encode()
                self.assertEqual(hashlib.sha256(content).hexdigest(), trial['acceptance_sha256_utf8_lf'])
                code, actual = replay(workspace)
                self.assertEqual(code, trial['acceptance_exit_code'])
                for key in ('accepted', 'tests_expected', 'tests_run', 'tests_passed', 'skipped',
                            'expected_failures', 'unexpected_successes'):
                    self.assertEqual(actual.get(key), published.get(key))
                    self.assertEqual(actual.get(key), trial['outcome'].get(key))
                self.assertEqual([(r['test'], r['status']) for r in actual.get('tests', [])],
                                 [(r['test'], r['status']) for r in published.get('tests', [])])
                if 'tests' in actual:
                    self.assertEqual(len(actual['tests']), 28)
                else:
                    self.assertEqual(code, 2)


if __name__ == '__main__':
    unittest.main()
