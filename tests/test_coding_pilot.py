"""Replay pilot snapshots and verify that acceptance requires passing tests."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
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

    def run_score(self, workspace, acceptance=None):
        command = [sys.executable, str(PILOT / 'score.py'), '--workspace', str(workspace)]
        if acceptance is not None:
            command += ['--acceptance', str(acceptance)]
        process = subprocess.run(command, capture_output=True, text=True, timeout=60)
        return process.returncode, json.loads(process.stdout)

    def test_seeded_baseline_fails_every_task(self):
        code, result = self.run_score(PILOT / 'baseline')
        self.assertEqual(code, 1)
        self.assertEqual(result['tasks_passed'], 0)
        self.assertEqual(result['tests_run'], 36)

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

    def test_parent_timeout_emits_execution_error_json(self):
        scorer = self.load_score_module()
        stdout, stderr = io.StringIO(), io.StringIO()
        timeout = subprocess.TimeoutExpired(['pilot-worker'], 60,
                                            output=b'partial output', stderr=b'partial error')
        with (
            mock.patch.object(sys, 'argv', ['score.py', '--workspace', str(PILOT)]),
            mock.patch.object(subprocess, 'run', side_effect=timeout),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = scorer.main()

        self.assertEqual(code, 2)
        result = json.loads(stdout.getvalue())
        self.assertFalse(result['accepted'])
        self.assertIn('timed out', result['execution_error'].lower())
        self.assertEqual(stderr.getvalue(), '')
