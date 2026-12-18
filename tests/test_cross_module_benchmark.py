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
    def run_standalone(self, benchmark, fixture, *, simulate=None):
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

                    def run(command, **kwargs):
                        if scenario == 'timeout':
                            expected = {'coding-pilot': 60, 'repository-maintenance': 120,
                                        'external-sources': 45, 'cross-module': 45}
                            assert kwargs['timeout'] == expected[benchmark]
                            return real_run(command, **{**kwargs, 'timeout': 2})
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
                        try:
                            for fd in held_writers:
                                assert os.lseek(fd, 0, os.SEEK_CUR) == 3, 'writer offset changed'
                        finally:
                            for fd in held_writers:
                                os.close(fd)
                    """)
                command += ['-c', bootstrap, simulate, benchmark]
            env = dict(os.environ, PYTHONUTF8='0', PYTHONIOENCODING='utf-8')
            return subprocess.run(command + args, capture_output=True, env=env, timeout=7)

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
