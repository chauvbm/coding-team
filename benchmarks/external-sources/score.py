"""Replay frozen external-module acceptance; no model or network calls."""
import argparse
from collections import Counter
from contextlib import redirect_stdout
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest


# The published suite was frozen at these 18 fully qualified test IDs.
FROZEN_TESTS = {
    'Clamp': (
        'test_boundaries', 'test_comparable_strings', 'test_defaults_and_empty',
        'test_empty_reversed_bounds', 'test_scalar_compatibility', 'test_streaming',
    ),
    'Combination': (
        'test_all_small_ranks', 'test_invalid_order_and_bounds',
        'test_large_first_and_last_without_pool', 'test_one_shot_empty',
        'test_public_export_and_old_negative_rank', 'test_type_checks',
    ),
    'Mapping': (
        'test_duplicate_insertion_order', 'test_existing_parser_unchanged',
        'test_non_strict_skips_bad_line', 'test_quotes_multiline_escape_and_no_interpolation',
        'test_strict_reports_start_line', 'test_values_comments_and_key_only',
    ),
}


class Results(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.successes = Counter()

    def addSuccess(self, test):
        super().addSuccess(test)
        self.successes[test.id()] += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.worker:
        # Let diagnostics go directly to stderr; keep JSON bytes until the worker exits.
        try:
            run = subprocess.run([sys.executable, str(Path(__file__).resolve()), '--worker',
                '--workspace', str(args.workspace.resolve())], stdout=subprocess.PIPE, timeout=45)
        except subprocess.TimeoutExpired:
            print(json.dumps({'accepted': False, 'execution_error': 'acceptance exceeded 45 seconds'}))
            return 2
        sys.stdout.buffer.write(run.stdout)
        return run.returncode
    try:
        os.environ['EXTERNAL_WORKSPACE'] = str(args.workspace.resolve())
        with redirect_stdout(sys.stderr):
            spec = importlib.util.spec_from_file_location(
                'external_acceptance', Path(__file__).with_name('acceptance.py'))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            result = Results()
            unittest.defaultTestLoader.loadTestsFromModule(module).run(result)
        expected = Counter(f'external_acceptance.{group}.{method}'
                           for group, methods in FROZEN_TESTS.items() for method in methods)
        missing = sorted((expected - result.successes).elements())
        unexpected = sorted((result.successes - expected).elements())
        accepted = (result.wasSuccessful() and result.testsRun == sum(expected.values())
                    and not result.skipped and not result.expectedFailures and not missing and not unexpected)
        print(json.dumps({'tests_run': result.testsRun, 'skipped': len(result.skipped),
            'expected_failures': len(result.expectedFailures),
            'missing_successful_ids': missing, 'unexpected_successful_ids': unexpected,
            'accepted': accepted,
            'failures': [{'test': test.id(), 'detail': detail}
                         for test, detail in result.failures + result.errors + result.expectedFailures]},
            indent=2))
        return 0 if accepted else 1
    except Exception as error:
        print(json.dumps({'accepted': False, 'execution_error': str(error)}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
