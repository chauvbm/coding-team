"""Score the repository pilot; this never dispatches model workers."""
import ast
import errno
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


def score_with_published_ids(changes='', *, live_changes='', frozen_replay=False):
    # Keep IDs from the fixture, not the scorer. Stub only the OS operation behind
    # symlink_to so the score subprocess exercises the real live/frozen setup.
    frozen = (PILOT / 'acceptance.py').read_text(encoding='utf-8')
    source = ['import unittest', 'from unittest import mock', 'symlink_error = None']
    for group in ast.parse(frozen).body:
        if not isinstance(group, ast.ClassDef):
            continue
        source.append(f'class {group.name}(unittest.TestCase):')
        for method in group.body:
            if not isinstance(method, ast.FunctionDef):
                continue
            if group.name == 'SafeExport' and method.name == 'link':
                source.append('    ' + ast.get_source_segment(frozen, method))
            elif method.name.startswith('test_'):
                if group.name == 'SafeExport' and method.name != 'test_normal_export_omits_oracle':
                    source.extend([
                        f'    def {method.name}(self):',
                        '        path = mock.Mock()',
                        '        path.symlink_to.side_effect = symlink_error',
                        '        self.link(path, "target")',
                        '        path.symlink_to.assert_called_once_with("target", target_is_directory=False)',
                    ])
                else:
                    source.append(f'    def {method.name}(self): pass')

    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        runner = root / 'score.py'
        runner.write_bytes((PILOT / 'score.py').read_bytes())
        (root / 'acceptance.py').write_text('\n'.join(source) + '\n' + dedent(changes),
                                           encoding='utf-8')
        live = (PILOT / 'acceptance-live.py').read_text(encoding='utf-8')
        (root / 'acceptance-live.py').write_text(live + '\n' + dedent(live_changes), encoding='utf-8')
        command = [sys.executable, '-B', str(runner), '--workspace', str(root)]
        if frozen_replay:
            command.append('--frozen-replay')
        run = subprocess.run(command, capture_output=True, timeout=30)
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
            (root / 'acceptance-live.py').write_text(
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

    def test_all_frozen_ids_succeed_when_symlinks_work(self):
        code, result = score_with_published_ids()
        self.assertEqual(code, 0, result)
        self.assertEqual(result['tests_run'], 15)
        self.assertIs(result['passed_available_checks'], True)
        self.assertIs(result['accepted'], True)
        self.assertEqual(result['skipped'], 0)
        self.assertEqual(result['coverage_limits'], [])
        self.assertEqual(result['missing_successful_ids'], [])

    @unittest.skipUnless(os.name == 'nt', 'tests WinError behavior')
    def test_windows_privilege_and_unsupported_operation_limit_coverage(self):
        for winerror in (1314, 50):
            with self.subTest(winerror=winerror):
                code, result = score_with_published_ids(
                    f'symlink_error = OSError(0, "fixture message", "fixture link", {winerror})')
                self.assertEqual(code, 0, result)
                self.assertEqual(result['tests_run'], 15)
                self.assertEqual(result['skipped'], 5)
                self.assertIs(result['passed_available_checks'], True)
                self.assertIs(result['accepted'], False)
                self.assertEqual(result['failures'], [])
                self.assertEqual(len(result['missing_successful_ids']), 5)
                self.assertEqual(len(result['coverage_limits']), 5)
                for detail in result['coverage_limits']:
                    self.assertIn(f'[WinError {winerror}]', detail)

    def test_symlink_io_errors_fail_instead_of_limiting_coverage(self):
        for err, winerror in ((errno.EINVAL, None), (0, 87), (errno.EACCES, None),
                              (0, 5), (errno.ENOSPC, None), (0, 112)):
            with self.subTest(errno=err, winerror=winerror):
                code, result = score_with_published_ids(
                    f'symlink_error = OSError({err}, "fixture I/O failure", "fixture link", {winerror!r})')
                self.assertEqual(code, 1, result)
                self.assertEqual(result['tests_run'], 15)
                self.assertEqual(result['skipped'], 0)
                self.assertIs(result['passed_available_checks'], False)
                self.assertIs(result['accepted'], False)
                self.assertEqual(result['coverage_limits'], [])
                self.assertEqual(len(result['failures']), 5)
                for failure in result['failures']:
                    self.assertIn('fixture I/O failure', failure['detail'])

    @unittest.skipUnless(os.name == 'nt', 'tests WinError behavior')
    def test_frozen_replay_is_explicit_and_preserves_historical_privilege_skips(self):
        code, result = score_with_published_ids(
            'symlink_error = OSError(0, "fixture privilege error", "fixture link", 1314)',
            frozen_replay=True)
        self.assertEqual(code, 0, result)
        self.assertEqual(result['tests_run'], 15)
        self.assertEqual(result['skipped'], 5)
        self.assertTrue(result['passed_available_checks'])
        self.assertFalse(result['accepted'])
        code, result = score_with_published_ids(
            f'symlink_error = OSError({errno.EINVAL}, "fixture invalid argument")',
            frozen_replay=True)
        self.assertEqual(code, 1, result)
        self.assertEqual(result['skipped'], 5)  # Frozen fixture still skips all OSErrors.
        self.assertEqual(result['coverage_limits'], [])
        self.assertEqual(len(result['failures']), 5)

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
                code, result = score_with_published_ids(live_changes=f'''
                    import unittest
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

    def test_fabricated_symlink_skip_reason_is_rejected_even_for_a_symlink_id(self):
        reason = 'symlink unavailable: [WinError 1314] A required privilege is not held by the client'
        code, result = score_with_published_ids(f'''
            SafeExport.test_broken_link_rejected = unittest.skip({reason!r})(SafeExport.test_broken_link_rejected)
            ''')
        test_id = 'maintenance_acceptance.SafeExport.test_broken_link_rejected'
        self.assertEqual(code, 1, result)
        self.assertEqual(result['tests_run'], 15)
        self.assertEqual(result['skipped'], 1)
        self.assertEqual(result['coverage_limits'], [])
        self.assertFalse(result['passed_available_checks'])
        self.assertFalse(result['accepted'])
        self.assertEqual(result['missing_successful_ids'], [test_id])
        self.assertEqual(result['failures'], [{'test': test_id, 'detail': f'unexpected skip: {reason}'}])

    @unittest.skipUnless(os.name == 'nt', 'tests WinError behavior')
    def test_confirmed_symlink_error_can_only_waive_the_exact_symlink_test_ids(self):
        code, result = score_with_published_ids('''
            symlink_error = OSError(0, "fixture message", "fixture link", 1314)
            SafeExport.test_normal_export_omits_oracle = SafeExport.test_broken_link_rejected
            ''')
        self.assertEqual(code, 1, result)
        self.assertEqual(result['tests_run'], 15)
        self.assertEqual(result['skipped'], 6)
        self.assertEqual(len(result['coverage_limits']), 5)
        self.assertFalse(result['passed_available_checks'])
        self.assertFalse(result['accepted'])
        self.assertEqual(len(result['failures']), 1)
        self.assertEqual(result['failures'][0]['test'], 'maintenance_acceptance.SafeExport.test_normal_export_omits_oracle')
        self.assertIn('unexpected skip:', result['failures'][0]['detail'])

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
