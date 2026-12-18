"""Replay frozen maintenance acceptance in a separate process; no agent invocation."""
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


# This inventory is independent of what the acceptance loader discovers.
SYMLINK_TESTS = (
    'test_linked_entry_rejected_before_destination', 'test_nested_outside_link_rejected',
    'test_linked_directory_rejected', 'test_broken_link_rejected', 'test_in_root_link_also_rejected',
)
FROZEN_TESTS = {
    'LedgerOperations': (
        'test_record_review_preserves_audit_and_makes_delivery_ready',
        'test_stale_review_is_saved_but_cannot_pass', 'test_writer_cannot_be_independent_qa',
        'test_rejected_review_remains_after_later_approval', 'test_unknown_field_and_stale_revision_do_not_write',
        'test_budget_reserve_then_use', 'test_budget_invalid_input_or_unreserved_use_does_not_write',
        'test_budget_excess_is_recorded_and_holds', 'test_two_concurrent_revisions_have_one_winner',
    ),
    'SafeExport': ('test_normal_export_omits_oracle', *SYMLINK_TESTS),
}
FROZEN_IDS = Counter(f'maintenance_acceptance.{group}.{method}'
                     for group, methods in FROZEN_TESTS.items() for method in methods)
SYMLINK_IDS = {f'maintenance_acceptance.SafeExport.{method}' for method in SYMLINK_TESTS}


class Results(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.started = Counter()
        self.successes = Counter()

    def startTest(self, test):
        super().startTest(test)
        self.started[test.id()] += 1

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
                '--workspace', str(args.workspace.resolve())], stdout=subprocess.PIPE, timeout=120)
        except subprocess.TimeoutExpired as error:
            print(json.dumps({'accepted': False,
                'execution_error': f'Maintenance acceptance timed out after {error.timeout} seconds'}))
            return 2
        sys.stdout.buffer.write(run.stdout)
        return run.returncode
    try:
        os.environ['MAINTENANCE_WORKSPACE'] = str(args.workspace.resolve())
        with redirect_stdout(sys.stderr):
            spec = importlib.util.spec_from_file_location(
                'maintenance_acceptance', Path(__file__).with_name('acceptance.py'))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            result = Results()
            unittest.defaultTestLoader.loadTestsFromModule(module).run(result)
        skipped_ids = Counter(test.id() for test, _ in result.skipped)
        coverage_only = all(test.id() in SYMLINK_IDS and detail.startswith('symlink unavailable: ')
                            for test, detail in result.skipped)
        passed = (result.wasSuccessful() and not result.expectedFailures and coverage_only
                  and result.started == FROZEN_IDS and result.successes + skipped_ids == FROZEN_IDS)
        print(json.dumps({'tests_run': result.testsRun, 'skipped': len(result.skipped),
            'passed_available_checks': passed, 'accepted': passed and result.successes == FROZEN_IDS,
            'expected_failures': len(result.expectedFailures),
            'missing_successful_ids': sorted((FROZEN_IDS - result.successes).elements()),
            'unexpected_successful_ids': sorted((result.successes - FROZEN_IDS).elements()),
            'failures': [{'test': test.id(), 'detail': detail}
                         for test, detail in result.failures + result.errors + result.expectedFailures],
            'coverage_limits': [detail for _, detail in result.skipped]}, indent=2))
        return 0 if passed else 1
    except Exception as error:
        print(json.dumps({'accepted': False, 'execution_error': str(error)}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
