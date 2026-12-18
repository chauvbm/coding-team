"""Replay external-source artifacts and verify provenance, never dispatch agents."""
from contextlib import redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

PILOT = Path(__file__).resolve().parents[1] / 'benchmarks/external-sources'


def digest(path):
    return hashlib.sha256(path.read_text(encoding='utf-8').encode('utf-8')).hexdigest()


class ExternalSourceTests(unittest.TestCase):
    def test_noisy_acceptance_preserves_cli_json(self):
        env = dict(os.environ, PYTHONUTF8='0', PYTHONIOENCODING='utf-8')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runner = root / 'score.py'
            runner.write_bytes((PILOT / 'score.py').read_bytes())
            child = ("import os; "
                     "os.write(1, 'external child stdout: \\u1ec7\\n'.encode()); "
                     "os.write(2, 'external child stderr: \\u1ec7\\n'.encode())")
            (root / 'acceptance.py').write_text(
                "import os, subprocess, sys, unittest\n"
                "print('external fixture import log: \u00c1')\n"
                "os.write(1, 'external native stdout: \\u1ec7\\n'.encode())\n"
                "os.write(2, 'external native stderr: \\u1ec7\\n'.encode())\n"
                f"subprocess.run([sys.executable, '-c', {child!r}], check=True)\n"
                "class AcceptanceTest(unittest.TestCase):\n"
                "    def test_case(self):\n"
                "        print('external fixture test log: \u00dd')\n"
                "        self.fail('fixture failure')\n",
                encoding='utf-8',
            )
            run = subprocess.run([sys.executable, '-B', str(runner), '--workspace', str(root)],
                                 capture_output=True, env=env, timeout=30)

        self.assertEqual(run.returncode, 1, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['tests_run'], 1)
        self.assertFalse(result['accepted'])
        self.assertEqual(result['failures'][0]['test'], 'external_acceptance.AcceptanceTest.test_case')
        self.assertIn('fixture failure', result['failures'][0]['detail'])
        self.assertCountEqual(run.stderr.decode('utf-8').splitlines(), [
            'external fixture import log: \u00c1',
            'external fixture test log: \u00dd',
            'external native stdout: \u1ec7', 'external native stderr: \u1ec7',
            'external child stdout: \u1ec7', 'external child stderr: \u1ec7',
        ])

    def test_baseline_rejected_and_four_frozen_conditions_pass(self):
        for mode in ('baseline', 'control', 'solo', 'auto', 'full_team'):
            with self.subTest(mode=mode):
                workspace = PILOT / ('baseline' if mode == 'baseline' else 'results/' + mode)
                run = subprocess.run([sys.executable, str(PILOT / 'score.py'), '--workspace', str(workspace)],
                                     capture_output=True, text=True, timeout=50)
                result = json.loads(run.stdout)
                self.assertEqual(run.returncode, 1 if mode == 'baseline' else 0, result)
                self.assertEqual(result['accepted'], mode != 'baseline')
                self.assertEqual(result['tests_run'], 18)
                self.assertEqual(result['skipped'], 0)
                self.assertEqual(result['expected_failures'], 0)

    def run_stubbed_worker(self, *, wrong_id=False):
        spec = importlib.util.spec_from_file_location('external_score', PILOT / 'score.py')
        scorer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scorer)
        load_suite = unittest.defaultTestLoader.loadTestsFromModule

        def success():
            pass

        @unittest.expectedFailure
        def unsuccessful():
            raise AssertionError('known failed check')

        def synthetic_suite(module):
            suite = load_suite(module)
            for group in suite:
                for case in group:
                    case.setUp = success
                    method = case.id().rsplit('.', 1)[-1]
                    setattr(case, method, success)
                    if case.id() == 'external_acceptance.Clamp.test_boundaries':
                        if wrong_id:
                            case.id = lambda: 'external_acceptance.Clamp.test_replacement'
                        else:
                            setattr(case, method, unsuccessful)
            return suite

        output = io.StringIO()
        with tempfile.TemporaryDirectory() as temporary:
            result_path = Path(temporary) / 'result.json'
            with (
                mock.patch.object(sys, 'argv',
                                  ['score.py', '--worker', str(result_path), '--workspace', str(PILOT)]),
                mock.patch.dict(scorer.os.environ),
                mock.patch.object(unittest.defaultTestLoader, 'loadTestsFromModule',
                                  side_effect=synthetic_suite),
                redirect_stdout(output),
            ):
                code = scorer.main()
            self.assertEqual(output.getvalue(), '')
            return code, json.loads(result_path.read_text(encoding='utf-8'))

    def test_seventeen_passes_and_one_expected_failure_are_rejected(self):
        code, result = self.run_stubbed_worker()
        self.assertEqual(code, 1, result)
        self.assertFalse(result['accepted'])
        self.assertEqual(result['tests_run'], 18)
        self.assertEqual(result['skipped'], 0)
        self.assertEqual(result['expected_failures'], 1)
        self.assertEqual(result['missing_successful_ids'],
                         ['external_acceptance.Clamp.test_boundaries'])

    def test_equal_count_with_wrong_test_id_is_rejected(self):
        code, result = self.run_stubbed_worker(wrong_id=True)
        self.assertEqual(code, 1, result)
        self.assertFalse(result['accepted'])
        self.assertEqual(result['tests_run'], 18)
        self.assertEqual(result['expected_failures'], 0)
        self.assertEqual(result['missing_successful_ids'],
                         ['external_acceptance.Clamp.test_boundaries'])
        self.assertEqual(result['unexpected_successful_ids'],
                         ['external_acceptance.Clamp.test_replacement'])

    def test_source_license_contract_acceptance_and_result_hashes(self):
        sources = json.loads((PILOT / 'sources.json').read_text(encoding='utf-8'))
        for source in sources:
            for filename, metadata in source['files'].items():
                path = PILOT / 'baseline' / source['name'] / filename
                self.assertEqual(digest(path), metadata['sha256_utf8_lf'])
                original = path.read_text(encoding='utf-8')
                if metadata['original_line_endings'] == 'CRLF':
                    original = original.replace('\n', '\r\n')
                self.assertEqual(hashlib.sha256(original.encode('utf-8')).hexdigest(), metadata['sha256'])
        summary = json.loads((PILOT / 'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(digest(PILOT / 'TASK.md'), summary['contract_sha256_utf8_lf'])
        self.assertEqual(digest(PILOT / 'acceptance.py'), summary['acceptance_sha256_utf8_lf'])
        for mode, run in summary['runs'].items():
            for filename, expected in run['file_sha256_utf8_lf'].items():
                self.assertEqual(digest(PILOT / 'results' / mode / filename), expected)
                if filename.endswith('/LICENSE'):
                    self.assertEqual(digest(PILOT / 'results' / mode / filename), digest(PILOT / 'baseline' / filename))


if __name__ == '__main__':
    unittest.main()
