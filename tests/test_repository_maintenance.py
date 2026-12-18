"""Replay the frozen repository pilot; this never dispatches model workers."""
import ast
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest
from unittest import mock

PILOT = Path(__file__).resolve().parents[1] / 'benchmarks/repository-maintenance'


def score_with_published_ids(changes=''):
    # Generate inert bodies under the IDs from the fixture, not from the scorer's inventory.
    published = ast.parse((PILOT / 'acceptance.py').read_text(encoding='utf-8'))
    source = ['import unittest']
    for group in published.body:
        if isinstance(group, ast.ClassDef):
            source.append(f'class {group.name}(unittest.TestCase):')
            for method in group.body:
                if isinstance(method, ast.FunctionDef) and method.name.startswith('test_'):
                    source.append(f'    def {method.name}(self): pass')

    # Replay against a disposable synthetic suite, through the public CLI.
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        runner = root / 'score.py'
        runner.write_bytes((PILOT / 'score.py').read_bytes())
        (root / 'acceptance.py').write_text('\n'.join(source) + '\n' + dedent(changes),
                                           encoding='utf-8')
        run = subprocess.run([sys.executable, '-B', str(runner), '--workspace', str(root)],
                             capture_output=True, timeout=30)
        return run.returncode, json.loads(run.stdout)


