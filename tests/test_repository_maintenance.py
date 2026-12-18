"""Replay the frozen repository pilot; this never dispatches model workers."""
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
import unittest
from unittest import mock

PILOT = Path(__file__).resolve().parents[1] / 'benchmarks/repository-maintenance'


class RepositoryMaintenanceTests(unittest.TestCase):
    def test_noisy_acceptance_preserves_cli_json(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runner = root / 'score.py'
            runner.write_bytes((PILOT / 'score.py').read_bytes())
            (root / 'acceptance.py').write_text(
                "import unittest\n"
                "print('maintenance fixture import log')\n"
                "class AcceptanceTest(unittest.TestCase):\n"
                "    def test_case(self):\n"
                "        print('maintenance fixture test log')\n",
                encoding='utf-8',
            )
            run = subprocess.run([sys.executable, '-B', str(runner), '--workspace', str(root)],
                                 capture_output=True, text=True, timeout=30)

        self.assertEqual(run.returncode, 1, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['tests_run'], 1)
        self.assertFalse(result['accepted'])
        self.assertIn('maintenance fixture import log', run.stderr)
        self.assertIn('maintenance fixture test log', run.stderr)

    def score(self, workspace):
        run = subprocess.run([sys.executable, str(PILOT / 'score.py'), '--workspace', str(workspace)],
                             capture_output=True, text=True, timeout=120)
        return run.returncode, json.loads(run.stdout)

    def test_parent_worker_timeout_returns_single_json_error(self):
        scorer = str(PILOT / 'score.py')
        args = [scorer, '--workspace', str(PILOT / 'baseline')]
        timeout = subprocess.TimeoutExpired(
            args, 120, output=b'partial child stdout', stderr=b'partial child stderr')
        stdout, stderr = io.StringIO(), io.StringIO()

        with mock.patch.object(sys, 'argv', args), mock.patch.object(subprocess, 'run', side_effect=timeout):
            with redirect_stdout(stdout), redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
                runpy.run_path(scorer, run_name='__main__')

        self.assertEqual(caught.exception.code, 2)
        self.assertEqual(json.loads(stdout.getvalue()), {
            'accepted': False,
            'execution_error': 'Maintenance acceptance timed out after 120 seconds',
        })
        self.assertEqual(stderr.getvalue(), '')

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
