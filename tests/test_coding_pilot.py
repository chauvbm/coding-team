"""Replay pilot snapshots and verify that acceptance requires passing tests."""
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / 'benchmarks/coding-pilot'


class CodingPilotTests(unittest.TestCase):
    def load_score_module(self):
        spec = importlib.util.spec_from_file_location('pilot_score', PILOT / 'score.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def run_score_process(self, workspace, acceptance=None, *, env=None):
        command = [sys.executable, str(PILOT / 'score.py'), '--workspace', str(workspace)]
        if acceptance is not None:
            command += ['--acceptance', str(acceptance)]
        return subprocess.run(command, capture_output=True, env=env, timeout=60)

    def run_score(self, workspace, acceptance=None):
        process = self.run_score_process(workspace, acceptance)
        return process.returncode, json.loads(process.stdout)

    def test_noisy_acceptance_preserves_cli_json(self):
        source = (
            'import logging, os, subprocess, sys, unittest\n'
            'logging.basicConfig(stream=sys.stdout, level=logging.WARNING)\n'
            'print("fixture import print: \u00c1")\n'
            'logging.warning("fixture import log: \u00dd")\n'
            'os.write(1, "fixture native stdout: \\u1ec7\\n".encode())\n'
            'os.write(2, "fixture native stderr: \\u1ec7\\n".encode())\n'
            'subprocess.run([sys.executable, "-c", "import os; "'
            '"os.write(1, \\"child stdout: \\\\u1ec7\\\\n\\".encode()); "'
            '"os.write(2, \\"child stderr: \\\\u1ec7\\\\n\\".encode())"], check=True)\n'
            'class Task1(unittest.TestCase):\n'
            ' def test_ok(self):\n'
            '  print("fixture test print: \u00dd")\n'
            '  logging.warning("fixture test log: \u00c1")\n'
        )
        # Windows CP1252 remains the locale encoding, while both processes emit UTF-8.
        env = dict(os.environ, PYTHONUTF8='0', PYTHONIOENCODING='utf-8')
        with tempfile.TemporaryDirectory() as temporary:
            acceptance = Path(temporary) / 'test_cases.py'
            for import_error in (False, True):
                with self.subTest(import_error=import_error):
                    acceptance.write_text(
                        source + ('raise RuntimeError("fixture failed import")\n' if import_error else ''),
                        encoding='utf-8',
                    )
                    process = self.run_score_process(PILOT, acceptance, env=env)
                    result = json.loads(process.stdout)
                    self.assertEqual(result['acceptance_mode'], 'diagnostic')
                    self.assertFalse(result['accepted'])
                    diagnostics = ['fixture import print: \u00c1', 'WARNING:root:fixture import log: \u00dd']
                    if import_error:
                        self.assertEqual(process.returncode, 2)
                        self.assertEqual(result['execution_error'], 'fixture failed import')
                    else:
                        self.assertEqual(process.returncode, 1)
                        self.assertEqual(result['tests_run'], 1)
                        self.assertEqual(result['tasks_passed'], 1)
                        self.assertTrue(result['tasks']['Task1'])
                        diagnostics += ['fixture test print: \u00dd', 'WARNING:root:fixture test log: \u00c1']
                    self.assertCountEqual(process.stderr.decode('utf-8').splitlines(), diagnostics + [
                        'fixture native stdout: \u1ec7', 'fixture native stderr: \u1ec7',
                        'child stdout: \u1ec7', 'child stderr: \u1ec7',
                    ])

    def test_seeded_baseline_fails_every_task(self):
        code, result = self.run_score(PILOT / 'baseline')
        self.assertEqual(code, 1)
        self.assertEqual(result['tasks_passed'], 0)
        self.assertEqual(result['tests_run'], 36)
        self.assertEqual(result['acceptance_mode'], 'frozen')

    def test_published_snapshots_pass_with_matching_hashes(self):
        import hashlib
        summary = json.loads((PILOT / 'results/summary.json').read_text())
        for mode in ('solo', 'auto', 'full_team'):
            with self.subTest(mode=mode):
                workspace = PILOT / 'results' / mode
                self.assertEqual(hashlib.sha256((workspace / 'utilities.py').read_text(encoding='utf-8').encode('utf-8')).hexdigest(),
                                 summary['runs'][mode]['implementation_sha256'])
                code, result = self.run_score(workspace)
                self.assertEqual(code, 0, result)
                self.assertEqual(result['tasks_passed'], 6)
                self.assertEqual(result['tests_run'], 36)
                self.assertEqual(result['acceptance_mode'], 'frozen')
                self.assertEqual(result['missing_published_ids'], [])
                self.assertEqual(result['missing_published_success_ids'], [])
                self.assertEqual(result['unexpected_success_ids'], [])

    def test_skipped_acceptance_and_import_error_cannot_pass(self):
        with tempfile.TemporaryDirectory() as temporary:
            acceptance = Path(temporary) / 'test_cases.py'
            source = 'import unittest\n'
            for number in range(1, 7):
                source += (f'class Task{number}(unittest.TestCase):\n'
                           ' def test_ok(self): pass\n'
                           ' @unittest.skip("not executed")\n'
                           ' def test_missing(self): pass\n')
            acceptance.write_text(source, encoding='utf-8')
            code, result = self.run_score(PILOT / 'baseline', acceptance)
            self.assertEqual(code, 1)
            self.assertFalse(result['accepted'])
            self.assertEqual(result['skipped'], 6)
            self.assertEqual(result['tasks_passed'], 0)
            self.assertEqual(result['acceptance_mode'], 'diagnostic')
            acceptance.write_text('raise RuntimeError("fixture failed import")', encoding='utf-8')
            code, result = self.run_score(PILOT / 'baseline', acceptance)
            self.assertEqual(code, 2)
            self.assertIn('execution_error', result)

    def test_mixed_pass_and_expected_failure_cannot_pass(self):
        class PassingCase(unittest.TestCase):
            def test_ok(self):
                pass

        class ExpectedFailureCase(unittest.TestCase):
            @unittest.expectedFailure
            def test_known_failure(self):
                self.fail('fixture expected failure')

        scorer = self.load_score_module()
        for case_name in ('Task6', 'ExtraChecks'):
            with self.subTest(case_name=case_name):
                passing = [type(f'Task{number}', (PassingCase,), {})('test_ok')
                           for number in range(1, 7)]
                xfail = type(case_name, (ExpectedFailureCase,), {})('test_known_failure')
                suite = unittest.TestSuite([*passing, xfail])
                with (
                    mock.patch.object(unittest.defaultTestLoader, 'loadTestsFromModule',
                                      return_value=suite),
                    mock.patch.object(sys, 'path', sys.path.copy()),
                ):
                    result = scorer.score(PILOT, Path(__file__))

                self.assertFalse(result['accepted'])
                self.assertEqual(result['tests_run'], 7)
                self.assertEqual(result['expected_failures'], 1)
                self.assertEqual(result['skipped'], 0)
                self.assertEqual(result['tasks']['Task6'], case_name != 'Task6')
                self.assertEqual(result['tasks_passed'], 5 if case_name == 'Task6' else 6)
                self.assertEqual(len(result['failures']), 1)
                self.assertEqual(result['failures'][0]['task'], case_name)
                self.assertIn('fixture expected failure', result['failures'][0]['detail'])

    def run_stubbed_worker(self, *, diagnostic=False, omit=None, skip=None, no_outcome=None):
        scorer = self.load_score_module()
        utilities = ModuleType('utilities')
        for name in ('ExpiringCache', 'apply_transfers', 'deep_merge', 'paginate',
                     'parse_csv_rows', 'topological_order'):
            setattr(utilities, name, None)
        load_suite = unittest.TestLoader().loadTestsFromModule

        def success():
            pass

        def stop_without_outcome(test, result):
            result.startTest(test)
            result.stopTest(test)
            return result

        def synthetic_suite(module):
            tests = []
            for group in load_suite(module):
                for case in group:
                    if case.id() == omit:
                        continue
                    method = case.id().rsplit('.', 1)[-1]
                    setattr(case, method, unittest.skip('not executed')(lambda: None)
                            if case.id() == skip else success)
                    if case.id() == no_outcome:
                        case.run = partial(stop_without_outcome, case)
                    tests.append(case)
            return unittest.TestSuite(tests)

        argv = ['score.py', '--workspace', str(PILOT)]
        if diagnostic:
            argv += ['--acceptance', str(PILOT / 'acceptance/test_contract.py')]
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as temporary:
            result_path = Path(temporary) / 'result.json'
            with (
                mock.patch.object(sys, 'argv', [*argv, '--worker', str(result_path)]),
                mock.patch.object(sys, 'path', sys.path.copy()),
                mock.patch.dict(sys.modules, {'utilities': utilities}),
                mock.patch.object(unittest.defaultTestLoader, 'loadTestsFromModule',
                                  side_effect=synthetic_suite),
                redirect_stdout(output),
            ):
                code = scorer.main()
            self.assertEqual(output.getvalue(), '')
            return code, json.loads(result_path.read_text(encoding='utf-8'))

    def test_missing_published_test_rejects_otherwise_passing_frozen_groups(self):
        missing = 'pilot_acceptance.Task1.test_generator'
        code, result = self.run_stubbed_worker(omit=missing)
        self.assertEqual(code, 1, result)
        self.assertFalse(result['accepted'])
        self.assertEqual(result['acceptance_mode'], 'frozen')
        self.assertEqual(result['tests_run'], 35)
        self.assertEqual(result['missing_published_ids'], [missing])
        self.assertEqual(result['tasks_passed'], 5)
        self.assertFalse(result['tasks']['Task1'])

    def test_explicit_acceptance_is_diagnostic_even_when_all_groups_pass(self):
        code, result = self.run_stubbed_worker(diagnostic=True)
        self.assertEqual(code, 1, result)
        self.assertFalse(result['accepted'])
        self.assertEqual(result['acceptance_mode'], 'diagnostic')
        self.assertEqual(result['tasks_passed'], 6)

    def test_started_test_without_success_rejects_frozen_acceptance(self):
        incomplete = 'pilot_acceptance.Task1.test_generator'
        code, result = self.run_stubbed_worker(no_outcome=incomplete)
        self.assertEqual(code, 1, result)
        self.assertFalse(result['accepted'])
        self.assertEqual(result['tests_run'], 36)
        self.assertEqual(result['missing_published_ids'], [])
        self.assertEqual(result['unexpected_test_ids'], [])
        self.assertEqual(result['missing_published_success_ids'], [incomplete])
        self.assertEqual(result['tasks_passed'], 5)
        self.assertFalse(result['tasks']['Task1'])

    def test_one_skipped_test_marks_only_its_own_group_not_passed(self):
        skip = 'pilot_acceptance.Task3.test_empty_and_single'
        code, result = self.run_stubbed_worker(skip=skip)
        self.assertEqual(code, 1, result)
        self.assertFalse(result['accepted'])
        self.assertEqual(result['skipped'], 1)
        self.assertEqual(result['tasks_passed'], 5)
        self.assertFalse(result['tasks']['Task3'])
        self.assertEqual(result['missing_published_ids'], [])

    def test_parent_timeout_emits_execution_error_json(self):
        scorer = self.load_score_module()
        stdout, stderr = io.StringIO(), io.StringIO()
        timeout = subprocess.TimeoutExpired(['pilot-worker'], 60, output=b'partial output')
        with (
            mock.patch.object(sys, 'argv', ['score.py', '--workspace', str(PILOT)]),
            mock.patch.object(subprocess, 'run', side_effect=timeout) as run,
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = scorer.main()

        self.assertEqual(code, 2)
        result = json.loads(stdout.getvalue())
        self.assertFalse(result['accepted'])
        self.assertIn('timed out', result['execution_error'].lower())
        self.assertEqual(run.call_args.kwargs['timeout'], 60)
        self.assertIsNot(run.call_args.kwargs['stdout'], run.call_args.kwargs['stderr'])
        self.assertEqual(stderr.getvalue(), '')