class RepositoryMaintenanceTests(unittest.TestCase):
    def test_noisy_acceptance_preserves_cli_json(self):
        env = dict(os.environ, PYTHONUTF8='0', PYTHONIOENCODING='utf-8')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runner = root / 'score.py'
            runner.write_bytes((PILOT / 'score.py').read_bytes())
            child = ("import os; "
                     "os.write(1, 'maintenance child stdout: \\u1ec7\\n'.encode()); "
                     "os.write(2, 'maintenance child stderr: \\u1ec7\\n'.encode())")
            (root / 'acceptance.py').write_text(
                "import os, subprocess, sys, unittest\n"
                "print('maintenance fixture import log: \u00c1')\n"
                "os.write(1, 'maintenance native stdout: \\u1ec7\\n'.encode())\n"
                "os.write(2, 'maintenance native stderr: \\u1ec7\\n'.encode())\n"
                f"subprocess.run([sys.executable, '-c', {child!r}], check=True)\n"
                "class AcceptanceTest(unittest.TestCase):\n"
                "    def test_case(self):\n"
                "        print('maintenance fixture test log: \u00dd')\n"
                "        print('maintenance fixture stderr: \u1ec7', file=sys.stderr)\n",
                encoding='utf-8',
            )
            run = subprocess.run([sys.executable, '-B', str(runner), '--workspace', str(root)],
                                 capture_output=True, env=env, timeout=30)

        self.assertEqual(run.returncode, 1, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['tests_run'], 1)
        self.assertFalse(result['accepted'])
        self.assertFalse(result['passed_available_checks'])
        self.assertCountEqual(run.stderr.decode('utf-8').splitlines(), [
            'maintenance fixture import log: \u00c1',
            'maintenance fixture test log: \u00dd',
            'maintenance fixture stderr: \u1ec7',
            'maintenance native stdout: \u1ec7', 'maintenance native stderr: \u1ec7',
            'maintenance child stdout: \u1ec7', 'maintenance child stderr: \u1ec7',
        ])

    def score(self, workspace):
        run = subprocess.run([sys.executable, str(PILOT / 'score.py'), '--workspace', str(workspace)],
                             capture_output=True, text=True, timeout=120)
        return run.returncode, json.loads(run.stdout)

    def test_parent_worker_timeout_returns_single_json_error(self):
        scorer = str(PILOT / 'score.py')
        args = [scorer, '--workspace', str(PILOT / 'baseline')]
        timeout = subprocess.TimeoutExpired(args, 120, output=b'partial child stdout')
        stdout, stderr = io.StringIO(), io.StringIO()

        with (
            mock.patch.object(sys, 'argv', args),
            mock.patch.object(subprocess, 'run', side_effect=timeout) as run,
            redirect_stdout(stdout), redirect_stderr(stderr),
            self.assertRaises(SystemExit) as caught,
        ):
            runpy.run_path(scorer, run_name='__main__')

        self.assertEqual(caught.exception.code, 2)
        self.assertEqual(json.loads(stdout.getvalue()), {
            'accepted': False,
            'execution_error': 'Maintenance acceptance timed out after 120 seconds',
        })
        self.assertEqual(run.call_args.kwargs['timeout'], 120)
        self.assertIsNot(run.call_args.kwargs['stdout'], run.call_args.kwargs['stderr'])
        self.assertEqual(stderr.getvalue(), '')

    def test_all_frozen_ids_must_succeed_for_acceptance(self):
        permission_error = 'symlink unavailable: [WinError 1314] A required privilege is not held by the client'
        denied_links = {
            'test_broken_link_rejected': r'C:\fixture\skill\scripts\broken',
            'test_in_root_link_also_rejected': r'C:\fixture\skill\scripts\copy',
            'test_linked_directory_rejected': r'C:\fixture\skill\references',
            'test_linked_entry_rejected_before_destination': r'C:\fixture\skill\SKILL.md',
            'test_nested_outside_link_rejected': r'C:\fixture\skill\scripts\secret.json',
        }
        for symlinks_available in (True, False):
            with self.subTest(symlinks_available=symlinks_available):
                skip_details = {} if symlinks_available else {
                    method: f'{permission_error}: {link!r}' for method, link in denied_links.items()
                }
                changes = '\n'.join(
                    f'SafeExport.{method} = unittest.skip({detail!r})(SafeExport.{method})'
                    for method, detail in skip_details.items()
                )
                code, result = score_with_published_ids(changes)
                self.assertEqual(code, 0, result)
                self.assertEqual(result['tests_run'], 15)
                self.assertIs(result['passed_available_checks'], True)
                self.assertIs(result['accepted'], symlinks_available)
                self.assertEqual(result['skipped'], 0 if symlinks_available else 5)
                self.assertEqual(result['coverage_limits'], [
                    skip_details[method] for method in sorted(skip_details)
                ])
                self.assertEqual(result['missing_successful_ids'], [
                    f'maintenance_acceptance.SafeExport.{method}' for method in sorted(skip_details)
                ])

    def test_fourteen_published_passes_and_one_expected_failure_are_rejected(self):
        code, result = score_with_published_ids('''
            @unittest.expectedFailure
            def fails(self):
                self.fail('published fixture expected failure')

            SafeExport.test_normal_export_omits_oracle = fails
            ''')
        test_id = 'maintenance_acceptance.SafeExport.test_normal_export_omits_oracle'
        self.assertEqual(code, 1, result)
        self.assertEqual(result['tests_run'], 15)
        self.assertEqual(result['expected_failures'], 1)
        self.assertFalse(result['accepted'])
        self.assertFalse(result['passed_available_checks'])
        self.assertEqual(result['missing_successful_ids'], [test_id])
        self.assertEqual(result['unexpected_successful_ids'], [])
        self.assertEqual(result['failures'][0]['test'], test_id)
        self.assertIn('published fixture expected failure', result['failures'][0]['detail'])

    def test_wrong_and_duplicate_ids_are_rejected_even_at_frozen_count(self):
        for replacement, duplicate in (('test_not_published', False), ('test_broken_link_rejected', True)):
            with self.subTest(duplicate=duplicate):
                code, result = score_with_published_ids(f'''
                    SafeExport.test_not_published = lambda self: None

                    def load_tests(loader, suite, pattern):
                        cases = [test for group in suite for test in group]
                        cases.remove(SafeExport('test_normal_export_omits_oracle'))
                        cases.remove(SafeExport('test_not_published'))
                        cases.append(SafeExport({replacement!r}))
                        return unittest.TestSuite(cases)
                    ''')
                prefix = 'maintenance_acceptance.SafeExport.'
                self.assertEqual(code, 1, result)
                self.assertEqual(result['tests_run'], 15)
                self.assertFalse(result['accepted'])
                self.assertFalse(result['passed_available_checks'])
                self.assertEqual(result['missing_successful_ids'], [prefix + 'test_normal_export_omits_oracle'])
                self.assertEqual(result['unexpected_successful_ids'], [prefix + replacement])

    def test_started_frozen_id_without_an_outcome_is_rejected(self):
        code, result = score_with_published_ids('''
            def incomplete_run(self, result):
                if self._testMethodName == 'test_normal_export_omits_oracle':
                    result.startTest(self)
                    result.stopTest(self)
                    return result
                return unittest.TestCase.run(self, result)

            SafeExport.run = incomplete_run
            ''')
        self.assertEqual(code, 1, result)
        self.assertEqual(result['tests_run'], 15)
        self.assertFalse(result['accepted'])
        self.assertFalse(result['passed_available_checks'])
        self.assertEqual(result['missing_successful_ids'], [
            'maintenance_acceptance.SafeExport.test_normal_export_omits_oracle',
        ])

    def test_unavailable_windows_symlink_is_a_coverage_limit_only_for_symlink_ids(self):
        reason = 'symlink unavailable: [WinError 1314] A required privilege is not held by the client'
        for method, available in (('test_broken_link_rejected', True), ('test_normal_export_omits_oracle', False)):
            with self.subTest(method=method):
                code, result = score_with_published_ids(f'''
                    SafeExport.{method} = unittest.skip({reason!r})(SafeExport.{method})
                    ''')
                self.assertEqual(code, 0 if available else 1, result)
                self.assertEqual(result['tests_run'], 15)
                self.assertEqual(result['skipped'], 1)
                self.assertEqual(result['coverage_limits'], [reason])
                self.assertEqual(result['passed_available_checks'], available)
                self.assertFalse(result['accepted'])
                self.assertEqual(result['missing_successful_ids'], [f'maintenance_acceptance.SafeExport.{method}'])

    def test_unmodified_repository_baseline_is_rejected(self):
        code, result = self.score(PILOT / 'baseline')
        self.assertEqual(code, 1)
        self.assertFalse(result['passed_available_checks'])
        self.assertTrue(result['failures'])

    def test_all_published_implementations(self):
        for mode in ('solo', 'auto', 'full_team'):
            with self.subTest(mode=mode):
                code, result = self.score(PILOT / 'results' / mode)
                self.assertEqual(code, 0, result)
                self.assertEqual(result['tests_run'], 15)
                self.assertTrue(result['passed_available_checks'])
                self.assertEqual(result['accepted'], result['skipped'] == 0)
                if os.name != 'nt':
                    self.assertEqual(result['skipped'], 0, result)
                    self.assertTrue(result['accepted'])

    def test_frozen_contract_acceptance_and_implementation_hashes(self):
        summary = json.loads((PILOT / 'results/summary.json').read_text(encoding='utf-8'))
        def digest(path):
            return hashlib.sha256(path.read_text(encoding='utf-8').encode('utf-8')).hexdigest()
        self.assertEqual(digest(PILOT / 'TASK.md'), summary['contract_sha256'])
        self.assertEqual(digest(PILOT / 'acceptance.py'), summary['acceptance_sha256'])
        for mode, run in summary['runs'].items():
            for filename, expected in run['implementation_sha256'].items():
                self.assertEqual(digest(PILOT / 'results' / mode / 'scripts' / filename), expected)


if __name__ == '__main__':
    unittest.main()
